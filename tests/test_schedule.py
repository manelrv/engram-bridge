import json
import os
import plistlib
import stat
import sys
import unittest
from unittest import mock

from engram_bridge import schedule
from tests.support import Base

TOOL = r'''#!/usr/bin/env python3
import os, sys
open(os.path.join(os.environ["STUB_DIR"], "tools.log"), "a").write(os.path.basename(sys.argv[0]) + " " + " ".join(sys.argv[1:]) + "\n")
open(os.path.join(os.environ["STUB_DIR"], "tools.env"), "a").write(" ".join(sorted(os.environ)) + "\n")
rc = 0
fail = os.environ.get("STUB_FAIL", "")
line = " ".join(sys.argv[1:])
if any(f and f in line for f in fail.split("|")):
    sys.stderr.write("boom\n")
    rc = 1
sys.exit(rc)
'''
BRIDGE = "#!/bin/sh\nexit 0\n"


class Sched(Base):
    plat = "linux"

    def setUp(self):
        super().setUp()
        self.home = os.path.join(self.tmp, "home")
        os.makedirs(self.home)
        for n, body in (("launchctl", TOOL), ("systemctl", TOOL), ("engram-bridge", BRIDGE)):
            p = os.path.join(self.stub, n)
            with open(p, "w") as f:
                f.write(body)
            os.chmod(p, 0o755)
        self.exe = os.path.join(self.stub, "engram-bridge")
        env = {"HOME": self.home, "PATH": self.stub + os.pathsep + os.environ["PATH"],
               "XDG_CONFIG_HOME": os.path.join(self.home, ".config")}
        p = mock.patch.dict(os.environ, env)
        p.start()
        self.addCleanup(p.stop)
        os.environ.pop("STUB_FAIL", None)
        q = mock.patch.object(schedule, "platform", lambda: self.plat)
        q.start()
        self.addCleanup(q.stop)
        r = mock.patch.object(sys, "argv", ["pytest"])
        r.start()
        self.addCleanup(r.stop)
        self.write_config()

    def tools(self):
        try:
            with open(os.path.join(self.stub, "tools.log")) as f:
                return f.read().splitlines()
        except FileNotFoundError:
            return []

    def read(self, path):
        with open(path, "rb") as f:
            return f.read()

    def assert_refused_for_control_chars(self, value_env=None, cfg=None):
        before = os.listdir(self.home)
        args = ["install-schedule"] + (["--config", cfg] if cfg else [])
        with mock.patch.dict(os.environ, value_env or {}):
            rc, out, _ = self.cli(*args, "--json")
            dry_rc, _, _ = self.cli(*args, "--dry-run")
        self.assertEqual(rc, 2)
        doc = json.loads(out)
        self.assertEqual((doc["contract"], doc["ok"]), (1, False))
        self.assertIn("control character", doc["error"])
        self.assertEqual(os.listdir(self.home), before)
        self.assertEqual(self.tools(), [])
        self.assertEqual(dry_rc, 2)

    def check_control_characters_refused(self):
        self.assert_refused_for_control_chars(cfg=os.path.join(self.tmp, "a\nExecStartPre=/bin/evil.json"))
        self.assert_refused_for_control_chars(cfg=os.path.join(self.tmp, "a\tb.json"))
        self.assert_refused_for_control_chars(cfg=os.path.join(self.tmp, "a\x1bb.json"))
        hidden = os.path.join(self.tmp, "bad\t", "..", "clean.json")  # normalization would erase the tab
        self.assert_refused_for_control_chars(cfg=hidden)
        self.assert_refused_for_control_chars(value_env={"ENGRAM_BRIDGE_CONFIG": hidden})
        self.assert_refused_for_control_chars(value_env={"ENGRAM_BRIDGE_ENGRAM_BIN": self.engram + "\n"})
        self.assert_refused_for_control_chars(
            value_env={"PATH": os.environ["PATH"] + os.pathsep + "/x\ny"})

    def check_spaces_and_quotes_still_install(self):
        cfg = os.path.join(self.tmp, 'my "cfg" dir', "c d.json")
        rc, _, _ = self.cli("install-schedule", "--config", cfg)
        self.assertEqual(rc, 0)


