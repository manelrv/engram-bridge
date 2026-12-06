import io
import json
import os
import stat
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest import mock

from engram_bridge import __version__, cli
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
        self.assertEqual(self.cli("--config", p, "init", "--source", os.path.relpath(self.src))[0], 0)
        with open(p) as f:
            self.assertEqual(json.load(f)["source"]["store"], self.src)

    def test_init_tilde_source_kept(self):
        os.makedirs(os.path.join(os.environ["HOME"], ".engram"))
        open(os.path.join(os.environ["HOME"], ".engram", "engram.db"), "w").close()
        self.cli("init", "--source", "~/.engram")
        with open(self.cfg) as f:
            self.assertEqual(json.load(f)["source"]["store"], "~/.engram")


class InitGuards(Base):
    """L77: explicit empty paths are usage errors; init needs an initialized Engram store; text output unchanged."""

    def test_init_with_an_explicit_source_prints_only_the_created_line(self):
        rc, out, _ = self.cli("init", "--source", self.src)
        self.assertEqual((rc, out), (0, "created %s\n" % self.cfg))

    def test_explicit_empty_source_and_store_are_usage_errors(self):
        rc, _, err = self.cli("init", "--source=")
        self.assertEqual(rc, 2)
        self.assertIn("--source must not be empty", err)
        self.assertFalse(os.path.exists(self.cfg))
        rc, doc, _ = self.cli_json("init", "--source=")
        self.assertEqual((rc, doc["ok"]), (2, False))
        self.assertFalse(os.path.exists(self.cfg))
        self.cli("init", "--source", self.src)
        with open(self.cfg, "rb") as f:
            before = f.read()
        for args in (("--store=",), ("--store", "")):
            rc, _, err = self.cli("target", "add", "alpha", "--server", self.SERVERS["tA"], "--token-env", "V", *args)
            self.assertEqual(rc, 2)
            self.assertIn("--store must not be empty", err)
        rc, doc, _ = self.cli_json("target", "add", "alpha", "--server", self.SERVERS["tA"], "--store=")
        self.assertEqual((rc, doc["ok"]), (2, False))
        with open(self.cfg, "rb") as f:
            self.assertEqual(f.read(), before)
        self.assertEqual(self.log(), [])

    def test_init_refuses_a_directory_that_is_not_an_initialized_store(self):
        empty = os.path.join(self.tmp, "empty")
        os.mkdir(empty)
        for args, env in ((("--source", empty), {}), ((), {"ENGRAM_DATA_DIR": empty}),
                          (("--source", os.path.join(self.tmp, "missing")), {})):
            with mock.patch.dict(os.environ, env):
                rc, out, err = self.cli("init", *args)
            self.assertEqual((rc, out), (2, ""))
            self.assertIn("not an initialized Engram store (no engram.db)", err)
            self.assertFalse(os.path.exists(self.cfg))
        rc, doc, _ = self.cli_json("init", "--source", empty)
        self.assertEqual((rc, doc["ok"]), (2, False))
        self.assertFalse(os.path.exists(self.cfg))


