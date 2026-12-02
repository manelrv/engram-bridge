import json
import os
import stat
import unittest

from engram_bridge import __version__
from tests.support import Base, status_out


class Init(Base):
    def test_init_creates_private_config(self):
        rc, out, _ = self.cli("init", "--source", self.src)
        self.assertEqual(rc, 0)
        self.assertEqual(stat.S_IMODE(os.stat(self.cfg).st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(os.stat(self.cfgdir).st_mode), 0o700)
        with open(self.cfg) as f:
            self.assertEqual(json.load(f), {"version": 1, "source": {"store": self.src}, "targets": []})

    def test_init_refuses_to_overwrite(self):
        self.write_config()
        with open(self.cfg, "rb") as f:
            before = f.read()
        rc, _, err = self.cli("init", "--source", self.src)
        self.assertEqual(rc, 2)
        self.assertIn("exists", err)
        with open(self.cfg, "rb") as f:
            self.assertEqual(f.read(), before)

    def test_init_config_flag_and_relative_source(self):
        p = os.path.join(self.tmp, "other", "c.json")
        self.assertEqual(self.cli("--config", p, "init", "--source", "rel")[0], 0)
        with open(p) as f:
            self.assertEqual(json.load(f)["source"]["store"], os.path.abspath("rel"))

    def test_init_tilde_source_kept(self):
        self.cli("init", "--source", "~/.engram")
        with open(self.cfg) as f:
            self.assertEqual(json.load(f)["source"]["store"], "~/.engram")


class TargetCmds(Base):
    def setUp(self):
        super().setUp()
        self.cli("init", "--source", self.src)

    def load(self):
        with open(self.cfg) as f:
            return json.load(f)

    def add(self, name="alpha", kind="tA", *extra):
        return self.cli("target", "add", name, "--store", self.stores[kind], "--server", self.SERVERS[kind], *extra)

    def test_add_variants(self):
        self.assertEqual(self.add("alpha", "tA", "--token-keychain", "svc/alpha")[0], 0)
        self.assertEqual(self.add("beta", "tB", "--token-env", "MY_VAR")[0], 0)
        t = self.load()["targets"]
        self.assertEqual(t[0]["token"], {"keychain": {"service": "svc/alpha"}})
        self.assertEqual(t[1]["token"], {"env": "MY_VAR"})
        self.assertEqual(t[0]["projects"], [])

    def test_add_secret_tool_and_none(self):
        self.assertEqual(self.add("alpha", "tA", "--token-secret-tool", "service=engram-bridge", "target=alpha")[0], 0)
        self.assertEqual(self.load()["targets"][0]["token"],
                         {"secret_tool": {"attributes": {"service": "engram-bridge", "target": "alpha"}}})
        self.assertEqual(self.add("beta", "tB")[0], 0)
        self.assertNotIn("token", self.load()["targets"][1])

    def test_add_rejections_leave_config_unchanged(self):
        self.add()
        before = self.load()
        for args in (("alpha", "tB"),  # duplicate name
                     ("Bad Name", "tB")):
            rc, _, _ = self.add(*args)
            self.assertEqual(rc, 2, args)
        rc, _, _ = self.cli("target", "add", "gamma", "--store", self.stores["tB"], "--server", "http://evil.example")
        self.assertEqual(rc, 2)
        rc, _, _ = self.cli("target", "add", "gamma", "--store", self.stores["tB"], "--server", "https://x.example",
                            "--token-env", "A", "--token-keychain", "s")
        self.assertEqual(rc, 2)
        rc, _, _ = self.cli("target", "add", "gamma", "--store", self.stores["tB"], "--server", "https://x.example",
                            "--token-secret-tool", "novalue")
        self.assertEqual(rc, 2)
        self.assertEqual(self.load(), before)

    def test_add_aliased_store_is_safety_refusal(self):
        rc, _, _ = self.cli("target", "add", "x", "--store", self.src, "--server", "https://x.example")
        self.assertEqual(rc, 3)
        self.assertEqual(self.load()["targets"], [])

    def test_remove(self):
        self.add()
        self.assertEqual(self.cli("target", "remove", "alpha")[0], 0)
        self.assertEqual(self.load()["targets"], [])
        self.assertTrue(os.path.isdir(self.stores["tA"]))
        self.assertEqual(self.cli("target", "remove", "alpha")[0], 2)


class ListAddRemove(Base):
    def setUp(self):
        super().setUp()
        self.write_config()

    def load(self):
        with open(self.cfg) as f:
            return json.load(f)

    def test_list_json_and_human(self):
        rc, doc, _ = self.cli_json("list")
        self.assertEqual(rc, 0)
        self.assertEqual(doc, {"contract": 1, "targets": [
            {"name": "alpha", "server": "https://a.example", "projects": ["a"]},
            {"name": "beta", "server": "https://b.example", "projects": ["b"]}]})
        _, out, _ = self.cli("list")
        self.assertIn("alpha", out)
        self.assertIn("a", out)

    def test_add_enrolls_in_target_store_and_saves(self):
        self.set("tA cloud status --project newp", status_out("x", False))
        rc, _, _ = self.cli("add", "newp", "--target", "alpha")
        self.assertEqual(rc, 0)
        self.assertEqual(self.load()["targets"][0]["projects"], ["a", "newp"])
        enroll = [r for r in self.log() if r["argv"][:2] == ["cloud", "enroll"]]
        self.assertEqual([(r["kind"], r["argv"], r["token"]) for r in enroll],
                         [("tA", ["cloud", "enroll", "newp"], "env-token-A")])
        self.assertEqual([r["token"] for r in self.calls("src")], [None])

    def test_add_refusals_change_nothing(self):
        before = self.load()
        cases = {}
        # source cloud enrolled
        self.set("src cloud status --project p", status_out("x", True))
        cases["source enrolled"] = ("p", "alpha")
        # unknown source enrollment
        self.set("src cloud status --project q", "nothing")
        cases["unknown"] = ("q", "alpha")
        # belongs to other target
        cases["other target"] = ("b", "alpha")
        for label, (p, t) in cases.items():
            rc, _, _ = self.cli("add", p, "--target", t)
            self.assertEqual(rc, 3, label)
        self.set("tA cloud status", status_out("https://wrong.example"))
        self.assertEqual(self.cli("add", "r", "--target", "alpha")[0], 3)
        self.assertEqual(self.load(), before)
        self.assertEqual([r for r in self.log() if r["argv"][:2] == ["cloud", "enroll"]], [])

    def test_add_missing_token_refused(self):
        del os.environ["ENGRAM_BRIDGE_TOKEN_A"]
        self.assertEqual(self.cli("add", "r", "--target", "alpha")[0], 3)
        self.assertEqual(self.calls("tA"), [])

    def test_add_usage_errors(self):
        self.assertEqual(self.cli("add", "../x", "--target", "alpha")[0], 2)
        self.assertEqual(self.cli("add", "r", "--target", "nope")[0], 2)
        self.assertEqual(self.cli("add", "r")[0], 2)
        self.assertEqual(self.log(), [])

    def test_add_already_listed_is_noop_success(self):
        self.assertEqual(self.cli("add", "a", "--target", "alpha")[0], 0)
        self.assertEqual(self.load()["targets"][0]["projects"], ["a"])

    def test_enroll_failure_exits_1_and_saves_nothing(self):
        self.set("tA cloud enroll", "nope", rc=1)
        before = self.load()
        self.assertEqual(self.cli("add", "r", "--target", "alpha")[0], 1)
        self.assertEqual(self.load(), before)

    def test_remove(self):
        self.assertEqual(self.cli("remove", "a")[0], 0)
        self.assertEqual(self.load()["targets"][0]["projects"], [])
        self.assertEqual(self.log(), [])
        self.assertEqual(self.cli("remove", "a")[0], 2)


class Status(Base):
    def test_status_shape_never_run_and_after_run(self):
        self.write_config()
        rc, doc, _ = self.cli_json("status")
        self.assertEqual(rc, 0)
        self.assertEqual(doc, {"contract": 1, "targets": [
            {"name": "alpha", "projects": [{"name": "a", "last_run": None}]},
            {"name": "beta", "projects": [{"name": "b", "last_run": None}]}]})
        self.assertEqual(self.log(), [])
        self.cli("run")
        _, doc, _ = self.cli_json("status")
        lr = doc["targets"][0]["projects"][0]["last_run"]
        self.assertEqual(set(lr), {"time", "ok", "imported", "updated", "skipped", "pending_remirror", "error"})
        self.assertEqual((lr["ok"], lr["imported"], lr["skipped"], lr["error"]), (True, 3, 1, None))
        self.assertRegex(lr["time"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d[+-]\d\d:\d\d$")
        _, out, _ = self.cli("status")
        self.assertIn("alpha", out)

    def test_corrupt_state_is_treated_as_empty(self):
        self.write_config()
        with open(os.path.join(self.cfgdir, "state.json"), "w") as f:
            f.write("{nope")
        _, doc, _ = self.cli_json("status")
        self.assertIsNone(doc["targets"][0]["projects"][0]["last_run"])


class Misc(Base):
    def test_version(self):
        rc, doc, _ = self.cli_json("version")
        self.assertEqual(rc, 0)
        self.assertEqual(doc["contract"], 1)
        self.assertEqual(doc["version"], __version__)
        self.assertEqual(doc["supported_engram"], ">=3.7,<4")
        _, out, _ = self.cli("version")
        self.assertIn(__version__, out)

    def test_usage_errors_exit_2(self):
        self.assertEqual(self.cli()[0], 2)
        self.assertEqual(self.cli("bogus")[0], 2)
        self.assertEqual(self.cli("run", "--nope")[0], 2)

    def test_missing_config_exit_2_with_json_error(self):
        rc, doc, _ = self.cli_json("list")
        self.assertEqual(rc, 2)
        self.assertEqual((doc["contract"], doc["ok"]), (1, False))
        self.assertIn("init", doc["error"])

    def test_config_flag_overrides_env_and_flag_position(self):
        self.write_config()
        os.environ["ENGRAM_BRIDGE_CONFIG"] = "/nonexistent/c.json"
        self.assertEqual(self.cli("list", "--config", self.cfg)[0], 0)
        self.assertEqual(self.cli("--config", self.cfg, "--json", "list")[0], 0)
        self.assertEqual(self.cli("list", "--json", "--config", self.cfg)[0], 0)

    def test_json_suppresses_human_output(self):
        self.write_config()
        rc, out, err = self.cli("run", "--json")
        json.loads(out)
        self.assertEqual(err, "")


if __name__ == "__main__":
    unittest.main()
