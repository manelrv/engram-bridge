"""S15.1-S15.4: opt-in pull-back. A pull target also exports each routed project from the TARGET store and imports it
into the MAIN store (`engram import` only). Non-pull targets are unchanged."""
import json
import os
import re

from engram_bridge import config as cfgmod
from engram_bridge.errors import ConfigError
from tests.support import Base, status_out

UNKNOWN = "engram: unknown project: {project}\n"
MAIN_IMPORT = "2 imported, 1 updated, 3 skipped\n"
HOSTILE = ("ENGRAM_CLOUD_SERVER", "ENGRAM_CLOUD_TOKEN", "ENGRAM_URL", "ENGRAM_CLOUD_SYNC", "ENGRAM_PORT",
           "ENGRAM_BRIDGE_TOKEN_A", "ENGRAM_BRIDGE_TOKEN_B")


class PullBase(Base):
    def setUp(self):
        super().setUp()
        self.set("src import", MAIN_IMPORT)

    def pull_config(self, a_pull=True, b_pull=False, a_projects=("a",), b_projects=("b",)):
        ta, tb = self.target("alpha", "tA", a_projects), self.target("beta", "tB", b_projects)
        if a_pull:
            ta["pull"] = True
        if b_pull:
            tb["pull"] = True
        self.write_config([ta, tb])

    def seq(self):
        return [(r["kind"], r["argv"][0] if r["argv"][0] != "cloud" else " ".join(r["argv"][:2]))
                for r in self.log() if r["kind"] != "none"]  # `none` is the one-time version check

    def norm(self, kind):
        """A target's calls without the per-run temp paths."""
        return [(r["argv"][:1] + ["<file>" if a.endswith(".json") else a for a in r["argv"][1:]], r["token"],
                 r["data_dir"], r["env_keys"]) for r in self.calls(kind)]

    def cfg_bytes(self):
        with open(self.cfg, "rb") as f:
            return f.read()


class PullConfig(PullBase):
    def test_default_false_and_true_loads(self):
        self.write_config()
        self.assertEqual([t.pull for t in cfgmod.load(self.cfg).targets], [False, False])
        self.pull_config()
        self.assertEqual([t.pull for t in cfgmod.load(self.cfg).targets], [True, False])
        self.write_config([dict(self.target("alpha", "tA", ["a"]), pull=False)])
        self.assertIs(cfgmod.load(self.cfg).targets[0].pull, False)

    def test_non_boolean_pull_is_a_config_error(self):
        for bad in ("yes", "true", 1, 0, None, [], {}):
            with self.subTest(bad):
                self.write_config([dict(self.target("alpha", "tA", ["a"]), pull=bad)])
                with self.assertRaises(ConfigError) as cm:
                    cfgmod.load(self.cfg)
                self.assertEqual(str(cm.exception), "target alpha: pull must be true or false")
                rc, out, err = self.cli("list")
                self.assertEqual((rc, out, err), (2, "", "error: target alpha: pull must be true or false\n"))


