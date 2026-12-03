"""S9.1: `engram-bridge tui`. Model/actions are tested without a terminal; a pty smoke test drives real curses."""
import errno
import fcntl
import io
import json
import os
import pty
import re
import signal
import select
import struct
import subprocess
import sys
import termios
import time
import unittest
from unittest import mock

from engram_bridge import schedule, tui
from tests.support import Base
from tests.test_token_stdin import FAKE_SECRET_TOOL, FAKE_SECURITY

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TOKEN = "synthetic-tui-token-123"


class ModelBase(Base):
    def setUp(self):
        super().setUp()
        self.write_config([self.target("alpha", "tA", ["a"]), self.target("beta", "tB", ["b"])])
        self.m = tui.Model(self.cfg)
        self.set("src projects alias resolve", json.dumps({"project": "cur", "candidate": {"source": "git",
                                                                                              "directory": "/x"}}))

    def cfg_targets(self):
        with open(self.cfg) as f:
            return {t["name"]: t["projects"] for t in json.load(f)["targets"]}


class Panel(ModelBase):
    def test_rows_show_targets_projects_and_last_run(self):
        self.m.refresh()
        text = [r.text for r in self.m.rows()]
        self.assertEqual([(r.kind, r.target, r.project) for r in self.m.rows()],
                         [("target", "alpha", None), ("project", "alpha", "a"), ("target", "beta", None),
                          ("project", "beta", "b")])
        self.assertIn("https://a.example", text[0])
        self.assertIn("never run", text[1])

    def test_rows_after_a_run_show_status_counts_and_failures(self):
        self.assertEqual(self.cli("run")[0], 0)
        self.set("tB import", "", rc=1, err="boom")
        self.cli("run", "--target", "beta")
        self.m.refresh()
        a, b = [r.text for r in self.m.rows() if r.kind == "project"]
        self.assertIn("ok", a)
        self.assertIn("3 new, 0 upd, 1 skip", a)
        self.assertIn("FAILED", b)
        self.assertIn("boom", b)

    def test_failed_row_shows_the_last_line_of_the_error(self):
        err = ('Exporting memories for project "a" to cloud...\n'
               'engram: cloud: fetch manifest: Get "https://x/sync/pull?project=a": context deadline exceeded\n')
        self.set("tA import", "", rc=1, err=err)
        self.cli("run", "--target", "alpha")
        self.m.refresh()
        text = self.m.rows()[1].text
        self.assertIn("context deadline exceeded", text)
        self.assertNotIn("Exporting memories", text)

    def test_header_shows_the_config_path_in_use(self):
        with mock.patch.dict(os.environ, {"ENGRAM_BRIDGE_CONFIG": "/env/c.json"}):
            self.assertEqual(tui.Model().config_in_use(), "/env/c.json")
            self.assertEqual(tui.Model("/flag/c.json").config_in_use(), "/flag/c.json")
        env = {k: v for k, v in os.environ.items() if k != "ENGRAM_BRIDGE_CONFIG"}
        with mock.patch.dict(os.environ, dict(env, XDG_CONFIG_HOME="/xdg"), clear=True):
            self.assertEqual(tui.Model().config_in_use(), "/xdg/engram-bridge/config.json")

    def test_key_footer_wraps_without_losing_a_key(self):
        for width in (60, 30, 100):
            lines = tui.wrap_help(width)
            self.assertTrue(all(len(l) <= width - 1 for l in lines), (width, lines))
            self.assertEqual("  ".join(lines), tui.HELP)
        self.assertGreater(len(tui.wrap_help(60)), 1)

    def test_footer_wraps_inside_a_label_and_loses_no_word(self):
        for width in (12, 25, 40):
            lines = tui.wrap_help(width)
            self.assertTrue(all(len(l) <= width - 1 for l in lines), (width, lines))
            self.assertEqual(" ".join(" ".join(lines).split()), " ".join(tui.HELP.split()))

    def test_pending_remirror_is_shown(self):
        self.set("tA import", "0 imported, 2 updated, 0 skipped\n")
        self.set("tA cloud upgrade remirror", "", rc=1, err="nope")
        self.cli("run", "--target", "alpha")
        self.m.refresh()
        self.assertIn("remirror pending", self.m.rows()[1].text)

    def test_missing_config_is_shown_not_raised(self):
        m = tui.Model(os.path.join(self.tmp, "nope.json"))
        m.refresh()
        self.assertEqual(m.rows(), [])
        self.assertTrue(m.error)

    def test_control_characters_never_reach_the_screen(self):
        self.set("tA import", "", rc=1, err="bad\x1b[2Jthing")
        self.cli("run", "--target", "alpha")
        self.m.refresh()
        for r in self.m.rows():
            self.assertNotIn("\x1b", r.text)


