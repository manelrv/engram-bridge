import copy
import json
import os
import stat
import unittest
from unittest import mock

from engram_bridge import config
from engram_bridge.errors import ConfigError, SafetyError
from tests.support import Base


class Validate(Base):
    def raw(self):
        return {"version": 1, "source": {"store": self.src},
                "targets": [self.target("alpha", "tA", ["a"]), self.target("beta", "tB", ["b"])]}

    def test_valid(self):
        c = config.validate(self.raw())
        self.assertEqual(c.source, self.src)
        self.assertEqual([t.name for t in c.targets], ["alpha", "beta"])
        self.assertEqual(c.targets[0].projects, ["a"])
        self.assertEqual(c.targets[0].token, {"env": "ENGRAM_BRIDGE_TOKEN_A"})

    def test_tilde_expansion(self):
        r = self.raw()
        r["source"]["store"] = "~/x-src"
        self.assertEqual(config.validate(r).source, os.path.expanduser("~/x-src"))

    def test_invalid_values_are_config_errors(self):
        def mut(f):
            r = self.raw()
            f(r)
            return r
        cases = {
            "version": mut(lambda r: r.update(version=2)),
            "no source": mut(lambda r: r.pop("source")),
            "relative store": mut(lambda r: r["targets"][0].update(store="rel/dir")),
            "target name": mut(lambda r: r["targets"][0].update(name="Bad Name")),
            "dup target": mut(lambda r: r["targets"][1].update(name="alpha")),
            "server http remote": mut(lambda r: r["targets"][0].update(server="http://evil.example")),
            "server junk": mut(lambda r: r["targets"][0].update(server="ftp://x")),
            "project traversal": mut(lambda r: r["targets"][0].update(projects=["../x"])),
            "project empty": mut(lambda r: r["targets"][0].update(projects=[""])),
            "project dup": mut(lambda r: r["targets"][0].update(projects=["a", "a"])),
            "token two keys": mut(lambda r: r["targets"][0].update(token={"env": "A", "keychain": {"service": "s"}})),
            "token env name": mut(lambda r: r["targets"][0].update(token={"env": "bad name"})),
            "token keychain no service": mut(lambda r: r["targets"][0].update(token={"keychain": {}})),
            "token secret_tool empty": mut(lambda r: r["targets"][0].update(token={"secret_tool": {"attributes": {}}})),
        }
        for label, raw in cases.items():
            with self.subTest(label), self.assertRaises(ConfigError):
                config.validate(raw)

    def test_labs_http_servers_allowed_without_token(self):
        for s in ("http://127.0.0.1:18080", "http://localhost:8080"):
            r = self.raw()
            r["targets"][0]["server"] = s
            r["targets"][0].pop("token")
            config.validate(r)

    def test_http_server_with_token_rejected(self):
        # Engram refuses to send a bearer token over plain http, even to localhost.
        for s in ("http://127.0.0.1:18080", "http://localhost:8080"):
            for token in ({"env": "X"}, {"keychain": {"service": "s"}}, {"secret_tool": {"attributes": {"a": "b"}}}):
                r = self.raw()
                r["targets"][0].update(server=s, token=token)
                with self.subTest(s=s, token=token), self.assertRaises(ConfigError) as cm:
                    config.validate(r)
                self.assertIn("https://", str(cm.exception))
                self.assertIn("alpha", str(cm.exception))
        r = self.raw()
        r["targets"][0].update(server="https://x.example", token={"env": "X"})
        config.validate(r)

    def test_null_or_omitted_token(self):
        r = self.raw()
        r["targets"][0]["token"] = None
        del r["targets"][1]["token"]
        c = config.validate(r)
        self.assertIsNone(c.targets[0].token)
        self.assertIsNone(c.targets[1].token)

    def test_project_in_two_targets_rejected(self):
        r = self.raw()
        r["targets"][1]["projects"] = ["a"]
        with self.assertRaises(ConfigError) as cm:
            config.validate(r)
        self.assertIn("a", str(cm.exception))

    def test_aliased_stores_are_safety_refusals(self):
        link = os.path.join(self.tmp, "link")
        os.symlink(self.src, link)
        r = self.raw()
        r["targets"][0]["store"] = link
        with self.assertRaises(SafetyError):
            config.validate(r)
        r = self.raw()
        r["targets"][1]["store"] = self.stores["tA"]
        with self.assertRaises(SafetyError):
            config.validate(r)


class Paths(Base):
    def test_precedence(self):
        self.assertEqual(config.config_path("/x/c.json"), "/x/c.json")
        self.assertEqual(config.config_path(None), self.cfg)
        with mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": "/xdg"}):
            del os.environ["ENGRAM_BRIDGE_CONFIG"]
            self.assertEqual(config.config_path(None), "/xdg/engram-bridge/config.json")
            del os.environ["XDG_CONFIG_HOME"]
            self.assertEqual(config.config_path(None),
                             os.path.expanduser("~/.config/engram-bridge/config.json"))

    def test_load_missing_and_malformed(self):
        with self.assertRaises(ConfigError):
            config.load(self.cfg)
        os.makedirs(self.cfgdir)
        with open(self.cfg, "w") as f:
            f.write("{not json")
        with self.assertRaises(ConfigError):
            config.load(self.cfg)


class Save(Base):
    def test_atomic_save_perms(self):
        raw = {"version": 1, "source": {"store": self.src}, "targets": []}
        config.save(self.cfg, raw)
        self.assertEqual(stat.S_IMODE(os.stat(self.cfg).st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(os.stat(self.cfgdir).st_mode), 0o700)
        self.assertEqual(os.listdir(self.cfgdir), ["config.json"])
        with open(self.cfg) as f:
            self.assertEqual(json.load(f), raw)

    def test_failed_save_keeps_original_and_leaves_no_temp(self):
        raw = {"version": 1, "source": {"store": self.src}, "targets": []}
        config.save(self.cfg, raw)
        with mock.patch("os.replace", side_effect=OSError("boom")), self.assertRaises(OSError):
            config.save(self.cfg, dict(raw, targets=[1]))
        self.assertEqual(os.listdir(self.cfgdir), ["config.json"])
        with open(self.cfg) as f:
            self.assertEqual(json.load(f), raw)

    def test_save_tightens_existing_file_mode(self):
        os.makedirs(self.cfgdir)
        with open(self.cfg, "w") as f:
            f.write("{}")
        os.chmod(self.cfg, 0o644)
        config.save(self.cfg, {"version": 1})
        self.assertEqual(stat.S_IMODE(os.stat(self.cfg).st_mode), 0o600)


if __name__ == "__main__":
    unittest.main()