class TargetPull(PullBase):
    def test_on_writes_config_and_prints(self):
        self.write_config()
        rc, out, err = self.cli("target", "pull", "alpha", "on")
        self.assertEqual((rc, out, err), (0, "pull on for target alpha\n", ""))
        cfg = cfgmod.load(self.cfg)
        self.assertEqual([t.pull for t in cfg.targets], [True, False])
        self.assertEqual(self.log(), [])  # no Engram call, no token
        self.assertEqual(oct(os.stat(self.cfg).st_mode & 0o777), "0o600")

    def test_off_writes_config_and_prints(self):
        self.pull_config()
        rc, out, err = self.cli("target", "pull", "alpha", "off")
        self.assertEqual((rc, out, err), (0, "pull off for target alpha\n", ""))
        self.assertEqual([t.pull for t in cfgmod.load(self.cfg).targets], [False, False])
        self.assertEqual(self.log(), [])

    def test_json(self):
        self.write_config()
        rc, out, err = self.cli("target", "pull", "alpha", "on", "--json")
        self.assertEqual((rc, json.loads(out), err), (0, {"ok": True, "contract": 1}, ""))

    def test_already_in_that_state_does_not_write(self):
        for state, cfgset in (("on", self.pull_config), ("off", self.write_config)):
            with self.subTest(state):
                cfgset()
                before, mtime = self.cfg_bytes(), os.stat(self.cfg).st_mtime_ns
                rc, out, err = self.cli("target", "pull", "alpha", state)
                self.assertEqual((rc, out, err), (0, "pull %s for target alpha\n" % state, ""))
                self.assertEqual((self.cfg_bytes(), os.stat(self.cfg).st_mtime_ns), (before, mtime))
                self.assertEqual(self.log(), [])

    def test_unknown_target_changes_nothing(self):
        self.write_config()
        before = self.cfg_bytes()
        rc, out, err = self.cli("target", "pull", "zzz", "on")
        self.assertEqual((rc, out, err), (2, "", "error: unknown target 'zzz'\n"))
        self.assertEqual(self.cfg_bytes(), before)
        rc, doc, _ = self.cli_json("target", "pull", "zzz", "on")
        self.assertEqual((rc, doc["ok"], doc["error"]), (2, False, "unknown target 'zzz'"))

    def test_state_must_be_on_or_off(self):
        self.write_config()
        before = self.cfg_bytes()
        rc, out, err = self.cli("target", "pull", "alpha", "maybe")
        self.assertEqual((rc, out), (2, ""))
        self.assertIn("invalid choice: 'maybe'", err)
        self.assertEqual(self.cfg_bytes(), before)

    def test_target_add_pull_flag(self):
        self.write_config([])
        store = self.stores["tA"]
        base = ["target", "add", "alpha", "--store", store, "--server", "https://a.example",
                "--token-env", "ENGRAM_BRIDGE_TOKEN_A", "--no-configure-store"]
        rc, out, err = self.cli(*base, "--pull")
        self.assertEqual((rc, out, err), (0, "added target alpha\n", ""))
        self.assertIs(cfgmod.load(self.cfg).targets[0].pull, True)
        self.assertIs(json.loads(self.cfg_bytes())["targets"][0]["pull"], True)

    def test_target_add_without_pull_leaves_it_out(self):
        self.write_config([])
        rc, _, _ = self.cli("target", "add", "alpha", "--store", self.stores["tA"], "--server", "https://a.example",
                            "--token-env", "ENGRAM_BRIDGE_TOKEN_A", "--no-configure-store")
        self.assertEqual(rc, 0)
        self.assertNotIn("pull", json.loads(self.cfg_bytes())["targets"][0])

    def test_help_says_pull_writes_the_main_store(self):
        for argv in (["target", "pull", "--help"], ["target", "add", "--help"]):
            rc, out, _ = self.cli(*argv)
            self.assertEqual(rc, 0)
            self.assertRegex(re.sub(r"\s+", " ", out), r"main store")

    def test_list_text_and_json(self):
        self.pull_config()
        rc, out, _ = self.cli("list")
        self.assertEqual(out, "alpha (https://a.example) [pull]: a\nbeta (https://b.example): b\nkept local: -\n")
        rc, doc, _ = self.cli_json("list")
        self.assertEqual([(t["name"], t["pull"]) for t in doc["targets"]], [("alpha", True), ("beta", False)])


