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

from . import __version__, cli, schedule
from . import config as cfgmod
from .errors import BridgeError

LOG_LINES = 200

# Rose Pine, as used by the engram and gentle-ai TUIs. With 256 colours the screen is painted with `base` (panels
# with `surface`); with fewer colours the terminal keeps its own background.
PALETTE = {"base": "191724", "surface": "1f1d2e", "text": "e0def4", "lavender": "c4a7e7", "mauve": "ebbcba",
           "blue": "31748f", "teal": "9ccfd8", "red": "eb6f92", "yellow": "f1ca93", "subtext": "908caa",
           "overlay": "6e6a86"}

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
    "text": ("text", "", None, ""),
    "num": ("teal", "A_BOLD", "COLOR_CYAN", "A_BOLD"),
    "band_blue": ("blue", "A_BOLD", "COLOR_BLUE", "A_BOLD"),
}

# BRIDGE in 5-row block letters on a pixel grid (# = pixel), like the Engram logo: each pixel is two full blocks
# wide, letters are one blank pixel apart, and only `\u2588` and spaces are used (no half blocks).
PIXELS = {
    "B": ("####.", "#...#", "####.", "#...#", "####."),
    "R": ("####.", "#...#", "####.", "#..#.", "#...#"),
    "I": ("###", ".#.", ".#.", ".#.", "###"),
    "D": ("###..", "#..#.", "#...#", "#..#.", "###.."),
    "G": (".###.", "#....", "#.###", "#...#", ".###."),
    "E": ("#####", "#....", "####.", "#....", "#####"),
}
FONT = {c: tuple("".join("\u2588\u2588" if p == "#" else "  " for p in row) for row in rows)
        for c, rows in PIXELS.items()}
BANNER = tuple("  ".join(FONT[c][i] for c in "BRIDGE") for i in range(5))
BANDS = ("section", "title", "band_blue", "num", "num")  # pink, lavender, blue, teal, teal
UNICODE = {"cursor": "\u25b8 ", "ok": "\u2713", "fail": "\u2717", "warn": "!", "sep": " \u2022 ", "rule": "\u2500",
           "box": ("\u256d", "\u256e", "\u2570", "\u256f", "\u2502"), "more": "\u2026", "lock": "\u25c7",
           "dbox": ("\u2554", "\u2557", "\u255a", "\u255d", "\u2551", "\u2550"), "swap": "\u21c4", "dash": "\u2014",
           "banner": BANNER, "pull": "\u21e3 pull", "pulled": "\u21e3"}
ASCII = {"cursor": "> ", "ok": "+", "fail": "x", "warn": "!", "sep": " | ", "rule": "-", "box": ("+", "+", "+", "+", "|"),
         "more": "...", "lock": "#", "dbox": ("+", "+", "+", "+", "|", "="), "swap": "<>", "dash": "-", "banner": ("BRIDGE",),
         "pull": "pull", "pulled": "pulled"}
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
    """Role -> curses attribute (on the base colour; `surface=True` gives the panel variant). Built once per run from
    what the terminal can do: exact Rose Pine when it can redefine colours, the nearest xterm-256 colours when it has
    256 (and then the screen is painted: `painted`), the 8 basic colours when it has 8, bold, dim and reverse when it
    has no colours."""

    def __init__(self, curses):
        self.mode = "none"
        self.painted = False
        self.attrs = {}
        self.panel = self.attrs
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
            self.attrs = self.panel = {role: _attrs(curses, spec[3]) for role, spec in ROLES.items()}
            return
        self.painted = self.mode == "256"
        ids = self._colour_ids(curses) if self.painted else {}
        base = ids["base"] if self.painted else background
        card = ids["surface"] if self.painted else background
        self.panel = {}
        pairs = {}

        def pair(fg, bg):
            if (fg, bg) not in pairs:
                pairs[(fg, bg)] = len(pairs) + 1
                curses.init_pair(pairs[(fg, bg)], fg, bg)
            return curses.color_pair(pairs[(fg, bg)])

        for role, (name, extra, basic, plain) in ROLES.items():
            colour = ids.get(name) if self.painted else (getattr(curses, basic) if basic else None)
            if colour is None:  # the terminal's own foreground
                self.attrs[role] = self.panel[role] = _attrs(curses, plain)
                continue
            self.attrs[role] = pair(colour, base) | _attrs(curses, extra)
            self.panel[role] = pair(colour, card) | _attrs(curses, extra)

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

    def attr(self, role, surface=False):
        return (self.panel if surface else self.attrs)[role]


