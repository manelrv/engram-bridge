import os
import unittest
from unittest import mock

from engram_bridge import engram as eg
from engram_bridge.errors import BridgeError, ParseError
from tests.support import Base

TOKEN = "synthetic-secret-token-123456"


class Parsers(unittest.TestCase):
    def test_server_exactly_one_line(self):
        self.assertEqual(eg.parse_server("a\nServer: https://x\nb\n"), "https://x")

    def test_server_missing_or_duplicated_fails_closed(self):
        for out in ("", "Cloud status: configured\n", "Server: a\nServer: a\n", "Server: a\nServer: b\n"):
            with self.subTest(out=out), self.assertRaises(ParseError):
                eg.parse_server(out)

    def test_server_value_is_not_stripped(self):
        self.assertEqual(eg.parse_server("Server: https://x \t\n"), "https://x \t")

    def test_enrollment(self):
        self.assertIs(eg.parse_enrollment("Project enrollment: enrolled (p)\n"), True)
        self.assertIs(eg.parse_enrollment("Project enrollment: not enrolled (p)\n"), False)

    def test_enrollment_missing_or_conflicting_fails_closed(self):
        for out in ("", "Server: x\n", "Project enrollment: maybe (p)\n",
                    "Project enrollment: enrolled (p)\nProject enrollment: not enrolled (p)\n"):
            with self.subTest(out=out), self.assertRaises(ParseError):
                eg.parse_enrollment(out)

    def test_versions(self):
        self.assertEqual(eg.parse_versions("Versions: server 3.7.2; installed CLI 3.8.0\n"), ("3.7.2", "3.8.0"))

    def test_versions_missing_or_ambiguous_fails_closed(self):
        v = "Versions: server 3.7.2; installed CLI 3.7.2\n"
        for out in ("", "Versions: nonsense\n", v + v):
            with self.subTest(out=out), self.assertRaises(ParseError):
                eg.parse_versions(out)

    def test_import_counts(self):
        self.assertEqual(eg.parse_import("3 imported, 0 updated, 1 skipped stale\n"), (3, 0, 1))

    def test_import_unparseable_or_ambiguous_fails_closed(self):
        for out in ("", "done", "1 imported, 0 updated, 0 skipped\n2 imported, 0 updated, 0 skipped\n"):
            with self.subTest(out=out), self.assertRaises(ParseError):
                eg.parse_import(out)

    def test_cli_version(self):
        self.assertEqual(eg.parse_cli_version("engram 3.7.2\n"), "3.7.2")
        self.assertEqual(eg.parse_cli_version("engram v3.9.0-rc1"), "3.9.0")
        with self.assertRaises(ParseError):
            eg.parse_cli_version("something else")

    def test_supported_range(self):
        for v, ok in (("3.7.0", True), ("3.7.2", True), ("3.10.1", True), ("3.6.9", False),
                      ("4.0.0", False), ("2.9.0", False)):
            self.assertIs(eg.supported(v), ok, v)


class Redaction(unittest.TestCase):
    def test_token_and_bearer(self):
        t = eg.redact("x %s y Authorization: Bearer other-token" % TOKEN, [TOKEN])
        self.assertNotIn(TOKEN, t)
        self.assertNotIn("other-token", t)

    def test_redacts_before_truncating(self):
        long = "Bearer " + TOKEN + " " + "x" * 190
        self.assertNotIn(TOKEN[-12:], eg.redact(long, [TOKEN])[-200:])


class Runner(Base):
    def runner(self, **kw):
        return eg.Engram(extra_strip=("ENGRAM_BRIDGE_TOKEN_A", "PLAIN_TOKEN_VAR"), **kw)

    def test_sanitized_env_with_data_dir_and_no_update_check(self):
        os.environ["ENGRAM_BRIDGE_OTHER"] = "x"
        os.environ["PLAIN_TOKEN_VAR"] = "x"
        self.runner().run(self.stores["tA"], ["cloud", "status"])
        (rec,) = self.log()
        self.assertEqual(rec["data_dir"], self.stores["tA"])
        self.assertEqual(rec["no_update"], "1")
        for k in ("ENGRAM_URL", "ENGRAM_CLOUD_SERVER", "ENGRAM_CLOUD_TOKEN", "ENGRAM_CLOUD_SYNC",
                  "ENGRAM_PORT", "ENGRAM_BRIDGE_TOKEN_A", "ENGRAM_BRIDGE_OTHER", "ENGRAM_BRIDGE_ENGRAM_BIN",
                  "PLAIN_TOKEN_VAR"):
            self.assertNotIn(k, rec["env_keys"], k)
        self.assertIsNone(rec["token"])

    def test_token_injected_only_when_given(self):
        r = self.runner()
        r.run(self.stores["tA"], ["cloud", "status"], token=TOKEN)
        r.run(self.src, ["cloud", "status", "--project", "p"])
        self.assertEqual([x["token"] for x in self.log()], [TOKEN, None])

    def test_no_store_leaves_data_dir_unset(self):
        self.runner().run(None, ["version"])
        self.assertIsNone(self.log()[0]["data_dir"])

    def test_own_binary_variable_only(self):
        with mock.patch.dict(os.environ, {"ENGRAM_BIN": "/nonexistent/engram"}):
            self.runner().run(None, ["version"])
        self.assertEqual(len(self.log()), 1)
        with mock.patch.dict(os.environ, {"ENGRAM_BRIDGE_ENGRAM_BIN": ""}):
            self.assertEqual(eg.Engram().bin, "engram")

    def test_failure_is_redacted_before_truncation(self):
        self.set("tA sync", "Bearer " + TOKEN + " " + "x" * 290, rc=1)
        with self.assertRaises(BridgeError) as cm:
            self.runner().run(self.stores["tA"], ["sync", "--cloud"], token=TOKEN)
        self.assertNotIn(TOKEN[-12:], str(cm.exception))
        self.assertIn("exited 1", str(cm.exception))

    def test_missing_binary_is_bridge_error(self):
        with self.assertRaises(BridgeError):
            eg.Engram(bin="/nonexistent/engram").run(None, ["version"])


if __name__ == "__main__":
    unittest.main()
