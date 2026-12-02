import json
import os
from unittest import mock

from engram_bridge import schedule
from tests.support import Base


class Log(Base):
    def setUp(self):
        super().setUp()
        self.write_config()
        p = mock.patch.object(schedule, "platform", return_value="darwin")
        p.start()
        self.addCleanup(p.stop)
        self.path = os.path.join(self.tmp, "home", "Library", "Logs", "engram-bridge.log")

    def write_log(self, text):
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        with open(self.path, "w") as f:
            f.write(text)

    def test_default_is_the_last_50_lines_with_the_source(self):
        self.write_log("".join("line %d\n" % i for i in range(120)))
        rc, doc, err = self.cli_json("log")
        self.assertEqual((rc, err), (0, ""))
        self.assertEqual(doc, {"contract": 1, "ok": True, "source": self.path,
                               "lines": ["line %d" % i for i in range(70, 120)]})

    def test_linux_journal_failure_scrubs_env_and_redacts_error(self):
        self.write_config([self.target("alpha", "tA", ["a"], token={"env": "PLAIN_CRED"})])
        stub = self.stub
        jc = os.path.join(stub, "journalctl")
        with open(jc, "w") as f:
            f.write("#!/usr/bin/env python3\nimport os, sys\nassert 'PLAIN_CRED' not in os.environ\n"
                    "print('retry synthetic-log-secret', file=sys.stderr)\nsys.exit(7)\n")
        os.chmod(jc, 0o755)
        with mock.patch.object(schedule, "platform", return_value="linux"), \
                mock.patch.dict(os.environ, {"PATH": stub + os.pathsep + os.environ["PATH"],
                                             "PLAIN_CRED": "synthetic-log-secret"}):
            rc, doc, err = self.cli_json("log")
        self.assertEqual((rc, err), (1, ""))
        self.assertEqual(doc["error"], "journalctl exited 7: retry [REDACTED]")

    def test_linux_journal_scrubs_token_env_even_with_an_invalid_config(self):
        os.makedirs(self.cfgdir, exist_ok=True)
        with open(self.cfg, "w") as f:  # invalid: unsupported version, but it still names the token variable
            json.dump({"version": 99, "source": {"store": self.src}, "targets": [self.target("alpha", "tA", [], token={"env": "PLAIN_CRED"})]}, f)
        jc = os.path.join(self.stub, "journalctl")
        with open(jc, "w") as f:
            f.write("#!/usr/bin/env python3\nimport os\nprint('LEAK' if 'PLAIN_CRED' in os.environ else 'scrubbed')\n")
        os.chmod(jc, 0o755)
        with mock.patch.object(schedule, "platform", return_value="linux"), \
                mock.patch.dict(os.environ, {"PATH": self.stub + os.pathsep + os.environ["PATH"],
                                             "PLAIN_CRED": "synthetic-log-secret"}):
            rc, doc, err = self.cli_json("log")
        self.assertEqual((rc, err, doc["lines"]), (0, "", ["scrubbed"]))

    def test_linux_journal_error_is_redacted_before_truncation(self):
        # The token straddles the start of the kept tail: truncating first would leak its end.
        self.write_config([self.target("alpha", "tA", ["a"], token={"env": "PLAIN_CRED"})])
        jc = os.path.join(self.stub, "journalctl")
        with open(jc, "w") as f:
            f.write("#!/usr/bin/env python3\nimport sys\n"
                    "print('synthetic-log-secret' + 'y' * 290, file=sys.stderr)\nsys.exit(7)\n")
        os.chmod(jc, 0o755)
        with mock.patch.object(schedule, "platform", return_value="linux"), \
                mock.patch.dict(os.environ, {"PATH": self.stub + os.pathsep + os.environ["PATH"],
                                             "PLAIN_CRED": "synthetic-log-secret"}):
            rc, doc, err = self.cli_json("log")
        self.assertEqual((rc, err), (1, ""))
        self.assertNotIn("secret", doc["error"])
        self.assertTrue(doc["error"].startswith("journalctl exited 7: "))

    def test_lines_option_and_text_mode(self):
        self.write_log("a\nb\nc\n")
        rc, doc, _ = self.cli_json("log", "--lines", "2")
        self.assertEqual((rc, doc["lines"]), (0, ["b", "c"]))
        rc, out, err = self.cli("log", "--lines", "2")
        self.assertEqual((rc, out, err), (0, "b\nc\n", ""))

    def test_lines_out_of_range_is_a_usage_error_and_reads_nothing(self):
        self.write_log("a\n")
        for bad in ("0", "501", "-1", "x"):
            with mock.patch.object(schedule, "log_tail") as tail:
                rc, out, err = self.cli("log", "--lines", bad)
                self.assertEqual((rc, out), (2, ""), bad)
                self.assertIn("--lines", err)
                tail.assert_not_called()
            rc, doc, _ = self.cli_json("log", "--lines", bad)
            self.assertEqual((rc, doc["ok"], doc["contract"]), (2, False, 1))
        self.assertEqual(self.cli_json("log", "--lines", "500")[0], 0)
        self.assertEqual(self.cli_json("log", "--lines", "1")[1]["lines"], ["a"])

    def test_missing_log_is_ok_and_empty(self):
        rc, doc, _ = self.cli_json("log")
        self.assertEqual((rc, doc), (0, {"contract": 1, "ok": True, "lines": [], "source": self.path}))
        rc, out, err = self.cli("log")
        self.assertEqual((rc, err), (0, ""))
        self.assertIn("no log yet", out)
        self.assertIn(self.path, out)

    def test_unreadable_log_is_a_failure(self):
        os.makedirs(self.path)  # a directory: exists but cannot be read
        rc, doc, _ = self.cli_json("log")
        self.assertEqual((rc, doc["ok"]), (1, False))
        self.assertIn("cannot read", doc["error"])

    def test_redacts_configured_tokens_and_strips_control_characters(self):
        self.write_log("push env-token-A done\nBearer abc123\nkeep\ttab \x1b[31mred\x07\x00 x\r\n")
        rc, doc, _ = self.cli_json("log")
        self.assertEqual(rc, 0)
        self.assertEqual(doc["lines"], ["push [REDACTED] done", "Bearer [REDACTED]", "keep\ttab [31mred x"])
        rc, out, _ = self.cli("log")
        self.assertNotIn("env-token-A", out)
        self.assertNotIn("\x1b", out)

    def test_no_config_still_shows_the_log_with_bearer_redaction(self):
        os.remove(self.cfg)
        self.write_log("Bearer zzz\nok\n")
        rc, doc, _ = self.cli_json("log")
        self.assertEqual((rc, doc["lines"]), (0, ["Bearer [REDACTED]", "ok"]))

    def test_linux_reads_the_user_journal(self):
        jc = os.path.join(self.stub, "journalctl")
        with open(jc, "w") as f:
            f.write("#!/bin/sh\necho \"$@\" > '%s.argv'\necho journal env-token-B\n" % jc)
        os.chmod(jc, 0o755)
        with mock.patch.object(schedule, "platform", return_value="linux"), \
                mock.patch.dict(os.environ, {"PATH": self.stub + os.pathsep + os.environ["PATH"]}):
            rc, doc, _ = self.cli_json("log", "--lines", "7")
        self.assertEqual((rc, doc["lines"], doc["source"]),
                         (0, ["journal [REDACTED]"], "journalctl --user -u engram-bridge.service"))
        with open(jc + ".argv") as f:
            self.assertEqual(f.read().split(), ["--user", "-u", "engram-bridge.service", "-n", "7", "--no-pager"])

    def test_existing_commands_unchanged(self):
        rc, doc, _ = self.cli_json("version")
        self.assertEqual((rc, sorted(doc)), (0, ["contract", "supported_engram", "version"]))