class Defaults(Base):
    """S13.2: `init` without --source and `target add` without --store use the documented defaults."""

    def load(self):
        with open(self.cfg) as f:
            return json.load(f)

    def test_init_without_source_uses_engram_data_dir_and_says_so(self):
        with mock.patch.dict(os.environ, {"ENGRAM_DATA_DIR": self.src}):
            rc, out, _ = self.cli("init")
        self.assertEqual(rc, 0)
        self.assertEqual(self.load()["source"]["store"], self.src)
        self.assertIn(self.src, out)

    def test_init_without_source_or_env_uses_home_engram_and_says_so(self):
        with mock.patch.dict(os.environ):
            os.environ.pop("ENGRAM_DATA_DIR")
            os.makedirs(os.path.join(os.environ["HOME"], ".engram"))
            open(os.path.join(os.environ["HOME"], ".engram", "engram.db"), "w").close()
            rc, out, _ = self.cli("init")
        self.assertEqual(rc, 0)
        self.assertEqual(self.load()["source"]["store"], "~/.engram")
        self.assertIn("~/.engram", out)

    def test_init_default_is_reported_in_json_and_explicit_source_wins(self):
        with mock.patch.dict(os.environ, {"ENGRAM_DATA_DIR": self.src}):
            rc, doc, _ = self.cli_json("init")
            self.assertEqual((rc, doc["ok"], doc["source"]), (0, True, self.src))
        other = self.stores["tA"]
        open(os.path.join(other, "engram.db"), "w").close()
        os.remove(self.cfg)
        with mock.patch.dict(os.environ, {"ENGRAM_DATA_DIR": self.src}):
            self.assertEqual(self.cli("init", "--source", other)[0], 0)
        self.assertEqual(self.load()["source"]["store"], other)

    def test_init_without_source_still_refuses_to_overwrite(self):
        self.write_config()
        with open(self.cfg, "rb") as f:
            before = f.read()
        rc, _, err = self.cli("init")
        self.assertEqual(rc, 2)
        self.assertIn("exists", err)
        with open(self.cfg, "rb") as f:
            self.assertEqual(f.read(), before)

    def test_target_add_without_store_uses_home_engram_name(self):
        self.cli("init", "--source", self.src)
        self.set(".engram-alpha cloud status", status_out(self.SERVERS["tA"]))
        self.set(".engram-alpha cloud config", "ok\n")
        rc, _, _ = self.cli("target", "add", "alpha", "--server", self.SERVERS["tA"], "--token-env", "MY_VAR")
        self.assertEqual(rc, 0)
        self.assertEqual(self.load()["targets"][0]["store"], "~/.engram-alpha")
        self.assertEqual({c["data_dir"] for c in self.log() if c["argv"][0] == "cloud"},
                         {os.path.expanduser("~/.engram-alpha")})

    def test_target_add_still_requires_a_server(self):
        self.cli("init", "--source", self.src)
        self.assertEqual(self.cli("target", "add", "alpha")[0], 2)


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

    def test_main_accepts_a_one_shot_argv_iterator(self):
        out_buf, err_buf = io.StringIO(), io.StringIO()
        with redirect_stdout(out_buf), redirect_stderr(err_buf):
            rc = cli.main(iter(["version", "--json"]))
        self.assertEqual((rc, err_buf.getvalue()), (0, ""))
        self.assertEqual(json.loads(out_buf.getvalue())["contract"], 1)

    def test_add_configures_the_target_store_cloud_without_token(self):
        self.assertEqual(self.add("alpha", "tA", "--token-env", "ENGRAM_BRIDGE_TOKEN_A")[0], 0)
        calls = self.calls("tA")
        self.assertEqual([c["argv"] for c in calls],
                         [["cloud", "config", "--server", "https://a.example"], ["cloud", "status"]])
        for c in calls:
            self.assertIsNone(c["token"])
            self.assertEqual(c["data_dir"], self.stores["tA"])
            self.assertEqual(c["no_update"], "1")
            self.assertNotIn("ENGRAM_CLOUD_SERVER", c["env_keys"])
            self.assertNotIn("ENGRAM_BRIDGE_TOKEN_A", c["env_keys"])
        self.assertEqual(self.calls("src"), [])
        self.assertEqual([c["argv"] for c in self.calls("none")], [["version"]])
        self.assertEqual(self.load()["targets"][0]["name"], "alpha")

    def test_add_no_configure_store_skips_engram(self):
        self.assertEqual(self.add("alpha", "tA", "--no-configure-store")[0], 0)
        self.assertEqual([r["argv"] for r in self.log()], [["version"]])  # only the version gate
        self.assertEqual(self.load()["targets"][0]["server"], "https://a.example")

    def test_add_requires_exact_server_line_after_configuring(self):
        for out in ("Server: https://other.example\n", "Server: https://a.example \n", "no server line\n",
                    "Server: https://a.example\nServer: https://a.example\n"):
            self.set("tA cloud status", out)
            rc, _, err = self.add()
            self.assertEqual(rc, 3, out)
            self.assertIn("alpha", err)
            self.assertEqual(self.load()["targets"], [], out)

    def test_add_configure_failure_saves_nothing(self):
        self.set("tA cloud config", "boom", rc=1)
        rc, _, err = self.add()
        self.assertEqual(rc, 3)
        self.assertEqual(self.load()["targets"], [])
        self.assertEqual([c["argv"][:2] for c in self.calls("tA")], [["cloud", "config"]])

    def test_add_http_server_with_token_rejected_before_any_engram_call(self):
        for flag in (("--token-env", "X"), ("--token-keychain", "s"), ("--token-secret-tool", "a=b")):
            rc, _, err = self.cli("target", "add", "gamma", "--store", self.stores["tB"],
                                  "--server", "http://127.0.0.1:18080", *flag)
            self.assertEqual(rc, 2, flag)
            self.assertIn("https://", err)
        self.assertEqual(self.log(), [])
        self.assertEqual(self.load()["targets"], [])
        rc, _, _ = self.cli("target", "add", "gamma", "--store", self.stores["tB"],
                            "--server", "http://127.0.0.1:18080", "--no-configure-store")
        self.assertEqual(rc, 0)

    def test_add_keychain_account(self):
        self.assertEqual(self.add("alpha", "tA", "--token-keychain", "svc/alpha", "--token-keychain-account", "bob")[0], 0)
        self.assertEqual(self.add("beta", "tB", "--token-keychain", "svc/beta")[0], 0)
        t = self.load()["targets"]
        self.assertEqual(t[0]["token"], {"keychain": {"service": "svc/alpha", "account": "bob"}})
        self.assertEqual(t[1]["token"], {"keychain": {"service": "svc/beta"}})

    def test_add_keychain_account_needs_keychain(self):
        before = self.load()
        for extra in (("--token-env", "X"), ()):
            rc, _, err = self.add("alpha", "tA", *extra, "--token-keychain-account", "bob")
            self.assertEqual(rc, 2, extra)
            self.assertIn("--token-keychain-account", err)
        self.assertEqual(self.load(), before)
        self.assertEqual(self.log(), [])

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
            {"name": "alpha", "server": "https://a.example", "pull": False, "projects": ["a"]},
            {"name": "beta", "server": "https://b.example", "pull": False, "projects": ["b"]}], "keep_local": []})
        _, out, _ = self.cli("list")
        self.assertEqual(out, "alpha (https://a.example): a\nbeta (https://b.example): b\nkept local: -\n")

    def test_add_enrolls_in_target_store_and_saves(self):
        self.set("tA cloud status --project newp", status_out("x", False))
        rc, _, _ = self.cli("add", "newp", "--target", "alpha")
        self.assertEqual(rc, 0)
        self.assertEqual(self.load()["targets"][0]["projects"], ["a", "newp"])
        enroll = [r for r in self.log() if r["argv"][:2] == ["cloud", "enroll"]]
        self.assertEqual([(r["kind"], r["argv"], r["token"]) for r in enroll],
                         [("tA", ["cloud", "enroll", "newp"], "env-token-A")])
        self.assertEqual([r["token"] for r in self.calls("src")], [None, None])  # status, then the S14 project list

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
        self.assertEqual([c["argv"][0] for c in self.log()], ["projects"])  # only the S17.4 source read, which failed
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

    BAD = {"target": ["target"], "target add": ["target", "add", "x"],
           "target remove": ["target", "remove"], "list": ["list", "--nope"], "add": ["add"],
           "remove": ["remove"], "run": ["run", "--unknown-option"], "status": ["status", "--nope"],
           "doctor": ["doctor", "--nope"], "install-schedule": ["install-schedule", "--interval", "x"],
           "uninstall-schedule": ["uninstall-schedule", "--nope"], "project": ["project", "--nope"],
           "version": ["version", "--nope"], "unknown command": ["bogus"], "no command": []}

    def test_usage_errors_are_one_json_envelope_under_json(self):
        for name, argv in self.BAD.items():
            for args in (argv + ["--json"], ["--json"] + argv):
                with self.subTest(command=name, argv=args):
                    rc, out, err = self.cli(*args)
                    self.assertEqual(rc, 2)
                    self.assertEqual(err, "")
                    self.assertEqual(len(out.splitlines()), 1)
                    doc = json.loads(out)
                    self.assertEqual(set(doc), {"contract", "ok", "error"})
                    self.assertEqual((doc["contract"], doc["ok"]), (1, False))
                    self.assertTrue(doc["error"])
        _, out, _ = self.cli("run", "--unknown-option", "--json")
        self.assertIn("--unknown-option", json.loads(out)["error"])

    def test_usage_errors_without_json_keep_argparse_output(self):
        for name, argv in self.BAD.items():
            with self.subTest(command=name, argv=argv):
                rc, out, err = self.cli(*argv)
                self.assertEqual(rc, 2)
                self.assertEqual(out, "")
                self.assertTrue(err.startswith("usage: engram-bridge"))
                self.assertIn(": error: ", err)

    def test_option_abbreviations_are_not_accepted(self):
        for argv in (["--j", "version"], ["--js", "run", "--unknown"], ["version", "--j"]):
            with self.subTest(argv=argv):
                rc, out, err = self.cli(*argv)
                self.assertEqual((rc, out), (2, ""))
                self.assertIn("error:", err)
        rc, out, err = self.cli("--j", "run", "--unknown", "--json")
        self.assertEqual((rc, err), (2, ""))
        self.assertFalse(json.loads(out)["ok"])
        self.write_config()
        rc, _, err = self.cli("run", "--tar", "alpha", "--dry-run")
        self.assertEqual(rc, 2)
        self.assertIn("unrecognized arguments", err)

    def test_documented_full_option_names_still_work(self):
        self.write_config()
        self.assertEqual(self.cli("run", "--target", "alpha", "--dry-run", "--json")[0], 0)
        self.assertEqual(self.cli("--json", "--config", self.cfg, "list")[0], 0)
        self.assertEqual(self.cli("version", "--json")[0], 0)
        self.assertEqual(self.cli("install-schedule", "--interval", "x")[0], 2)

    def test_help_is_unchanged_by_json_handling(self):
        for argv in (["--help"], ["run", "--help"], ["target", "add", "--help"]):
            with self.subTest(argv=argv):
                rc, out, err = self.cli(*argv)
                rc_j, out_j, err_j = self.cli(*argv, "--json")
                self.assertEqual((rc, err), (0, ""))
                self.assertEqual((rc_j, out_j, err_j), (rc, out, err))
                self.assertTrue(out.startswith("usage: engram-bridge"))

    def test_missing_config_exit_2_with_json_error(self):
        rc, doc, _ = self.cli_json("list")
        self.assertEqual(rc, 2)
        self.assertEqual((doc["contract"], doc["ok"]), (1, False))
        self.assertIn("init", doc["error"])

    def test_missing_config_has_a_stable_code_on_every_command(self):
        for argv in (["list"], ["status"], ["run"], ["add", "alpha", "--target", "t"], ["remove", "alpha"],
                     ["target", "remove", "alpha"], ["target", "add", "alpha", "--server", "https://x.example.com"]):
            with self.subTest(argv=argv):
                rc, doc, err = self.cli_json(*argv)
                self.assertEqual(rc, 2)
                self.assertEqual(err, "")
                self.assertEqual(doc["code"], "config_not_found")
                self.assertEqual((doc["contract"], doc["ok"]), (1, False))
                self.assertTrue(doc["error"].startswith("config not found at "))
        rc, out, err = self.cli("list")
        self.assertEqual((rc, out), (2, ""))
        self.assertTrue(err.startswith("error: config not found at "))
        self.assertNotIn("config_not_found", err)

    def test_other_errors_have_no_code(self):
        self.write_config()
        rc, doc, _ = self.cli_json("add", "bad name!")
        self.assertEqual(rc, 2)
        self.assertNotIn("code", doc)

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