class Darwin(Sched):
    plat = "darwin"

    def plist(self):
        return os.path.join(self.home, "Library", "LaunchAgents", "io.github.manelrv.engram-bridge.plist")

    def test_install(self):
        rc, doc, _ = self.cli_json("install-schedule", "--interval", "15")
        self.assertEqual(rc, 0)
        d = plistlib.loads(self.read(self.plist()))
        self.assertEqual(d["Label"], "io.github.manelrv.engram-bridge")
        self.assertEqual(d["ProgramArguments"], [self.exe, "run"])
        self.assertEqual(d["StartInterval"], 900)
        self.assertIs(d["RunAtLoad"], True)
        log = os.path.join(self.home, "Library", "Logs", "engram-bridge.log")
        self.assertEqual((d["StandardOutPath"], d["StandardErrorPath"]), (log, log))
        env = d["EnvironmentVariables"]
        self.assertEqual(env["PATH"].split(os.pathsep)[0], self.stub)
        self.assertEqual(env["ENGRAM_BRIDGE_CONFIG"], self.cfg)
        self.assertEqual(env["ENGRAM_BRIDGE_ENGRAM_BIN"], self.engram)
        self.assertEqual(set(env), {"PATH", "ENGRAM_BRIDGE_CONFIG", "ENGRAM_BRIDGE_ENGRAM_BIN"})
        raw = self.read(self.plist()).decode()
        for secret in ("env-token-A", "env-token-B", "hostile-token"):
            self.assertNotIn(secret, raw)
        uid = os.getuid()
        self.assertEqual(self.tools(), ["launchctl bootout gui/%d/io.github.manelrv.engram-bridge" % uid,
                                        "launchctl bootstrap gui/%d %s" % (uid, self.plist())])
        self.assertEqual(doc, {"contract": 1, "ok": True, "platform": "darwin", "files": [self.plist()],
                               "commands": ["launchctl bootout gui/%d/io.github.manelrv.engram-bridge" % uid,
                                            "launchctl bootstrap gui/%d %s" % (uid, self.plist())]})

    def test_default_interval_and_ignored_bootout_failure_and_idempotent(self):
        os.environ["STUB_FAIL"] = "bootout"
        self.assertEqual(self.cli("install-schedule")[0], 0)
        first = self.read(self.plist())
        self.assertEqual(plistlib.loads(first)["StartInterval"], 1800)
        self.assertEqual(self.cli("install-schedule")[0], 0)
        self.assertEqual(self.read(self.plist()), first)

    def test_bootstrap_failure(self):
        os.environ["STUB_FAIL"] = "bootstrap"
        rc, doc, _ = self.cli_json("install-schedule")
        self.assertEqual(rc, 1)
        self.assertIs(doc["ok"], False)

    def test_uninstall(self):
        self.cli("install-schedule")
        rc, doc, _ = self.cli_json("uninstall-schedule")
        self.assertEqual(rc, 0)
        self.assertFalse(os.path.exists(self.plist()))
        self.assertEqual(self.tools()[-1], "launchctl bootout gui/%d/io.github.manelrv.engram-bridge" % os.getuid())
        self.assertEqual((doc["platform"], doc["files"]), ("darwin", [self.plist()]))
        os.environ["STUB_FAIL"] = "bootout"
        self.assertEqual(self.cli("uninstall-schedule")[0], 0)  # already gone: idempotent

    def test_dry_run(self):
        rc, out, _ = self.cli("install-schedule", "--dry-run")
        self.assertEqual(rc, 0)
        self.assertIn("StartInterval", out)
        self.assertIn("launchctl bootstrap", out)
        rc, doc, _ = self.cli_json("install-schedule", "--dry-run")
        self.assertIs(doc["dry_run"], True)
        self.assertFalse(os.path.exists(self.plist()))
        self.assertFalse(os.path.exists(os.path.join(self.home, "Library")))
        self.cli("uninstall-schedule", "--dry-run")
        self.assertEqual(self.tools(), [])
        self.cli("install-schedule")
        self.cli("uninstall-schedule", "--dry-run")
        self.assertTrue(os.path.exists(self.plist()))

    def test_doctor_check(self):
        def status():
            rc, doc, _ = self.cli_json("doctor")
            return {c["id"]: c for c in doc["checks"]}["schedule.installed"]["status"]
        self.assertEqual(status(), "warn")
        self.cli("install-schedule")
        self.assertEqual(status(), "ok")
        self.assertIn("launchctl print gui/%d/io.github.manelrv.engram-bridge" % os.getuid(), self.tools())
        os.environ["STUB_FAIL"] = "print"
        self.assertEqual(status(), "warn")

    def test_tool_runner_never_sees_engram_or_token_variables(self):
        self.write_config([self.target("alpha", "tA", ["a"], token={"env": "MY_PLAIN_TOKEN_VAR"})])
        os.environ["MY_PLAIN_TOKEN_VAR"] = "plain-token"
        self.addCleanup(os.environ.pop, "MY_PLAIN_TOKEN_VAR", None)
        self.cli("install-schedule")
        self.cli("doctor")
        self.cli("uninstall-schedule")
        with open(os.path.join(self.stub, "tools.env")) as f:
            lines = f.read().splitlines()
        self.assertGreaterEqual(len(lines), 4)
        for line in lines:
            names = line.split()
            self.assertEqual([n for n in names if n.startswith("ENGRAM_")], [], line)
            self.assertNotIn("MY_PLAIN_TOKEN_VAR", names, line)
            self.assertIn("PATH", names)

    def test_control_characters_are_refused_and_nothing_is_written(self):
        self.check_control_characters_refused()

    def test_spaces_and_quotes_in_values_still_install(self):
        self.check_spaces_and_quotes_still_install()