class PullRun(PullBase):
    def setUp(self):
        super().setUp()
        self.pull_config()

    def test_sequence_text_json_and_state(self):
        rc, out, err = self.cli("run", "--target", "alpha")
        self.assertEqual((rc, err), (0, ""))
        self.assertEqual(out, "alpha/a: 3 imported, 0 updated, 1 already present, pulled 2 new, 1 upd, 3 already present\n")
        self.assertEqual(self.seq(), [("tA", "cloud status"), ("src", "cloud status"), ("src", "export"),
                                      ("tA", "cloud status"), ("tA", "import"), ("tA", "cloud status"),
                                      ("tA", "sync"), ("tA", "cloud status"), ("tA", "sync"), ("tA", "export"),
                                      ("src", "cloud status"), ("src", "import")])
        exp, imp = self.log()[-3], self.log()[-1]
        self.assertEqual(exp["argv"][:1] + exp["argv"][2:], ["export", "--project", "a"])
        self.assertEqual(imp["argv"], ["import", exp["argv"][1]])
        self.assertEqual(self.state()["targets"]["alpha"]["a"]["pull"], {"imported": 2, "updated": 1, "skipped": 3})

    def test_json_result_and_status(self):
        rc, doc, _ = self.cli_json("run", "--target", "alpha")
        r = doc["results"][0]
        self.assertEqual((rc, r["ok"], r["error"], r["pull"]), (0, True, None, {"imported": 2, "updated": 1, "skipped": 3}))
        self.assertEqual((r["imported"], r["updated"], r["skipped"]), (3, 0, 1))
        rc, doc, _ = self.cli_json("status")
        lr = doc["targets"][0]["projects"][0]["last_run"]
        self.assertEqual(lr["pull"], {"imported": 2, "updated": 1, "skipped": 3})
        self.assertNotIn("pull", doc["targets"][1]["projects"][0]["last_run"] or {})
        rc, out, _ = self.cli("status")
        self.assertRegex(out, r"alpha/a: ok at \S+ \[pulled 2 new, 1 upd, 3 already present\]\n")
        self.assertRegex(out, r"beta/b: never run\n")

    def test_status_after_a_waiting_pull_run(self):
        self.set("src export@a", UNKNOWN, rc=1)
        self.cli("run", "--target", "alpha")
        rc, out, _ = self.cli("status")
        self.assertRegex(out, r"alpha/a: waiting: no memories yet at \S+ \[pulled 2 new, 1 upd, 3 already present\]\n")

    def test_status_ignores_a_malformed_pull_in_state(self):
        self.cli("run", "--target", "alpha")
        st = self.state()
        st["targets"]["alpha"]["a"]["pull"] = {"imported": "x"}
        with open(os.path.join(self.cfgdir, "state.json"), "w") as f:
            json.dump(st, f)
        rc, doc, _ = self.cli_json("status")
        self.assertNotIn("pull", doc["targets"][0]["projects"][0]["last_run"])

    def test_waiting_project_still_syncs_and_pulls(self):
        self.set("src export@a", UNKNOWN, rc=1)
        rc, out, err = self.cli("run", "--target", "alpha")
        self.assertEqual((rc, err), (0, ""))
        self.assertEqual(out, "alpha/a: waiting: no memories yet in the main store; pulled 2 new, 1 upd, 3 already present\n")
        self.assertEqual(self.seq(), [("tA", "cloud status"), ("src", "cloud status"), ("src", "export"),
                                      ("tA", "cloud status"), ("tA", "sync"), ("tA", "cloud status"), ("tA", "sync"),
                                      ("tA", "export"), ("src", "cloud status"), ("src", "import")])
        push, pull = [r for r in self.calls("tA") if r["argv"][0] == "sync"]
        self.assertEqual((push["argv"], push["token"]), (["sync", "--cloud", "--project", "a"], "env-token-A"))
        self.assertEqual((pull["argv"], pull["token"]), (["sync", "--cloud", "--import", "--project", "a"], "env-token-A"))
        rc, doc, _ = self.cli_json("run", "--target", "alpha")
        r = doc["results"][0]
        self.assertEqual((r["ok"], r["waiting"], r["pull"]), (True, True, {"imported": 2, "updated": 1, "skipped": 3}))

    def test_the_cloud_download_is_a_target_call_with_the_token_after_a_server_check(self):
        rc, _, err = self.cli("run", "--target", "alpha")
        self.assertEqual((rc, err), (0, ""))
        log = [r for r in self.log() if r["kind"] != "none"]
        i = next(n for n, r in enumerate(log) if r["argv"] == ["sync", "--cloud", "--import", "--project", "a"])
        self.assertEqual((log[i]["kind"], log[i]["token"], log[i]["data_dir"]), ("tA", "env-token-A", self.stores["tA"]))
        self.assertEqual((log[i - 1]["kind"], log[i - 1]["argv"][:2], log[i - 1]["token"]), ("tA", ["cloud", "status"], None))
        self.assertEqual(log[i + 1]["argv"][0], "export")  # the target export reads what the download brought
        self.assertEqual(log[i + 1]["kind"], "tA")
        self.assertEqual([r["kind"] for r in self.log() if r["argv"][:3] == ["sync", "--cloud", "--import"]], ["tA"])
        for r in self.log():
            if r["kind"] == "src":
                self.assertIsNone(r["token"])
                self.assertNotEqual(r["argv"][0], "sync")
        for k in (h for h in HOSTILE if h != "ENGRAM_CLOUD_TOKEN"):  # the token is the one the target call sets itself
            self.assertNotIn(k, log[i]["env_keys"])

    def test_a_non_pull_target_never_runs_the_cloud_download(self):
        self.cli("run", "--target", "beta")
        self.assertEqual([r for r in self.log() if "--import" in r["argv"]], [])

    def test_waiting_project_with_nothing_in_the_cloud_yet(self):
        self.set("src export@a", UNKNOWN, rc=1)
        self.set("tA export@a", UNKNOWN, rc=1)
        rc, doc, _ = self.cli_json("run", "--target", "alpha")
        r = doc["results"][0]
        self.assertEqual((rc, r["ok"], r["waiting"], r["pull"]), (0, True, True, {"imported": 0, "updated": 0, "skipped": 0}))
        self.assertNotIn("src import", [" ".join([x["kind"], x["argv"][0]]) for x in self.log()])

    def test_dry_run_line_and_no_calls(self):
        rc, out, err = self.cli("run", "--dry-run")
        self.assertEqual((rc, err), (0, ""))
        self.assertEqual(out, "alpha/a: would export (source) -> import -> sync --cloud (target) -> sync --cloud --import (target) -> "
                              "export (target) -> import (main)\nbeta/b: would export (source) -> import -> sync --cloud (target)\n")
        self.assertEqual(self.log(), [])
        rc, doc, _ = self.cli_json("run", "--dry-run")
        self.assertNotIn("pull", doc["results"][0])

    def test_filters_respected(self):
        self.pull_config(a_projects=("a", "c"), b_pull=True)
        rc, doc, _ = self.cli_json("run", "--target", "alpha", "--project", "c")
        exports = [r["argv"][2:] for r in self.calls("tA") if r["argv"][0] == "export"]
        self.assertEqual((rc, exports), (0, [["--project", "c"]]))
        self.assertEqual(self.calls("tB"), [])
        self.assertEqual([r["argv"][0] for r in self.calls("src")], ["cloud", "export", "cloud", "import"])


