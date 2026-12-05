"""S13.1: `engram-bridge setup` and `tui` without a config. Prompts and the platform are injected; the Keychain,
secret-tool, launchctl and systemctl are fakes on PATH, so nothing real is touched."""
import io
import json
import os
import sys
from contextlib import redirect_stderr, redirect_stdout
from unittest import mock

from engram_bridge import schedule, setup
from tests.support import Base, status_out
from tests.test_schedule import BRIDGE, TOOL
from tests.test_token_stdin import FAKE_SECRET_TOOL, FAKE_SECURITY

TOKEN = "synthetic-setup-token-AbC123"
SERVER = "https://a.example"
RESOLVED = json.dumps({"project": "notes", "candidate": {"source": "git", "directory": "/work/notes"}})


class Setup(Base):
    plat = "linux"

    def setUp(self):
        super().setUp()
        open(os.path.join(self.src, "engram.db"), "w").close()  # an initialized Engram store
        self.home = os.path.join(self.tmp, "home")
        os.makedirs(os.path.join(self.home, ".engram-personal"))
        self.fake = os.path.join(self.tmp, "fake")
        os.mkdir(self.fake)
        for d, files in ((self.fake, (("security", FAKE_SECURITY), ("secret-tool", FAKE_SECRET_TOOL))),
                         (self.stub, (("launchctl", TOOL), ("systemctl", TOOL), ("engram-bridge", BRIDGE)))):
            for name, body in files:
                path = os.path.join(d, name)
                with open(path, "w") as f:
                    f.write(body)
                os.chmod(path, 0o755)
        env = {"PATH": os.pathsep.join([self.fake, self.stub, os.environ["PATH"]]), "FAKE_DIR": self.fake,
               "USER": "tester", "ENGRAM_DATA_DIR": self.src}
        p = mock.patch.dict(os.environ, env)
        p.start()
        self.addCleanup(p.stop)
        for q in (mock.patch.object(schedule, "platform", lambda: self.plat), mock.patch.object(sys, "argv", ["pytest"])):
            q.start()
            self.addCleanup(q.stop)
        self.tokens_ok[SERVER] = TOKEN
        self.set(".engram-personal cloud status", status_out(SERVER, True))
        self.set(".engram-personal cloud config", "ok\n")
        self.set("src projects alias resolve", RESOLVED)
        self.prompts = []

    def go(self, answers, token=TOKEN, abort_at=None, abort_secret=None):
        """Run the wizard. `answers` feed the line prompts in order ('' = Enter); `abort_at` raises EOF at that
        line prompt, `abort_secret` raises Ctrl-C at the token prompt."""
        answers = iter(answers)

        def ask(prompt):
            self.prompts.append(prompt)
            if abort_at is not None and len(self.prompts) - 1 == abort_at:
                raise EOFError
            return next(answers)

        def secret(prompt):
            if abort_secret:
                raise KeyboardInterrupt
            return token

        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            rc = setup.run(None, ask=ask, secret=secret)
        return rc, out.getvalue(), err.getvalue()

    def test_the_add_current_project_step_shows_the_note(self):
        self.set("src projects list", "Projects (1):\n  other  1 obs  1 session  0 prompts\n")
        self.set(".engram-personal cloud status --project notes", status_out(SERVER, False))
        rc, out, err = self.go(["", "", SERVER, "", "", "", "y", "n"])
        self.assertEqual((rc, err), (0, ""))
        self.assertIn("added notes to target personal\nnotes has no memories in the main store yet; "
                      "engram-bridge will copy it once it has some\n", out)

    HAPPY = ["", "", SERVER, "", "", "", "", "n"]  # defaults, server, default dir/backend, no pull, no project, no schedule

    def config(self):
        with open(self.cfg) as f:
            return json.load(f)

    def helper_calls(self):
        try:
            with open(os.path.join(self.fake, "calls.jsonl")) as f:
                return [json.loads(l) for l in f]
        except FileNotFoundError:
            return []

    def test_defaults_are_shown_and_accepted_with_enter(self):
        rc, out, err = self.go(self.HAPPY)
        self.assertEqual((rc, err), (0, ""))
        self.assertIn("[%s]" % self.src, self.prompts[0])
        self.assertIn("[personal]", self.prompts[1])
        self.assertIn("[~/.engram-personal]", self.prompts[3])
        self.assertIn("[secret-tool]", self.prompts[4])
        cfg = self.config()
        self.assertEqual(cfg["source"]["store"], self.src)
        self.assertEqual([(t["name"], t["store"], t["server"]) for t in cfg["targets"]],
                         [("personal", "~/.engram-personal", SERVER)])
        self.assertEqual(cfg["targets"][0]["token"],
                         {"secret_tool": {"attributes": {"service": "engram-bridge", "target": "personal"}}})
        self.assertIn("[ok] engram.version", out)  # the doctor result is shown
        self.assertIn("engram-bridge tui", out)
        self.assertIn("/engram-route", out)

    def test_an_uninitialized_main_store_is_explained_and_asked_again(self):
        empty = os.path.join(self.tmp, "empty")
        os.mkdir(empty)
        rc, out, _ = self.go([empty] + self.HAPPY)
        self.assertEqual(rc, 0)
        self.assertIn("not an initialized Engram store", out)
        self.assertEqual(self.config()["source"]["store"], self.src)
        self.assertEqual(self.prompts[0].split(" [")[0], self.prompts[1].split(" [")[0])

    def test_abort_while_the_main_store_is_still_wrong_writes_nothing(self):
        empty = os.path.join(self.tmp, "empty")
        os.mkdir(empty)
        rc, _, err = self.go([empty], abort_at=1)
        self.assertEqual(rc, 1)
        self.assertFalse(os.path.exists(self.cfg))
        self.assertIn("Nothing was changed", err)

    def test_an_existing_config_skips_init_and_says_so(self):
        self.write_config([])
        before = self.config()
        rc, out, _ = self.go(self.HAPPY[1:])
        self.assertEqual(rc, 0)
        self.assertIn("config already exists", out)
        self.assertIn("skipping init", out)
        self.assertEqual(self.config()["source"], before["source"])
        self.assertIn("target name", self.prompts[0])

    def test_macos_uses_the_keychain_with_service_per_target(self):
        self.plat = "darwin"
        self.set(".engram-personal cloud status", status_out(SERVER, True))
        rc, _, _ = self.go(self.HAPPY)
        self.assertEqual(rc, 0)
        self.assertIn("[keychain]", self.prompts[4])
        self.assertEqual(self.config()["targets"][0]["token"], {"keychain": {"service": "engram-bridge/personal"}})
        with open(os.path.join(self.fake, "store.json")) as f:
            self.assertEqual(json.load(f), {"engram-bridge/personal|tester": TOKEN})
        self.assertEqual({c["tool"] for c in self.helper_calls()}, {"security"})

    def test_linux_uses_secret_tool_attributes(self):
        self.assertEqual(self.go(self.HAPPY)[0], 0)
        stores = [c for c in self.helper_calls() if c["argv"][0] == "store"]
        self.assertEqual([c["argv"] for c in stores],
                         [["store", "--label=engram-bridge", "service", "engram-bridge", "target", "personal"]])
        self.assertEqual({c["tool"] for c in self.helper_calls()}, {"secret-tool"})

    def test_the_token_never_reaches_argv_output_or_config(self):
        rc, out, err = self.go(self.HAPPY)
        self.assertEqual(rc, 0)
        for c in self.helper_calls():
            self.assertNotIn(TOKEN, json.dumps(c["argv"]))
        self.assertEqual([c["stdin"] for c in self.helper_calls() if c["argv"][0] == "store"], [TOKEN])
        for r in self.log():
            self.assertNotIn(TOKEN, json.dumps(r["argv"]))
        self.assertNotIn(TOKEN, out + err + json.dumps(self.prompts))
        with open(self.cfg) as f:
            self.assertNotIn(TOKEN, f.read())

    def test_stdin_is_restored_after_the_token_is_handed_over(self):
        real = sys.stdin
        self.go(self.HAPPY)
        self.assertIs(sys.stdin, real)

    def test_a_token_with_a_control_character_is_refused_clearly_and_nothing_is_saved(self):
        rc, out, err = self.go(self.HAPPY, token="bad\x07token")
        self.assertEqual(rc, 3)
        self.assertIn("control character", err)
        self.assertNotIn("bad", out + err.replace("bad\x07token", ""))
        self.assertEqual(self.config()["targets"], [])
        self.assertEqual([c for c in self.helper_calls() if c["argv"][0] == "store"], [])
        self.assertIn("Done so far: config created", err)

    def test_an_empty_token_is_refused(self):
        rc, _, err = self.go(self.HAPPY, token="")
        self.assertEqual(rc, 3)
        self.assertIn("empty", err)
        self.assertEqual(self.config()["targets"], [])

    def test_a_token_item_used_by_another_target_is_refused_and_not_overwritten(self):
        other = self.target("other", "tB", token={"secret_tool": {"attributes": {"service": "engram-bridge",
                                                                              "target": "personal"}}})
        self.write_config([other])
        rc, _, err = self.go(self.HAPPY[1:])
        self.assertEqual(rc, 3)
        self.assertIn("already used by target other", err)
        self.assertEqual([t["name"] for t in self.config()["targets"]], ["other"])
        self.assertEqual(self.helper_calls(), [])

    def test_a_tokenless_localhost_target_asks_no_token(self):
        local = "http://localhost:7437"
        self.set(".engram-personal cloud status", status_out(local, True))
        rc, _, _ = self.go(["", "", local, "", "none", "", "", "n"], token=None)
        self.assertEqual(rc, 0)
        self.assertNotIn("token", self.config()["targets"][0])
        self.assertEqual(self.helper_calls(), [])

    def test_a_plain_http_remote_server_is_refused_by_the_config_guard_before_any_token_is_stored(self):
        rc, _, err = self.go(["", "", "http://evil.example", "", "", ""])
        self.assertEqual(rc, 2)
        self.assertTrue(err.startswith("error: "))
        self.assertEqual(self.config()["targets"], [])
        self.assertEqual(self.helper_calls(), [])

    def test_abort_at_each_prompt_leaves_only_the_confirmed_steps(self):
        # (index of the line prompt that aborts, or None for the token prompt) -> what must exist afterwards
        for abort_at, secret_abort in ((0, False), (1, False), (2, False), (3, False), (4, False), (None, True),
                                       (5, False), (6, False), (7, False)):
            with self.subTest(abort_at=abort_at, secret=secret_abort):
                for d in (self.cfgdir, self.fake):
                    for n in os.listdir(d) if os.path.isdir(d) else []:
                        if n in ("config.json", "state.json", "store.json", "calls.jsonl"):
                            os.remove(os.path.join(d, n))
                self.prompts = []
                answers = ["", "", SERVER, "", "", "", "", ""]
                rc, out, err = self.go(answers, abort_at=abort_at, abort_secret=secret_abort)
                self.assertEqual(rc, 1)
                self.assertIn("aborted", err)
                self.assertEqual(os.path.exists(self.cfg), abort_at != 0)
                if abort_at == 0:
                    self.assertIn("Nothing was changed", err)
                    continue
                targets = self.config()["targets"]
                added = abort_at in (5, 6, 7)
                self.assertEqual(len(targets), 1 if added else 0)
                self.assertEqual("target personal added" in err, added)
                self.assertEqual("config created" in err, True)
                self.assertEqual(bool([c for c in self.helper_calls() if c["argv"][0] == "store"]), added)
                self.assertEqual(os.path.exists(os.path.join(self.home, ".config", "systemd")), False)

    def test_ctrl_c_while_a_step_runs_gives_the_same_done_so_far_report(self):
        with mock.patch.object(schedule, "install", side_effect=KeyboardInterrupt):
            rc, _, err = self.go(["", "", SERVER, "", "", "", "n", ""])
        self.assertEqual(rc, 1)
        self.assertIn("aborted", err)
        self.assertIn("Done so far: config created", err)
        self.assertIn("target personal added", err)
        self.assertIn("interrupted while installing the schedule", err)
        self.assertNotIn("Nothing else was changed", err)
        self.assertNotIn("Traceback", err)
        self.assertEqual(self.config()["targets"][0]["name"], "personal")

    def test_ctrl_c_while_adding_the_target_says_it_may_be_partial(self):
        with mock.patch.object(setup.cli, "cmd_target_add", side_effect=KeyboardInterrupt):
            rc, _, err = self.go(self.HAPPY)
        self.assertEqual(rc, 1)
        self.assertIn("Done so far: config created", err)
        self.assertIn("interrupted while adding target personal: the secret item and the target store may already "
                      "exist; check with `engram-bridge doctor`", err)
        self.assertNotIn("Nothing else was changed", err)
        self.assertNotIn("Traceback", err)

    def test_ctrl_c_while_creating_the_config_or_adding_the_project_is_reported_too(self):
        with mock.patch.object(setup.cli, "cmd_init", side_effect=KeyboardInterrupt):
            rc, _, err = self.go(self.HAPPY)
        self.assertEqual(rc, 1)
        self.assertIn("interrupted while creating the config", err)
        self.assertNotIn("Nothing was changed", err)
        os.path.exists(self.cfg) and os.remove(self.cfg)
        with mock.patch.object(setup.cli, "cmd_add", side_effect=KeyboardInterrupt):
            rc, _, err = self.go(["", "", SERVER, "", "", "", "y", "n"])
        self.assertIn("interrupted while adding project notes", err)
        self.assertIn("target personal added", err)

    def test_a_prompt_time_abort_keeps_the_plain_report(self):
        rc, _, err = self.go(self.HAPPY, abort_at=6)
        self.assertEqual(rc, 1)
        self.assertIn("Nothing else was changed", err)
        self.assertNotIn("interrupted while", err)

    def test_ctrl_c_during_the_checks_is_reported_too(self):
        with mock.patch.object(setup.cli, "cmd_doctor", side_effect=KeyboardInterrupt):
            rc, _, err = self.go(self.HAPPY)
        self.assertEqual(rc, 1)
        self.assertIn("aborted", err)
        self.assertIn("target personal added", err)
        self.assertIn("Nothing else was changed", err)  # the checks are read-only

    def test_the_current_project_and_the_schedule_are_offered_and_done_on_yes(self):
        rc, out, _ = self.go(["", "", SERVER, "", "", "", "y", ""])
        self.assertEqual(rc, 0)
        self.assertEqual(self.config()["targets"][0]["projects"], ["notes"])
        self.assertIn(["cloud", "enroll", "notes"], [r["argv"] for r in self.calls(".engram-personal")])
        timer = os.path.join(self.home, ".config", "systemd", "user", "engram-bridge.timer")
        self.assertTrue(os.path.exists(timer))
        with open(os.path.join(self.stub, "tools.log")) as f:
            self.assertIn("systemctl", f.read())
        self.assertIn("project notes routed to personal", out)
        self.assertIn("schedule installed", out)

    def test_a_failing_optional_step_is_reported_and_the_exit_is_non_zero(self):
        self.set("src projects alias resolve", "not json")
        rc, out, err = self.go(["", "", SERVER, "", "", "", "y", "n"])
        self.assertEqual(rc, 1)
        self.assertIn("project not added", err)
        self.assertEqual(self.config()["targets"][0]["projects"], [])
        self.assertIn("target personal added", out)  # the confirmed steps still stand in the summary

    PULL_PROMPT = "Also bring this target's cloud memories into this machine's main store? [y/N]: "

    def test_the_pull_question_is_asked_after_the_target_and_defaults_to_no(self):
        rc, out, err = self.go(self.HAPPY)
        self.assertEqual((rc, err), (0, ""))
        self.assertEqual(self.prompts[5], self.PULL_PROMPT)
        self.assertNotIn("pull", self.config()["targets"][0])
        self.assertNotIn("pull on for target", out)

    def test_yes_to_the_pull_question_turns_pull_on_like_target_pull(self):
        rc, out, err = self.go(["", "", SERVER, "", "", "y", "", "n"])
        self.assertEqual((rc, err), (0, ""))
        self.assertIs(self.config()["targets"][0]["pull"], True)
        self.assertIn("pull on for target personal\n", out)
        self.assertIn("pull on", out.split("6. summary:")[1])

    def test_escape_at_the_pull_question_keeps_the_target_and_does_not_set_pull(self):
        rc, _, err = self.go(self.HAPPY, abort_at=5)
        self.assertEqual(rc, 1)
        self.assertIn("target personal added", err)
        self.assertNotIn("pull", self.config()["targets"][0])