class Linux(Sched):
    def unit(self, n):
        return os.path.join(self.home, ".config", "systemd", "user", n)

    def test_install(self):
        rc, doc, _ = self.cli_json("install-schedule", "--interval", "45")
        self.assertEqual(rc, 0)
        svc = self.read(self.unit("engram-bridge.service")).decode()
        tim = self.read(self.unit("engram-bridge.timer")).decode()
        self.assertIn("Type=oneshot", svc)
        self.assertIn('ExecStart="%s" run' % self.exe, svc)
        self.assertIn('Environment="ENGRAM_BRIDGE_CONFIG=%s"' % self.cfg, svc)
        self.assertIn('Environment="ENGRAM_BRIDGE_ENGRAM_BIN=%s"' % self.engram, svc)
        self.assertIn('Environment="PATH=%s' % self.stub, svc)
        for secret in ("env-token-A", "env-token-B", "hostile-token"):
            self.assertNotIn(secret, svc + tim)
        for line in ("OnBootSec=2min", "OnUnitActiveSec=45min", "Persistent=true", "WantedBy=timers.target"):
            self.assertIn(line, tim)
        self.assertEqual(self.tools(), ["systemctl --user daemon-reload",
                                        "systemctl --user enable --now engram-bridge.timer"])
        self.assertEqual(doc["files"], [self.unit("engram-bridge.service"), self.unit("engram-bridge.timer")])
        self.assertEqual((doc["platform"], doc["ok"], doc["commands"]),
                         ("linux", True, ["systemctl --user daemon-reload",
                                          "systemctl --user enable --now engram-bridge.timer"]))

    def test_idempotent_and_failure(self):
        self.cli("install-schedule")
        a = self.read(self.unit("engram-bridge.timer"))
        self.assertEqual(self.cli("install-schedule")[0], 0)
        self.assertEqual(self.read(self.unit("engram-bridge.timer")), a)
        os.environ["STUB_FAIL"] = "enable"
        self.assertEqual(self.cli("install-schedule")[0], 1)

    def test_uninstall(self):
        self.cli("install-schedule")
        rc, _, _ = self.cli("uninstall-schedule")
        self.assertEqual(rc, 0)
        self.assertFalse(os.path.exists(self.unit("engram-bridge.service")))
        self.assertFalse(os.path.exists(self.unit("engram-bridge.timer")))
        self.assertEqual(self.tools()[-2:], ["systemctl --user disable --now engram-bridge.timer",
                                             "systemctl --user daemon-reload"])
        os.environ["STUB_FAIL"] = "disable"
        self.assertEqual(self.cli("uninstall-schedule")[0], 0)

    def test_dry_run(self):
        rc, out, _ = self.cli("install-schedule", "--dry-run")
        self.assertEqual(rc, 0)
        self.assertIn("OnUnitActiveSec=30min", out)
        self.assertIn("systemctl --user enable --now", out)
        self.assertFalse(os.path.exists(os.path.join(self.home, ".config")))
        self.assertEqual(self.tools(), [])

    def test_doctor_check(self):
        def status():
            rc, doc, _ = self.cli_json("doctor")
            return {c["id"]: c for c in doc["checks"]}["schedule.installed"]["status"]
        self.assertEqual(status(), "warn")
        self.cli("install-schedule")
        self.assertEqual(status(), "ok")
        self.assertIn("systemctl --user is-enabled engram-bridge.timer", self.tools())
        os.environ["STUB_FAIL"] = "is-enabled"
        self.assertEqual(status(), "warn")

    def test_control_characters_are_refused_and_nothing_is_written(self):
        self.check_control_characters_refused()

    def test_spaces_and_quotes_in_values_still_install(self):
        self.check_spaces_and_quotes_still_install()


class Common(Sched):
    def test_interval_bounds(self):
        for bad in ("4", "1441", "x", "0"):
            rc, _, err = self.cli("install-schedule", "--interval", bad)
            self.assertEqual(rc, 2, bad)
        self.assertFalse(os.path.exists(os.path.join(self.home, ".config")))
        for good in ("5", "1440"):
            self.assertEqual(self.cli("install-schedule", "--interval", good)[0], 0)

    def test_unsupported_platform(self):
        self.plat = "win32"
        for cmd in ("install-schedule", "uninstall-schedule"):
            rc, doc, _ = self.cli_json(cmd)
            self.assertEqual(rc, 2)
            self.assertIn("not supported", doc["error"])
        self.assertEqual(self.tools(), [])
        rc, doc, _ = self.cli_json("doctor")
        self.assertEqual({c["id"]: c for c in doc["checks"]}["schedule.installed"]["status"], "warn")

    def test_missing_executable(self):
        os.remove(self.exe)
        os.environ["PATH"] = self.stub
        rc, doc, _ = self.cli_json("install-schedule")
        self.assertEqual(rc, 2)
        self.assertEqual(self.tools(), [])


if __name__ == "__main__":
    unittest.main()