class PullGuards(PullBase):
    def setUp(self):
        super().setUp()
        self.pull_config(b_pull=True)

    def test_only_routed_projects_from_their_owner_target(self):
        self.pull_config(b_pull=True, a_projects=("a", "c"))
        rc, doc, _ = self.cli_json("run")
        self.assertEqual(rc, 0)
        pulls = {k: [r["argv"][2:] for r in self.calls(k) if r["argv"][0] == "export"] for k in ("tA", "tB")}
        self.assertEqual(pulls, {"tA": [["--project", "a"], ["--project", "c"]], "tB": [["--project", "b"]]})
        self.assertEqual([r["project"] for r in doc["results"]], ["a", "c", "b"])
        # nothing is ever imported into the main store for a project nobody routes
        self.assertEqual(sum(1 for r in self.calls("src") if r["argv"][0] == "import"), 3)

    def test_main_enrolled_project_refused_before_anything_and_not_pulled(self):
        self.set("src cloud status --project a", status_out("x", True))
        rc, doc, err = self.cli_json("run", "--target", "alpha")
        self.assertEqual(rc, 3)
        self.assertIn("enrolled in the source store's cloud", doc["results"][0]["error"])
        self.assertNotIn("pull", doc["results"][0])
        self.assertEqual(self.seq(), [("tA", "cloud status"), ("src", "cloud status")])  # no export, no import, nothing on the target either
        self.assertNotIn("pull", self.state()["targets"]["alpha"]["a"])

    def test_refuses_pull_if_source_becomes_enrolled_during_sync(self):
        self.set_seq("src cloud status --project a", [status_out("https://main.example", False),
                                                      status_out("https://main.example", True)])
        self.set("src export@a", UNKNOWN, rc=1)
        rc, doc, err = self.cli_json("run", "--project", "a")
        self.assertEqual((rc, err), (3, ""))
        self.assertEqual(doc["results"][0]["error"], "a is enrolled in the source store's cloud; refusing")
        self.assertNotIn("import", [x["argv"][0] for x in self.calls("src")])
        self.assertNotIn("pull", doc["results"][0])

    def test_refuses_pull_if_source_becomes_enrolled_after_a_push(self):
        self.set_seq("src cloud status --project a", [status_out("https://main.example", False),
                                                      status_out("https://main.example", True)])
        rc, doc, err = self.cli_json("run", "--project", "a")
        self.assertEqual((rc, err), (3, ""))
        self.assertEqual(doc["results"][0]["error"], "a is enrolled in the source store's cloud; refusing")
        self.assertNotIn("import", [x["argv"][0] for x in self.calls("src")])

    def test_real_uninitialized_main_store_status_is_refused_before_anything(self):
        os.unlink(os.path.join(self.src, "engram.db"))
        self.set("src cloud status --project a",
                 "Cloud status: not configured\nProject enrollment: unavailable (%s has not been initialized)\n" % self.src)
        rc, doc, err = self.cli_json("run", "--target", "alpha")
        self.assertEqual((rc, err), (3, ""))
        self.assertTrue(doc["results"][0]["error"].startswith(
            "cannot determine the source cloud enrollment of a; refusing"), doc["results"][0]["error"])
        self.assertEqual(self.seq(), [("tA", "cloud status"), ("src", "cloud status")])
        self.assertFalse(os.path.exists(os.path.join(self.src, "engram.db")))

    def test_nonwaiting_target_unknown_project_is_a_pull_failure(self):
        self.set("tA export@a", UNKNOWN, rc=1)
        rc, out, err = self.cli("run", "--project", "a")
        self.assertEqual((rc, out, err), (1, "", "alpha/a: FAILED: pull: engram export exited 1: engram: unknown project: a\n"))
        self.assertNotIn("import", [x["argv"][0] for x in self.calls("src")])

    def test_failed_waiting_pull_is_reported_as_failed(self):
        self.set("src export@a", UNKNOWN, rc=1)
        self.set("src import", "locked", rc=1)
        rc, out, err = self.cli("run", "--project", "a")
        self.assertEqual((rc, out, err), (1, "", "alpha/a: FAILED: pull: engram import exited 1: locked\n"))
        rc, out, err = self.cli("status")
        self.assertEqual((rc, err), (0, ""))
        self.assertRegex(out, r"alpha/a: FAILED \(pull: engram import exited 1: locked\) at \S+\n")

    def test_a_failed_waiting_result_never_carries_waiting(self):
        for label, key, rc_ in (("pull import", "src import", 1), ("target sync", "tA sync", 1)):
            with self.subTest(label):
                self.set("src import", MAIN_IMPORT)
                self.set("tA sync", "")
                self.set("src export@a", UNKNOWN, rc=1)
                self.set(key, "boom", rc=rc_)
                rc, doc, _ = self.cli_json("run", "--project", "a")
                r = doc["results"][0]
                self.assertEqual((rc, r["ok"], "waiting" in r), (1, False, False))
                self.assertNotIn("waiting", self.state()["targets"]["alpha"]["a"])
                rc, out, err = self.cli("status")
                self.assertEqual((rc, err), (0, ""))
                self.assertRegex(out, r"alpha/a: FAILED \(\S.*\) at \S+\n")
                self.assertNotIn("waiting", out.split("alpha/a:")[1].split("\n")[0])
                rc, doc, _ = self.cli_json("status")
                last = doc["targets"][0]["projects"][0]["last_run"]
                self.assertEqual((last["ok"], "waiting" in last), (False, False))

    def test_a_stale_state_with_waiting_and_failed_is_a_failure(self):
        with open(os.path.join(self.cfgdir, "state.json"), "w") as f:
            json.dump({"targets": {"alpha": {"a": {"time": "2026-12-05T10:00:00+01:00", "ok": False,
                                                   "error": "pull: boom", "waiting": True}}}}, f)
        rc, doc, _ = self.cli_json("status")
        last = doc["targets"][0]["projects"][0]["last_run"]
        self.assertEqual((last["ok"], "waiting" in last), (False, False))

    def test_status_omits_pull_as_soon_as_target_is_disabled(self):
        self.assertEqual(self.cli("run", "--project", "a")[0], 0)
        self.assertEqual(self.cli("target", "pull", "alpha", "off")[0], 0)
        rc, doc, _ = self.cli_json("status")
        self.assertEqual(rc, 0)
        self.assertNotIn("pull", doc["targets"][0]["projects"][0]["last_run"])
        self.assertNotIn("[pulled", self.cli("status")[1])

    def test_main_store_is_written_only_by_import_without_token(self):
        self.cli("run", "--target", "alpha")
        src = self.calls("src")
        self.assertEqual([r["argv"][0] for r in src], ["cloud", "export", "cloud", "import"])
        imp = src[-1]
        self.assertEqual((imp["data_dir"], imp["token"], imp["no_update"]), (self.src, None, "1"))
        for k in HOSTILE:
            self.assertNotIn(k, imp["env_keys"])
        self.assertEqual(self.log()[-1], imp)
        exp = self.log()[-3]
        self.assertEqual((exp["kind"], exp["data_dir"], exp["token"]), ("tA", self.stores["tA"], None))
        for k in HOSTILE:
            self.assertNotIn(k, exp["env_keys"])

    def test_main_store_without_engram_db_is_never_created(self):
        os.unlink(os.path.join(self.src, "engram.db"))
        rc, doc, err = self.cli_json("run", "--target", "alpha")
        r = doc["results"][0]
        self.assertEqual((rc, r["ok"]), (1, False))
        self.assertTrue(r["error"].startswith("pull: "))
        self.assertIn("engram.db", r["error"])
        self.assertNotIn("import", [x["argv"][0] for x in self.calls("src")])
        self.assertEqual([x["argv"][0] for x in self.calls("tA")], ["cloud", "cloud", "import", "cloud", "sync"])  # push unchanged
        self.assertEqual(r["imported"], 3)
        self.assertFalse(os.path.exists(os.path.join(self.src, "engram.db")))
        self.assertTrue(self.state()["targets"]["alpha"]["a"]["error"].startswith("pull: "))

    def test_pull_failures_fail_the_project_with_a_pull_prefix_and_retry(self):
        cases = {"target export fails": ("tA export", "boom", 1, "pull: engram export exited 1: boom"),
                 "cloud download fails": ("tA sync --cloud --import", "boom", 1, "pull: engram sync exited 1: boom"),
                 "main import fails": ("src import", "locked", 1, "pull: engram import exited 1: locked"),
                 "unparseable import": ("src import", "weird\n", 0, "pull: cannot parse import output")}
        for label, (key, out, rc_, msg) in cases.items():
            with self.subTest(label):
                self.set("src import", MAIN_IMPORT)
                self.set("tA export", "")
                self.set("tA sync --cloud --import", "")
                self.set(key, out, rc=rc_)
                rc, doc, err = self.cli_json("run", "--target", "alpha")
                r = doc["results"][0]
                self.assertEqual((rc, r["ok"], r["refused"] if "refused" in r else None), (1, False, None))
                self.assertTrue(r["error"].startswith(msg), r["error"])
                self.assertNotIn("pull", r)
                self.assertFalse(r["pending_remirror"])
                entry = self.state()["targets"]["alpha"]["a"]
                self.assertEqual((entry["ok"], entry["pending_remirror"], "pull" in entry), (False, False, False))
                self.assertTrue(entry["error"].startswith(msg))
                # only reads on the target and the main import ran: nothing deleted, nothing rewritten
                self.assertEqual({x["argv"][0] for x in self.log()} - {"cloud", "export", "import", "sync", "version"}, set())
                self.set("src import", MAIN_IMPORT)
                self.set("tA export", "")
                self.set("tA sync --cloud --import", "")
                rc, doc, _ = self.cli_json("run", "--target", "alpha")  # the next run retries on its own
                self.assertEqual((rc, doc["results"][0]["ok"], doc["results"][0]["pull"]["imported"]), (0, True, 2))
                self.assertNotIn("error", {k for k, v in self.state()["targets"]["alpha"]["a"].items() if v})

    def test_pull_failure_text_goes_to_stderr(self):
        self.set("tA export", "boom", rc=1)
        rc, out, err = self.cli("run", "--target", "alpha")
        self.assertEqual((rc, out), (1, ""))
        self.assertEqual(err, "alpha/a: FAILED: pull: engram export exited 1: boom\n")

    def test_refused_target_is_not_pulled(self):
        self.set("tA cloud status", status_out("https://other.example", True))
        rc, doc, _ = self.cli_json("run", "--target", "alpha")
        self.assertEqual(rc, 3)
        self.assertNotIn("export", [r["argv"][0] for r in self.calls("tA")])
        self.assertNotIn("import", [r["argv"][0] for r in self.calls("src")])

    def test_push_failure_skips_the_pull(self):
        self.set("tA sync", "net down", rc=1)
        rc, doc, _ = self.cli_json("run", "--target", "alpha")
        self.assertEqual((rc, doc["results"][0]["ok"]), (1, False))
        self.assertFalse(doc["results"][0]["error"].startswith("pull"))
        self.assertNotIn("import", [r["argv"][0] for r in self.calls("src")])