class Sync(ModelBase):
    def test_sync_one_project(self):
        ok, msg = self.m.sync("alpha", "a")
        self.assertTrue(ok, msg)
        self.assertEqual([c["argv"][0] for c in self.calls("tA") if c["argv"][0] in ("import", "sync")],
                         ["import", "sync"])
        self.assertEqual(self.calls("tB"), [])
        self.assertIn("alpha/a", msg)
        self.assertEqual(self.state()["targets"]["alpha"]["a"]["ok"], True)

    def test_sync_all(self):
        ok, msg = self.m.sync()
        self.assertTrue(ok, msg)
        self.assertEqual(sorted(self.state()["targets"]), ["alpha", "beta"])

    def test_sync_failure_is_reported(self):
        self.set("tA import", "", rc=1, err="boom")
        ok, msg = self.m.sync("alpha", "a")
        self.assertFalse(ok)
        self.assertIn("boom", msg)

    def test_sync_refusal_by_the_guards_is_reported(self):
        self.set("tA cloud status", "Server: https://evil.example\n")
        ok, msg = self.m.sync("alpha", "a")
        self.assertFalse(ok)
        self.assertIn("refus", msg)
        self.assert_no_pushes()


class Projects(ModelBase):
    def test_add_current_directory_project(self):
        self.assertEqual(self.m.current_project(), ("cur", None))
        ok, msg = self.m.add_current("alpha")
        self.assertTrue(ok, msg)
        self.assertEqual(self.cfg_targets()["alpha"], ["a", "cur"])
        self.assertIn(["cloud", "enroll", "cur"], [c["argv"] for c in self.calls("tA")])

    def test_add_current_without_a_resolvable_project(self):
        self.set("src projects alias resolve", "not json")
        ok, msg = self.m.add_current("alpha")
        self.assertFalse(ok)
        self.assertIn("alias resolve", msg)
        self.assertEqual(self.cfg_targets()["alpha"], ["a"])

    def test_add_typed_project_uses_the_cli_validation(self):
        ok, msg = self.m.add_project("alpha", "typed.name_1")
        self.assertTrue(ok, msg)
        self.assertEqual(self.cfg_targets()["alpha"], ["a", "typed.name_1"])
        before = len(self.log())
        for bad in ("bad name!", "", "-x", "a\n"):
            ok, msg = self.m.add_project("alpha", bad)
            self.assertFalse(ok, bad)
            self.assertIn("invalid project name", msg)
        self.assertEqual(len(self.log()), before)
        self.assertEqual(self.cfg_targets()["alpha"], ["a", "typed.name_1"])

    def test_add_refused_when_enrolled_in_source_keeps_config(self):
        self.set("src cloud status --project", "Project enrollment: enrolled ({project})\n")
        ok, msg = self.m.add_project("alpha", "x")
        self.assertFalse(ok)
        self.assertIn("refus", msg)
        self.assertEqual(self.cfg_targets()["alpha"], ["a"])

    def test_move_refused_by_source_keeps_original_route(self):
        with open(self.cfg, "rb") as f:
            before = f.read()
        self.set("src cloud status --project", "Project enrollment: enrolled ({project})\n")
        ok, msg = self.m.move("a", "beta")
        self.assertFalse(ok)
        self.assertIn("is enrolled in the source store's cloud; refusing", msg)
        with open(self.cfg, "rb") as f:
            self.assertEqual(f.read(), before)

    def test_remove(self):
        ok, msg = self.m.remove("a")
        self.assertTrue(ok, msg)
        self.assertEqual(self.cfg_targets(), {"alpha": [], "beta": ["b"]})
        self.assertFalse(self.m.remove("a")[0])

    def test_move_between_targets(self):
        ok, msg = self.m.move("a", "beta")
        self.assertTrue(ok, msg)
        self.assertEqual(self.cfg_targets(), {"alpha": [], "beta": ["b", "a"]})

    def test_failed_move_restores_the_original_target(self):
        self.set("tB cloud enroll", "", rc=1, err="nope")
        ok, msg = self.m.move("a", "beta")
        self.assertFalse(ok)
        self.assertEqual(self.cfg_targets(), {"alpha": ["a"], "beta": ["b"]})

    def test_move_to_an_unknown_target_changes_nothing(self):
        self.assertFalse(self.m.move("a", "nope")[0])
        self.assertEqual(self.cfg_targets(), {"alpha": ["a"], "beta": ["b"]})


