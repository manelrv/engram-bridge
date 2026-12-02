import os
import unittest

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
        self.assertEqual(ids, {"engram.binary", "engram.version", "config.valid", "source.store",
                               "target.store", "target.server", "target.server_version",
                               "target.token", "target.enrollment", "schedule.installed"})
        self.assertEqual({c["status"] for c in doc["checks"] if c["id"] != "schedule.installed"}, {"ok"})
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
        self.assertIs(doc["ok"], False)
        self.assertEqual(self.log(), [])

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

    def test_old_or_unreadable_server_version(self):
        for line in ("Versions: server 3.5.0; installed CLI 3.7.2\n",
                     "Versions: server 4.1.0; installed CLI 3.7.2\n",
                     "Versions: server 3.7.2; installed CLI 3.2.0\n", ""):
            self.set("tA cloud status", status_out(self.SERVERS["tA"], True, versions=line))
            self.assertEqual(self.status("target.server_version", "alpha"), "fail", line)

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
