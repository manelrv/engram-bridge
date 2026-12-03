import json
import os
import stat
import sys
import unittest
from unittest import mock

from tests.support import Base, status_out

TOKEN = "synthetic-secret-token-123456"


class Run(Base):
    def setUp(self):
        super().setUp()
        self.write_config()

    def argvs(self, kind):
        return [r["argv"][:3] for r in self.calls(kind)]

    def test_happy_path_sequence_and_json_shape(self):
        rc, doc, _ = self.cli_json("run")
        self.assertEqual(rc, 0)
        self.assertEqual(doc["contract"], 1)
        self.assertIs(doc["ok"], True)
        self.assertEqual([(r["target"], r["project"]) for r in doc["results"]], [("alpha", "a"), ("beta", "b")])
        r = doc["results"][0]
        self.assertEqual(set(r), {"target", "project", "ok", "imported", "updated", "skipped",
                                  "remirrored", "pending_remirror", "error"})
        self.assertEqual((r["imported"], r["updated"], r["skipped"]), (3, 0, 1))
        self.assertEqual([a[0] for a in self.argvs("src")], ["cloud", "export", "cloud", "export"])
        self.assertEqual([a[0] for a in self.argvs("tA")], ["cloud", "cloud", "import", "cloud", "sync"])
        self.assertEqual(self.calls("tA")[4]["argv"], ["sync", "--cloud", "--project", "a"])
        self.assertEqual(self.calls("src")[1]["argv"][2:], ["--project", "a"])
        self.assertEqual(self.calls("src")[0]["argv"], ["cloud", "status", "--project", "a"])
        self.assertNotIn(["cloud", "upgrade", "remirror"], self.argvs("tA"))

    def test_remirror_when_updated(self):
        self.set("tA import", "0 imported, 2 updated, 0 skipped\n")
        rc, doc, _ = self.cli_json("run")
        self.assertEqual(rc, 0)
        self.assertIs(doc["results"][0]["remirrored"], True)
        self.assertIs(doc["results"][0]["pending_remirror"], False)
        last = self.calls("tA")[-1]["argv"]
        self.assertEqual(last, ["cloud", "upgrade", "remirror", "--project", "a"])

    def test_pending_remirror_retried_until_success(self):
        self.set("tA import", "0 imported, 1 updated, 0 skipped\n")
        self.set("tA cloud upgrade remirror", "connection interrupted", rc=1)
        rc, doc, _ = self.cli_json("run", "--target", "alpha")
        self.assertEqual(rc, 1)
        self.assertIs(doc["results"][0]["pending_remirror"], True)
        self.assertIs(self.state()["targets"]["alpha"]["a"]["pending_remirror"], True)
        self.set("tA import", "0 imported, 0 updated, 1 skipped\n")
        self.set("tA cloud upgrade remirror", "", rc=0)
        rc, doc, _ = self.cli_json("run", "--target", "alpha")
        self.assertEqual(rc, 0)
        self.assertIs(doc["results"][0]["remirrored"], True)
        self.assertIs(self.state()["targets"]["alpha"]["a"]["pending_remirror"], False)
        n = [r for r in self.calls("tA") if r["argv"][:3] == ["cloud", "upgrade", "remirror"]]
        self.assertEqual(len(n), 2)

    def test_pending_survives_a_sync_failure(self):
        self.set("tA import", "0 imported, 1 updated, 0 skipped\n")
        self.set("tA sync", "down", rc=1)
        self.assertEqual(self.cli("run", "--target", "alpha")[0], 1)
        self.assertIs(self.state()["targets"]["alpha"]["a"]["pending_remirror"], True)
        self.set("tA import", "0 imported, 0 updated, 1 skipped\n")
        self.set("tA sync", "", rc=0)
        self.assertEqual(self.cli("run", "--target", "alpha")[0], 0)
        self.assertIn(["cloud", "upgrade", "remirror", "--project", "a"], [r["argv"] for r in self.calls("tA")])

    def test_project_failures_are_isolated(self):
        self.write_config([self.target("alpha", "tA", ["a", "c"]), self.target("beta", "tB", ["b"])])
        self.set("tA sync --cloud --project a", "boom", rc=1)
        rc, doc, _ = self.cli_json("run")
        self.assertEqual(rc, 1)
        self.assertIs(doc["ok"], False)
        self.assertEqual([r["ok"] for r in doc["results"]], [False, True, True])
        self.assertIn("engram sync exited 1: boom", doc["results"][0]["error"])

    def test_unparseable_import_fails_before_sync(self):
        self.set("tA import", "done\n")
        rc, doc, _ = self.cli_json("run", "--target", "alpha")
        self.assertEqual(rc, 1)
        self.assertIn("cannot parse import output", doc["results"][0]["error"])
        self.assertNotIn("sync", [a[0] for a in self.argvs("tA")])

    def test_undecodable_import_output_fails_before_sync(self):
        self.set_raw("tA import", b"3 imported, 0 updated, 1 skipped \xff\n")
        rc, doc, _ = self.cli_json("run", "--target", "alpha")
        self.assertEqual(rc, 1)
        self.assertFalse(doc["results"][0]["ok"])
        self.assertIn("failed to run", doc["results"][0]["error"])
        self.assertNotIn("sync", [a[0] for a in self.argvs("tA")])
        self.assertFalse(self.state()["targets"]["alpha"]["a"]["ok"])

    def test_target_tokens_never_cross(self):
        self.cli("run")
        self.assertTrue(self.calls("tA") and self.calls("tB"))
        writes = lambda kind: [r for r in self.calls(kind) if r["argv"][:2] != ["cloud", "status"]]
        self.assertEqual({r["token"] for r in writes("tA")}, {"env-token-A"})
        self.assertEqual({r["token"] for r in writes("tB")}, {"env-token-B"})
        self.assertEqual({r["token"] for r in self.calls("src")}, {None})
        for r in self.log():
            for k in ("ENGRAM_BRIDGE_TOKEN_A", "ENGRAM_BRIDGE_TOKEN_B", "ENGRAM_URL", "ENGRAM_CLOUD_SERVER",
                      "ENGRAM_CLOUD_SYNC", "ENGRAM_PORT", "ENGRAM_BRIDGE_ENGRAM_BIN"):
                self.assertNotIn(k, r["env_keys"])
            self.assertEqual(r["no_update"], "1")
            self.assertEqual(r["data_dir"], {"src": self.src, "tA": self.stores["tA"], "tB": self.stores["tB"],
                                              "none": None}[r["kind"]])

    def test_hostile_inherited_token_never_reaches_tokenless_target(self):
        self.write_config([self.target("alpha", "tA", ["a"], token=None)])
        self.cli("run")
        self.assertEqual({r["token"] for r in self.log()}, {None})

    def test_aliased_stores_refused_before_any_call(self):
        link = os.path.join(self.tmp, "link")
        os.symlink(self.src, link)
        t = self.target("alpha", "tA", ["a"])
        t["store"] = link
        self.write_config([t])
        rc, _, err = self.cli("run")
        self.assertEqual(rc, 3)
        self.assertEqual(self.log(), [])

    def test_server_line_must_be_exact_and_single(self):
        for value in (self.SERVERS["tA"] + " \t", self.SERVERS["tA"] + "\nServer: https://b.example",
                      "https://other.example"):
            with self.subTest(value=value):
                self.set("tA cloud status", status_out(value))
                rc, doc, _ = self.cli_json("run", "--target", "alpha")
                self.assertEqual(rc, 3)
                self.assertIs(doc["results"][0]["ok"], False)
                self.assert_no_pushes()

    def test_missing_server_line_refused(self):
        self.set("tA cloud status", "Cloud status: configured\n")
        self.assertEqual(self.cli("run", "--target", "alpha")[0], 3)
        self.assert_no_pushes()

    def test_refused_target_does_not_block_other_target(self):
        self.set("tA cloud status", status_out("https://other.example"))
        rc, doc, _ = self.cli_json("run")
        self.assertEqual(rc, 3)
        self.assertEqual([r["ok"] for r in doc["results"]], [False, True])
        self.assertEqual(self.argvs("tA"), [["cloud", "status"]])

    def test_source_cloud_enrolled_project_refused(self):
        self.set("src cloud status --project a", status_out("x", True))
        rc, doc, _ = self.cli_json("run", "--target", "alpha")
        self.assertEqual(rc, 3)
        self.assertIn("source", doc["results"][0]["error"])
        self.assert_no_pushes()
        self.assertNotIn("export", [r["argv"][0] for r in self.log()])

    def test_unknown_source_enrollment_fails_closed(self):
        self.set("src cloud status --project a", "Cloud status: configured\nServer: x\n")
        self.assertEqual(self.cli("run", "--target", "alpha")[0], 3)
        self.assert_no_pushes()
        self.set("src cloud status --project a", "boom", rc=1)
        self.assertEqual(self.cli("run", "--target", "alpha")[0], 3)
        self.assert_no_pushes()

    def test_enrolled_project_does_not_stop_other_projects(self):
        self.write_config([self.target("alpha", "tA", ["a", "c"])])
        self.set("src cloud status --project a", status_out("x", True))
        rc, doc, _ = self.cli_json("run")
        self.assertEqual(rc, 3)
        self.assertEqual([r["ok"] for r in doc["results"]], [False, True])

    def test_missing_token_refuses_only_that_target(self):
        del os.environ["ENGRAM_BRIDGE_TOKEN_A"]
        rc, doc, _ = self.cli_json("run")
        self.assertEqual(rc, 3)
        self.assertEqual([r["ok"] for r in doc["results"]], [False, True])
        self.assertIn("env:ENGRAM_BRIDGE_TOKEN_A", doc["results"][0]["error"])
        self.assertEqual(self.calls("tA"), [])

    def test_tokens_redacted_everywhere(self):
        os.environ["ENGRAM_BRIDGE_TOKEN_A"] = TOKEN
        for command, limit, code in (("sync", 300, 1), ("import", 200, 0)):
            with self.subTest(command=command):
                self.set("tA " + command, "Authorization: Bearer " + TOKEN + " " + "x" * (limit - 13), rc=code)
                rc, out, err = self.cli("run", "--target", "alpha")
                self.assertEqual(rc, 1)
                jrc, jout, _ = self.cli("run", "--target", "alpha", "--json")
                src, sout, serr = self.cli("status")
                jsrc, jstat, _ = self.cli("status", "--json")
                with open(os.path.join(self.cfgdir, "state.json")) as f:
                    state = f.read()
                for text in (out, err, jout, state, sout, serr, jstat):
                    self.assertNotIn(TOKEN[-12:], text)
                    self.assertNotIn(TOKEN, text)

    def test_hand_edited_project_name_rejected_at_load(self):
        t = self.target("alpha", "tA", ["../probe-export"])
        self.write_config([t])
        rc, _, err = self.cli("run")
        self.assertEqual(rc, 2)
        self.assertEqual(self.log(), [])
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "probe-export.json")))

    def test_dry_run_runs_nothing_and_writes_no_state(self):
        rc, doc, _ = self.cli_json("run", "--dry-run")
        self.assertEqual(rc, 0)
        self.assertIs(doc["dry_run"], True)
        self.assertEqual(len(doc["results"]), 2)
        self.assertEqual(self.log(), [])
        self.assertFalse(os.path.exists(os.path.join(self.cfgdir, "state.json")))

    def test_filters_and_usage_errors(self):
        rc, doc, _ = self.cli_json("run", "--project", "b")
        self.assertEqual([(r["target"], r["project"]) for r in doc["results"]], [("beta", "b")])
        self.assertEqual(self.calls("tA"), [])
        self.assertEqual(self.cli("run", "--target", "nope")[0], 2)
        self.assertEqual(self.cli("run", "--project", "nope")[0], 2)

    def test_empty_selector_rejects_without_invoking_engram(self):
        for flag, value in (("--target", "alpha"), ("--project", "a")):
            for selector in ((flag, ""), (flag + "=", flag, value)):
                for opts in ((), ("--dry-run",)):
                    with self.subTest(selector=selector, opts=opts):
                        message = flag + " must not be empty"
                        self.assertEqual(self.cli("run", *selector, *opts), (2, "", "error: " + message + "\n"))
                        self.assertEqual(self.cli_json("run", *selector, *opts),
                                         (2, {"contract": 1, "ok": False, "error": message}, ""))
                        self.assertEqual(self.log(), [])
                        self.assertFalse(os.path.exists(os.path.join(self.cfgdir, "state.json")))

    def test_empty_selector_rejects_before_config_validation(self):
        self.write_config([dict(self.target("alpha", "tA", ["a"]), store=self.src)])
        self.assertEqual(self.cli_json("run", "--project="),
                         (2, {"contract": 1, "ok": False, "error": "--project must not be empty"}, ""))
        self.assertEqual(self.log(), [])
        self.assertFalse(os.path.exists(os.path.join(self.cfgdir, "state.json")))

    def test_case_alias_stores_refused_before_invoking_engram(self):
        alias = os.path.join(self.tmp, "SRC")
        if not os.path.exists(alias):
            self.skipTest("fixture filesystem is case-sensitive")
        self.assertTrue(os.path.samefile(self.src, alias))
        for base, label in ((self.src, "source"), (self.stores["tA"], "target alpha")):
            t = self.target("beta", "tB", ["b"])
            t["store"] = os.path.join(self.tmp, os.path.basename(base).upper())
            self.assertTrue(os.path.samefile(base, t["store"]))
            self.write_config([self.target("alpha", "tA", ["a"]), t])
            with self.subTest(label=label):
                rc, doc, err = self.cli_json("run")
                self.assertEqual((rc, err), (3, ""))
                self.assertEqual(doc, {"contract": 1, "ok": False, "error":
                                       "%s and target beta resolve to the same store (%s); refusing"
                                       % (label, os.path.realpath(t["store"]))})
                self.assertEqual(self.log(), [])
                self.assertFalse(os.path.exists(os.path.join(self.cfgdir, "state.json")))

    def test_inherited_engram_controls_never_reach_engram(self):
        inherited = {"ENGRAM_CLOUD_AUTOSYNC": "1", "ENGRAM_PROJECT": "hostile",
                     "ENGRAM_SOCKET": "/tmp/hostile.sock", "ENGRAM_BIN": "/tmp/hostile-wrapper"}
        with mock.patch.dict(os.environ, inherited):
            rc, _, _ = self.cli_json("run")
        self.assertEqual(rc, 0)
        own = {"ENGRAM_DATA_DIR", "ENGRAM_NO_UPDATE_CHECK", "ENGRAM_CLOUD_TOKEN"}
        for r in self.log():
            with self.subTest(argv=r["argv"], kind=r["kind"]):
                self.assertEqual([k for k in r["env_keys"] if k.startswith("ENGRAM_") and k not in own], [])
                self.assertEqual(r["token"] is not None,
                                 r["kind"] in ("tA", "tB") and r["argv"][:2] != ["cloud", "status"])

    def test_secret_helper_gets_no_other_token_or_engram_controls(self):
        helper = os.path.join(self.tmp, "bin")
        os.mkdir(helper)
        envlog = os.path.join(self.tmp, "helper-env.json")
        script = os.path.join(helper, "security")
        with open(script, "w") as f:
            f.write("#!%s\nimport json, os\njson.dump(sorted(os.environ), open(%r, 'w'))\nprint('keychain-token-A')\n"
                    % (sys.executable, envlog))
        os.chmod(script, 0o755)
        self.write_config([self.target("alpha", "tA", ["a"], token={"keychain": {"service": "svc"}}),
                           self.target("beta", "tB", ["b"], token={"env": "PLAIN_TOKEN_B"})])
        extra = {"PATH": helper + os.pathsep + os.environ["PATH"], "PLAIN_TOKEN_B": "plain-token-B",
                 "ENGRAM_PROJECT": "hostile"}
        with mock.patch.dict(os.environ, extra):
            rc, _, _ = self.cli_json("run", "--target", "alpha")
        self.assertEqual(rc, 0)
        with open(envlog) as f:
            keys = json.load(f)
        self.assertNotIn("PLAIN_TOKEN_B", keys)
        self.assertEqual([k for k in keys if k.startswith("ENGRAM_")], [])
        self.assertEqual({r["token"] for r in self.calls("tA") if r["argv"][:2] != ["cloud", "status"]},
                         {"keychain-token-A"})

    def steps(self, kind):
        return [r["argv"][1] if r["argv"][0] == "cloud" else r["argv"][0] for r in self.calls(kind)]

    def test_target_status_checks_never_carry_the_token(self):
        self.assertEqual(self.cli_json("run")[0], 0)
        for kind in ("tA", "tB"):
            for r in self.calls(kind):
                with self.subTest(kind=kind, argv=r["argv"]):
                    self.assertEqual(r["token"] is None, r["argv"][:2] == ["cloud", "status"])

    def test_server_is_rechecked_before_every_target_write(self):
        self.set("tA import", "0 imported, 1 updated, 0 skipped\n")
        rc, doc, _ = self.cli_json("run", "--target", "alpha")
        self.assertEqual((rc, doc["results"][0]["remirrored"]), (0, True))
        self.assertEqual(self.steps("tA"), ["status", "status", "import", "status", "sync", "status", "upgrade"])

    def test_store_reconfigured_mid_run_stops_before_the_next_write(self):
        ok = status_out(self.SERVERS["tA"], True)
        self.set_seq("tA cloud status", [ok, ok, status_out("https://other.example", True)])
        rc, doc, _ = self.cli_json("run", "--target", "alpha")
        self.assertEqual(rc, 3)
        r = doc["results"][0]
        self.assertEqual((r["ok"], r["imported"]), (False, 3))
        self.assertIn("https://other.example", r["error"])
        self.assertEqual(self.steps("tA"), ["status", "status", "import", "status"])

    def test_misconfigured_target_is_refused_before_any_source_work(self):
        os.makedirs(self.cfgdir, exist_ok=True)
        with open(os.path.join(self.cfgdir, "state.json"), "w") as f:
            json.dump({"targets": {"alpha": {"a": {"pending_remirror": True}}}}, f)
        self.set("tA cloud status", status_out("https://other.example", True))
        rc, doc, _ = self.cli_json("run", "--target", "alpha")
        self.assertEqual(rc, 3)
        r = doc["results"][0]
        self.assertEqual((r["ok"], r["pending_remirror"]), (False, True))
        self.assertIn("refusing", r["error"])
        self.assertEqual(self.steps("tA"), ["status"])
        self.assertEqual(self.calls("src"), [])

    def test_status_output_never_shows_the_token(self):
        os.environ["ENGRAM_BRIDGE_TOKEN_A"] = TOKEN
        echoed = "Cloud status: configured\nServer: https://u:%s@a.example\n" % TOKEN
        for rc_status in (17, 0):  # a failed status, and a successful one reporting another server
            self.set("tA cloud status", echoed, rc=rc_status)
            for args in (("run", "--target", "alpha"), ("add", "c", "--target", "alpha"), ("doctor",)):
                with self.subTest(rc=rc_status, args=args), \
                        mock.patch("engram_bridge.doctor.schedule.check", return_value=("warn", "not installed")):
                    rc, out, err = self.cli(*args, "--json")
                    self.assertNotEqual(rc, 0)
                    self.assertNotIn(TOKEN, out + err)
            with open(os.path.join(self.cfgdir, "state.json")) as f:
                self.assertNotIn(TOKEN, f.read())

    def test_server_check_compares_raw_values_and_redacts_only_messages(self):
        token = "tok-staging-123"
        os.environ["ENGRAM_BRIDGE_TOKEN_A"] = token
        for configured, reported, expected in (("https://a.example/" + token, "https://a.example/" + token, 0),
                                               ("https://a.example/[REDACTED]", "https://a.example/" + token, 3)):
            self.write_config([self.target("alpha", "tA", ["a"], server=configured)])
            self.set("tA cloud status", status_out(reported, True))
            for args in (("run", "--target", "alpha"), ("add", "c", "--target", "alpha")):
                with self.subTest(configured=configured, args=args):
                    before = len(self.log())
                    rc, out, err = self.cli(*args, "--json")
                    self.assertEqual(rc, expected)
                    self.assertNotIn(token, out + err)
                    writes = [r for r in self.log()[before:] if r["kind"] == "tA" and r["argv"][:2] != ["cloud", "status"]]
                    self.assertEqual(bool(writes), expected == 0)

    def test_mismatch_message_redacts_before_quoting(self):
        token = "tok\\back-123"  # a backslash is doubled by %r and by JSON
        os.environ["ENGRAM_BRIDGE_TOKEN_A"] = token
        self.set("tA cloud status", status_out("https://a.example/" + token, True))
        rc, out, err = self.cli("run", "--target", "alpha")
        jrc, jout, _ = self.cli("run", "--target", "alpha", "--json")
        self.assertEqual((rc, jrc), (3, 3))
        for text in (out + err, jout):
            self.assertNotIn("back-123", text)
        self.assertIn("[REDACTED]", err)

    def test_add_checks_the_server_immediately_before_enrolling(self):
        rc, _, _ = self.cli_json("add", "c", "--target", "alpha")
        self.assertEqual(rc, 0)
        self.assertEqual([(r["kind"], r["argv"][1]) for r in self.log() if r["kind"] != "none"],
                         [("src", "status"), ("tA", "status"), ("tA", "enroll"),
                          ("src", "list")])  # the last one is the S14 note: read-only listing after the add

    def test_server_line_without_space_is_refused(self):
        self.set("tA cloud status", status_out(self.SERVERS["tA"], True) + "Server:https://wrong.example\n")
        self.assertEqual(self.cli_json("run", "--target", "alpha")[0], 3)
        self.assert_no_pushes()

    def test_source_enrollment_must_name_the_requested_project_once(self):
        for out in ("Cloud status: configured\nProject enrollment: not enrolled (other)\n",
                    "Project enrollment: not enrolled ({project})\nProject enrollment: not enrolled ({project})\n"):
            with self.subTest(out=out):
                self.set("src cloud status --project", out)
                self.assertEqual(self.cli_json("run", "--target", "alpha")[0], 3)
                self.assertNotIn("export", [r["argv"][0] for r in self.log()])
                self.assert_no_pushes()

    def test_unsupported_engram_version_refuses_before_any_write(self):
        self.set("none version", "engram 3.6.9\n")
        for args in (("run",), ("add", "c", "--target", "alpha")):
            with self.subTest(args=args):
                rc, doc, _ = self.cli_json(*args)
                self.assertEqual(rc, 3)
                self.assertIn("3.6.9", doc["error"])
                self.assert_no_pushes()

    def test_version_output_must_be_exactly_one_supported_version(self):
        for out in ("engram 3.7.2broken\n", "engram 3.7.2\nengram 4.0.0\n", "warning\nengram 3.7.2\n"):
            with self.subTest(out=out):
                self.set("none version", out)
                rc, _, err = self.cli_json("run")
                self.assertEqual((rc, err), (3, ""))
                self.assert_no_pushes()

    def test_target_add_refuses_an_unsupported_engram_even_without_configuring(self):
        self.set("none version", "engram 4.0.0\n")
        with open(self.cfg, "rb") as f:
            before = f.read()
        rc, doc, _ = self.cli_json("target", "add", "gamma", "--store", os.path.join(self.tmp, "g"),
                                   "--server", "https://g.example", "--no-configure-store")
        self.assertEqual(rc, 3)
        self.assertIn("4.0.0", doc["error"])
        with open(self.cfg, "rb") as f:
            self.assertEqual(f.read(), before)

    def test_bad_utf8_in_status_recheck_after_import_refuses_before_sync(self):
        key = "tA cloud status"
        good = "Server: https://a.example\n"
        self.set_raw(key, good.encode() + b"Server source: cloud.json\xff\n")
        self.canned[key] = [{"out": good}, {"out": good}, self.canned[key]]
        self.set("tA import", "1 imported, 1 updated, 0 skipped\n")
        rc, doc, err = self.cli_json("run", "--target", "alpha")
        self.assertEqual((rc, doc["ok"], err), (3, False, ""))
        ops = [call["argv"][0] for call in self.calls("tA")]
        self.assertIn("import", ops)
        self.assertNotIn("sync", ops)
        self.assertFalse(self.state()["targets"]["alpha"]["a"]["ok"])

    def test_real_engram_import_output_is_parsed(self):
        # Engram 3.7.2 prints the summary on an indented 'Observations:' line (seen in the two-cloud lab).
        self.set("tA import", "Imported from /x/a.json\n  Sessions:     1\n"
                               "  Observations: 3 imported, 0 updated, 0 skipped stale\n  Prompts:      0\n")
        rc, doc, _ = self.cli_json("run", "--target", "alpha")
        self.assertEqual(rc, 0)
        self.assertEqual((doc["results"][0]["imported"], doc["results"][0]["updated"]), (3, 0))

    def test_stderr_lines_are_not_glued_to_unterminated_stdout(self):
        out = "Cloud status: configured\nServer: %s\nServer source: cloud.json" % self.SERVERS["tA"]
        self.set("tA cloud status", out, err="Server:https://wrong.example\n")
        self.assertEqual(self.cli_json("run", "--target", "alpha")[0], 3)
        self.assert_no_pushes()

    def test_output_that_is_not_utf8_fails_closed_without_a_traceback(self):
        for key, data in (("none version", b"engram 3.7.2\xff\n"),
                          ("tA cloud status", b"Server: https://a.example\xff\n"),
                          ("tA cloud status", b"Server: https://a.example\nServer source: cloud.json\xff\n")):
            with self.subTest(key=key):
                self.set_raw(key, data)
                rc, doc, err = self.cli_json("run", "--target", "alpha")
                self.assertEqual((rc, doc["ok"], err), (3, False, ""))
                self.assert_no_pushes()
                self.set(key, "engram 3.7.2\n" if key == "none version" else status_out(self.SERVERS["tA"], True))

    def test_doctor_health_and_token_messages_never_show_the_token(self):
        token = "tok-health-123"
        server = "https://a.example/" + token
        os.environ["ENGRAM_BRIDGE_TOKEN_A"] = token
        self.write_config([self.target("alpha", "tA", ["a"], server=server)])
        self.set("tA cloud status", status_out(server, True))
        for kind in ("health", "pull"):
            self.http_override[(server, kind)] = (503, "unavailable at " + server)
        with mock.patch("engram_bridge.doctor.schedule.check", return_value=("warn", "not installed")):
            rc, out, err = self.cli("doctor", "--json")
        self.assertEqual(rc, 1)
        self.assertNotIn(token, out + err)

    def test_doctor_with_invalid_config_still_hides_token_variables(self):
        self.write_config([dict(self.target("alpha", "tA", ["a"]), store=self.src),
                           self.target("beta", "tB", ["b"], token={"env": "PLAIN_TOKEN_B"})])
        with mock.patch.dict(os.environ, {"PLAIN_TOKEN_B": "plain-token-B"}):
            rc, doc, _ = self.cli_json("doctor")
        self.assertEqual(rc, 2)
        self.assertEqual([c["id"] for c in doc["checks"] if c["status"] == "fail"], ["config.valid"])
        calls = self.log()
        self.assertEqual([r["argv"] for r in calls], [["version"]])
        for r in calls:
            self.assertNotIn("PLAIN_TOKEN_B", r["env_keys"])
            self.assertEqual([k for k in r["env_keys"] if k.startswith("ENGRAM_")], ["ENGRAM_NO_UPDATE_CHECK"])

    def test_state_file_perms_and_other_entries_preserved(self):
        self.cli("run")
        p = os.path.join(self.cfgdir, "state.json")
        self.assertEqual(stat.S_IMODE(os.stat(p).st_mode), 0o600)
        self.cli("run", "--project", "a")
        self.assertIn("b", self.state()["targets"]["beta"])

    def test_export_tmpdir_is_private_and_removed(self):
        self.cli("run", "--target", "alpha")
        with open(os.path.join(self.stub, "tmpdirs")) as f:
            path, mode = f.read().split()
        self.assertEqual(mode, "0o700")
        self.assertFalse(os.path.exists(path))

    def test_nothing_to_run_is_ok(self):
        self.write_config([])
        rc, doc, _ = self.cli_json("run")
        self.assertEqual((rc, doc["ok"], doc["results"]), (0, True, []))


if __name__ == "__main__":
    unittest.main()
