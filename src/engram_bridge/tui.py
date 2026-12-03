"""`engram-bridge tui`: an interactive panel (stdlib curses). Human-only: not part of the JSON contract.

`Model` holds the state and runs every action through `cli.main(... --json ...)`, so each action goes through the
same code paths and guards as the command line (no second copy of any validation). `run` is only a thin curses
view over it."""
import io
import json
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


class Row(NamedTuple):
    kind: str  # "target" | "project"
    target: str
    project: str | None
    text: str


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
            "FAILED: %s" % (last_line(r["error"]) or "unknown error")
        return clean("%s  %s%s" % (what, r["time"], "  [remirror pending]" if r["pending_remirror"] else ""))

    def rows(self):
        rows = []
        for t in self.targets:
            rows.append(Row("target", t["name"], None, clean("%s  %s" % (t["name"], t["server"]))))
            for p in t["projects"]:
                rows.append(Row("project", t["name"], p["name"], clean("  %s  %s" % (p["name"], self.describe_run(p["last_run"])))))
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


HELP = ("up/down move  s sync selected  S sync all  a add current dir project  A add typed project  r remove  "
        "m move  t add target  d doctor  l log  g refresh  q quit")


def wrap_help(width):
    """HELP broken into lines that fit `width` columns. Labels are 2-space separated and wrap between words only
    when a label is longer than a line."""
    room = max(1, width - 1)
    lines, current = [], ""
    for item in HELP.split("  "):
        if len(item) > room:
            if current:
                lines.append(current)
            *whole, current = textwrap.wrap(item, room)
            lines += whole
        elif current and len(current) + 2 + len(item) > room:
            lines.append(current)
            current = item
        else:
            current = current + "  " + item if current else item
    return lines + [current]


def _put(scr, y, x, text, n, attr=0):
    """addnstr clipped to the screen. Never raises: a too-small or just-resized terminal must not crash the panel."""
    import curses
    h, w = scr.getmaxyx()
    if not (0 <= y < h and 0 <= x < w):
        return
    try:
        scr.addnstr(y, x, text, max(0, min(n, w - x - (1 if y == h - 1 else 0))), attr)
    except curses.error:
        pass


def _message_row(scr):
    h, w = scr.getmaxyx()
    return h - 1 - len(wrap_help(w))


def _too_small(scr):
    """True when the panel (header, one list row, message and footer) does not fit the terminal."""
    h, w = scr.getmaxyx()
    return h - 4 - len(wrap_help(w)) < 1


def _prompt(scr, curses, label, mask=False):
    """One line of input at the bottom; Esc cancels (returns None). A masked value is never echoed. If a resize
    leaves no room for the prompt it is cancelled (returns None) and the main loop shows the too-small message."""
    value, pending = "", b""
    curses.curs_set(1)
    try:
        while True:
            if _too_small(scr):
                return None
            h, w = scr.getmaxyx()  # re-read every pass: the terminal may have been resized
            row = _message_row(scr)
            shown = "*" * len(value) if mask else value
            _put(scr, row, 0, " " * (w - 1), w - 1)
            _put(scr, row, 0, "%s: %s" % (label, shown), w - 1)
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


def _show(scr, curses, title, lines):
    top = max(0, len(lines) - (scr.getmaxyx()[0] - 3))
    while True:
        h, w = scr.getmaxyx()
        scr.erase()
        _put(scr, 0, 0, title + "  (up/down scroll, q back)", w - 1, curses.A_BOLD)
        for i, line in enumerate(lines[top:top + h - 2]):
            _put(scr, i + 1, 0, line, w - 1)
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


def _loop(scr, curses, model):
    curses.curs_set(0)
    model.refresh()
    cursor, message = 0, "ready"
    while True:
        rows = model.rows()
        cursor = min(cursor, max(0, len(rows) - 1))
        h, w = scr.getmaxyx()
        scr.erase()
        footer = wrap_help(w)
        room = h - 4 - len(footer)  # list rows: below the header, above the message and footer
        if room < 1:
            _put(scr, 0, 0, "terminal too small", w - 1)  # nothing else on screen
            scr.refresh()
            if scr.getch() in (ord("q"), 27):
                return
            continue
        _put(scr, 0, 0, "engram-bridge  config: %s" % model.config_in_use(), w - 1, curses.A_BOLD)
        if model.error:
            _put(scr, 2, 0, "error: %s" % model.error, w - 1)
        first = max(0, cursor - (room - 1))
        for i, row in enumerate(rows[first:first + room]):
            attr = curses.A_REVERSE if first + i == cursor else curses.A_BOLD if row.kind == "target" else 0
            _put(scr, i + 2, 0, row.text, w - 1, attr)
        _put(scr, h - 1 - len(footer), 0, clean(message), w - 1)
        for i, line in enumerate(footer):
            _put(scr, h - len(footer) + i, 0, line, w - 1, curses.A_DIM)
        scr.refresh()
        key = scr.getch()
        row = rows[cursor] if rows else None
        if key in (ord("q"), 27):
            return
        elif key in (curses.KEY_UP, ord("k")):
            cursor = max(0, cursor - 1)
        elif key in (curses.KEY_DOWN, ord("j")):
            cursor = min(len(rows) - 1, cursor + 1)
        elif key == ord("g"):
            model.refresh()
            message = "refreshed"
        elif key == ord("d"):
            message = "running doctor..."
            _put(scr, _message_row(scr), 0, message.ljust(w - 1), w - 1)
            scr.refresh()
            _show(scr, curses, "doctor", model.doctor()[1])
        elif key == ord("l"):
            _show(scr, curses, "scheduled run log", model.log_tail()[1])
        elif key == ord("t"):
            message = _add_target(scr, curses, model)[1]
        elif key in (ord("s"), ord("S"), ord("a"), ord("A"), ord("r"), ord("m")) and (row or key == ord("S")):
            message = _row_action(scr, curses, model, key, row)
        else:
            continue
        if message is None:
            message = "cancelled"


def _row_action(scr, curses, model, key, row):
    _put(scr, _message_row(scr), 0, "working...".ljust(scr.getmaxyx()[1] - 1), scr.getmaxyx()[1] - 1)
    scr.refresh()
    if key == ord("S"):
        return model.sync()[1]
    if key == ord("s"):
        return model.sync(row.target, row.project)[1]
    if key in (ord("a"), ord("A")):
        if key == ord("a"):
            return model.add_current(row.target)[1]
        name = _prompt(scr, curses, "Project name for %s" % row.target)
        return None if name is None else model.add_project(row.target, name)[1]
    if row.project is None:
        return "select a project first"
    if key == ord("r"):
        return model.remove(row.project)[1] if _prompt(scr, curses, "Remove %s from %s? (y/N)" % (row.project, row.target)) in ("y", "Y") else "cancelled"
    names = [t["name"] for t in model.targets if t["name"] != row.target]
    to = _prompt(scr, curses, "Move %s to (%s)" % (row.project, ", ".join(names)))
    return None if to is None else model.move(row.project, to)[1]


def run(config=None):
    import curses
    model = Model(config)
    curses.wrapper(lambda scr: _loop(scr, curses, model))
    return 0