def glyphs(encoding=None):
    """Unicode glyphs when the locale can encode them, ASCII otherwise."""
    try:
        "\u25b8\u2713\u2717\u2022\u2500\u256d\u2026\u21c4\u2550\u2588\u2014\u25c7".encode(encoding or locale.getpreferredencoding(False))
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
    pull: bool = False  # the row's target brings its cloud memories into the main store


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
        self.main = None  # the main store's cloud view (`source`), None until loaded or when unavailable
        self.main_error = None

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
        try:  # not the `status` command: it also reads the main store (slow), which only startup and `g` may do
            status = cli.status_targets(cfgmod.load(cfgmod.config_path(self.config)))
        except BridgeError as ex:
            self.targets, self.error = [], clean(str(ex))
            return
        rc2, listing, err2 = self.call("list")
        if rc2 or not listing:
            self.targets, self.error = [], err2
            return
        servers = {t["name"]: t["server"] for t in listing["targets"]}
        pulls = {t["name"]: t.get("pull") is True for t in listing["targets"]}
        self.targets = [{"name": t["name"], "server": servers.get(t["name"], ""), "pull": pulls.get(t["name"], False),
                         "projects": t["projects"]} for t in status]
        self.error = None

    def refresh_main(self):
        """Load the read-only Main cloud view. Slow (one engram call per project): only at startup and on `g`."""
        rc, doc, err = self.call("source")
        self.main = None
        names = lambda v: isinstance(v, list) and all(isinstance(n, str) and cfgmod.PROJECT_RE.fullmatch(n) for n in v)
        if rc == 0 and doc and doc.get("ok") is True and names(doc.get("enrolled")) and names(doc.get("unknown")) \
                and all(isinstance(doc.get(k), int) and not isinstance(doc.get(k), bool)
                        for k in ("local_only", "routed", "total")):
            if "unrouted" in doc and not names(doc["unrouted"]):  # optional: an invalid list is as if absent
                doc = {k: v for k, v in doc.items() if k != "unrouted"}
            self.main, self.main_error = doc, None
        else:
            self.main_error = err if rc else "unexpected answer from engram-bridge source"

    @staticmethod
    def describe_run(r):
        if not r:
            return "never run"
        what = "waiting: no memories yet" if r.get("waiting") else \
            "ok, %d new, %d upd, %d present" % (r["imported"], r["updated"], r["skipped"]) if r["ok"] else \
            "failed: %s" % (last_line(r["error"]) or "unknown error")
        return clean("%s  %s%s" % (what, r["time"], "  [remirror pending]" if r["pending_remirror"] else ""))

    def rows(self):
        rows = []
        for t in self.targets:
            rows.append(Row("target", t["name"], None, clean("%s  %s" % (t["name"], t["server"])), clean(t["server"]),
                            None, t.get("pull") is True))
            for p in t["projects"]:
                rows.append(Row("project", t["name"], p["name"],
                                clean("  %s  %s" % (p["name"], self.describe_run(p["last_run"]))), "", p["last_run"],
                                t.get("pull") is True))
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
            lines.append("%s: %s" % (name, "waiting (no memories yet)" if r.get("waiting") else
                                     "ok (%d new, %d upd, %d present)" % (r["imported"], r["updated"], r["skipped"])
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
        warning = (doc or {}).get("warning")
        return self._result(rc, doc, err, "added %s to %s%s" % (project, target, "; " + clean(warning)
                                                                if isinstance(warning, str) else ""))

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


HELP_ITEMS = ("j/k: navigate", "tab: focus", "enter: select", "s: sync", "S: sync all", "q: quit")
# The Actions menu: label and the letter key it runs (Enter runs the same code path as the letter).
ACTIONS = (("Sync selected", "s"), ("Sync all", "S"), ("Add current dir project", "a"), ("Add typed project", "A"),
           ("Remove", "r"), ("Move", "m"), ("Add target", "t"), ("Main cloud", "c"), ("Doctor", "d"), ("Log", "l"), ("Refresh", "g"),
           ("Quit", "q"))
FULL_ROWS, FULL_COLS = 38, 73  # the banner and the stats card need this room; below it the header is one line
BANNER_WIDTH = 74
MARGIN_TOP, MARGIN_SIDE = 1, 2  # outer margin around the whole dashboard, as in the Engram TUI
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


class Inset:
    """The screen minus the outer margin (MARGIN_TOP rows on top, MARGIN_SIDE columns on each side): everything the
    panel draws goes through it, so sizes and coordinates already account for the margin. `outer` is the whole
    screen, which the painted background fills."""

    def __init__(self, outer):
        self.outer = outer

    def getmaxyx(self):
        h, w = self.outer.getmaxyx()
        return max(0, h - MARGIN_TOP), max(0, w - 2 * MARGIN_SIDE)

    def addnstr(self, y, x, text, n, attr=0):
        self.outer.addnstr(y + MARGIN_TOP, x + MARGIN_SIDE, text, n, attr)

    def move(self, y, x):
        self.outer.move(y + MARGIN_TOP, x + MARGIN_SIDE)

    def erase(self):
        self.outer.erase()

    def refresh(self):
        self.outer.refresh()

    def getch(self):
        return self.outer.getch()


_CANVAS = 0  # the attribute of the painted base colour (0: nothing painted); what a cell without a style gets


def _put(scr, y, x, text, n, attr=0):
    """addnstr clipped to the screen. Never raises: a too-small or just-resized terminal must not crash the panel."""
    import curses
    h, w = scr.getmaxyx()
    if not (0 <= y < h and 0 <= x < w):
        return
    text = text[:max(0, min(n, w - x - (1 if y == h - 1 else 0)))]
    try:
        scr.addnstr(y, x, text, len(text.encode("utf-8", "replace")), attr or _CANVAS)  # curses counts bytes
    except curses.error:
        pass


def _seg(scr, y, x, text, attr=0):
    """Draw `text` at (y, x) clipped at the right edge; returns the next x."""
    _put(scr, y, x, text, scr.getmaxyx()[1], attr)
    return x + len(text)


def _fit(text, room, more):
    """`text` cut to `room` columns, ending in `more` when it was cut."""
    return text if len(text) <= room else text[:max(0, room - len(more))] + more[:room]


def _tail(text, room, more):
    """`text` cut from the left to `room` columns, starting with `more` when it was cut (a path keeps its end)."""
    return text if len(text) <= room else more[:room] + text[len(text) - max(0, room - len(more)):]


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
    _cursor(curses, 1)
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
        _cursor(curses, 0)


def _check_line(look, line):
    """(glyph, role, rest) for a doctor line "[status] ...", or None. The glyph and role are named after the status."""
    status, sep, rest = line[1:].partition("] ")
    if line.startswith("[") and sep and status in ("ok", "warn", "fail"):
        return look.g[status], status, rest
    return None


def main_lines(look, model):
    """The lines of the `c` panel: every enrolled and unknown project of the loaded Main cloud view and the
    local-only count, or the same unavailable line the dashboard shows."""
    if model.main_error or model.main is None:
        return ["main cloud: unavailable (%s)" % (clean(model.main_error) if model.main_error else "not loaded")]
    main, g = model.main, look.g
    return (["managed by Engram%sengram cloud enroll" % g["sep"], ""]
            + ["%s %s" % (g["lock"], clean(n)) for n in main["enrolled"]]
            + ["? %s  enrollment unknown" % clean(n) for n in main["unknown"]]
            + ["", "%d local-only (not in any cloud)" % main["local_only"]])


def _show(scr, curses, title, lines, checks=False, at_end=True):
    """A bordered, scrollable, read-only panel: it opens on the last lines (a log) or, with `at_end=False`, the first."""
    look = _look(curses)
    top = max(0, len(lines) - (scr.getmaxyx()[0] - 2)) if at_end else 0
    while True:
        h, w = scr.getmaxyx()
        scr.erase()
        _paint(scr, look)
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


def _draw_row(scr, look, row, y, selected, name_width, focused=True):
    th, g = look.theme, look.g
    w = scr.getmaxyx()[1]
    mark = "selected" if focused else "muted"  # the cursor of the section that has no focus is dimmed
    x = _seg(scr, y, 0, g["cursor"] if selected else "  ", th.attr(mark) if selected else 0)
    if row.kind == "target":
        x = _seg(scr, y, x, clean(row.target), th.attr(mark if selected else "section"))
        if row.pull:
            x = _seg(scr, y, x + 2, g["pull"], th.attr("ok"))
        _seg(scr, y, x, "  " + row.server, th.attr("muted"))
        return
    name = clean(row.project).ljust(name_width)
    run = row.run
    pull = (run or {}).get("pull")
    counts = "%s %d new, %d upd, %d present" % (g["pulled"], pull["imported"], pull["updated"], pull["skipped"]) \
        if row.pull and run and run["ok"] and isinstance(pull, dict) else ""  # display only: the last pull's counts
    if counts:  # the project name yields first: the pulled counts must stay visible whenever they fit
        when = short_time(run["time"])
        reserved = x + 2 + 2 + 10 + (22 if run["pending_remirror"] else 0) + 2 + len(counts) + 1 + len(when)
        name = _fit(name.rstrip(), max(8, w - 1 - reserved), g["more"])
    x = _seg(scr, y, x + 2, name, th.attr(mark if selected else "text"))
    if not run:
        _seg(scr, y, x + 2, "never run", th.attr("idle"))
        return
    waiting = run.get("waiting") is True
    status = "%s waiting" % g["more"] if waiting else "%s %s" % (g["ok"], "ok") if run["ok"] else \
        "%s %s" % (g["fail"], "failed")
    x = _seg(scr, y, x + 2, status.ljust(10), th.attr("idle" if waiting else "ok" if run["ok"] else "fail"))
    when = short_time(run["time"])
    end = w - 1 - len(when)  # the time sits at the right edge and is the first thing to go on a narrow screen
    if end < x + 8:
        end = w - 1
    else:
        _seg(scr, y, end, when, th.attr("muted"))
    if run["pending_remirror"]:
        x = _seg(scr, y, x, _fit("%s remirror pending  " % g["warn"], end - x - 1, g["more"]), th.attr("warn"))
    if waiting:
        detail, role = "no memories yet", "muted"
    elif run["ok"]:
        detail, role = "%d new, %d upd, %d present" % (run["imported"], run["updated"], run["skipped"]), "muted"
    else:
        detail, role = clean(last_line(run["error"]) or "unknown error"), "fail"
    room = end - x - 2
    if counts:
        if len(detail) + 2 + len(counts) <= room:
            detail += ", " + counts
        elif room - 2 - len(counts) >= len(g["more"]) + 4:  # the detail is cut to make room, with its ellipsis
            detail = _fit(detail, room - 2 - len(counts), g["more"]) + ", " + counts
        elif len(counts) <= room:  # no room for a useful detail: the counts alone, without a separator
            detail = counts
    _seg(scr, y, x, _fit(detail, room, g["more"]), th.attr(role))


class Stats(NamedTuple):
    targets: int
    projects: int
    ok: int
    failed: int
    pending: int
    waiting: int = 0


STAT_LABELS = (("targets", "target"), ("projects routed", "project routed"), ("ok", "ok"), ("failed", "failed"),
               ("pending remirror", "pending remirror"), ("waiting", "waiting"))


def stats_of(model):
    """Counts from the last-run data the model already holds (never from doctor)."""
    runs = [p["last_run"] for t in model.targets for p in t["projects"]]
    done = [r for r in runs if r]
    waiting = [r for r in done if r.get("waiting")]
    return Stats(len(model.targets), len(runs), sum(1 for r in done if r["ok"]) - len(waiting),
                 sum(1 for r in done if not r["ok"]), sum(1 for r in done if r["pending_remirror"]), len(waiting))


def stat_lines(stats):
    """(number, label) per stats line: zero counts are left out except targets and projects."""
    return [(n, one if n == 1 else many) for i, (n, (many, one)) in enumerate(zip(stats, STAT_LABELS)) if n or i < 2]


def degraded(stats, error):
    return bool(error or stats.failed)


def sync_parts(stats, error):
    """(text, role) segments of the SYNC status."""
    if error:
        return [("SYNC: ERROR", "error")]
    parts = [("SYNC: %d FAILED" % stats.failed, "fail")] if stats.failed else \
        [("SYNC: OK %d/%d" % (stats.ok, stats.projects), "ok")]
    return parts + ([("%d PENDING" % stats.pending, "warn")] if stats.pending else []) + \
        ([("%d WAITING" % stats.waiting, "idle")] if stats.waiting else [])


def _parts(scr, y, x, parts, attr):
    """Draw (text, role) segments two spaces apart; returns the next x."""
    for i, (text, role) in enumerate(parts):
        x = _seg(scr, y, x + 2 if i else x, text, attr(role))
    return x


class Layout(NamedTuple):
    full: bool  # banner and stats card, or the one-line header
    top: int  # rows above the Targets heading
    t_rows: int  # visible rows of the Targets list
    a_rows: int  # visible rows of the Actions menu (0: it does not fit)
    m_rows: int = 0  # rows of the Main cloud block (0: nothing to show or no room)


def banner_height(look):
    return len(look.g["banner"]) + 6  # border, status row, blank, letters, blank, tagline, border


MAIN_PREVIEW = 5  # projects the dashboard lists; the `c` panel lists them all
MAIN_CHROME = 2  # the heading and the local-only line (plus the warning line when projects are in no cloud)
MAIN_MIN = 3  # heading, the "…and n more" line and the local-only line; fewer rows: the one-line summary


class MainPlan(NamedTuple):
    want: int  # rows the block would like: chrome + the preview + the "…and n more" line when something is left out
    shown: int | None  # projects listed in the rows given (None: only the one-line summary fits)
    hidden: int  # projects not listed in those rows (they get the "…and n more" line when `shown` is not None)


def main_plan(n, rows=None, warn=0):
    """The one place that sizes the Main cloud block for `n` listed projects (enrolled + unknown). `_layout` asks for
    `.want` (no `rows`); `_draw_main` asks how the `rows` it was given are used. When the list is cut, the "…and n
    more" line takes one of the rows. The block only gets the rows the Targets and the Actions menu leave over, so
    the preview shrinks (fewer than 5 names, then none, then the one-line summary) before they do."""
    preview = min(n, MAIN_PREVIEW)
    want = MAIN_CHROME + warn + preview + (1 if n > MAIN_PREVIEW else 0)
    if rows is None or rows >= want:
        shown = preview
    elif rows < MAIN_MIN + warn:
        shown = None
    else:
        shown = rows - MAIN_CHROME - warn - 1
    return MainPlan(want, shown, n - (shown or 0))


def main_want(model):
    """The rows the Main cloud block would like; an error is one line, 0 = no block."""
    if model.main_error:
        return 1
    if model.main is None:
        return 0
    return main_plan(len(model.main["enrolled"]) + len(model.main["unknown"]), warn=_warn_rows(model.main)).want


def _warn_of(model):
    """The warning rows of a model's loaded Main cloud view (0 when it is not loaded or unavailable)."""
    return 0 if model.main_error or model.main is None else _warn_rows(model.main)


def _warn_rows(main):
    """1 when the Main cloud view lists projects in no cloud (S17.5): they get their own warning line."""
    return 1 if main.get("unrouted") else 0


def unrouted_line(unrouted, width, g, indent="  "):
    """`! N in no cloud: <names> • keep local: engram-bridge keep-local <first>`, the names cut to fit `width`."""
    head = "! %d in no cloud: " % len(unrouted)
    tail = "%skeep local: engram-bridge keep-local %s" % (g["sep"], clean(unrouted[0]))
    room, shown = width - len(indent) - len(head) - len(tail), []
    for name in unrouted:  # the names give way first: the hint is only clipped when even "…" leaves no room
        cand = shown + [clean(name)]
        if len(", ".join(cand) + (g["more"] if len(cand) < len(unrouted) else "")) > room:
            break
        shown = cand
    names = ", ".join(shown) + (g["more"] if len(shown) < len(unrouted) else "")
    return _fit(indent + head + names + tail, width, g["more"])


def _layout(h, w, look, stats, count, want=0, warn=0):
    """The row budget of the home screen, or None when it does not fit. The list rows and the Actions heading share
    what is left under the Targets heading, above the rule, the message and the footer."""
    for full in (h >= FULL_ROWS and w >= FULL_COLS, False):
        top = banner_height(look) + len(stat_lines(stats)) + 3 if full else 1  # a blank row under the card
        whole = h - len(wrap_help(w)) - 3 - top
        if whole < 1:
            continue
        keep = min(1 + warn, whole - 1) if want and whole > 1 else 0  # rows always kept for the one-liner (+ warning)
        avail = whole - keep
        need = max(1, count)
        room = avail - min(need, 4) - 1  # what an Actions menu may take after its heading
        a_rows = min(len(ACTIONS), room) if room >= 1 else 0
        t_rows = min(need, avail - (a_rows + 1 if a_rows else 0))
        free = whole - t_rows - (a_rows + 1 if a_rows else 0)  # the kept row plus what the lists leave over
        return Layout(full, top, t_rows, a_rows, min(want, free if full else keep) if keep else 0)
    return None


def _draw_main(scr, look, model, y, rows, width):
    """The Main cloud block in `rows` rows from `y`: read-only, dimmed, nothing selectable."""
    th, g = look.theme, look.g
    muted = th.attr("muted")
    if model.main_error:
        _seg(scr, y, 0, _fit("main cloud: unavailable (%s)" % clean(model.main_error), width, g["more"]), th.attr("error"))
        return
    main = model.main
    listed = [(g["lock"], n, "") for n in main["enrolled"]] + [("?", n, "  enrollment unknown") for n in main["unknown"]]
    local = "%d local-only (not in any cloud)" % main["local_only"]
    warn = _warn_rows(main)
    plan = main_plan(len(listed), rows, warn)
    if plan.shown is None:  # no room for a useful list: the summary, then the warning when a row is left
        _seg(scr, y, 0, _fit("Main cloud (Engram): %d enrolled%s%d local-only%sc: view" % (
            len(main["enrolled"]), g["sep"], main["local_only"], g["sep"]), width, g["more"]), muted)
        if warn and rows > 1:
            _seg(scr, y + 1, 0, unrouted_line(main["unrouted"], width, g, ""), th.attr("warn"))
        return
    x = _seg(scr, y, 0, "Main cloud", th.attr("section"))
    _seg(scr, y, x + 2, "managed by Engram%sengram cloud enroll" % g["sep"], muted)
    for i, (mark, name, note) in enumerate(listed[:plan.shown]):
        _seg(scr, y + 1 + i, 0, _fit("  %s %s%s" % (mark, clean(name), note), width, g["more"]), muted)
    if plan.hidden:
        _seg(scr, y + 1 + plan.shown, 0, _fit("  %sand %d more%sc: view all" % (g["more"], plan.hidden, g["sep"]),
                                              width, g["more"]), muted)
    _seg(scr, y + rows - 1 - warn, 0, _fit("  " + local, width, g["more"]), muted)
    if warn:
        _seg(scr, y + rows - 1, 0, unrouted_line(main["unrouted"], width, g), th.attr("warn"))


def _frame(scr, look, y0, y1, x1, double=False):
    """A panel on the surface colour: columns 0..x1-1, rows y0..y1, border in overlay."""
    th = look.theme
    tl, tr, bl, br, v, hz = look.g["dbox"] if double else look.g["box"] + (look.g["rule"],)
    border = th.attr("border", True)
    for y in range(y0, y1 + 1):
        _put(scr, y, 0, " " * x1, x1, th.attr("text", True))
    _seg(scr, y0, 0, tl + hz * (x1 - 2) + tr, border)
    _seg(scr, y1, 0, bl + hz * (x1 - 2) + br, border)
    for y in range(y0 + 1, y1):
        _seg(scr, y, 0, v, border)
        _seg(scr, y, x1 - 1, v, border)


def _draw_banner(scr, look, width, stats, error):
    th, g = look.theme, look.g
    bw = min(width, BANNER_WIDTH)
    surface = lambda role: th.attr(role, True)
    rows = g["banner"]
    _frame(scr, look, 0, banner_height(look) - 1, bw, double=True)
    bad = degraded(stats, error)
    _seg(scr, 1, 3, "%s BRIDGE %s" % (g["swap"], "DEGRADED" if bad else "ONLINE"), surface("error" if bad else "title"))
    parts = sync_parts(stats, error)
    _parts(scr, 1, bw - 3 - sum(len(t) for t, _ in parts) - 2 * (len(parts) - 1), parts, surface)
    for i, row in enumerate(rows):
        _seg(scr, 3 + i, 3, row, surface(BANDS[i]))
    tagline = "> engram-bridge %s %s every memory, its cloud" % (__version__, g["dash"])
    _seg(scr, 4 + len(rows), 3, _fit(tagline, bw - 6, g["more"]), surface("idle"))


def _draw_card(scr, look, y, width, stats):
    th = look.theme
    lines = stat_lines(stats)
    num_w = max(4, max(len(str(n)) for n, _ in lines))
    cw = min(width, 2 + 2 + num_w + 2 + max(len(label) for _, label in lines) + 2)
    _frame(scr, look, y, y + len(lines) + 1, cw)
    for i, (n, label) in enumerate(lines):
        x = _seg(scr, y + 1 + i, 2, str(n).rjust(num_w), th.attr("num", True))
        _seg(scr, y + 1 + i, x + 2, label, th.attr("text", True))


def _draw_stats_inline(scr, look, y, x, stats):
    th = look.theme
    for i, (n, label) in enumerate(stat_lines(stats)):
        if i:
            x = _seg(scr, y, x, look.g["sep"], th.attr("border"))
        x = _seg(scr, y, x, str(n), th.attr("num"))
        x = _seg(scr, y, x, " " + label.split()[0], th.attr("muted"))


def _draw_action(scr, look, y, item, selected, focused, label_w):
    th = look.theme
    label, key = item
    mark = "selected" if focused else "muted"
    x = _seg(scr, y, 0, look.g["cursor"] if selected else "  ", th.attr(mark) if selected else 0)
    x = _seg(scr, y, x, label.ljust(label_w), th.attr(mark if selected else "text"))
    _seg(scr, y, x + 2, key, th.attr("key"))


def _render(scr, look, model, cursor, message, tone, focus="targets", acur=0):
    """Draw one frame. Returns the Layout, or False (and draws only the message) when the terminal is too small.
    No I/O here."""
    h, w = scr.getmaxyx()
    th, g = look.theme, look.g
    scr.erase()
    _paint(scr, look)
    footer = wrap_help(w)
    rows = model.rows()
    stats = stats_of(model)
    lay = _layout(h, w, look, stats, len(rows), main_want(model), _warn_of(model))
    if not lay:
        whole = getattr(scr, "outer", scr)  # the message gets the whole screen, margin included
        _put(whole, 0, 0, "terminal too small", whole.getmaxyx()[1] - 1)
        return False
    width = w - 1
    path = clean(model.config_in_use())
    if lay.full:
        _draw_banner(scr, look, width, stats, model.error)
        _draw_card(scr, look, banner_height(look), width, stats)
    else:
        x = _seg(scr, 0, 0, "%s engram-bridge" % g["swap"], th.attr("title"))
        x = _parts(scr, 0, x + 2, sync_parts(stats, model.error), th.attr) + 2
        _seg(scr, 0, x, _tail(path, width - x, g["more"]), th.attr("muted"))
    focus = focus if lay.a_rows else "targets"
    y = lay.top
    x = _seg(scr, y, 0, "Targets", th.attr("section"))
    if len(rows) > lay.t_rows:  # the list scrolls: say where the cursor is
        x = _seg(scr, y, x + 2, "%d/%d" % (cursor + 1, len(rows)), th.attr("muted"))
    if lay.full:
        path = _tail(path, width - x - 2, g["more"])
        _seg(scr, y, width - len(path), path, th.attr("muted"))
    else:
        _draw_stats_inline(scr, look, y, x + 2, stats)
    if model.error:
        _seg(scr, y + 1, 0, "%s %s" % (g["fail"], model.error), th.attr("error"))
    name_width = min(24, max([len(clean(r.project)) for r in rows if r.kind == "project"] or [0]))
    first = max(0, cursor - (lay.t_rows - 1))
    for i, row in enumerate(rows[first:first + lay.t_rows]):
        _draw_row(scr, look, row, y + 1 + i, first + i == cursor, name_width, focus == "targets")
    y += 1 + lay.t_rows
    if lay.a_rows:
        x = _seg(scr, y, 0, "Actions", th.attr("section"))
        if rows:
            row = rows[cursor]
            x = _seg(scr, y, x + 2, clean("%s/%s" % (row.target, row.project) if row.project else row.target),
                     th.attr("muted"))
        if lay.a_rows < len(ACTIONS):  # the menu scrolls: say where the cursor is
            _seg(scr, y, x + 2, "%d/%d" % (acur + 1, len(ACTIONS)), th.attr("muted"))
        first = max(0, acur - (lay.a_rows - 1))
        label_w = max(len(label) for label, _ in ACTIONS)
        for i, item in enumerate(ACTIONS[first:first + lay.a_rows]):
            _draw_action(scr, look, y + 1 + i, item, first + i == acur, focus == "actions", label_w)
        y += 1 + lay.a_rows
    if lay.m_rows:  # last: the Actions menu stays next to the Targets
        _draw_main(scr, look, model, y, lay.m_rows, width)
    _seg(scr, h - 2 - len(footer), 0, g["rule"] * (w - 1), th.attr("border"))
    _status(scr, look, tone, message)
    _draw_footer(scr, look, footer, h - len(footer))
    return lay


def _paint(scr, look):
    """Fill the screen with the Rose Pine base colour (`bkgd` cannot: ncurses lets its colour win over the colour of
    every cell written later) and make a cell drawn without a style take it too. Nothing without colours."""
    global _CANVAS
    _CANVAS = look.theme.attr("text") if look.theme.painted else 0
    if not _CANVAS:
        return
    import curses
    scr = getattr(scr, "outer", scr)  # the margin is painted too
    h, w = scr.getmaxyx()
    for y in range(h):
        _put(scr, y, 0, " " * w, w, _CANVAS)
    try:  # the last cell: curses places it and then reports an error for the cursor that has nowhere to go
        scr.addnstr(h - 1, w - 1, " ", 1, _CANVAS)
    except curses.error:
        pass


QUIT = object()


def _act(scr, curses, model, key, row):
    """Run the action of a letter key (Enter on a menu item runs the same key). Returns QUIT, None (the message
    stays) or (message, tone)."""
    if key == ord("q"):
        return QUIT
    look = _look(curses)
    if key == ord("g"):
        _status(scr, look, "warn", "reading main cloud%s" % look.g["more"])
        scr.refresh()
        model.refresh()
        model.refresh_main()
        return "refreshed", "info"
    if key == ord("c"):  # the data is already loaded (startup / g): nothing is read here
        _show(scr, curses, "Main cloud", main_lines(look, model), at_end=False)
        return None
    if key == ord("d"):
        _status(scr, look, "warn", "running doctor...")
        scr.refresh()
        _show(scr, curses, "doctor", model.doctor()[1], checks=True)
        return None
    if key == ord("l"):
        _show(scr, curses, "scheduled run log", model.log_tail()[1])
        return None
    if key == ord("t"):
        result = _add_target(scr, curses, model)
    elif key in (ord("s"), ord("S"), ord("a"), ord("A"), ord("r"), ord("m")) and (row or key == ord("S")):
        result = _row_action(scr, curses, model, key, row)
    else:
        return None
    ok, message = result if result else (False, "cancelled")
    return message, _tone(ok, message)


def _cursor(curses, visibility):
    """Show or hide the cursor when the terminal can (vt100 and xterm-color cannot)."""
    try:
        curses.curs_set(visibility)
    except curses.error:
        pass

def _loop(screen, curses, model):
    global _LOOK
    scr = Inset(screen)
    _cursor(curses, 0)
    _LOOK = look = make_look(curses)
    model.refresh()
    model.refresh_main()
    cursor, acur, focus, message, tone = 0, 0, "targets", "ready", "info"
    while True:
        rows = model.rows()
        cursor = min(cursor, max(0, len(rows) - 1))
        shown = _render(scr, look, model, cursor, message, tone, focus, acur)
        scr.refresh()
        key = scr.getch()
        if not shown:
            if key in (ord("q"), 27):
                return
            continue
        if not shown.a_rows:
            focus = "targets"
        row = rows[cursor] if rows else None
        if key == 27:
            return
        if key in (9, curses.KEY_BTAB):
            if shown.a_rows:
                focus = "actions" if focus == "targets" else "targets"
            continue
        if key in (10, 13, curses.KEY_ENTER):
            if focus == "targets":  # the selected row becomes the context of the Actions menu
                if row and shown.a_rows:
                    focus = "actions"
                continue
            key = ord(ACTIONS[acur][1])
        elif key in (curses.KEY_UP, ord("k"), curses.KEY_DOWN, ord("j")):
            step = -1 if key in (curses.KEY_UP, ord("k")) else 1
            if focus == "actions":
                acur = min(len(ACTIONS) - 1, max(0, acur + step))
            else:
                cursor = min(max(0, len(rows) - 1), max(0, cursor + step))
            continue
        result = _act(scr, curses, model, key, row)
        if result is QUIT:
            return
        if result:
            message, tone = result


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
