import json
import os
import unittest
from unittest import mock

from tests.support import Base, status_out


class Doctor(Base):
    def setUp(self):
        super().setUp()
        self.write_config()

    def checks(self, *args):
        rc, doc, _ = self.cli_json("doctor", *args)
        return rc, doc, {(c["id"], c["target"]): c for c in doc["checks"]}

    def status(self, cid, target=None):
        return self.checks()[2][(cid, target)]["status"]

    def test_all_ok_and_shape(self):
        rc, doc, by = self.checks()
        self.assertEqual((rc, doc["ok"], doc["contract"]), (0, True, 1))
        for c in doc["checks"]:
            self.assertEqual(set(c), {"id", "target", "status", "message"})
            self.assertIn(c["status"], ("ok", "warn", "fail"))
            self.assertIsInstance(c["message"], str)
        ids = {c["id"] for c in doc["checks"]}
        self.assertEqual(ids, {"engram.binary", "engram.version", "env.overrides", "config.valid", "source.store",
                               "target.store", "target.server", "target.server_health",
                               "target.token", "target.enrollment", "schedule.installed"})
        self.assertEqual({c["status"] for c in doc["checks"]
                          if c["id"] not in ("schedule.installed", "env.overrides")}, {"ok"})
        self.assertIn(by[("schedule.installed", None)]["status"], ("ok", "warn"))
        self.assertIn("engram 3.7.2 (supported >=3.7,<4)", by[("engram.version", None)]["message"])

    def test_human_output(self):
        rc, out, _ = self.cli("doctor")
        self.assertEqual(rc, 0)
        self.assertIn("engram.version", out)

    def test_binary_missing(self):
        os.environ["ENGRAM_BRIDGE_ENGRAM_BIN"] = "/nonexistent/engram"
        rc, doc, by = self.checks()
        self.assertEqual(rc, 1)
        self.assertEqual(by[("engram.binary", None)]["status"], "fail")
        self.assertTrue(by[("engram.binary", None)]["message"].startswith(
            "engram executable '/nonexistent/engram' not found (set ENGRAM_BRIDGE_ENGRAM_BIN or put engram on PATH)"))
        self.assertIs(doc["ok"], False)
        self.assertEqual(self.log(), [])

    def test_env_overrides_warn_names_only_never_values(self):
        rc, doc, by = self.checks()
        c = by[("env.overrides", None)]
        self.assertEqual((rc, c["status"]), (0, "warn"))
        for name in ("ENGRAM_CLOUD_SERVER", "ENGRAM_CLOUD_TOKEN", "ENGRAM_DATA_DIR", "ENGRAM_URL"):
            self.assertIn(name, c["message"])
        self.assertIn("engram-bridge ignores them, but `engram` commands you run by hand use them for every store",
                      c["message"])
        text = json.dumps(doc)
        for value in ("https://hostile.example", "hostile-token", "/should/be/overridden", "http://127.0.0.1:7437"):
            self.assertNotIn(value, text)
        self.assertNotIn("ENGRAM_PORT", c["message"])  # only the four named variables count

    def test_env_overrides_lists_only_the_variables_that_are_set(self):
        for name in ("ENGRAM_CLOUD_SERVER", "ENGRAM_CLOUD_TOKEN", "ENGRAM_URL"):
            del os.environ[name]
        c = self.checks()[2][("env.overrides", None)]
        self.assertEqual(c["status"], "warn")
        self.assertIn("ENGRAM_DATA_DIR", c["message"])
        self.assertNotIn("ENGRAM_URL", c["message"])

    def test_env_overrides_ok_when_none_set(self):
        for name in ("ENGRAM_CLOUD_SERVER", "ENGRAM_CLOUD_TOKEN", "ENGRAM_DATA_DIR", "ENGRAM_URL"):
            del os.environ[name]
        self.assertEqual(self.status("env.overrides"), "ok")

    def test_env_overrides_reported_with_an_invalid_config(self):
        with open(self.cfg, "w") as f:
            f.write("{}")
        self.assertEqual(self.checks()[2][("env.overrides", None)]["status"], "warn")

    def test_binary_missing_hints_at_a_local_bin_that_is_off_path(self):
        home = os.environ["HOME"]
        os.makedirs(os.path.join(home, ".local", "bin"))
        exe = os.path.join(home, ".local", "bin", "engram")
        with open(exe, "w") as f:
            f.write("#!/bin/sh\n")
        os.chmod(exe, 0o755)
        os.environ.pop("ENGRAM_BRIDGE_ENGRAM_BIN")
        with mock.patch.dict(os.environ, {"PATH": "/usr/bin:/bin"}):
            rc, doc, by = self.checks()
        c = by[("engram.binary", None)]
        self.assertEqual((rc, c["status"]), (1, "fail"))
        self.assertIn("~/.local/bin", c["message"])
        self.assertIn('export PATH="$HOME/.local/bin:$PATH"', c["message"])

    def test_binary_missing_has_no_hint_without_an_engram_in_local_bin(self):
        os.environ["ENGRAM_BRIDGE_ENGRAM_BIN"] = "/nonexistent/engram"
        self.assertNotIn("export PATH", self.checks()[2][("engram.binary", None)]["message"])
        os.environ.pop("ENGRAM_BRIDGE_ENGRAM_BIN")
        with mock.patch.dict(os.environ, {"PATH": "/usr/bin:/bin"}):
            self.assertNotIn("export PATH", self.checks()[2][("engram.binary", None)]["message"])

    def test_directory_named_engram_does_not_trigger_path_hint(self):
        os.makedirs(os.path.join(os.environ["HOME"], ".local", "bin", "engram"))
        os.environ.pop("ENGRAM_BRIDGE_ENGRAM_BIN")
        with mock.patch.dict(os.environ, {"PATH": self.stub + "/absent"}):
            rc, _, checks = self.checks()
        self.assertEqual(rc, 1)
        self.assertNotIn("export PATH", checks[("engram.binary", None)]["message"])

    def test_binary_missing_has_no_hint_when_local_bin_is_on_path(self):
        home = os.environ["HOME"]
        bindir = os.path.join(home, ".local", "bin")
        os.makedirs(bindir)
        os.environ["ENGRAM_BRIDGE_ENGRAM_BIN"] = "/nonexistent/engram"
        with open(os.path.join(bindir, "engram"), "w") as f:
            f.write("#!/bin/sh\n")
        os.chmod(os.path.join(bindir, "engram"), 0o755)
        self.assertNotIn("export PATH", self.checks()[2][("engram.binary", None)]["message"])

    def test_unsupported_engram_version(self):
        for v in ("engram 3.6.0", "engram 4.0.1", "garbage"):
            self.set("none version", v)
            self.assertEqual(self.status("engram.version"), "fail", v)

    def test_invalid_config(self):
        with open(self.cfg, "w") as f:
            f.write("{}")
        rc, doc, by = self.checks()
        self.assertEqual(rc, 2)
        self.assertEqual(by[("config.valid", None)]["status"], "fail")

    def test_store_dirs(self):
        os.remove(os.path.join(self.src, "engram.db"))
        os.rmdir(self.src)
        os.rmdir(self.stores["tA"])
        _, _, by = self.checks()
        self.assertEqual(by[("source.store", None)]["status"], "fail")
        self.assertEqual(by[("target.store", "alpha")]["status"], "fail")
        self.assertEqual(by[("target.store", "beta")]["status"], "ok")

    def test_server_mismatch(self):
        self.set("tA cloud status", status_out("https://other.example"))
        _, _, by = self.checks()
        self.assertEqual(by[("target.server", "alpha")]["status"], "fail")
        self.assertEqual(by[("target.server", "beta")]["status"], "ok")

    def test_versions_line_is_not_a_server_check(self):
        # In Engram 3.7.2 the `Versions:` line describes the local daemon, not the cloud: it must be ignored.
        for line in ("Versions: server 3.5.0; installed CLI 3.7.2\n", ""):
            self.set("tA cloud status", status_out(self.SERVERS["tA"], True, versions=line))
            rc, doc, by = self.checks()
            self.assertEqual(rc, 0, line)
            self.assertNotIn("target.server_version", {c["id"] for c in doc["checks"]})

    def test_server_health_ok_uses_https_health_url(self):
        _, _, by = self.checks()
        self.assertEqual(by[("target.server_health", "alpha")]["status"], "ok")
        self.assertIn("https://a.example/health", [h["url"] for h in self.http])
        self.assertTrue(all(h["token"] is None for h in self.http if h["url"].endswith("/health")))

    def test_server_health_failures(self):
        a, b = self.SERVERS["tA"], self.SERVERS["tB"]
        self.http_override[(a, "health")] = (200, '{"service": "something-else"}')
        self.http_override[(b, "health")] = (503, "")
        rc, _, by = self.checks()
        self.assertEqual(rc, 1)
        self.assertEqual(by[("target.server_health", "alpha")]["status"], "fail")
        self.assertIn("engram-cloud", by[("target.server_health", "alpha")]["message"])
        self.assertEqual(by[("target.server_health", "beta")]["status"], "fail")
        self.assertIn("503", by[("target.server_health", "beta")]["message"])
        for body in ("not json", "[]", "null"):
            self.http_override[(a, "health")] = (200, body)
            self.assertEqual(self.status("target.server_health", "alpha"), "fail", body)
        self.http_override.clear()
        self.http_down.add(a)
        self.assertEqual(self.status("target.server_health", "alpha"), "fail")
        self.assertEqual(self.status("target.server_health", "beta"), "ok")

    def test_server_health_runs_without_engram_binary(self):
        os.environ["ENGRAM_BRIDGE_ENGRAM_BIN"] = "/nonexistent/engram"
        _, _, by = self.checks()
        self.assertEqual(by[("target.server_health", "alpha")]["status"], "ok")
        self.assertEqual(by[("target.token", "alpha")]["status"], "ok")

    def test_token_probe_ok_sends_bearer_to_own_server_only(self):
        _, _, by = self.checks()
        self.assertEqual(by[("target.token", "alpha")]["status"], "ok")
        pulls = [h for h in self.http if "/sync/pull" in h["url"]]
        self.assertEqual({(h["url"].split("/sync")[0], h["token"]) for h in pulls},
                         {("https://a.example", "env-token-A"), ("https://b.example", "env-token-B")})
        self.assertIn("/sync/pull?project=a", [h["url"][len("https://a.example"):] for h in pulls
                                                 if h["url"].startswith("https://a.example")])

    def test_token_probe_rejected_is_fail_and_redacted(self):
        self.tokens_ok["https://a.example"] = "some-other-token"
        for code in (401, 403):
            self.http_override[("https://a.example", "pull")] = (code, "bad env-token-A")
            rc, doc, by = self.checks()
            self.assertEqual(rc, 1)
            c = by[("target.token", "alpha")]
            self.assertEqual(c["status"], "fail")
            self.assertIn("token rejected by server", c["message"])
            self.assertEqual(by[("target.token", "beta")]["status"], "ok")
            self.assertNotIn("env-token", str(doc))

    def test_token_probe_ok_on_404_and_other_statuses_fail(self):
        a = self.SERVERS["tA"]
        self.http_override[(a, "pull")] = (404, "")
        self.assertEqual(self.status("target.token", "alpha"), "ok")
        self.http_override[(a, "pull")] = (500, "env-token-A boom")
        rc, doc, by = self.checks()
        self.assertEqual(by[("target.token", "alpha")]["status"], "fail")
        self.assertIn("500", by[("target.token", "alpha")]["message"])
        self.assertNotIn("env-token", str(doc))

    def test_token_probe_network_error_is_fail(self):
        self.http_down.add(self.SERVERS["tA"])
        self.assertEqual(self.status("target.token", "alpha"), "fail")

    def test_probe_uses_a_sentinel_project_when_none_listed(self):
        self.write_config([self.target("alpha", "tA", [])])
        self.assertEqual(self.status("target.token", "alpha"), "ok")
        self.assertTrue(any("/sync/pull?project=engram-bridge-doctor" in h["url"] for h in self.http))

    def test_tokenless_target_is_not_probed(self):
        self.write_config([self.target("alpha", "tA", ["a"], token=None)])
        self.assertEqual(self.status("target.token", "alpha"), "warn")
        self.assertFalse(any("/sync/pull" in h["url"] for h in self.http))

    def test_env_token_with_installed_schedule_warns(self):
        with mock.patch("engram_bridge.schedule.check", return_value=("ok", "launchd agent loaded")):
            _, _, by = self.checks()
            self.assertEqual(by[("target.token", "alpha")]["status"], "warn")
            self.assertIn("scheduled runs do not inherit your shell environment; use keychain/secret-tool",
                          by[("target.token", "alpha")]["message"])
            self.write_config([self.target("alpha", "tA", ["a"], token={"keychain": {"service": "s"}})])
            with mock.patch("engram_bridge.tokens.resolve", return_value="env-token-A"):
                self.assertEqual(self.status("target.token", "alpha"), "ok")
        with mock.patch("engram_bridge.schedule.check", return_value=("warn", "not installed")):
            self.write_config()
            self.assertEqual(self.status("target.token", "alpha"), "ok")

    def test_rejected_env_token_with_schedule_stays_fail(self):
        self.tokens_ok["https://a.example"] = "other"
        with mock.patch("engram_bridge.schedule.check", return_value=("ok", "x")):
            self.assertEqual(self.status("target.token", "alpha"), "fail")

    def test_token_missing_fails_and_no_token_warns(self):
        del os.environ["ENGRAM_BRIDGE_TOKEN_A"]
        _, doc, by = self.checks()
        c = by[("target.token", "alpha")]
        self.assertEqual(c["status"], "fail")
        self.assertIn("env:ENGRAM_BRIDGE_TOKEN_A", c["message"])
        self.assertEqual(by[("target.token", "beta")]["status"], "ok")
        self.write_config([self.target("alpha", "tA", ["a"], token=None)])
        self.assertEqual(self.status("target.token", "alpha"), "warn")

    def test_token_value_never_in_output(self):
        rc, out, err = self.cli("doctor")
        rc2, jout, _ = self.cli("doctor", "--json")
        for t in (out, err, jout):
            self.assertNotIn("env-token", t)

    def test_enrollment(self):
        self.set("tA cloud status --project a", status_out(self.SERVERS["tA"], False))
        self.assertEqual(self.status("target.enrollment", "alpha"), "fail")
        self.set("tA cloud status --project a", status_out(self.SERVERS["tA"], True))
        self.set("src cloud status --project a", status_out("x", True))
        self.assertEqual(self.status("target.enrollment", "alpha"), "fail")
        self.set("src cloud status --project a", "no enrollment line")
        self.assertEqual(self.status("target.enrollment", "alpha"), "fail")

    def test_doctor_never_pushes(self):
        self.cli("doctor")
        self.assert_no_pushes()
        self.assertTrue(all(r["no_update"] == "1" for r in self.log()))


if __name__ == "__main__":
    unittest.main()