class Entry(Base):
    def test_setup_without_a_tty_is_a_usage_error_and_prompts_nothing(self):
        with mock.patch.object(setup, "run_detailed") as run:
            rc, _, err = self.cli("setup")
        self.assertEqual(rc, 2)
        self.assertIn("setup needs an interactive terminal", err)
        run.assert_not_called()

    def test_setup_with_json_is_a_usage_error_with_the_envelope(self):
        with mock.patch("sys.stdin.isatty", return_value=True, create=True), mock.patch.object(setup, "run_detailed") as run:
            rc, out, _ = self.cli("setup", "--json")
        self.assertEqual(rc, 2)
        doc = json.loads(out)
        self.assertEqual((doc["contract"], doc["ok"]), (1, False))
        self.assertIn("--json", doc["error"])
        run.assert_not_called()

    def test_setup_runs_the_wizard_on_a_terminal(self):
        with mock.patch("engram_bridge.cli._need_tty"), mock.patch.object(setup, "run_detailed",
                                                                         return_value=(0, False)) as run:
            self.assertEqual(self.cli("setup")[0], 0)
        run.assert_called_once_with(None)

    def test_tui_without_a_config_runs_setup_first_then_the_dashboard(self):
        order = []
        with mock.patch("engram_bridge.cli._need_tty"), \
                mock.patch.object(setup, "run_detailed", side_effect=lambda c: order.append("setup") or (0, False)), \
                mock.patch("engram_bridge.tui.run", side_effect=lambda c: order.append("tui") or 0):
            self.assertEqual(self.cli("tui")[0], 0)
        self.assertEqual(order, ["setup", "tui"])

    def test_tui_with_a_config_does_not_run_setup(self):
        self.write_config()
        with mock.patch("engram_bridge.cli._need_tty"), mock.patch.object(setup, "run_detailed") as run, \
                mock.patch("engram_bridge.tui.run", return_value=0) as tui:
            self.assertEqual(self.cli("tui")[0], 0)
        run.assert_not_called()
        tui.assert_called_once()

    def test_tui_opens_the_dashboard_when_only_an_optional_step_failed(self):
        with mock.patch("engram_bridge.cli._need_tty"), \
                mock.patch.object(setup, "run_detailed", return_value=(1, True)), \
                mock.patch("engram_bridge.tui.run", return_value=0) as tui:
            self.assertEqual(self.cli("tui")[0], 0)
        tui.assert_called_once()

    def test_setup_alone_still_exits_1_when_an_optional_step_failed(self):
        with mock.patch("engram_bridge.cli._need_tty"), \
                mock.patch.object(setup, "run_detailed", return_value=(1, True)):
            self.assertEqual(self.cli("setup")[0], 1)

    def test_tui_stops_when_setup_aborts_or_fails(self):
        with mock.patch("engram_bridge.cli._need_tty"), mock.patch.object(setup, "run_detailed", return_value=(1, False)), \
                mock.patch("engram_bridge.tui.run") as tui:
            self.assertEqual(self.cli("tui")[0], 1)
        tui.assert_not_called()

    def test_help_lists_setup(self):
        self.assertIn("setup", self.cli("--help")[1])

