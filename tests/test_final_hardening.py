"""T7 final review fixes: control characters in tokens, token options, prereleases, import lines, selectors."""
import json
import os
from unittest import mock

from tests.support import Base

BAD_TOKENS = ("abc\ndef", "abc\tdef", "abc\x7fdef", "abc\r\ndef\n")


class TokenControlCharacters(Base):
    def setUp(self):
        super().setUp()
        self.write_config()

    def test_doctor_never_tracebacks_or_prints_a_token_with_control_characters(self):
        for bad in BAD_TOKENS:
            with self.subTest(token=bad), mock.patch.dict(os.environ, {"ENGRAM_BRIDGE_TOKEN_A": bad}):
                rc, out, err = self.cli("doctor", "--json")
                self.assertEqual((rc, err), (1, ""))
                doc = json.loads(out)
                by = {(c["id"], c["target"]): c for c in doc["checks"]}
                self.assertEqual(by[("target.token", "alpha")]["status"], "fail")
                self.assertEqual(by[("target.token", "beta")]["status"], "ok")
                self.assertNotIn("def", out)

    def test_run_refuses_such_a_token_without_pushing(self):
        with mock.patch.dict(os.environ, {"ENGRAM_BRIDGE_TOKEN_A": "abc\ndef"}):
            rc, out, err = self.cli("run", "--target", "alpha", "--json")
        self.assertEqual((rc, err), (3, ""))
        self.assertNotIn("def", out)
        self.assert_no_pushes()

    def test_probe_value_error_is_a_failed_check_without_the_token(self):
        def get(url, token=None):
            if token:
                raise ValueError("Invalid header value b'Bearer %s'" % token)
            return 200, json.dumps({"service": "engram-cloud"})
        with mock.patch("engram_bridge.cloud._get", side_effect=get):
            rc, out, err = self.cli("doctor", "--json")
        self.assertEqual((rc, err), (1, ""))
        self.assertNotIn("env-token", out)
        by = {(c["id"], c["target"]): c for c in json.loads(out)["checks"]}
        self.assertEqual(by[("target.token", "alpha")]["status"], "fail")


class TargetAddTokens(Base):
    def setUp(self):
        super().setUp()
        self.cli("init", "--source", self.src)

    def add(self, *extra, kind="tA"):
        return self.cli("target", "add", "alpha", "--store", self.stores[kind], "--server", self.SERVERS[kind], *extra)

    def test_empty_token_options_are_usage_errors_and_change_nothing(self):
        with open(self.cfg) as f:
            before = f.read()
        for extra in (("--token-env=",), ("--token-keychain=",), ("--token-env", ""), ("--token-keychain", "")):
            with self.subTest(extra=extra):
                rc, out, err = self.add(*extra)
                self.assertEqual((rc, out), (2, ""))
                self.assertIn("error:", err)
                with open(self.cfg) as f:
                    self.assertEqual(f.read(), before)
                self.assertEqual(self.log(), [])

    def test_mismatch_diagnostics_never_show_the_new_targets_token(self):
        self.set("tA cloud status", "Cloud status: configured\nServer: https://a.example/env-token-A\n")
        rc, out, err = self.add("--token-env", "ENGRAM_BRIDGE_TOKEN_A")
        self.assertEqual(rc, 3)
        self.assertNotIn("env-token-A", out + err)
        self.assertIn("[REDACTED]", err)

    def test_undecodable_helper_output_never_fails_target_add(self):
        helper = os.path.join(self.stub, "secret-tool")
        with open(helper, "w") as f:
            f.write("#!/bin/sh\necho called >> '%s'\nprintf '\\377'\n" % os.path.join(self.stub, "helper.log"))
        os.chmod(helper, 0o755)
        with mock.patch.dict(os.environ, {"PATH": self.stub + os.pathsep + os.environ["PATH"]}):
            for extra in ((), ("--no-configure-store",)):
                with self.subTest(extra=extra):
                    rc, out, err = self.cli("target", "add", "alpha" + ("n" if extra else ""), "--store",
                                            self.stores["tA" if not extra else "tB"], "--server",
                                            self.SERVERS["tA" if not extra else "tB"],
                                            "--token-secret-tool", "service=x", *extra, "--json")
                    self.assertEqual((rc, err), (0, ""))
                    self.assertTrue(json.loads(out)["ok"])
        with open(self.cfg) as f:
            self.assertEqual([t["name"] for t in json.load(f)["targets"]], ["alpha", "alphan"])
        with open(os.path.join(self.stub, "helper.log")) as f:
            self.assertEqual(f.read().count("called"), 1)  # not looked up with --no-configure-store

    def test_an_unresolvable_token_does_not_fail_target_add(self):
        os.environ.pop("ENGRAM_BRIDGE_UNSET", None)
        self.assertEqual(self.add("--token-env", "ENGRAM_BRIDGE_UNSET")[0], 0)