class AddTarget(ModelBase):
    def setUp(self):
        super().setUp()
        self.fake = os.path.join(self.tmp, "fake")
        os.mkdir(self.fake)
        for name, body in (("security", FAKE_SECURITY), ("secret-tool", FAKE_SECRET_TOOL)):
            path = os.path.join(self.fake, name)
            with open(path, "w") as f:
                f.write(body)
            os.chmod(path, 0o755)
        p = mock.patch.dict(os.environ, {"PATH": self.fake + os.pathsep + os.environ["PATH"], "FAKE_DIR": self.fake,
                                         "USER": "tester"})
        p.start()
        self.addCleanup(p.stop)
        os.mkdir(os.path.join(self.tmp, "newstore"))

    def calls_of_fakes(self):
        with open(os.path.join(self.fake, "calls.jsonl")) as f:
            return [json.loads(l) for l in f]

    def new(self, source, token=TOKEN, name="gamma"):
        os.makedirs(self.stores.setdefault("tC", os.path.join(self.tmp, "tC")), exist_ok=True)
        self.set("tC cloud status", "Cloud status: configured\nServer: https://c.example\n")
        self.set("tC cloud config", "ok\n")
        return self.m.add_target(name, self.stores["tC"], "https://c.example", source, token)

    def test_add_target_with_keychain_uses_the_token_stdin_path(self):
        stdin = sys.stdin
        ok, msg = self.new(("keychain", "svc/gamma", None))
        self.assertTrue(ok, msg)
        self.assertIs(sys.stdin, stdin)
        self.assertNotIn(TOKEN, msg)
        self.assertEqual(self.cfg_targets()["gamma"], [])
        with open(os.path.join(self.fake, "store.json")) as f:
            self.assertEqual(json.load(f), {"svc/gamma|tester": TOKEN})
        for c in self.calls_of_fakes():
            self.assertNotIn(TOKEN, " ".join(c["argv"]))

    def test_add_target_with_secret_tool(self):
        ok, msg = self.new(("secret_tool", ["service=engram-bridge", "target=gamma"]))
        self.assertTrue(ok, msg)
        self.assertEqual(self.calls_of_fakes()[0]["argv"][:3], ["store", "--label=engram-bridge", "service"])

    def test_invalid_secret_tool_attributes_never_reach_the_engine(self):
        bad = ["-x=1", "--label=a", "k", "k=", "=v", "a=b=c", "k=v\x01", "", "   "]
        for text in bad:
            answers = iter(["n", "s", "https://c.example", text, "tok"])
            with mock.patch.object(schedule, "platform", return_value="linux"), \
                    mock.patch.object(tui, "_prompt", side_effect=lambda *a, **k: next(answers)), \
                    mock.patch.object(self.m, "add_target") as add:
                ok, msg = tui._add_target(None, None, self.m)
            self.assertFalse(ok, text)
            self.assertTrue(msg, text)
            add.assert_not_called()

    def test_valid_secret_tool_attributes_are_passed_as_items(self):
        answers = iter(["n", "s", "https://c.example", "service=eb  target=n", "tok"])
        with mock.patch.object(schedule, "platform", return_value="linux"), \
                mock.patch.object(tui, "_prompt", side_effect=lambda *a, **k: next(answers)), \
                mock.patch.object(self.m, "add_target", return_value=(True, "ok")) as add:
            self.assertEqual(tui._add_target(None, None, self.m), (True, "ok"))
        self.assertEqual(add.call_args[0][3], ("secret_tool", ["service=eb", "target=n"]))

    def test_add_target_refusal_saves_nothing_and_hides_the_token(self):
        ok, msg = self.new(("keychain", "svc/gamma", None), token="has space")
        self.assertFalse(ok)
        self.assertIn("security -i", msg)
        self.assertNotIn("has space", msg)
        self.assertEqual(sorted(self.cfg_targets()), ["alpha", "beta"])