class NonPullTargetsUnchanged(PullBase):
    def test_non_pull_output_and_calls_are_exactly_as_before(self):
        self.write_config()
        rc, out, err = self.cli("run", "--target", "beta")
        self.assertEqual((rc, err, out), (0, "", "beta/b: 3 imported, 0 updated, 1 already present\n"))
        self.assertEqual(self.seq(), [("tB", "cloud status"), ("src", "cloud status"), ("src", "export"),
                                      ("tB", "cloud status"), ("tB", "import"), ("tB", "cloud status"),
                                      ("tB", "sync")])
        rc, doc, _ = self.cli_json("run", "--target", "beta")
        self.assertEqual(set(doc["results"][0]), {"target", "project", "ok", "imported", "updated", "skipped",
                                                  "remirrored", "pending_remirror", "error"})
        self.assertEqual(set(self.state()["targets"]["beta"]["b"]),
                         {"time", "ok", "imported", "updated", "skipped", "pending_remirror", "error"})
        rc, out, _ = self.cli("run", "--dry-run", "--target", "beta")
        self.assertEqual(out, "beta/b: would export (source) -> import -> sync --cloud (target)\n")
        rc, out, _ = self.cli("status")
        self.assertRegex(out, r"beta/b: ok at \S+\n")
        self.assertNotIn("pulled", out)
        rc, out, _ = self.cli("list")
        self.assertEqual(out.splitlines()[1], "beta (https://b.example): b")

    def test_a_pull_target_does_not_change_the_other_targets_calls_or_waiting_line(self):
        self.write_config()
        self.cli("run", "--target", "beta")
        baseline = self.norm("tB")
        os.unlink(os.path.join(self.stub, "log.jsonl"))
        self.pull_config(a_pull=True)
        self.cli("run")
        self.assertEqual(self.norm("tB"), baseline)
        self.assertEqual([r["argv"][0] for r in self.log() if r["kind"] == "tB"],
                         ["cloud", "cloud", "import", "cloud", "sync"])
        # a waiting non-pull project keeps the S14 line byte for byte
        self.write_config()
        self.set("src export@b", UNKNOWN, rc=1)
        rc, out, _ = self.cli("run", "--target", "beta")
        self.assertEqual(out, "beta/b: waiting: no memories yet in the main store\n")
