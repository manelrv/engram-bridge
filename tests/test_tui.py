"""S9.1: `engram-bridge tui`. Model/actions are tested without a terminal; a pty smoke test drives real curses."""
import curses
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
from types import SimpleNamespace
from unittest import mock

from engram_bridge import schedule, tui
from tests.support import Base, status_out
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
        self.assertIn("3 new, 0 upd, 1 present", a)
        self.assertIn("failed", b)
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
            self.assertEqual(tui.SEP.join(lines), tui.HELP)
        self.assertGreater(len(tui.wrap_help(60)), 1)

    def test_footer_wraps_inside_a_label_and_loses_no_word(self):
        for width in (12, 25, 40):
            lines = tui.wrap_help(width)
            self.assertTrue(all(len(l) <= width - 1 for l in lines), (width, lines))
            self.assertEqual(" ".join(" ".join(lines).replace("\u2022", " ").split()),
                             " ".join(tui.HELP.replace("\u2022", " ").split()))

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


class PullModel(ModelBase):
    def test_pull_targets_are_marked_from_the_list_data_and_others_are_not(self):
        ta = self.target("alpha", "tA", ["a"])
        ta["pull"] = True
        self.write_config([ta, self.target("beta", "tB", ["b"])])
        self.m.refresh()
        self.assertEqual([(t["name"], t["pull"]) for t in self.m.targets], [("alpha", True), ("beta", False)])
        self.assertEqual([(r.target, r.pull) for r in self.m.rows() if r.kind == "target"],
                         [("alpha", True), ("beta", False)])

    def test_the_pulled_counts_reach_the_model_from_a_real_run(self):
        ta = self.target("alpha", "tA", ["a"])
        ta["pull"] = True
        self.write_config([ta])
        self.set("src import", "2 imported, 1 updated, 3 skipped\n")
        self.assertEqual(self.cli("run")[0], 0)
        self.m.refresh()
        self.assertEqual(self.m.targets[0]["projects"][0]["last_run"]["pull"],
                         {"imported": 2, "updated": 1, "skipped": 3})


class Waiting(ModelBase):
    def test_a_waiting_project_is_listed_as_waiting_not_failed(self):
        self.set("src export@a", "engram: unknown project: {project}\n", rc=1)
        self.assertEqual(self.cli("run", "--target", "alpha")[0], 0)
        self.m.refresh()
        text = self.m.rows()[1].text
        self.assertRegex(text, r"^  a  waiting: no memories yet  \d{4}-")
        self.assertNotIn("failed", text)

    def test_a_failed_waiting_pull_is_failed_in_rows_stats_banner_and_sync_status(self):
        ta = self.target("alpha", "tA", ["a"])
        ta["pull"] = True
        self.write_config([ta])
        self.set("src export@a", "engram: unknown project: {project}\n", rc=1)
        self.set("src import", "locked", rc=1)
        self.assertEqual(self.cli("run")[0], 1)
        self.m.refresh()
        self.assertRegex(self.m.rows()[1].text, r"^  a  failed: pull: engram import exited 1: locked  \d{4}-")
        stats = tui.stats_of(self.m)
        self.assertEqual((stats.ok, stats.failed, stats.waiting), (0, 1, 0))
        self.assertEqual(tui.sync_parts(stats, None), [("SYNC: 1 FAILED", "fail")])
        self.assertTrue(tui.degraded(stats, None))
        ok, msg = self.m.sync("alpha", "a")
        self.assertEqual((ok, msg), (False, "alpha/a: FAILED: pull: engram import exited 1: locked"))

    def test_sync_reports_waiting_without_failing(self):
        self.set("src export@a", "engram: unknown project: {project}\n", rc=1)
        ok, msg = self.m.sync("alpha", "a")
        self.assertTrue(ok, msg)
        self.assertEqual(msg, "alpha/a: waiting (no memories yet)")

    def test_add_shows_the_note_when_the_project_has_no_memories(self):
        self.set("src projects list", "Projects (1):\n  other  1 obs  1 session  0 prompts\n")
        ok, msg = self.m.add_current("alpha")
        self.assertTrue(ok, msg)
        self.assertEqual(msg, "added cur to alpha; cur has no memories in the main store yet; "
                              "engram-bridge will copy it once it has some")

    def test_existing_rows_and_messages_are_unchanged(self):
        self.assertEqual(self.cli("run")[0], 0)
        self.set("tB import", "", rc=1, err="boom")
        self.cli("run", "--target", "beta")
        self.m.refresh()
        a, b = [r.text for r in self.m.rows() if r.kind == "project"]
        self.assertRegex(a, r"^  a  ok, 3 new, 0 upd, 1 present  \d{4}-\S+$")
        self.assertRegex(b, r"^  b  failed: engram import exited 1: boom  \d{4}-\S+$")
        self.assertEqual(self.m.sync("alpha", "a"), (True, "alpha/a: ok (3 new, 0 upd, 1 present)"))
        ok, msg = self.m.add_current("alpha")
        self.assertEqual((ok, msg), (True, "added cur to alpha"))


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
        stores = [c for c in self.calls_of_fakes() if c["argv"][0] == "store"]
        self.assertEqual(stores[0]["argv"][:3], ["store", "--label=engram-bridge", "service"])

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


SRC_LIST = ("Projects (5):\n" + "".join("  %s  1 obs  1 session  0 prompts\n" % n
                                        for n in ("one", "two", "three", "four", "five")))


class MainCloudModel(ModelBase):
    """S11.2: the Main cloud data comes from `engram-bridge source --json`, read once per load."""

    def setUp(self):
        super().setUp()
        open(os.path.join(self.src, "engram.db"), "w").close()  # an initialized Engram store
        self.set("src projects list", SRC_LIST)
        self.set("src cloud status --project", status_out("https://main.example", False))
        for n in ("one", "two"):
            self.set("src cloud status --project " + n, status_out("https://main.example", True))
        self.set("src cloud status --project five", "Cloud status: configured\nServer: x\ngarbage\n")

    def test_not_loaded_until_asked_and_never_part_of_the_rows(self):
        self.m.refresh()
        self.assertIsNone(self.m.main)
        self.assertEqual(self.log(), [])  # refresh() (also run after every sync) never reads the main store
        self.m.refresh_main()
        self.assertEqual((self.m.main["enrolled"], self.m.main["unknown"], self.m.main["local_only"]),
                         (["one", "two"], ["five"], 2))
        self.assertIsNone(self.m.main_error)
        self.assertEqual([(r.kind, r.project) for r in self.m.rows()],
                         [("target", None), ("project", "a"), ("target", None), ("project", "b")])

    def test_refresh_reads_no_main_store_while_status_still_returns_unrouted(self):
        self.set("src projects list", "Projects (1):\n  solo  1 obs  1 sessions  0 prompts\n")
        self.m.refresh()
        self.assertEqual([t["name"] for t in self.m.targets], ["alpha", "beta"])
        self.assertEqual([c for c in self.log() if c["argv"][:2] in (["projects", "list"], ["cloud", "status"])], [])
        rc, doc, _ = self.cli_json("status")
        self.assertEqual((rc, doc["unrouted"]), (0, ["solo"]))

    def test_failure_is_kept_as_a_reason_and_clears_on_success(self):
        self.set("src projects list", "garbage\n")
        self.m.refresh_main()
        self.assertIsNone(self.m.main)
        self.assertEqual(self.m.main_error, "cannot read the main store's project list (unsupported Engram output)")
        self.set("src projects list", SRC_LIST)
        self.m.refresh_main()
        self.assertIsNone(self.m.main_error)
        self.assertEqual(self.m.main["total"], 5)

    def test_malformed_document_is_unavailable(self):
        with mock.patch.object(self.m, "call", return_value=(0, {"ok": True, "enrolled": "x"}, "")):
            self.m.refresh_main()
        self.assertIsNone(self.m.main)
        self.assertTrue(self.m.main_error)

    def test_reading_never_writes_or_sends_a_token(self):
        self.m.refresh_main()
        self.assertEqual({c["argv"][0] for c in self.log()}, {"projects", "cloud"})
        self.assertTrue(all(c["token"] is None and c["data_dir"] == self.src for c in self.log()))
        self.assert_no_pushes()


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



class FakeScreen:
    """Records what is drawn: per cell (char, attr). `keys` feeds getch; `frames` keeps the screen at each refresh."""

    def __init__(self, rows, cols, keys=(), count_bytes=False):
        self.rows, self.cols, self.keys, self.frames, self.count_bytes = rows, cols, list(keys), [], count_bytes
        self.cell_frames = []
        self.erase()

    def getmaxyx(self):
        return self.rows, self.cols

    def erase(self):
        self.cells = {}

    def addnstr(self, y, x, text, n, attr=0):
        if self.count_bytes:  # like narrow curses: n is a byte count
            text = text.encode("utf-8")[:n].decode("utf-8", "ignore")
        for i, ch in enumerate(text[:n]):
            if x + i < self.cols:
                self.cells[(y, x + i)] = (ch, attr)

    def move(self, y, x):
        pass

    def refresh(self):
        self.frames.append(self.lines())
        self.cell_frames.append(dict(self.cells))

    def getch(self):
        return self.keys.pop(0)

    def lines(self):
        return ["".join(self.cells.get((y, x), (" ", 0))[0] for x in range(self.cols)).rstrip()
                for y in range(self.rows)]

    def attr_of(self, text):
        """The attribute of the first cell of `text` on screen."""
        for y, line in enumerate(self.lines()):
            if text in line:
                return self.cells[(y, line.index(text))][1]
        raise AssertionError("%r not on screen: %r" % (text, self.lines()))