class Logs(ModelBase):
    def test_log_tail_macos_file_is_limited_and_sanitized(self):
        path = os.path.join(self.tmp, "run.log")
        with open(path, "w") as f:
            f.write("".join("line %d\n" % i for i in range(300)) + "tok Bearer abcdef\x1b[31m\n")
        with mock.patch.object(schedule, "platform", return_value="darwin"), \
                mock.patch.object(schedule, "log_path", return_value=path):
            ok, lines = self.m.log_tail()
        self.assertTrue(ok)
        self.assertLessEqual(len(lines), 200)
        self.assertEqual(lines[-2], "line 299")
        self.assertNotIn("abcdef", lines[-1])
        self.assertNotIn("\x1b", "".join(lines))

    def test_log_view_redacts_configured_token(self):
        path = os.path.join(self.tmp, "run.log")
        with open(path, "w") as f:
            f.write("push %s done\n" % os.environ["ENGRAM_BRIDGE_TOKEN_A"])
        with mock.patch.object(schedule, "platform", return_value="darwin"), \
                mock.patch.object(schedule, "log_path", return_value=path):
            self.assertEqual(self.m.log_tail(), (True, ["push [REDACTED] done"]))

    def test_log_tail_missing_file(self):
        with mock.patch.object(schedule, "platform", return_value="darwin"), \
                mock.patch.object(schedule, "log_path", return_value=os.path.join(self.tmp, "none.log")):
            ok, lines = self.m.log_tail()
        self.assertTrue(ok)
        self.assertEqual(lines, ["no log yet (%s)" % os.path.join(self.tmp, "none.log")])

    def test_log_tail_linux_reads_the_user_journal(self):
        path = os.path.join(self.tmp, "journalctl")
        with open(path, "w") as f:
            f.write("#!/bin/sh\necho \"$@\" > '%s.argv'\necho journal-line\n" % path)
        os.chmod(path, 0o755)
        with mock.patch.object(schedule, "platform", return_value="linux"), \
                mock.patch.dict(os.environ, {"PATH": self.tmp + os.pathsep + os.environ["PATH"]}):
            ok, lines = self.m.log_tail()
        self.assertEqual((ok, lines), (True, ["journal-line"]))
        with open(path + ".argv") as f:
            self.assertEqual(f.read().split(), ["--user", "-u", "engram-bridge.service", "-n", "200", "--no-pager"])


class DoctorView(ModelBase):
    def test_doctor_lines(self):
        ok, lines = self.m.doctor()
        self.assertTrue(any(l.startswith("[ok] engram.binary") for l in lines), lines)
        self.assertTrue(any("target.server (alpha)" in l for l in lines), lines)


class Refusals(Base):
    def test_without_a_tty_is_a_usage_error(self):
        rc, out, err = self.cli("tui")
        self.assertEqual(rc, 2)
        self.assertIn("interactive terminal", err)

    def test_json_is_a_usage_error_with_the_envelope(self):
        with mock.patch("sys.stdin.isatty", return_value=True, create=True):
            rc, out, err = self.cli("tui", "--json")
        self.assertEqual(rc, 2)
        doc = json.loads(out)
        self.assertEqual((doc["contract"], doc["ok"]), (1, False))
        self.assertIn("--json", doc["error"])

    def test_help_lists_tui(self):
        rc, out, _ = self.cli("--help")
        self.assertIn("tui", out)



