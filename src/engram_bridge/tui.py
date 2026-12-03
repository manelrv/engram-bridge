"""`engram-bridge tui`: an interactive panel (stdlib curses). Human-only: not part of the JSON contract.

`Model` holds the state and runs every action through `cli.main(... --json ...)`, so each action goes through the
same code paths and guards as the command line (no second copy of any validation). `run` is only a thin curses
view over it."""
import functools
import io
import json
import locale
import os
import sys
import tempfile
import textwrap
import unicodedata
from contextlib import redirect_stderr, redirect_stdout
from typing import NamedTuple

from . import cli, schedule
from . import config as cfgmod

LOG_LINES = 200

# Rose Pine, as used by the engram and gentle-ai TUIs. The terminal keeps its own background.
PALETTE = {"lavender": "c4a7e7", "mauve": "ebbcba", "teal": "9ccfd8", "red": "eb6f92", "yellow": "f1ca93",
           "subtext": "908caa", "overlay": "6e6a86"}

# role: (palette colour, extra attrs with colours, 8-colour fallback or None = terminal default, attrs without
# colours). Colour never carries a state alone: every status also has a glyph or a word.
ROLES = {
    "title": ("lavender", "A_BOLD", "COLOR_MAGENTA", "A_BOLD"),
    "key": ("lavender", "", "COLOR_MAGENTA", "A_BOLD"),
    "selected": ("lavender", "A_BOLD", "COLOR_MAGENTA", "A_BOLD|A_REVERSE"),
    "section": ("mauve", "A_BOLD", None, "A_BOLD"),
    "ok": ("teal", "", "COLOR_CYAN", ""),
    "fail": ("red", "", "COLOR_RED", "A_BOLD"),
    "error": ("red", "A_BOLD", "COLOR_RED", "A_BOLD"),
    "warn": ("yellow", "", "COLOR_YELLOW", ""),
    "idle": ("subtext", "A_ITALIC", None, "A_DIM"),
    "muted": ("subtext", "", None, "A_DIM"),
    "border": ("overlay", "", None, "A_DIM"),
    "text": (None, "", None, ""),
}
UNICODE = {"cursor": "\u25b8 ", "ok": "\u2713", "fail": "\u2717", "warn": "!", "sep": " \u2022 ", "rule": "\u2500",
           "box": ("\u256d", "\u256e", "\u2570", "\u256f", "\u2502"), "more": "\u2026"}
ASCII = {"cursor": "> ", "ok": "+", "fail": "x", "warn": "!", "sep": " | ", "rule": "-", "box": ("+", "+", "+", "+", "|"),
         "more": "..."}
SEP = " \u2022 "  # the separator wrap_help measures; ASCII mode draws " | " (same width)