def fake_curses(colors=0, change=False, has_colors=True):
    """The curses names the look uses, with recorded colour calls instead of a terminal."""
    names = {k: getattr(curses, k) for k in dir(curses) if k.startswith(("A_", "COLOR_", "KEY_"))}
    c = SimpleNamespace(error=curses.error, COLORS=colors, calls=[], **names)
    c.has_colors = lambda: has_colors
    c.can_change_color = lambda: change
    c.use_default_colors = lambda: c.calls.append(("default",))
    c.init_color = lambda *a: c.calls.append(("color",) + a)
    c.init_pair = lambda *a: c.calls.append(("pair",) + a)
    c.color_pair = lambda n: n << 8
    c.curs_set = lambda n: None
    return c


class Look(ModelBase):
    PROJECTS = [
        {"name": "ok-one", "last_run": {"time": "2026-12-03T09:41:07+01:00", "ok": True, "imported": 3, "updated": 1,
                                        "skipped": 9, "pending_remirror": False, "error": None}},
        {"name": "broken", "last_run": {"time": "2026-12-03T09:41:07+01:00", "ok": False, "imported": 0, "updated": 0,
                                        "skipped": 0, "pending_remirror": False,
                                        "error": "Exporting...\nengram: cloud: context deadline exceeded"}},
        {"name": "owing", "last_run": {"time": "2026-12-03T09:41:07+01:00", "ok": True, "imported": 0, "updated": 2,
                                       "skipped": 0, "pending_remirror": True, "error": None}},
        {"name": "fresh", "last_run": None}]

    def model(self):
        m = tui.Model("/x/config.json")
        m.targets = [{"name": "alpha", "server": "https://a.example", "projects": self.PROJECTS}]
        return m

    def frame(self, look, rows=24, cols=80, cursor=0, message="ready", tone="info", model=None):
        scr = FakeScreen(rows, cols)
        self.assertTrue(tui._render(scr, look, model or self.model(), cursor, message, tone))
        return scr

    def uni(self, c=None):
        return tui.Look(tui.Theme(c or fake_curses(0, has_colors=False)), tui.UNICODE)

    # --- colour degradation ---
    def test_palette_maps_to_the_nearest_xterm_256_colour(self):
        self.assertEqual(tui.nearest_256("000000"), 16)
        self.assertEqual(tui.nearest_256("ffffff"), 231)
        self.assertEqual(tui.nearest_256("808080"), 244)
        self.assertEqual(tui.nearest_256("c4a7e7"), 182)  # lavender

    def test_256_colours_without_redefinition_use_the_nearest_colours_and_the_default_background(self):
        c = fake_curses(256, change=False)
        tui.Theme(c)
        self.assertIn(("default",), c.calls)
        self.assertFalse([x for x in c.calls if x[0] == "color"])
        pairs = [x for x in c.calls if x[0] == "pair"]
        self.assertTrue(pairs)
        # painted: the base and surface colours of the palette are the backgrounds (the terminal's own is not used)
        self.assertEqual({x[3] for x in pairs},
                         {tui.nearest_256(tui.PALETTE["base"]), tui.nearest_256(tui.PALETTE["surface"])})
        self.assertIn(tui.nearest_256(tui.PALETTE["lavender"]), {x[2] for x in pairs})
        self.assertTrue(all(16 <= x[2] <= 255 for x in pairs))

    def test_256_colours_with_redefinition_define_the_exact_palette(self):
        c = fake_curses(256, change=True)
        theme = tui.Theme(c)
        defined = {x[1]: x[2:] for x in c.calls if x[0] == "color"}
        self.assertEqual(len(defined), len(tui.PALETTE))
        self.assertEqual(sorted(defined)[0], 256 - len(tui.PALETTE))
        self.assertIn((0xc4 * 1000 // 255, 0xa7 * 1000 // 255, 0xe7 * 1000 // 255), defined.values())
        self.assertEqual({x[2] for x in c.calls if x[0] == "pair"} - set(defined), set())
        self.assertTrue(theme.attr("title") & c.A_BOLD)

    def test_eight_colours_use_basic_colours_only(self):
        c = fake_curses(8, change=True)
        theme = tui.Theme(c)
        self.assertFalse([x for x in c.calls if x[0] == "color"])
        self.assertTrue(all(0 <= x[2] <= 7 for x in c.calls if x[0] == "pair"))
        self.assertTrue(theme.attr("muted") & c.A_DIM)
        self.assertTrue(theme.attr("error") & c.A_BOLD)

    def test_without_colours_only_bold_dim_and_reverse_are_used(self):
        c = fake_curses(0, has_colors=False)
        theme = tui.Theme(c)
        self.assertEqual([x for x in c.calls if x[0] in ("pair", "color")], [])
        allowed = c.A_BOLD | c.A_DIM | c.A_REVERSE
        self.assertTrue(all(a & ~allowed == 0 for a in theme.attrs.values()), theme.attrs)
        self.assertTrue(theme.attr("selected") & c.A_REVERSE)
        self.assertTrue(theme.attr("muted") & c.A_DIM)

    # --- glyphs ---
    def test_ascii_when_the_locale_is_not_utf8(self):
        self.assertIs(tui.glyphs("ascii"), tui.ASCII)
        self.assertIs(tui.glyphs("ANSI_X3.4-1968"), tui.ASCII)
        self.assertIs(tui.glyphs("utf-8"), tui.UNICODE)

    def test_ascii_frame_has_only_ascii_and_unicode_frame_has_the_glyphs(self):
        c = fake_curses(0, has_colors=False)
        m = self.model()
        m.error = None
        ascii_look = tui.Look(tui.Theme(c), tui.ASCII)
        scr = self.frame(ascii_look, cursor=1, message="added x", tone="ok", model=m)
        text = "\n".join(scr.lines())
        self.assertTrue(text.isascii(), text)
        self.assertIn(">   ok-one", text)
        self.assertIn("x failed", text)
        self.assertIn(" | ", text)
        unicode_text = "\n".join(self.frame(self.uni(), cursor=1, message="added x", tone="ok").lines())
        for glyph in ("▸   ok-one", "✓ ok", "✗ failed", "•", "─", "✓ added x"):
            self.assertIn(glyph, unicode_text)

    # --- render ---
    def test_frame_layout(self):
        scr = self.frame(self.uni(), cols=100, cursor=0)
        lines = scr.lines()
        self.assertEqual(lines[0], "⇄ engram-bridge  SYNC: 1 FAILED  1 PENDING  /x/config.json")
        self.assertEqual(lines[1], "Targets  1 target • 4 projects • 2 ok • 1 failed • 1 pending")
        self.assertEqual(lines[2], "▸ alpha  https://a.example")
        self.assertRegex(lines[3], r"^    ok-one +✓ ok +3 new, 1 upd, 9 present +12-03 09:41$")
        self.assertRegex(lines[4], r"^    broken +✗ failed +engram: cloud: context deadline exceeded +12-03 09:41$")
        self.assertNotIn("Exporting", lines[4])
        self.assertRegex(lines[5], r"^    owing +✓ ok +! remirror pending +0 new, 2 upd, 0 present +12-03 09:41$")
        self.assertRegex(lines[6], r"^    fresh +never run$")
        n = len(tui.wrap_help(100))
        self.assertEqual(lines[-n - 2], "─" * 99)
        self.assertEqual(lines[-n - 1], "ready")

    def test_long_failure_cause_is_cut_with_an_ellipsis(self):
        m = self.model()
        m.targets[0]["projects"] = [dict(self.PROJECTS[1], last_run=dict(self.PROJECTS[1]["last_run"], error="x" * 200))]
        line = self.frame(self.uni(), model=m).lines()[3]
        self.assertRegex(line, r"x…  +12-03 09:41$")
        self.assertLessEqual(len(line), 79)

    def test_error_line_when_the_config_cannot_be_read(self):
        m = tui.Model("/x/config.json")
        m.error = "cannot read config"
        self.assertEqual(self.frame(self.uni(), model=m).lines()[2], "✗ cannot read config")

    def test_colour_roles_in_the_frame(self):
        c = fake_curses(256, change=False)
        look = self.uni(c)
        th = look.theme
        scr = self.frame(look, cursor=0, message="boom", tone="error")
        self.assertEqual(scr.attr_of("engram-bridge"), th.attr("title"))
        self.assertEqual(scr.attr_of("▸"), th.attr("selected"))
        self.assertEqual(scr.attr_of("https://a.example"), th.attr("muted"))
        self.assertEqual(scr.attr_of("✓ ok"), th.attr("ok"))
        self.assertEqual(scr.attr_of("✗ failed"), th.attr("fail"))
        self.assertEqual(scr.attr_of("never run"), th.attr("idle"))
        self.assertEqual(scr.attr_of("remirror pending"), th.attr("warn"))
        self.assertEqual(scr.attr_of("boom"), th.attr("error"))
        self.assertEqual(scr.attr_of("j/k"), th.attr("key"))
        self.assertEqual(scr.attr_of("sync all"), th.attr("muted"))
        sections = self.frame(look, cursor=3).attr_of("alpha")
        self.assertEqual(sections, th.attr("section"))
        for tone, role in (("ok", "ok"), ("warn", "warn")):
            self.assertEqual(self.frame(look, message="msg", tone=tone).attr_of("msg"), th.attr(role))

    def test_multibyte_text_is_never_cut_by_a_byte_count(self):
        scr = FakeScreen(24, 80, count_bytes=True)
        self.assertTrue(tui._render(scr, self.uni(), self.model(), 0, "ready", "info"))
        self.assertTrue(scr.lines()[0].startswith("⇄ engram-bridge  SYNC: "), scr.lines()[0])
        self.assertEqual(scr.lines()[-len(tui.wrap_help(80)) - 2], "─" * 79)
        self.assertIn("▸ alpha", scr.lines()[2])

    def test_frame_does_no_io(self):
        with mock.patch("builtins.open", side_effect=AssertionError("open")), \
                mock.patch("subprocess.run", side_effect=AssertionError("run")), \
                mock.patch("subprocess.Popen", side_effect=AssertionError("popen")):
            self.frame(self.uni(fake_curses(256)))

    def test_footer_lists_every_key_at_60_and_80_columns(self):
        for cols in (60, 80):
            lines = self.frame(self.uni(), cols=cols).lines()
            footer = " ".join(lines[-len(tui.wrap_help(cols)):])
            for key, _, label in (i.partition(": ") for i in tui.HELP_ITEMS):
                self.assertIn(key + ": " + label, footer, (cols, key))
            self.assertTrue(all(len(l) <= cols - 1 for l in lines[-len(tui.wrap_help(cols)):]), cols)

    # --- movement ---
    def test_j_and_k_move_like_down_and_up(self):
        for down, up in ((ord("j"), ord("k")), (curses.KEY_DOWN, curses.KEY_UP)):
            scr = FakeScreen(24, 80, [down, down, down, up, ord("q")])
            c = fake_curses(0, has_colors=False)
            m = self.model()
            with mock.patch.object(m, "refresh"), mock.patch.object(tui, "glyphs", return_value=tui.UNICODE):
                tui._loop(scr, c, m)
            marked = [[i for i, l in enumerate(f) if l.startswith("  ▸") and i < 8] for f in scr.frames]  # Targets list
            self.assertEqual(marked, [[3], [4], [5], [6], [5]])

    def test_j_and_k_scroll_the_doctor_view(self):
        lines = ["[ok] line %d" % i for i in range(30)]
        scr = FakeScreen(10, 60, [ord("k"), ord("k"), ord("j"), ord("q")])
        tui._LOOK = self.uni()
        tui._show(scr, curses, "doctor", lines, checks=True)
        first = [f[1].rstrip(" │") for f in scr.frames]
        self.assertEqual(first, ["│ ✓ line 22", "│ ✓ line 21", "│ ✓ line 20", "│ ✓ line 21"])

    def test_doctor_checks_get_a_glyph_and_a_role(self):
        c = fake_curses(256)
        look = self.uni(c)
        tui._LOOK = look
        scr = FakeScreen(10, 60, [ord("q")])
        tui._show(scr, curses, "doctor", ["[ok] a: fine", "[warn] b: hmm", "[fail] c: bad"], checks=True)
        frame = scr.frames[0]
        self.assertTrue(frame[0].startswith("╭─ doctor ─"), frame[0])
        self.assertEqual([l.rstrip(" │") for l in frame[1:4]], ["│ ✓ a: fine", "│ ! b: hmm", "│ ✗ c: bad"])
        self.assertEqual(scr.attr_of("✓"), look.theme.attr("ok"))
        self.assertEqual(scr.attr_of("!"), look.theme.attr("warn"))
        self.assertEqual(scr.attr_of("✗"), look.theme.attr("fail"))
        self.assertEqual(scr.attr_of("doctor"), look.theme.attr("section"))

    def test_prompt_is_a_bordered_panel_with_a_masked_value(self):
        tui._LOOK = self.uni()
        keys = [ord(ch) for ch in "abc"] + [10]
        scr = FakeScreen(24, 80, keys)
        self.assertEqual(tui._prompt(scr, fake_curses(0), "Token (hidden)", mask=True), "abc")
        frame = scr.frames[-1]
        self.assertTrue(frame[-3].startswith("╭─ Token (hidden) ─"), frame[-3])
        self.assertTrue(frame[-2].startswith("│ ***") and frame[-2].endswith("│"), frame[-2])
        self.assertNotIn("abc", "".join(frame))
        self.assertTrue(frame[-1].startswith("╰"), frame[-1])

    # --- S10.1: the Engram-style dashboard ---
    ALL_OK = [PROJECTS[0], PROJECTS[3]]

    def model_of(self, projects):
        m = self.model()
        m.targets[0]["projects"] = projects
        return m

    def drive(self, keys, model=None, rows=24, cols=80, colours=0):
        """Run the real loop on a FakeScreen; returns the screen (frames and cell_frames per refresh)."""
        scr = FakeScreen(rows, cols, keys)
        m = model or self.model()
        with mock.patch.object(m, "refresh"), mock.patch.object(m, "refresh_main"), \
                mock.patch.object(tui, "glyphs", return_value=tui.UNICODE):
            tui._loop(scr, fake_curses(colours, has_colors=bool(colours)), m)
        return scr

    @staticmethod
    def cursors(frame):
        """(line of the Targets cursor, line of the Actions cursor) of a frame."""
        actions = next(i for i, l in enumerate(frame) if l.startswith("  Actions"))
        marks = [i for i, l in enumerate(frame) if l.startswith("  ▸")]
        return [i for i in marks if i < actions][0], [i for i in marks if i > actions][0]

    def test_stats_come_from_the_last_runs(self):
        m = self.model()
        self.assertEqual(tui.stats_of(m), tui.Stats(targets=1, projects=4, ok=2, failed=1, pending=1))
        self.assertEqual(tui.stat_lines(tui.stats_of(m)), [(1, "target"), (4, "projects routed"), (2, "ok"),
                                                           (1, "failed"), (1, "pending remirror")])
        quiet = tui.stats_of(self.model_of([self.PROJECTS[3]]))
        self.assertEqual(tui.stat_lines(quiet), [(1, "target"), (1, "project routed")])  # zero lines are left out
        self.assertEqual(tui.stats_of(tui.Model("/x")), tui.Stats(0, 0, 0, 0, 0))

    def test_stats_card_shows_right_aligned_numbers_and_omits_zero_lines(self):
        lines = self.frame(self.uni(), rows=40, cols=100).lines()
        self.assertTrue(lines[11].startswith("╭") and lines[17].startswith("╰"), lines[11:18])
        for line, want in zip(lines[12:17], ("   1  target", "   4  projects routed", "   2  ok", "   1  failed",
                                           "   1  pending remirror")):
            self.assertRegex(line, r"^│ %s +│$" % want)
        quiet = self.frame(self.uni(), rows=40, cols=100, model=self.model_of([self.PROJECTS[3]])).lines()
        self.assertEqual([l.rstrip(" │") for l in quiet[12:14]], ["│    1  target", "│    1  project routed"])
        self.assertTrue(quiet[14].startswith("╰"), quiet[14])

    def test_status_row_degraded_when_a_run_failed(self):
        look = self.uni(fake_curses(256))
        scr = self.frame(look, rows=40, cols=100)
        row = scr.lines()[1]
        self.assertIn("⇄ BRIDGE DEGRADED", row)
        self.assertTrue(row.rstrip(" ║").endswith("SYNC: 1 FAILED  1 PENDING"), row)
        th = look.theme
        self.assertEqual(scr.attr_of("BRIDGE DEGRADED"), th.attr("error", True))
        self.assertEqual(scr.attr_of("SYNC: 1 FAILED"), th.attr("fail", True))
        self.assertEqual(scr.attr_of("1 PENDING"), th.attr("warn", True))

    WAITING = {"name": "young", "last_run": {"time": "2026-12-03T09:41:07+01:00", "ok": True, "imported": 0,
                                             "updated": 0, "skipped": 0, "pending_remirror": False, "error": None,
                                             "waiting": True}}

    def test_a_waiting_project_is_not_failed_in_the_stats_banner_and_sync_status(self):
        m = self.model_of([self.PROJECTS[0], self.WAITING])
        stats = tui.stats_of(m)
        self.assertEqual(stats, tui.Stats(targets=1, projects=2, ok=1, failed=0, pending=0, waiting=1))
        self.assertEqual(tui.stat_lines(stats), [(1, "target"), (2, "projects routed"), (1, "ok"), (1, "waiting")])
        self.assertEqual(tui.sync_parts(stats, None), [("SYNC: OK 1/2", "ok"), ("1 WAITING", "idle")])
        self.assertFalse(tui.degraded(stats, None))
        scr = self.frame(self.uni(fake_curses(256)), rows=40, cols=100, model=m)
        self.assertIn("⇄ BRIDGE ONLINE", scr.lines()[1])
        self.assertTrue(scr.lines()[1].rstrip(" ║").endswith("SYNC: OK 1/2  1 WAITING"), scr.lines()[1])
        failed = tui.stats_of(self.model_of([self.PROJECTS[1], self.WAITING]))
        self.assertEqual(tui.sync_parts(failed, None), [("SYNC: 1 FAILED", "fail"), ("1 WAITING", "idle")])

    PULLED = {"imported": 2, "updated": 1, "skipped": 5}

    def pull_model(self, projects=None):
        m = self.model()
        m.targets[0]["pull"] = True
        if projects:
            m.targets[0]["projects"] = projects
        return m

    def test_a_pull_target_heading_shows_the_pull_marker_in_unicode_and_ascii(self):
        look = self.uni(fake_curses(256))
        scr = self.frame(look, model=self.pull_model())
        self.assertRegex(scr.lines()[2], r"^ ?▸ alpha  ⇣ pull  https://a\.example")
        self.assertEqual(scr.attr_of("⇣ pull"), look.theme.attr("ok"))
        ascii_look = tui.Look(tui.Theme(fake_curses(0, has_colors=False)), tui.ASCII)
        self.assertRegex(self.frame(ascii_look, model=self.pull_model()).lines()[2], r"alpha  pull  https://a\.example")
        self.assertNotIn("pull", self.frame(look).lines()[2])  # a non-pull target is drawn as before
        small = self.frame(look, rows=24, cols=80, model=self.pull_model()).lines()
        self.assertRegex(small[2], r"alpha  ⇣ pull  https://a\.example")
        self.assertEqual(len(small), 24)

    def test_the_last_run_text_appends_the_pulled_counts(self):
        run = dict(self.PROJECTS[0]["last_run"], pull=self.PULLED)
        waiting = dict(self.WAITING["last_run"], pull=self.PULLED)
        m = self.pull_model([{"name": "ok-one", "last_run": run}, {"name": "young", "last_run": waiting}])
        lines = self.frame(self.uni(), rows=24, cols=100, model=m).lines()
        self.assertRegex(lines[3], r"^    ok-one  ✓ ok +3 new, 1 upd, 9 present, ⇣ 2 new, 1 upd, 5 present +12-03 09:41$")
        self.assertRegex(self.frame(self.uni(), model=m).lines()[3], r"…, ⇣ 2 new, 1 upd, 5 present +12-03 09:41$")  # narrow: the pulled tail survives first
        self.assertRegex(lines[4], r"^    young +… waiting +no memories yet, ⇣ 2 new, 1 upd, 5 present +12-03 09:41$")
        ascii_look = tui.Look(tui.Theme(fake_curses(0, has_colors=False)), tui.ASCII)
        self.assertRegex(self.frame(ascii_look, rows=24, cols=100, model=m).lines()[3], r"3 new, 1 upd, 9 present, pulled 2 new, 1 upd, 5 present")

    def test_compact_pull_counts_visible_for_a_long_project_name(self):
        run = dict(self.PROJECTS[0]["last_run"], pull=self.PULLED)
        model = self.pull_model([{"name": "personal-research-notes", "last_run": run}])
        ascii_look = tui.Look(tui.Theme(fake_curses(0, has_colors=False)), tui.ASCII)
        for look, expected in ((self.uni(), "⇣ 2 new, 1 upd, 5 present"), (ascii_look, "pulled 2 new, 1 upd, 5 present")):
            with self.subTest(expected=expected):
                row = self.frame(look, rows=24, cols=80, model=model).lines()[3]
                self.assertIn(expected, row)

    def test_compact_ascii_keeps_pull_counts_for_a_45_character_project(self):
        run = dict(self.PROJECTS[0]["last_run"], pull=self.PULLED)
        model = self.pull_model([{"name": "customer-portal-infrastructure-terraform-live", "last_run": run}])
        look = tui.Look(tui.Theme(fake_curses(0, has_colors=False)), tui.ASCII)
        row = self.frame(look, rows=24, cols=80, model=model).lines()[3]
        self.assertIn("pulled 2 new, 1 upd, 5 present", row)
        urow = self.frame(self.uni(), rows=24, cols=80, model=model).lines()[3]
        self.assertIn("⇣ 2 new, 1 upd, 5 present", urow)
        for r in (row, urow):
            self.assertNotRegex(r, r"ok +,")  # no leading separator
            self.assertNotRegex(r, r"(\.\.\.|…),")  # no separator after a cut

    def test_a_last_run_without_pull_is_drawn_as_before(self):
        self.assertRegex(self.frame(self.uni(), model=self.pull_model()).lines()[3], r"✓ ok +3 new, 1 upd, 9 present +12-03")

    def test_a_waiting_row_says_so_without_the_failure_glyph(self):
        look = self.uni(fake_curses(256))
        scr = self.frame(look, model=self.model_of([self.WAITING]))
        line = scr.lines()[3]
        self.assertRegex(line, r"^    young +… waiting +no memories yet +12-03 09:41$")
        self.assertNotIn("✗", line)
        self.assertEqual(scr.attr_of("… waiting"), look.theme.attr("idle"))

    def test_status_row_online_with_sync_counts(self):
        look = self.uni(fake_curses(256))
        with mock.patch.object(tui.Model, "doctor", side_effect=AssertionError("doctor")):  # last runs only
            scr = self.frame(look, rows=40, cols=100, model=self.model_of(self.ALL_OK))
        row = scr.lines()[1]
        self.assertIn("⇄ BRIDGE ONLINE", row)
        self.assertTrue(row.rstrip(" ║").endswith("SYNC: OK 1/2"), row)
        self.assertEqual(scr.attr_of("BRIDGE ONLINE"), look.theme.attr("title", True))
        self.assertEqual(scr.attr_of("SYNC: OK 1/2"), look.theme.attr("ok", True))
        self.assertNotIn("PENDING", row)

    def test_banner_is_framed_block_letters_in_colour_bands_with_a_tagline(self):
        look = self.uni(fake_curses(256))
        scr = self.frame(look, rows=40, cols=100)
        lines = scr.lines()
        self.assertEqual(tui.BANNER[0], "████████    ████████    ██████  ██████        ██████    ██████████")
        self.assertEqual(tui.BANNER[4], "████████    ██      ██  ██████  ██████        ██████    ██████████")
        self.assertTrue(lines[0].startswith("╔═") and lines[0].endswith("═╗"), lines[0])
        self.assertTrue(lines[10].startswith("╚═") and lines[10].endswith("═╝"), lines[10])
        self.assertEqual((lines[2][1:-1].strip(" ║"), lines[8][1:-1].strip(" ║")), ("", ""))  # a blank row above and below
        for i, row in enumerate(tui.BANNER):
            self.assertEqual(lines[3 + i][1:].strip(" ║"), row.strip())
            self.assertEqual(scr.attr_of(row), look.theme.attr(tui.BANDS[i], True))
        self.assertEqual(tui.BANDS, ("section", "title", "band_blue", "num", "num"))  # pink, lavender, blue, teal, teal
        self.assertEqual(lines[9][1:].strip(" ║"), "> engram-bridge %s — every memory, its cloud" % tui.__version__)
        self.assertEqual(scr.attr_of("> engram-bridge"), look.theme.attr("idle", True))

    def test_font_is_only_full_blocks_and_spaces_on_a_pixel_grid(self):
        for letter, rows in tui.FONT.items():
            self.assertEqual(len(rows), 5, letter)
            self.assertEqual(len({len(r) for r in rows}), 1, letter)  # every row of a letter is as wide
            self.assertEqual(len(rows[0]) % 2, 0, letter)  # a pixel is two columns
            for row in rows:
                self.assertLessEqual(set(row), {"█", " "}, (letter, row))
        self.assertEqual(set("BRIDGE"), set(tui.FONT))
        self.assertEqual(len(tui.BANNER), 5)
        self.assertEqual(len({len(r) for r in tui.BANNER}), 1)
        for row in tui.BANNER:
            self.assertLessEqual(set(row), {"█", " "}, row)
            self.assertFalse(set(row) & set("▀▄"), row)
        self.assertEqual("".join(tui.BANNER).count("█") % 2, 0)

    def test_banner_fits_the_frame_at_80_columns(self):
        scr = self.frame(self.uni(), rows=40, cols=80 - 2 * tui.MARGIN_SIDE)  # the room inside the margin
        lines = scr.lines()
        self.assertEqual(len(lines[0]), tui.BANNER_WIDTH)
        self.assertLessEqual(len(lines[0]), 80 - 2 * tui.MARGIN_SIDE - 1)
        for i, row in enumerate(tui.BANNER):
            self.assertIn(row, lines[3 + i])
            self.assertTrue(lines[3 + i].endswith("║"), lines[3 + i])
        self.assertLessEqual(len(tui.BANNER[0]) + 6, tui.BANNER_WIDTH)

    def test_banner_falls_back_to_plain_text_in_ascii(self):
        ascii_look = tui.Look(tui.Theme(fake_curses(0, has_colors=False)), tui.ASCII)
        lines = self.frame(ascii_look, rows=40, cols=100).lines()
        text = "\n".join(lines)
        self.assertTrue(text.isascii(), text)
        self.assertEqual(tui.ASCII["banner"], ("BRIDGE",))
        self.assertEqual(lines[3][1:].strip(" |"), "BRIDGE")
        self.assertIn("<> BRIDGE DEGRADED", lines[1])
        self.assertTrue(lines[0].startswith("+=") and lines[6].startswith("+="), lines[:7])
        self.assertEqual(lines[5][1:].strip(" |"), "> engram-bridge %s - every memory, its cloud" % tui.__version__)

    def test_full_layout_only_when_there_is_room(self):
        look = self.uni()
        for rows, cols, full in ((38, 73, True), (45, 140, True), (37, 100, False), (38, 72, False), (24, 80, False)):
            lay = tui._layout(rows, cols, look, tui.stats_of(self.model()), 5)
            self.assertEqual(lay.full, full, (rows, cols))
            scr = self.frame(look, rows=rows, cols=cols)
            self.assertEqual(any(tui.BANNER[0] in l for l in scr.lines()), full, (rows, cols))
            self.assertEqual(scr.lines()[0].startswith("⇄ engram-bridge"), not full, (rows, cols))
            self.assertTrue(any("broken" in l for l in scr.lines()), (rows, cols))

    # --- the outer margin (L48): 1 row on top, 2 columns on each side, around the whole dashboard ---
    def test_margin_around_the_full_dashboard(self):
        scr = self.drive([ord("q")], rows=40, cols=100)
        lines = scr.frames[-1]
        self.assertEqual(lines[0], "")  # the row above everything is empty
        self.assertTrue(lines[1].startswith("  ╔"), lines[1])  # first content at column 2
        self.assertTrue(all(l == "" or l.startswith("  ") and not l.startswith("   ╔") for l in lines), lines)
        self.assertTrue(all(len(l) <= 100 - 2 - 1 for l in lines), max(map(len, lines)))  # the right margin is kept
        self.assertTrue(lines[-1].startswith("  j/k: navigate"), lines[-1])

    def test_margin_around_the_compact_dashboard(self):
        scr = self.drive([ord("q")], rows=24, cols=80)
        lines = scr.frames[-1]
        self.assertEqual(lines[0], "")
        self.assertTrue(lines[1].startswith("  ⇄ engram-bridge"), lines[1])
        self.assertTrue(all(l == "" or l.startswith("  ") for l in lines), lines)
        self.assertTrue(all(len(l) <= 80 - 2 - 1 for l in lines), max(map(len, lines)))

    def test_the_painted_background_fills_the_margin(self):
        c = fake_curses(256)
        scr = FakeScreen(40, 100, [ord("q")])
        m = self.model()
        with mock.patch.object(m, "refresh"), mock.patch.object(tui, "glyphs", return_value=tui.UNICODE):
            tui._loop(scr, c, m)
        bg = {x[1]: x[3] for x in c.calls if x[0] == "pair"}
        base = tui.nearest_256(tui.PALETTE["base"])
        for y, x in ((0, 0), (0, 50), (0, 99), (10, 0), (10, 1), (10, 98), (10, 99), (39, 0), (39, 99)):
            self.assertEqual(bg[(scr.cell_frames[-1][(y, x)][1] & c.A_COLOR) >> 8], base, (y, x))

    def test_the_too_small_threshold_counts_the_margin(self):
        for rows, cols, fits in ((24, 80, True), (8, 80, True), (7, 80, False), (8, 20, False)):  # a terminal of rows x cols
            scr = self.drive([ord("q")], rows=rows, cols=cols)
            self.assertEqual(any("terminal too small" in l for l in scr.frames[-1]), not fits, (rows, cols))
        inner = tui.Inset(FakeScreen(10, 84))
        self.assertEqual(inner.getmaxyx(), (9, 80))
        self.assertFalse(tui._too_small(tui.Inset(FakeScreen(10, 84))))
        self.assertTrue(tui._too_small(tui.Inset(FakeScreen(5, 84))))  # four rows of panel plus the margin row

    def test_the_full_banner_needs_the_room_inside_the_margin(self):
        for rows, cols, full in ((39, 77, True), (38, 77, False), (39, 76, False)):
            scr = self.drive([ord("q")], rows=rows, cols=cols)
            self.assertEqual(any(tui.BANNER[0] in l for l in scr.frames[-1]), full, (rows, cols))

    def test_prompts_and_panels_sit_inside_the_margin(self):
        tui._LOOK = self.uni()
        scr = FakeScreen(24, 84, [ord("x"), 10])
        tui._prompt(tui.Inset(scr), fake_curses(0), "Name")
        frame = scr.frames[-1]
        self.assertTrue(frame[-3].startswith("  ╭─ Name ─"), frame[-3])
        self.assertTrue(frame[-2].startswith("  │ x"), frame[-2])
        scr = FakeScreen(12, 64, [ord("q")])
        tui._show(tui.Inset(scr), curses, "doctor", ["[ok] a: fine"], checks=True)
        frame = scr.frames[0]
        self.assertEqual(frame[0], "")
        self.assertTrue(frame[1].startswith("  ╭─ doctor ─"), frame[1])
        self.assertTrue(frame[2].startswith("  │ ✓ a: fine"), frame[2])

    def test_compact_header_at_80x24_still_shows_every_target_and_the_menu(self):
        lines = self.frame(self.uni(), rows=24, cols=80).lines()
        text = "\n".join(lines)
        for name in ("alpha", "ok-one", "broken", "owing", "fresh"):
            self.assertIn(name, text)
        self.assertEqual(sum(1 for l in lines if l.startswith("Actions")), 1)
        for label, key in tui.ACTIONS:
            self.assertRegex(text, r"(?m)^[▸ ] %s +%s$" % (label, key))

    def test_targets_list_scrolls_and_says_where_the_cursor_is(self):
        many = [dict(self.PROJECTS[0], name="p%02d" % i) for i in range(40)]
        m = self.model_of(many)
        last = self.frame(self.uni(), model=m, cursor=40).lines()  # row 0 is the target, rows 1-40 the projects
        text = "\n".join(last)
        self.assertIn("p39", text)
        self.assertNotIn("p00", text)
        self.assertIn("41/41", last[1])
        self.assertEqual(sum(1 for l in last if l.startswith("Actions")), 1)
        top = self.frame(self.uni(), model=m, cursor=0).lines()
        self.assertIn("p00", "\n".join(top))
        self.assertIn("1/41", top[1])

    # --- S11.2: Main cloud (read-only, managed by Engram) ---
    MAIN = {"ok": True, "enrolled": ["m-one", "m-two", "m-three"], "unknown": ["m-odd"], "local_only": 7,
            "routed": 1, "total": 12}

    def main_model(self, main=None, error=None, projects=None):
        m = self.model_of(projects) if projects is not None else self.model()
        m.main, m.main_error = (self.MAIN if main is None and error is None else main), error
        return m

    def test_actions_follow_the_targets_directly_and_the_main_cloud_comes_last(self):
        lines = self.frame(self.uni(), rows=60, cols=100, model=self.main_model()).lines()
        text = "\n".join(lines)
        h = next(i for i, l in enumerate(lines) if l.startswith("Main cloud"))
        a = next(i for i, l in enumerate(lines) if l.startswith("Actions"))
        self.assertIn("managed by Engram \u2022 engram cloud enroll", lines[h])
        self.assertLess(next(i for i, l in enumerate(lines) if "owing" in l), a)
        self.assertLess(a, h)
        between = lines[next(i for i, l in enumerate(lines) if l.startswith("Targets")) + 1:a]
        self.assertEqual(len([l for l in between if l.strip()]), len(between))  # no gap: only Targets rows
        self.assertFalse(any("Main cloud" in l or "m-one" in l for l in between))
        for n in ("m-one", "m-two", "m-three"):
            self.assertRegex(text, r"(?m)^  \u25c7 %s$" % n)
        self.assertRegex(text, r"(?m)^  \? m-odd +enrollment unknown$")
        self.assertRegex(text, r"(?m)^  7 local-only \(not in any cloud\)$")

    def test_main_cloud_is_dimmed_and_the_heading_is_mauve(self):
        look = tui.Look(tui.Theme(fake_curses(256)), tui.UNICODE)
        scr = self.frame(look, rows=60, cols=100, model=self.main_model())
        self.assertEqual(scr.attr_of("Main cloud  managed"), look.theme.attr("section"))  # not the Actions item
        for t in ("m-one", "7 local-only"):
            self.assertEqual(scr.attr_of(t), look.theme.attr("muted"), t)

    def test_ascii_lock_is_a_hash(self):
        look = tui.Look(tui.Theme(fake_curses(0, has_colors=False)), tui.ASCII)
        lines = self.frame(look, rows=60, cols=100, model=self.main_model()).lines()
        self.assertIn("  # m-one", lines)
        self.assertTrue(all(ord(c) < 128 for l in lines for c in l))

    def test_short_space_lists_what_fits_then_n_more_and_keeps_the_local_only_line(self):
        many = dict(self.MAIN, enrolled=["e%02d" % i for i in range(30)], unknown=[])
        lines = self.frame(self.uni(), rows=60, cols=100, model=self.main_model(many)).lines()
        h = next(i for i, l in enumerate(lines) if l.startswith("Main cloud"))
        shown = [l for l in lines[h + 1:] if l.startswith("  \u25c7 ")]
        more = [l for l in lines if l.startswith("  \u2026and ")]
        self.assertTrue(0 < len(shown) < 30)
        self.assertEqual(more, ["  \u2026and %d more \u2022 c: view all" % (30 - len(shown))])
        self.assertIn("  7 local-only (not in any cloud)", lines)  # indented like the rows above it
        self.assertEqual(sum(1 for l in lines if l.startswith("Actions")), 1)

    def test_compact_one_liner_when_there_is_no_room_for_the_list(self):
        lines = self.frame(self.uni(), rows=16, cols=80, model=self.main_model()).lines()
        self.assertIn("Main cloud (Engram): 3 enrolled \u2022 7 local-only \u2022 c: view", lines)
        self.assertFalse(any("m-one" in l for l in lines))
        self.assertEqual(sum(1 for l in lines if l.startswith("Actions")), 1)
        for name in ("alpha", "ok-one", "broken", "owing"):
            self.assertIn(name, "\n".join(lines))

    def test_failure_is_one_line_and_the_rest_is_unaffected(self):
        base = self.frame(self.uni(), model=self.model()).lines()
        lines = self.frame(self.uni(), model=self.main_model(error="boom")).lines()
        self.assertIn("main cloud: unavailable (boom)", lines)
        self.assertEqual([l for l in lines if l != "main cloud: unavailable (boom)" and not l.startswith("Actions")
                          and l not in base], [])
        for name in ("alpha", "ok-one", "fresh"):
            self.assertIn(name, "\n".join(lines))

    def test_nothing_is_drawn_before_the_main_cloud_is_loaded(self):
        text = "\n".join(self.frame(self.uni(), rows=40, cols=100).lines())
        self.assertNotIn("managed by Engram", text)  # ("Main cloud" is also an Actions item)
        self.assertNotIn("local-only", text)
        self.assertNotIn("main cloud", text)

    def test_control_characters_in_main_names_never_reach_the_screen(self):
        m = self.main_model(dict(self.MAIN, enrolled=["a\x1b[2Jb"]))
        self.assertNotIn("\x1b", "\n".join(self.frame(self.uni(), rows=40, cols=100, model=m).lines()))

    def test_cursor_keys_never_land_on_main_cloud_rows(self):
        scr = self.drive([ord("j")] * 20 + [ord("k")] * 20 + [ord("q")], model=self.main_model(), rows=40, cols=100)
        heads = [next(i for i, l in enumerate(f) if l.startswith("  Main cloud")) for f in scr.frames]
        self.assertTrue(all(self.cursors(f)[0] < h for f, h in zip(scr.frames, heads)))

    def test_loaded_at_startup_and_on_g_with_a_message_and_never_while_drawing(self):
        m = self.model()
        scr = FakeScreen(24, 80, [ord("j"), ord("g"), ord("j"), ord("q")])
        with mock.patch.object(m, "refresh"), mock.patch.object(m, "refresh_main") as rm, \
                mock.patch.object(tui, "glyphs", return_value=tui.UNICODE):
            tui._loop(scr, fake_curses(0, has_colors=False), m)
        self.assertEqual(rm.call_count, 2)  # startup + g, not once per frame
        self.assertTrue(any("reading main cloud\u2026" in l for f in scr.frames for l in f))

    def test_render_does_no_io_with_the_section(self):
        with mock.patch.object(tui.Model, "call", side_effect=AssertionError("I/O while drawing")):
            self.frame(self.uni(), rows=40, cols=100, model=self.main_model())

    def test_main_cloud_is_one_line_at_80x24(self):
        scr = self.drive([ord("q")], model=self.main_model(), rows=24, cols=80)
        lines = [line.strip() for line in scr.frames[0]]
        self.assertIn("Main cloud (Engram): 3 enrolled \u2022 7 local-only \u2022 c: view", lines)
        self.assertFalse(any("\u25c7 m-one" in line for line in lines))

    # --- S17.5: warning for projects in no cloud ---
    def test_unrouted_warning_line_is_yellow_and_the_last_row_of_the_main_cloud_block(self):
        look = tui.Look(tui.Theme(fake_curses(256)), tui.UNICODE)
        scr = self.frame(look, rows=60, cols=100, model=self.main_model(dict(self.MAIN, unrouted=["foo", "bar"])))
        want = "  ! 2 in no cloud: foo, bar \u2022 keep local: engram-bridge keep-local foo"
        lines = scr.lines()
        self.assertIn(want, lines)
        self.assertEqual(lines[lines.index("  7 local-only (not in any cloud)") + 1], want)
        self.assertEqual(scr.attr_of("! 2 in no cloud"), look.theme.attr("warn"))

    def test_unrouted_warning_ascii_fallback_and_names_fitted_to_the_width(self):
        look = tui.Look(tui.Theme(fake_curses(0, has_colors=False)), tui.ASCII)
        names = ["project-%02d" % i for i in range(12)]
        lines = self.frame(look, rows=60, cols=100, model=self.main_model(dict(self.MAIN, unrouted=names))).lines()
        line = next(l for l in lines if "in no cloud" in l)
        self.assertTrue(line.startswith("  ! 12 in no cloud: project-00, project-01"))
        self.assertTrue(line.endswith("... | keep local: engram-bridge keep-local project-00"), line)
        self.assertNotIn("project-11", line)
        self.assertLessEqual(len(line), 100)
        self.assertTrue(all(ord(c) < 128 for l in lines for c in l))

    def test_unrouted_fits_names_before_clipping_hint_at_80x24(self):
        name = "release-notes-v2"
        scr = FakeScreen(24, 80)
        m = self.main_model(dict(self.MAIN, unrouted=[name]))
        self.assertTrue(tui._render(tui.Inset(scr), self.uni(), m, 0, "ready", "info"))
        self.assertIn(f" \u2022 keep local: engram-bridge keep-local {name}", "\n".join(scr.lines()))

    def test_compact_keeps_summary_and_adds_warning(self):
        m = self.main_model(dict(self.MAIN, unrouted=["foo"]))
        text = "\n".join(self.frame(self.uni(), rows=24, cols=80, model=m).lines())
        self.assertIn("Main cloud (Engram): 3 enrolled \u2022 7 local-only \u2022 c: view", text)
        self.assertIn("! 1 in no cloud: foo \u2022 keep local: engram-bridge keep-local foo", text)

    def test_unrouted_warning_is_otherwise_absent(self):
        m = self.main_model(dict(self.MAIN, unrouted=["foo"]))
        for model in (self.main_model(), self.main_model(dict(self.MAIN, unrouted=[]))):
            text = "\n".join(self.frame(self.uni(), rows=60, cols=100, model=model).lines())
            self.assertNotIn("in no cloud", text)

    def test_refresh_main_keeps_a_valid_unrouted_list_without_extra_engram_calls(self):
        doc = dict(self.MAIN, unrouted=["foo"])
        m = self.model()
        with mock.patch.object(m, "call", return_value=(0, doc, "")) as call:
            m.refresh_main()
        self.assertEqual((call.call_count, m.main["unrouted"]), (1, ["foo"]))
        for bad in ("foo", ["bad/name"], [1]):
            with mock.patch.object(m, "call", return_value=(0, dict(self.MAIN, unrouted=bad), "")):
                m.refresh_main()
            self.assertEqual((m.main["total"], m.main.get("unrouted")), (12, None), bad)

    # --- S11.4: preview of 5, `c` panel, one row budget ---
    def enrolled(self, n, unknown=()):
        return dict(self.MAIN, enrolled=["e%02d" % i for i in range(n)], unknown=list(unknown))

    def test_preview_lists_five_then_and_n_more_then_the_local_only_line(self):
        lines = self.frame(self.uni(), rows=60, cols=100, model=self.main_model(self.enrolled(20))).lines()
        h = next(i for i, l in enumerate(lines) if l.startswith("Main cloud"))
        self.assertEqual(lines[h + 1:h + 8], ["  \u25c7 e%02d" % i for i in range(5)] +
                         ["  \u2026and 15 more \u2022 c: view all", "  7 local-only (not in any cloud)"])
        self.assertFalse(any("e05" in l for l in lines))

    def test_actions_keep_all_their_rows_and_the_main_cloud_takes_what_is_left_at_100x45(self):
        m = self.main_model(self.enrolled(20), projects=[dict(self.PROJECTS[0], name="r%d" % i) for i in range(5)])
        lines = self.frame(self.uni(), rows=45, cols=100, model=m).lines()
        a = next(i for i, l in enumerate(lines) if l.startswith("Actions"))
        self.assertNotRegex(lines[a], r"\d+/12")
        for label, key in tui.ACTIONS:
            self.assertTrue(any(l[2:].startswith(label) and l.endswith(key) for l in lines), label)
        h = next(i for i, l in enumerate(lines) if l.startswith("Main cloud"))
        self.assertLess(a, h)
        self.assertTrue(any("\u2026and " in l and "c: view all" in l for l in lines[h:]))
        self.assertIn("  7 local-only (not in any cloud)", lines)
        self.assertTrue(any("r4" in l for l in lines))  # every routed project still shows

    def test_the_preview_shrinks_before_the_actions_menu_does(self):
        m = self.main_model(self.enrolled(20))
        seen = []
        for rows in range(30, 56):
            lines = self.frame(self.uni(), rows=rows, cols=100, model=m).lines()
            menu = next(l for l in lines if l.startswith("Actions"))
            names = sum(1 for l in lines if l.startswith("  \u25c7 "))
            seen.append((rows, "/12" in menu, names))
        for rows, scrolls, names in seen:
            if names:  # any name listed means the whole menu is showing
                self.assertFalse(scrolls, rows)
        counts = [n for _, _, n in seen]
        self.assertEqual(counts, sorted(counts))  # more room never shows fewer names
        self.assertEqual(max(counts), 5)

    def test_five_or_fewer_have_no_more_line_and_six_have_one(self):
        five = self.frame(self.uni(), rows=60, cols=100, model=self.main_model(self.enrolled(5))).lines()
        self.assertFalse(any("more" in l and "view all" in l for l in five))
        self.assertIn("  \u25c7 e04", five)
        six = self.frame(self.uni(), rows=60, cols=100, model=self.main_model(self.enrolled(6))).lines()
        self.assertIn("  \u2026and 1 more \u2022 c: view all", six)

    def test_unknown_ones_keep_the_question_mark_in_the_preview_and_stay_dimmed(self):
        look = tui.Look(tui.Theme(fake_curses(256)), tui.UNICODE)
        scr = self.frame(look, rows=60, cols=100, model=self.main_model(self.enrolled(2, ["odd"])))
        self.assertRegex("\n".join(scr.lines()), r"(?m)^  \? odd +enrollment unknown$")
        self.assertEqual(scr.attr_of("odd"), look.theme.attr("muted"))

    def test_ascii_more_line(self):
        look = tui.Look(tui.Theme(fake_curses(0, has_colors=False)), tui.ASCII)
        lines = self.frame(look, rows=60, cols=100, model=self.main_model(self.enrolled(9))).lines()
        self.assertIn("  ...and 4 more | c: view all", lines)
        self.assertTrue(all(ord(c) < 128 for l in lines for c in l))

    def test_row_budget_helper_is_the_one_source_for_layout_and_drawing(self):
        for n in (0, 1, 5, 6, 20):
            want = tui.main_plan(n).want
            self.assertEqual(want, 2 + min(n, 5) + (1 if n > 5 else 0))
            for rows in range(1, want + 3):
                plan = tui.main_plan(n, rows)
                self.assertEqual(plan.want, want)
                m = self.main_model(self.enrolled(n))
                scr = FakeScreen(rows + 1, 60)
                tui._draw_main(scr, self.uni(), m, 0, rows, 59)
                drawn = [l for l in scr.lines() if l]
                self.assertEqual(scr.lines()[rows:], [""], (n, rows))  # never past its rows
                if plan.shown is None:
                    self.assertEqual(len(drawn), 1, (n, rows))
                    self.assertTrue(drawn[0].startswith("Main cloud (Engram)"), drawn)
                else:
                    self.assertLessEqual(plan.shown, min(n, 5))
                    self.assertEqual(len(drawn), 2 + plan.shown + (1 if plan.shown < n else 0), (n, rows))
                    self.assertTrue(drawn[-1].endswith("local-only (not in any cloud)"), drawn)
                if rows >= want:
                    self.assertEqual(plan.shown, min(n, 5))
        for h in (24, 30, 40, 60):
            lay = tui._layout(h, 100, self.uni(), tui.Stats(1, 4, 2, 1, 1), 5, tui.main_want(self.main_model()))
            self.assertLessEqual(lay.m_rows, tui.main_want(self.main_model()))

    def panel(self, keys, model, rows=24, cols=80):
        return self.drive(keys, model=model, rows=rows, cols=cols)

    def test_c_opens_a_bordered_read_only_panel_listing_everything(self):
        m = self.main_model(self.enrolled(20, ["odd"]))
        scr = self.panel([ord("c"), ord("q"), ord("q")], m, rows=40, cols=100)
        text = "\n".join(scr.frames[1])
        self.assertTrue(scr.frames[1][1].lstrip().startswith("\u256d\u2500 Main cloud \u2500"), scr.frames[1][1])
        for i in range(20):
            self.assertIn("\u25c7 e%02d" % i, text)
        self.assertRegex(text, r"(?m)^ *\u2502 +\? odd +enrollment unknown")
        self.assertIn("7 local-only (not in any cloud)", text)
        self.assertIn("managed by Engram", text)
        self.assertIn("j/k: scroll", "\n".join(scr.frames[1]))
        self.assertIn("Targets", "\n".join(scr.frames[2]))  # q closed the panel: back on the dashboard

    def test_the_panel_scrolls_with_j_and_k_and_closes_with_esc_or_q(self):
        m = self.main_model(self.enrolled(30))
        for close in (ord("q"), 27):
            scr = self.panel([ord("c"), ord("j"), ord("j"), ord("k"), close, ord("q")], m)
            f = scr.frames
            self.assertIn("e00", "\n".join(f[1]))
            self.assertNotIn("e29", "\n".join(f[1]))
            self.assertIn("managed by Engram", "\n".join(f[1]))
            self.assertNotIn("managed by Engram", "\n".join(f[2]))  # j scrolled one line
            self.assertNotIn("managed by Engram", "\n".join(f[3]))  # j, j: two lines down (the blank one is next)
            self.assertNotIn("managed by Engram", "\n".join(f[4]))  # k: one line down
            self.assertNotEqual(f[3], f[4])
            self.assertIn("Targets", "\n".join(f[5]))  # closed: back on the dashboard
            self.assertNotIn("Main cloud \u2500", "\n".join(f[5]))

    def test_the_panel_uses_the_loaded_data_and_never_calls_engram(self):
        m = self.main_model()
        with mock.patch.object(tui.Model, "call", side_effect=AssertionError("I/O")):
            scr = FakeScreen(24, 80, [ord("c"), ord("q"), ord("q")])
            with mock.patch.object(m, "refresh"), mock.patch.object(tui, "glyphs", return_value=tui.UNICODE), \
                    mock.patch.object(tui.Model, "refresh_main"):
                tui._loop(scr, fake_curses(0, has_colors=False), m)
        self.assertIn("m-one", "\n".join(scr.frames[1]))

    def test_the_panel_shows_the_same_unavailable_line_when_not_loaded_or_failed(self):
        for model, reason in ((self.model(), "not loaded"), (self.main_model(error="boom"), "boom")):
            scr = self.panel([ord("c"), ord("q"), ord("q")], model)
            self.assertIn("main cloud: unavailable (%s)" % reason, "\n".join(scr.frames[1]))

    def test_main_cloud_is_an_actions_item_before_doctor_and_enter_opens_the_panel(self):
        names = [label for label, _ in tui.ACTIONS]
        self.assertEqual(tui.ACTIONS[names.index("Main cloud")], ("Main cloud", "c"))
        self.assertEqual(names.index("Main cloud") + 1, names.index("Doctor"))
        index = names.index("Main cloud")
        scr = self.panel([9] + [ord("j")] * index + [10, ord("q"), ord("q")], self.main_model(), rows=40, cols=100)
        self.assertTrue(scr.frames[index + 2][1].lstrip().startswith("\u256d\u2500 Main cloud"))

    def test_unicode_check_covers_the_lock_glyph(self):
        self.assertIs(tui.glyphs("ascii"), tui.ASCII)
        self.assertIs(tui.glyphs("utf-8"), tui.UNICODE)

    def test_scrolling_actions_menu_says_where_the_cursor_is_and_reaches_quit(self):
        m = self.main_model()
        top = self.frame(self.uni(), rows=40, cols=100, model=m)
        self.assertEqual(len(tui.ACTIONS), 12)
        lines = top.lines()
        self.assertTrue(any(l.startswith("Actions") and "1/12" in l for l in lines))
        self.assertFalse(any(l.startswith("  Quit") for l in lines))

    def test_every_action_is_reachable_with_the_section_and_enter_on_quit_exits(self):
        keys = [9] + [ord("j")] * 11 + [10]  # focus the menu, move to Quit, Enter
        scr = self.drive(keys, model=self.main_model(), rows=40, cols=100)
        last = scr.frames[-1]
        self.assertTrue(any("Actions" in l and "12/12" in l for l in last))
        self.assertTrue(any(l.startswith("  \u25b8 Quit") for l in last))
        self.assertFalse(scr.keys)  # the loop ended on Enter: nothing was left unread

    def test_targets_and_actions_keep_their_rows_at_the_minimum_size_with_the_section(self):
        lines = self.frame(self.uni(), rows=10, cols=84, model=self.main_model()).lines()
        self.assertFalse(any(l.startswith("Actions") for l in lines))
        self.assertTrue(any("alpha" in l for l in lines))

    def test_actions_menu_hides_when_there_is_no_room_and_tab_does_nothing(self):
        scr = FakeScreen(10, 84, [9, ord("j"), ord("q")])  # 9 x 80 inside the margin
        m = self.model()
        with mock.patch.object(m, "refresh"), mock.patch.object(m, "refresh_main"), \
                mock.patch.object(tui, "glyphs", return_value=tui.UNICODE):
            tui._loop(scr, fake_curses(0, has_colors=False), m)
        self.assertFalse(any(l.startswith("Actions") for f in scr.frames for l in f))
        self.assertEqual([[i for i, l in enumerate(f) if l.startswith("  ▸")] for f in scr.frames], [[3], [3], [4]])

    def test_tab_switches_focus_between_targets_and_actions(self):
        keys = [ord("j"), 9, ord("j"), ord("j"), 9, ord("k"), ord("q")]
        scr = self.drive(keys, colours=256)
        self.assertEqual([self.cursors(f) for f in scr.frames],
                         [(3, 8), (4, 8), (4, 8), (4, 9), (4, 10), (4, 10), (3, 10)])
        th = tui.Theme(fake_curses(256))
        focused = lambda i, which: scr.cell_frames[i][(self.cursors(scr.frames[i])[which], 2)][1]
        self.assertEqual((focused(1, 0), focused(1, 1)), (th.attr("selected"), th.attr("muted")))  # Targets focus
        self.assertEqual((focused(3, 0), focused(3, 1)), (th.attr("muted"), th.attr("selected")))  # Actions focus
        self.assertEqual((focused(5, 0), focused(5, 1)), (th.attr("selected"), th.attr("muted")))  # back
        scr = self.drive([curses.KEY_BTAB, ord("j"), ord("q")])  # Shift-Tab switches too
        self.assertEqual([self.cursors(f) for f in scr.frames], [(3, 8), (3, 8), (3, 9)])

    def test_enter_on_an_action_runs_the_same_code_path_as_its_letter_key(self):
        letters = {key: [ord(key), ord("q")] for _, key in tui.ACTIONS}
        for index, (label, key) in enumerate(tui.ACTIONS):
            if key == "q":
                continue
            calls = []
            for keys in (letters[key], [9] + [ord("j")] * index + [10, ord("q")]):
                m = self.model()
                with mock.patch.object(tui, "_act", wraps=tui._act) as act, \
                        mock.patch.object(tui, "_row_action", return_value=(True, "done")), \
                        mock.patch.object(tui, "_add_target", return_value=(True, "done")), \
                        mock.patch.object(tui, "_show"), mock.patch.object(m, "doctor", return_value=(True, [])), \
                        mock.patch.object(m, "log_tail", return_value=(True, [])):
                    self.drive(keys, model=m)
                calls.append([(c.args[3], c.args[4]) for c in act.call_args_list][:1])
            self.assertEqual(calls[0], calls[1], label)
            self.assertEqual(calls[0][0][0], ord(key), label)

    def test_enter_on_quit_quits_and_enter_on_sync_selected_syncs_the_row(self):
        scr = self.drive([9] + [ord("j")] * 11 + [10])  # Quit is the last item: the loop ends without a q
        self.assertEqual(len(scr.frames), 13)
        m = self.model()
        with mock.patch.object(m, "sync", return_value=(True, "synced")) as sync:
            scr = self.drive([ord("j"), ord("j"), 9, 10, ord("q")], model=m)
        sync.assert_called_once_with("alpha", "broken")
        self.assertIn("✓ synced", scr.frames[-1][-len(tui.wrap_help(76)) - 1])  # 80 columns minus the margin

    def test_enter_on_a_project_moves_focus_to_actions_with_that_project_as_context(self):
        m = self.model()
        with mock.patch.object(m, "sync", return_value=(True, "synced")) as sync:
            scr = self.drive([ord("j"), 10, 10, ord("q")], model=m, colours=256)
        before, after = scr.frames[1], scr.frames[2]
        self.assertTrue(next(l for l in before if l.startswith("  Actions")).rstrip().endswith("alpha/ok-one"))
        self.assertEqual(self.cursors(before), (4, 8))
        th = tui.Theme(fake_curses(256))
        self.assertEqual(scr.cell_frames[1][(4, 2)][1], th.attr("selected"))   # Targets focus
        self.assertEqual(scr.cell_frames[2][(4, 2)][1], th.attr("muted"))      # Enter moved it to Actions
        self.assertEqual(scr.cell_frames[2][(8, 2)][1], th.attr("selected"))
        sync.assert_called_once_with("alpha", "ok-one")  # the second Enter ran the first action on that project

    def test_letter_keys_work_whichever_section_has_focus(self):
        for keys in ([ord("s"), ord("q")], [9, ord("s"), ord("q")]):
            m = self.model()
            with mock.patch.object(m, "sync", return_value=(True, "synced")) as sync:
                self.drive(keys, model=m)
            sync.assert_called_once_with("alpha", None)

    def test_the_screen_is_painted_with_the_base_colour_and_panels_with_the_surface_colour(self):
        c = fake_curses(256, change=False)
        look = self.uni(c)
        scr = self.frame(look, rows=40, cols=100)
        bg = {x[1]: x[3] for x in c.calls if x[0] == "pair"}
        base, surface = tui.nearest_256(tui.PALETTE["base"]), tui.nearest_256(tui.PALETTE["surface"])
        seen = {bg[(attr & c.A_COLOR) >> 8] for _, attr in (scr.cells.get((y, x), (" ", 0))
                                                            for y in range(40) for x in range(100))}
        self.assertEqual(seen, {base, surface})
        self.assertEqual(bg[(scr.cells[(39, 99)][1] & c.A_COLOR) >> 8], base)  # even the last cell
        self.assertEqual(bg[(scr.cells[(1, 10)][1] & c.A_COLOR) >> 8], surface)  # inside the banner
        self.assertEqual(bg[(scr.cells[(20, 50)][1] & c.A_COLOR) >> 8], base)

    def test_nothing_is_painted_without_256_colours(self):
        for c in (fake_curses(8), fake_curses(0, has_colors=False)):
            look = self.uni(c)
            self.assertFalse(look.theme.painted)
            scr = self.frame(look, rows=40, cols=100)
            self.assertEqual({x[3] for x in c.calls if x[0] == "pair"} - {-1}, set())
            self.assertEqual(scr.cells.get((36, 50), (" ", 0))[1], 0)
        self.assertTrue(self.uni(fake_curses(256)).theme.painted)


def screen_text(data, rows, cols):
    """Minimal terminal emulation of what curses writes (cursor moves, clears, text): the visible screen lines."""
    grid = [[" "] * cols for _ in range(rows)]
    r = c = 0
    last = " "  # the last printed character, for REP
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
            elif final == "d":  # VPA: newer ncurses moves rows with it
                r = (nums[0] or 1) - 1 if nums else 0
            elif final in "ABCD":
                n = (nums[0] or 1) if nums else 1
                r, c = {"A": (r - n, c), "B": (r + n, c), "C": (r, c + n), "D": (r, c - n)}[final]
                r, c = max(0, min(rows - 1, r)), max(0, c)
            elif final == "X":  # ECH: erase n characters from the cursor
                for x in range(c, min(cols, c + ((nums[0] or 1) if nums else 1))):
                    grid[r][x] = " "
            elif final == "b":  # REP: repeat the last printed character
                for _ in range((nums[0] or 1) if nums else 1):
                    if c < cols:
                        grid[r][c] = last
                    c += 1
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
            grid[r][c] = last = ch
            c += 1
    return ["".join(line).rstrip() for line in grid]


class CursesSmoke(Base):
    """Real curses on a pseudo-terminal: start, show the panel, sync the selected target with `s`, quit with `q`."""

    def test_low_colour_terminals_render_without_painting(self):
        # xterm-color (8 colours) and vt100 (none) cannot hide the cursor: curs_set must not crash the panel.
        self.write_config([self.target("alpha", "tA", ["a"])])
        for term in ("xterm-color", "vt100"):
            with self.subTest(term=term):
                master, slave = pty.openpty()
                fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 40, 100, 0, 0))
                env = dict(os.environ, TERM=term, PYTHONPATH=os.path.join(ROOT, "src"))
                proc = subprocess.Popen([sys.executable, "-m", "engram_bridge.cli", "tui"],
                                        stdin=slave, stdout=slave, stderr=slave, env=env, close_fds=True)
                os.close(slave)
                try:
                    shown = self.read_until(master, b": quit")  # the key itself is coloured apart from its label
                    for label in (b"BRIDGE ONLINE", b"Targets", b"alpha", b": quit"):
                        self.assertIn(label, shown)
                    self.assertNotRegex(shown, rb"\x1b\[(?:[\d;]*;)?(?:48;[25];[\d;]+|4[0-7]|10[0-7])m")
                    os.write(master, b"q")
                    self.read_until(master, b"\0", 2)
                    self.assertEqual(proc.wait(timeout=10), 0)
                finally:
                    if proc.poll() is None:
                        proc.kill()
                        proc.wait()
                    os.close(master)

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
            for label in (b"navigate", b"focus", b"select", b"sync all", b"quit", b"Sync selected", b"Sync all",
                          b"Add current dir project", b"Add typed project", b"Remove", b"Move", b"Add target",
                          b"Doctor", b"Log", b"Refresh", b"Quit"):
                self.assertIn(label, shown)
            os.write(master, b"q")
            self.read_until(master, b"\0", 2)
            self.assertEqual(proc.wait(timeout=10), 0)
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()
            os.close(master)

    def test_256_colour_terminal_gets_a_painted_background(self):
        self.write_config([self.target("alpha", "tA", ["a"])])
        master, slave = pty.openpty()
        fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 24, 80, 0, 0))
        env = dict(os.environ, TERM="xterm-256color", PYTHONPATH=os.path.join(ROOT, "src"))
        proc = subprocess.Popen([sys.executable, "-m", "engram_bridge.cli", "tui"], stdin=slave, stdout=slave,
                                stderr=slave, env=env, close_fds=True)
        os.close(slave)
        try:
            shown = self.read_until(master, b"quit")
            self.assertIn(b"48;5;", shown)  # a background colour reaches the terminal
            os.write(master, b"q")
            self.read_until(master, b"\0", 2)
            self.assertEqual(proc.wait(timeout=10), 0)
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()
            os.close(master)

    def test_real_terminal_keeps_the_outer_margin_in_both_layouts(self):
        self.write_config([self.target("alpha", "tA", ["a"])])
        for rows, cols, first in ((40, 100, "╔"), (24, 80, "⇄")):
            with self.subTest(rows=rows, cols=cols):
                master, slave = pty.openpty()
                fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))
                env = dict(os.environ, TERM="xterm", PYTHONPATH=os.path.join(ROOT, "src"))
                proc = subprocess.Popen([sys.executable, "-m", "engram_bridge.cli", "tui"], stdin=slave,
                                        stdout=slave, stderr=slave, env=env, close_fds=True)
                os.close(slave)
                try:
                    shown = self.read_until(master, b": quit")
                    shown += self.read_until(master, b"\0", 0.5)
                    lines = screen_text(shown, rows, cols)
                    self.assertEqual(lines[0], "")
                    self.assertTrue(lines[1].startswith("  " + first), lines[1])
                    self.assertTrue(all(l == "" or l.startswith("  ") for l in lines), lines)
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