def screen_text(data, rows, cols):
    """Minimal terminal emulation of what curses writes (cursor moves, clears, text): the visible screen lines."""
    grid = [[" "] * cols for _ in range(rows)]
    r = c = 0
    text = data.decode("utf-8", "replace")
    pos = 0
    token = re.compile(r"\x1b\[([?0-9;]*)([A-Za-z@`])|\x1b[()][0-9A-Za-z]|\x1b[=>]")
    while pos < len(text):
        m = token.match(text, pos)
        if m:
            pos = m.end()
            params, final = m.group(1), m.group(2)
            if final is None or params.startswith("?"):
                continue
            nums = [int(n) if n else 0 for n in params.split(";")] if params else []
            if final == "H":
                r, c = (nums[0] or 1) - 1 if nums else 0, (nums[1] or 1) - 1 if len(nums) > 1 else 0
            elif final == "G":
                c = (nums[0] or 1) - 1 if nums else 0
            elif final == "J" and nums[:1] in ([], [0], [2]):
                if nums[:1] == [2]:
                    grid = [[" "] * cols for _ in range(rows)]
            elif final == "K":
                for x in range(c, cols):
                    grid[r][x] = " "
            continue
        ch = text[pos]
        pos += 1
        if ch == "\r":
            c = 0
        elif ch == "\n":
            r = min(rows - 1, r + 1)
        elif ch >= " " and r < rows and c < cols:
            grid[r][c] = ch
            c += 1
    return ["".join(line).rstrip() for line in grid]