def nearest_256(hex_colour):
    """The xterm-256 colour (16-255: the fixed cube and grey ramp) closest to an RRGGBB colour."""
    want = tuple(int(hex_colour[i:i + 2], 16) for i in (0, 2, 4))
    levels = (0, 95, 135, 175, 215, 255)
    best = None
    for n in range(16, 256):
        if n < 232:
            rgb = tuple(levels[(n - 16) // d % 6] for d in (36, 6, 1))
        else:
            rgb = (8 + (n - 232) * 10,) * 3
        dist = sum((a - b) ** 2 for a, b in zip(want, rgb))
        if best is None or dist < best[0]:
            best = (dist, n)
    return best[1]


def _attrs(curses, spec):
    out = 0
    for name in filter(None, spec.split("|")):
        out |= getattr(curses, name, 0)
    return out


class Theme:
    """Role -> curses attribute. Built once per run from what the terminal can do: exact Rose Pine when it can
    redefine colours, the nearest xterm-256 colours when it has 256, the 8 basic colours when it has 8, bold, dim
    and reverse when it has no colours."""

    def __init__(self, curses):
        self.mode = "none"
        self.attrs = {}
        try:
            colours = curses.has_colors()
        except curses.error:
            colours = False
        if colours:
            try:
                curses.use_default_colors()
                background = -1
            except curses.error:
                background = curses.COLOR_BLACK
            total = getattr(curses, "COLORS", 0)
            self.mode = "256" if total >= 256 else "8" if total >= 8 else "none"
        if self.mode == "none":
            self.attrs = {role: _attrs(curses, spec[3]) for role, spec in ROLES.items()}
            return
        ids = self._colour_ids(curses) if self.mode == "256" else {}
        pairs = {}
        for role, (name, extra, basic, plain) in ROLES.items():
            colour = ids.get(name) if self.mode == "256" else (getattr(curses, basic) if basic else None)
            if colour is None:  # the terminal's own foreground
                self.attrs[role] = _attrs(curses, extra if self.mode == "256" else plain)
                continue
            if colour not in pairs:
                pairs[colour] = len(pairs) + 1
                curses.init_pair(pairs[colour], colour, background)
            self.attrs[role] = curses.color_pair(pairs[colour]) | _attrs(curses, extra)

    @staticmethod
    def _colour_ids(curses):
        """Colour number per palette name: exact (init_color on the top slots) when the terminal can redefine
        colours, else the nearest xterm-256 colour."""
        ids = {name: nearest_256(hex_) for name, hex_ in PALETTE.items()}
        try:
            exact = curses.can_change_color()
        except curses.error:
            exact = False
        if exact:
            slot = curses.COLORS - len(PALETTE)
            for name, hex_ in PALETTE.items():
                rgb = [int(hex_[i:i + 2], 16) * 1000 // 255 for i in (0, 2, 4)]
                try:
                    curses.init_color(slot, *rgb)
                    ids[name] = slot
                except curses.error:
                    pass
                slot += 1
        return ids

    def attr(self, role):
        return self.attrs[role]


def glyphs(encoding=None):
    """Unicode glyphs when the locale can encode them, ASCII otherwise."""
    try:
        "\u25b8\u2713\u2717\u2022\u2500\u256d\u2026".encode(encoding or locale.getpreferredencoding(False))
        return UNICODE
    except (UnicodeEncodeError, LookupError):
        return ASCII


class Look(NamedTuple):
    theme: Theme
    g: dict


class Row(NamedTuple):
    kind: str  # "target" | "project"
    target: str
    project: str | None
    text: str
    server: str = ""
    run: dict | None = None


def clean(text):
    """Printable text only: nothing from a log or an error can drive the terminal."""
    return "".join("?" if unicodedata.category(c) == "Cc" else c for c in str(text))


def last_line(text):
    """The last non-empty line of a (possibly multi-line) error: where the cause is."""
    lines = [l.strip() for l in str(text).splitlines() if l.strip()]
    return lines[-1] if lines else ""


class Model:
    def __init__(self, config=None):
        self.config = config
        self.targets = []
        self.error = None

    def call(self, *argv, stdin=None):
        """Run one CLI command. Returns (rc, json document or None, error text). `stdin` is the text the command
        reads from stdin (used for the token only)."""
        args = ["--json"] + (["--config", self.config] if self.config else []) + list(argv)
        out, err, old = io.StringIO(), io.StringIO(), sys.stdin
        if stdin is not None:
            sys.stdin = io.StringIO(stdin)
        try:
            with redirect_stdout(out), redirect_stderr(err):
                try:
                    rc = cli.main(args)
                except SystemExit as ex:
                    rc = ex.code if isinstance(ex.code, int) else 1
        finally:
            sys.stdin = old
        try:
            doc = json.loads(out.getvalue())
        except ValueError:
            doc = None
        doc = doc if isinstance(doc, dict) else None
        message = (doc or {}).get("error") or err.getvalue().strip() or "exit %d" % rc
        return rc, doc, clean(message)

    def config_in_use(self):
        """The config path the CLI resolves (--config > ENGRAM_BRIDGE_CONFIG > XDG default)."""
        return clean(cfgmod.config_path(self.config))

    def refresh(self):
        rc, status, err = self.call("status")
        rc2, listing, err2 = self.call("list")
        if rc or rc2 or not status or not listing:
            self.targets, self.error = [], err if rc else err2
            return
        servers = {t["name"]: t["server"] for t in listing["targets"]}
        self.targets = [{"name": t["name"], "server": servers.get(t["name"], ""), "projects": t["projects"]}
                        for t in status["targets"]]
        self.error = None

    @staticmethod
    def describe_run(r):
        if not r:
            return "never run"
        what = "ok, %d new, %d upd, %d skip" % (r["imported"], r["updated"], r["skipped"]) if r["ok"] else \
            "failed: %s" % (last_line(r["error"]) or "unknown error")
        return clean("%s  %s%s" % (what, r["time"], "  [remirror pending]" if r["pending_remirror"] else ""))

    def rows(self):
        rows = []
        for t in self.targets:
            rows.append(Row("target", t["name"], None, clean("%s  %s" % (t["name"], t["server"])), clean(t["server"])))
            for p in t["projects"]:
                rows.append(Row("project", t["name"], p["name"],
                                clean("  %s  %s" % (p["name"], self.describe_run(p["last_run"]))), "", p["last_run"]))
        return rows

    def _result(self, rc, doc, err, done):
        self.refresh()
        return rc == 0, done if rc == 0 else err

    def sync(self, target=None, project=None):
        argv = ["run"] + (["--target", target] if target else []) + (["--project", project] if project else [])
        rc, doc, err = self.call(*argv)
        lines = []
        for r in (doc or {}).get("results", []):
            name = "%s/%s" % (r["target"], r["project"])
            lines.append("%s: %s" % (name, "ok (%d new, %d upd, %d skip)" % (r["imported"], r["updated"], r["skipped"])
                                     if r["ok"] else "%s: %s" % ("REFUSED" if rc == 3 else "FAILED", last_line(r["error"]))))
        text = clean("; ".join(lines)) or err
        self.refresh()
        return rc == 0, text

    def current_project(self):
        """(project, target it routes to) for the current directory, as Engram resolves it; None if it cannot."""
        rc, doc, _ = self.call("project")
        return (doc["project"], doc["target"]) if rc == 0 and doc else None

    def add_current(self, target):
        found = self.current_project()
        if not found:
            return False, self.call("project")[2]
        return self.add_project(target, found[0])

    def add_project(self, target, project):
        rc, doc, err = self.call("add", "--target", target, "--", project)
        return self._result(rc, doc, err, "added %s to %s" % (project, target))

    def remove(self, project):
        rc, doc, err = self.call("remove", "--", project)
        return self._result(rc, doc, err, "removed %s" % project)

    def move(self, project, to):
        """remove + add; if the add is refused the config file is put back exactly as it was."""
        self.refresh()
        owner = next((t["name"] for t in self.targets for p in t["projects"] if p["name"] == project), None)
        if owner is None or owner == to:
            return False, "%s is not in another target" % project
        if not any(t["name"] == to for t in self.targets):
            return False, "unknown target %s" % to
        path = cfgmod.config_path(self.config)
        with open(path, "rb") as f:
            before = f.read()
        rc, _, err = self.call("remove", "--", project)
        if rc:
            return False, err
        rc, _, err = self.call("add", "--target", to, "--", project)
        if rc:
            try:
                self._restore(path, before)
                note = "; %s stays in %s" % (project, owner)
            except OSError:
                note = "; could not put %s back in %s" % (project, owner)
            self.refresh()
            return False, err + note
        self.refresh()
        return True, "moved %s from %s to %s" % (project, owner, to)

    @staticmethod
    def _restore(path, data):
        """Put the config bytes back atomically (0600)."""
        fd, tmp = tempfile.mkstemp(dir=os.path.dirname(os.path.abspath(path)), prefix=".tmp-", suffix=".json")
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(data)
                f.flush()
                os.fsync(f.fileno())
            os.chmod(tmp, 0o600)
            os.replace(tmp, path)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise

    def add_target(self, name, store, server, source, token):
        """`source` is ("keychain", SERVICE, ACCOUNT or None) or ("secret_tool", ["K=V", ...]). The token goes to
        `target add --token-stdin` on stdin."""
        argv = ["target", "add", name, "--store", store, "--server", server]
        if source[0] == "keychain":
            argv += ["--token-keychain", source[1]] + (["--token-keychain-account", source[2]] if source[2] else [])
        else:
            argv += ["--token-secret-tool", *source[1]]
        argv.append("--token-stdin")
        rc, doc, err = self.call(*argv, stdin=token + "\n")
        return self._result(rc, doc, err, "added target %s" % name)

    def log_tail(self):
        """The `log` command's lines (configured tokens are redacted there)."""
        rc, doc, err = self.call("log", "--lines", str(LOG_LINES))
        if rc or not doc:
            return False, [err]
        return True, [clean(l) for l in doc["lines"]] or [clean("no log yet (%s)" % doc["source"])]

    def doctor(self):
        rc, doc, err = self.call("doctor")
        if not doc or "checks" not in doc:
            return False, [err]
        return doc["ok"], [clean("[%s] %s%s: %s" % (c["status"], c["id"], " (%s)" % c["target"] if c["target"] else "",
                                                    c["message"])) for c in doc["checks"]]


HELP_ITEMS = ("j/k: navigate", "s: sync selected", "S: sync all", "a: add current dir project",
              "A: add typed project", "r: remove", "m: move", "t: add target", "d: doctor", "l: log", "g: refresh",
              "q: quit")
HELP = SEP.join(HELP_ITEMS)


@functools.lru_cache(maxsize=64)
def wrap_help(width):
    """HELP_ITEMS broken into lines that fit `width` columns. Items are joined by SEP and wrap between words only
    when an item is longer than a line."""
    room = max(1, width - 1)
    lines, current = [], ""
    for item in HELP_ITEMS:
        if len(item) > room:
            if current:
                lines.append(current)
            *whole, current = textwrap.wrap(item, room)
            lines += whole
        elif current and len(current) + len(SEP) + len(item) > room:
            lines.append(current)
            current = item
        else:
            current = current + SEP + item if current else item
    return tuple(lines + [current])


def _put(scr, y, x, text, n, attr=0):
    """addnstr clipped to the screen. Never raises: a too-small or just-resized terminal must not crash the panel."""
    import curses
    h, w = scr.getmaxyx()
    if not (0 <= y < h and 0 <= x < w):
        return
    text = text[:max(0, min(n, w - x - (1 if y == h - 1 else 0)))]
    try:
        scr.addnstr(y, x, text, len(text.encode("utf-8", "replace")), attr)  # curses counts bytes, not characters
    except curses.error:
        pass


def _seg(scr, y, x, text, attr=0):
    """Draw `text` at (y, x) clipped at the right edge; returns the next x."""
    _put(scr, y, x, text, scr.getmaxyx()[1], attr)
    return x + len(text)


def _fit(text, room, more):
    """`text` cut to `room` columns, ending in `more` when it was cut."""
    return text if len(text) <= room else text[:max(0, room - len(more))] + more[:room]


def _clear_row(scr, y):
    _put(scr, y, 0, " " * scr.getmaxyx()[1], scr.getmaxyx()[1])


def _message_row(scr):
    h, w = scr.getmaxyx()
    return h - 1 - len(wrap_help(w))


def _too_small(scr):
    """True when the panel (header, one list row, message and footer) does not fit the terminal."""
    h, w = scr.getmaxyx()
    return h - 4 - len(wrap_help(w)) < 1


_LOOK = None


def make_look(curses):
    return Look(Theme(curses), glyphs())


def _look(curses):
    global _LOOK
    if _LOOK is None:
        _LOOK = make_look(curses)
    return _LOOK


def _tone(ok, message):
    return "warn" if message in ("cancelled", "select a project first") else "ok" if ok else "error"


def _status(scr, look, tone, message):
    """The message line: success teal, failure red bold, working and warnings yellow, plain info muted."""
    y = _message_row(scr)
    _clear_row(scr, y)
    glyph = {"ok": look.g["ok"], "error": look.g["fail"], "warn": look.g["warn"]}.get(tone)
    attr = look.theme.attr({"info": "muted"}.get(tone, tone))
    x = _seg(scr, y, 0, glyph + " ", attr) if glyph else 0
    _seg(scr, y, x, clean(message), attr)


def _box(scr, look, y0, y1, title, hint=""):
    """A thin overlay border from row y0 to y1 with a mauve title on top and a muted hint on the bottom edge. The
    right edge is one column short of the screen so the last cell is never written."""
    h, w = scr.getmaxyx()
    tl, tr, bl, br, v = look.g["box"]
    rule, border = look.g["rule"], look.theme.attr("border")
    right = w - 2
    for edge, left, end, text, role in ((y0, tl, tr, title, "section"), (y1, bl, br, hint, "muted")):
        _clear_row(scr, edge)
        x = _seg(scr, edge, 0, left + rule, border)
        if text:
            x = _seg(scr, edge, x, " %s " % _fit(text, max(0, right - x - 3), look.g["more"]), look.theme.attr(role))
        _seg(scr, edge, x, rule * max(0, right - x) + end, border)
    for y in range(y0 + 1, y1):
        _clear_row(scr, y)
        _seg(scr, y, 0, v, border)
        _seg(scr, y, right, v, border)


def _prompt(scr, curses, label, mask=False):
    """One line of input in a bordered panel at the bottom; Esc cancels (returns None). A masked value is never
    echoed. If a resize leaves no room for the prompt it is cancelled (returns None) and the main loop shows the
    too-small message."""
    value, pending = "", b""
    look = _look(curses)
    curses.curs_set(1)
    try:
        while True:
            if _too_small(scr):
                return None
            h, w = scr.getmaxyx()  # re-read every pass: the terminal may have been resized
            shown = "*" * len(value) if mask else value
            inner = max(0, w - 5)
            shown = shown[-inner:] if inner else ""
            _box(scr, look, h - 3, h - 1, label, "enter: confirm%sesc: cancel" % look.g["sep"])
            _seg(scr, h - 2, 2, shown)
            try:
                scr.move(h - 2, min(w - 1, 2 + len(shown)))
            except curses.error:
                pass
            scr.refresh()
            ch = scr.getch()  # get_wch is missing on non-wide curses builds (macOS system Python)
            if ch in (10, 13, curses.KEY_ENTER):
                return value
            if ch == 27:
                return None
            if ch in (127, 8, curses.KEY_BACKSPACE):
                value, pending = value[:-1], b""
            elif 0 <= ch < 256:
                pending += bytes([ch])
                try:
                    text = pending.decode("utf-8")
                except UnicodeDecodeError:
                    if len(pending) >= 4:
                        pending = b""
                    continue
                pending = b""
                if text.isprintable():
                    value += text
    finally:
        curses.curs_set(0)


def _check_line(look, line):
    """(glyph, role, rest) for a doctor line "[status] ...", or None. The glyph and role are named after the status."""
    status, sep, rest = line[1:].partition("] ")
    if line.startswith("[") and sep and status in ("ok", "warn", "fail"):
        return look.g[status], status, rest
    return None


def _show(scr, curses, title, lines, checks=False):
    look = _look(curses)
    top = max(0, len(lines) - (scr.getmaxyx()[0] - 2))
    while True:
        h, w = scr.getmaxyx()
        scr.erase()
        _box(scr, look, 0, h - 1, title, "j/k: scroll%sq: back" % look.g["sep"])
        for i, line in enumerate(lines[top:top + max(0, h - 2)]):
            found = _check_line(look, line) if checks else None
            if found:
                x = _seg(scr, i + 1, 2, found[0] + " ", look.theme.attr(found[1]))
                _put(scr, i + 1, x, found[2], max(0, w - 3 - x))
            else:
                _put(scr, i + 1, 2, line, max(0, w - 4))
        scr.refresh()
        key = scr.getch()
        if key in (ord("q"), 27):
            return
        if key in (curses.KEY_UP, ord("k")):
            top = max(0, top - 1)
        elif key in (curses.KEY_DOWN, ord("j")):
            top = min(max(0, len(lines) - 1), top + 1)


def parse_attributes(text):
    """Split the secret-tool attributes prompt into K=V items, each checked as data (never an option).
    Returns (items, None) or (None, message)."""
    items = text.split()
    if not items:
        return None, "give at least one K=V attribute"
    for item in items:
        key, sep, value = item.partition("=")
        if (item.startswith("-") or not sep or not key or not value or "=" in value
                or any(unicodedata.category(c) == "Cc" for c in item)):
            return None, "invalid attribute %s (expected K=V: no leading -, one =, non-empty key and value)" % clean(item)
    return items, None


def _add_target(scr, curses, model):
    mac = schedule.platform() == "darwin"
    fields = [_prompt(scr, curses, l) for l in ("Target name", "Store directory", "Server URL (https://...)")]
    if None in fields:
        return False, "cancelled"
    if mac:
        service = _prompt(scr, curses, "Keychain service")
        if service is None:
            return False, "cancelled"
        account = _prompt(scr, curses, "Keychain account (empty = $USER)")
        if account is None:
            return False, "cancelled"
        source = ("keychain", service, account or None)
    else:
        attrs = _prompt(scr, curses, "secret-tool attributes (K=V K=V ...)")
        if attrs is None:
            return False, "cancelled"
        items, error = parse_attributes(attrs)
        if error:
            return False, error
        source = ("secret_tool", items)
    token = _prompt(scr, curses, "Token (hidden)", mask=True)
    if token is None:
        return False, "cancelled"
    return model.add_target(*fields, source, token)


def _draw_footer(scr, look, lines, first_row):
    """Footer lines: `key: action` items, keys in lavender, the rest muted, joined by a muted separator."""
    th = look.theme
    for i, line in enumerate(lines):
        x = 0
        for n, item in enumerate(line.split(SEP)):
            if n:
                x = _seg(scr, first_row + i, x, look.g["sep"], th.attr("border"))
            key, colon, label = item.partition(": ")
            if colon and " " not in key:
                x = _seg(scr, first_row + i, x, key, th.attr("key"))
                x = _seg(scr, first_row + i, x, colon + label, th.attr("muted"))
            else:
                x = _seg(scr, first_row + i, x, item, th.attr("muted"))


def short_time(text):
    """MM-DD HH:MM of an ISO time."""
    return str(text)[5:16].replace("T", " ")


def _draw_row(scr, look, row, y, selected, name_width):
    th, g = look.theme, look.g
    w = scr.getmaxyx()[1]
    x = _seg(scr, y, 0, g["cursor"] if selected else "  ", th.attr("selected") if selected else 0)
    if row.kind == "target":
        x = _seg(scr, y, x, clean(row.target), th.attr("selected" if selected else "section"))
        _seg(scr, y, x, "  " + row.server, th.attr("muted"))
        return
    x = _seg(scr, y, x + 2, clean(row.project).ljust(name_width), th.attr("selected" if selected else "text"))
    run = row.run
    if not run:
        _seg(scr, y, x + 2, "never run", th.attr("idle"))
        return
    status = "%s %s" % (g["ok"], "ok") if run["ok"] else "%s %s" % (g["fail"], "failed")
    x = _seg(scr, y, x + 2, status.ljust(10), th.attr("ok" if run["ok"] else "fail"))
    when = short_time(run["time"])
    end = w - 1 - len(when)  # the time sits at the right edge and is the first thing to go on a narrow screen
    if end < x + 8:
        end = w - 1
    else:
        _seg(scr, y, end, when, th.attr("muted"))
    if run["pending_remirror"]:
        x = _seg(scr, y, x, _fit("%s remirror pending  " % g["warn"], end - x - 1, g["more"]), th.attr("warn"))
    if run["ok"]:
        detail, role = "%d new, %d upd, %d skip" % (run["imported"], run["updated"], run["skipped"]), "muted"
    else:
        detail, role = clean(last_line(run["error"]) or "unknown error"), "fail"
    _seg(scr, y, x, _fit(detail, end - x - 2, g["more"]), th.attr(role))


def _render(scr, look, model, cursor, message, tone):
    """Draw one frame. Returns False (and draws only the message) when the terminal is too small. No I/O here."""
    h, w = scr.getmaxyx()
    th, g = look.theme, look.g
    scr.erase()
    footer = wrap_help(w)
    room = h - 4 - len(footer)  # list rows: below the header rule, above the message rule and footer
    if room < 1:
        _put(scr, 0, 0, "terminal too small", w - 1)  # nothing else on screen
        return False
    x = _seg(scr, 0, 0, "engram-bridge", th.attr("title"))
    _seg(scr, 0, x, "  " + model.config_in_use(), th.attr("muted"))
    _seg(scr, 1, 0, g["rule"] * (w - 1), th.attr("border"))
    if model.error:
        _seg(scr, 2, 0, "%s %s" % (g["fail"], model.error), th.attr("error"))
    rows = model.rows()
    name_width = min(24, max([len(clean(r.project)) for r in rows if r.kind == "project"] or [0]))
    first = max(0, cursor - (room - 1))
    for i, row in enumerate(rows[first:first + room]):
        _draw_row(scr, look, row, i + 2, first + i == cursor, name_width)
    _seg(scr, h - 2 - len(footer), 0, g["rule"] * (w - 1), th.attr("border"))
    _status(scr, look, tone, message)
    _draw_footer(scr, look, footer, h - len(footer))
    return True


def _loop(scr, curses, model):
    global _LOOK
    curses.curs_set(0)
    _LOOK = look = make_look(curses)
    model.refresh()
    cursor, message, tone = 0, "ready", "info"
    while True:
        rows = model.rows()
        cursor = min(cursor, max(0, len(rows) - 1))
        shown = _render(scr, look, model, cursor, message, tone)
        scr.refresh()
        key = scr.getch()
        if not shown:
            if key in (ord("q"), 27):
                return
            continue
        row = rows[cursor] if rows else None
        result = None
        if key in (ord("q"), 27):
            return
        elif key in (curses.KEY_UP, ord("k")):
            cursor = max(0, cursor - 1)
            continue
        elif key in (curses.KEY_DOWN, ord("j")):
            cursor = min(len(rows) - 1, cursor + 1)
            continue
        elif key == ord("g"):
            model.refresh()
            message, tone = "refreshed", "info"
            continue
        elif key == ord("d"):
            _status(scr, look, "warn", "running doctor...")
            scr.refresh()
            _show(scr, curses, "doctor", model.doctor()[1], checks=True)
            continue
        elif key == ord("l"):
            _show(scr, curses, "scheduled run log", model.log_tail()[1])
            continue
        elif key == ord("t"):
            result = _add_target(scr, curses, model)
        elif key in (ord("s"), ord("S"), ord("a"), ord("A"), ord("r"), ord("m")) and (row or key == ord("S")):
            result = _row_action(scr, curses, model, key, row)
        else:
            continue
        ok, message = result if result else (False, "cancelled")
        tone = _tone(ok, message)


def _row_action(scr, curses, model, key, row):
    """(ok, message) of the action, or None when the user cancelled."""
    _status(scr, _look(curses), "warn", "working...")
    scr.refresh()
    if key == ord("S"):
        return model.sync()
    if key == ord("s"):
        return model.sync(row.target, row.project)
    if key in (ord("a"), ord("A")):
        if key == ord("a"):
            return model.add_current(row.target)
        name = _prompt(scr, curses, "Project name for %s" % row.target)
        return None if name is None else model.add_project(row.target, name)
    if row.project is None:
        return False, "select a project first"
    if key == ord("r"):
        if _prompt(scr, curses, "Remove %s from %s? (y/N)" % (row.project, row.target)) in ("y", "Y"):
            return model.remove(row.project)
        return False, "cancelled"
    names = [t["name"] for t in model.targets if t["name"] != row.target]
    to = _prompt(scr, curses, "Move %s to (%s)" % (row.project, ", ".join(names)))
    return None if to is None else model.move(row.project, to)


def run(config=None):
    import curses
    model = Model(config)
    curses.wrapper(lambda scr: _loop(scr, curses, model))
    return 0