class PrereleaseAndImport(Base):
    def setUp(self):
        super().setUp()
        self.write_config()

    def test_prerelease_engram_is_refused_before_any_write(self):
        for version in ("engram 3.7.0-rc.1\n", "engram v3.9.0-dev\n"):
            self.set("none version", version)
            with self.subTest(version=version):
                rc, out, err = self.cli("run", "--target", "alpha", "--json")
                self.assertEqual(rc, 3)
                self.assert_no_pushes()

    def test_doctor_fails_a_prerelease(self):
        self.set("none version", "engram 3.7.0-rc.1\n")
        rc, doc, _ = self.cli_json("doctor")
        by = {(c["id"], c["target"]): c for c in doc["checks"]}
        self.assertEqual(by[("engram.version", None)]["status"], "fail")

    def test_import_summary_must_start_its_line(self):
        self.set("tA import", "3 imported, 0 updated, 1 skipped stale\n")
        rc, doc, _ = self.cli_json("run", "--target", "alpha")
        self.assertEqual((rc, doc["results"][0]["imported"], doc["results"][0]["skipped"]), (0, 3, 1))
        self.set("tA import", "  Observations: 3 imported, 0 updated, 0 skipped stale\n")
        rc, doc, _ = self.cli_json("run", "--target", "alpha")
        self.assertEqual((rc, doc["results"][0]["imported"]), (0, 3))
        for bad in ("Error: expected 1 imported, 0 updated, 0 skipped\n", "3 imported, 0 updated, 1 skippedness\n",
                    "3 imported, 0 updated, 1 skipped \u2014 operation aborted\n"):
            with self.subTest(bad=bad):
                self.set("tA import", bad)
                before = len(self.calls("tA"))
                rc, doc, _ = self.cli_json("run", "--target", "alpha")
                self.assertEqual(rc, 1)
                self.assertFalse(doc["results"][0]["ok"])
                self.assertNotIn(["sync", "--cloud", "--project", "a"],
                                 [c["argv"] for c in self.calls("tA")[before:]])


class FullMatchAndSelectors(Base):
    def test_trailing_newline_is_never_a_valid_name(self):
        self.write_config()
        self.assertEqual(self.cli("add", "new\n", "--target", "alpha")[0], 2)
        self.assertEqual(self.cli("target", "add", "gamma\n", "--store", self.stores["tB"], "--server",
                                  "https://x.example")[0], 2)
        for target in (self.target("alpha", "tA", ["a\n"]),
                       dict(self.target("alpha", "tA", ["a"]), server="https://a.example\n"),
                       dict(self.target("alpha", "tA", ["a"]), name="alpha\n"),
                       self.target("alpha", "tA", ["a"], token={"env": "ENGRAM_BRIDGE_TOKEN_A\n"})):
            self.write_config([target])
            with self.subTest(target=target):
                self.assertEqual(self.cli("list")[0], 2)

    def test_repeated_selectors_are_usage_errors(self):
        self.write_config()
        for args in (("--target", "alpha", "--target", "beta"), ("--target", "alpha", "--target", "alpha"),
                     ("--project", "a", "--project", "b"), ("--project", "a", "--project", "a")):
            with self.subTest(args=args):
                self.assertEqual(self.cli("run", *args)[0:2], (2, ""))
                rc, doc, _ = self.cli_json("run", *args)
                self.assertEqual((rc, doc["ok"], doc["error"]), (2, False, args[0] + " may be given only once"))
                self.assertEqual(self.log(), [])


class GuideExitCodes(Base):
    def test_guide_exit_3_matches_the_contract(self):
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        with open(os.path.join(root, "docs", "guide.md")) as f:
            row = next(l for l in f if "refused (exit 3)" in l)
        self.assertNotIn("Nothing was pushed", row)
        self.assertIn("next write", row)