class CursesSmoke(Base):
    """Real curses on a pseudo-terminal: start, show the panel, sync the selected target with `s`, quit with `q`."""

    def read_until(self, fd, needle, timeout=10):
        buf = b""
        end = time.time() + timeout
        while needle not in buf and time.time() < end:
            if select.select([fd], [], [], 0.2)[0]:
                try:
                    chunk = os.read(fd, 4096)
                except OSError as ex:
                    if ex.errno == errno.EIO:
                        break
                    raise
                if not chunk:
                    break
                buf += chunk
        return buf

    def test_footer_is_complete_on_a_narrow_terminal(self):
        self.write_config([self.target("alpha", "tA", ["a"])])
        master, slave = pty.openpty()
        fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 30, 60, 0, 0))
        env = dict(os.environ, TERM="xterm", PYTHONPATH=os.path.join(ROOT, "src"))
        proc = subprocess.Popen([sys.executable, "-m", "engram_bridge.cli", "tui"], stdin=slave, stdout=slave,
                                stderr=slave, env=env, close_fds=True)
        os.close(slave)
        try:
            shown = self.read_until(master, b"quit")
            for label in (b"sync selected", b"sync all", b"add current dir project", b"add typed project", b"remove",
                          b"move", b"add target", b"doctor", b"log", b"refresh", b"quit"):
                self.assertIn(label, shown)
            os.write(master, b"q")
            self.read_until(master, b"\0", 2)
            self.assertEqual(proc.wait(timeout=10), 0)
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()
            os.close(master)

    def test_tiny_terminal_shows_a_message_and_quits_cleanly(self):
        self.write_config([self.target("alpha", "tA", ["a"])])
        master, slave = pty.openpty()
        fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 8, 24, 0, 0))
        env = dict(os.environ, TERM="xterm", PYTHONPATH=os.path.join(ROOT, "src"))
        proc = subprocess.Popen([sys.executable, "-m", "engram_bridge.cli", "tui"], stdin=slave, stdout=slave,
                                stderr=slave, env=env, close_fds=True)
        os.close(slave)
        try:
            shown = self.read_until(master, b"too small")
            self.assertIn(b"too small", shown)
            os.write(master, b"q")
            shown += self.read_until(master, b"\0", 2)
            self.assertNotIn(b"Traceback", shown)
            self.assertEqual(proc.wait(timeout=10), 0)
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()
            os.close(master)

    def test_too_small_screen_shows_only_the_message(self):
        self.write_config([self.target("alpha", "tA", ["a"])])
        master, slave = pty.openpty()
        fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 8, 24, 0, 0))
        env = dict(os.environ, TERM="xterm", PYTHONPATH=os.path.join(ROOT, "src"))
        proc = subprocess.Popen([sys.executable, "-m", "engram_bridge.cli", "tui"], stdin=slave, stdout=slave,
                                stderr=slave, env=env, close_fds=True)
        os.close(slave)
        try:
            shown = self.read_until(master, b"too small")
            shown += self.read_until(master, b"\0", 1)
            self.assertEqual([l for l in screen_text(shown, 8, 24) if l], ["terminal too small"])
            os.write(master, b"q")
            self.read_until(master, b"\0", 2)
            self.assertEqual(proc.wait(timeout=10), 0)
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()
            os.close(master)

    def test_resizing_while_a_prompt_is_open_cancels_it_safely(self):
        self.write_config([self.target("alpha", "tA", ["a"])])
        with open(self.cfg, "rb") as f:
            before = f.read()
        master, slave = pty.openpty()
        fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 24, 80, 0, 0))
        env = dict(os.environ, TERM="xterm", PYTHONPATH=os.path.join(ROOT, "src"))
        proc = subprocess.Popen([sys.executable, "-m", "engram_bridge.cli", "tui"], stdin=slave, stdout=slave,
                                stderr=slave, env=env, close_fds=True)
        os.close(slave)

        def resize(rows, cols):
            fcntl.ioctl(master, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))
            proc.send_signal(signal.SIGWINCH)

        try:
            self.read_until(master, b"alpha")
            os.write(master, b"A")
            self.read_until(master, b"Project name for alpha")
            os.write(master, b"typed")
            self.read_until(master, b"typed")
            resize(6, 20)
            shown = self.read_until(master, b"too small")
            self.assertIn(b"too small", shown)
            resize(24, 80)
            shown += self.read_until(master, b"quit")
            self.assertIn(b"quit", shown)
            os.write(master, b"q")
            shown += self.read_until(master, b"\0", 2)
            self.assertNotIn(b"Traceback", shown)
            self.assertEqual(proc.wait(timeout=10), 0)
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()
            os.close(master)
        with open(self.cfg, "rb") as f:
            self.assertEqual(f.read(), before)
        self.assertFalse(os.path.exists(os.path.join(self.cfgdir, "state.json")))

    def test_start_sync_and_quit(self):
        self.write_config([self.target("alpha", "tA", ["a"])])
        master, slave = pty.openpty()
        fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 30, 100, 0, 0))
        env = dict(os.environ, TERM="xterm", PYTHONPATH=os.path.join(ROOT, "src"))
        proc = subprocess.Popen([sys.executable, "-m", "engram_bridge.cli", "tui"], stdin=slave, stdout=slave,
                                stderr=slave, env=env, close_fds=True)
        os.close(slave)
        try:
            shown = self.read_until(master, b"alpha")
            self.assertIn(b"alpha", shown)
            os.write(master, b"s")
            deadline = time.time() + 15
            state = os.path.join(self.cfgdir, "state.json")
            while not os.path.exists(state) and time.time() < deadline:
                self.read_until(master, b"\0", 0.3)
            self.assertTrue(os.path.exists(state))
            os.write(master, b"A")
            self.assertIn(b"Project name for alpha", self.read_until(master, b"Project name for alpha"))
            os.write(master, b"typed.project\n")
            self.assertIn(b"added typed.project to alpha", self.read_until(master, b"added typed.project to alpha"))
            os.write(master, b"q")
            self.read_until(master, b"\0", 2)
            self.assertEqual(proc.wait(timeout=10), 0)
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()
            os.close(master)
        self.assertEqual(self.state()["targets"]["alpha"]["a"]["ok"], True)


if __name__ == "__main__":
    unittest.main()
