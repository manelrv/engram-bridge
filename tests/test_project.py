import json
import os

from tests.support import Base

GIT = {"candidate": {"key": "my-proj", "source": "git_root", "directory": "/x/my-proj", "raw_project": ""},
       "aliases": {"project": "my-proj", "key_alias": None, "cwd_alias": None, "conflict": False},
       "conflict": False, "enrolled": False, "disposition": "inbox", "project": "my-proj"}


class Project(Base):
    def setUp(self):
        super().setUp()
        self.write_config([self.target("alpha", "tA", ["my-proj"])])
        self.cwd = os.path.join(self.tmp, "w")
        os.mkdir(self.cwd)

    def resolve(self, doc, rc=0, cwd=None):
        out = doc if isinstance(doc, str) else json.dumps(doc)
        self.set("src projects alias resolve --cwd " + (cwd or self.cwd), out, rc)

    def test_routed(self):
        self.resolve(GIT)
        rc, doc, _ = self.cli_json("project", "--cwd", self.cwd)
        self.assertEqual(rc, 0)
        self.assertEqual(doc, {"contract": 1, "project": "my-proj", "source": "git_root",
                               "directory": "/x/my-proj", "target": "alpha"})
        call = self.calls()[-1]
        self.assertEqual((call["kind"], call["argv"]),
                         ("src", ["projects", "alias", "resolve", "--cwd", self.cwd]))
        self.assertEqual(call["no_update"], "1")
        self.assertIsNone(call["token"])
        for k in ("ENGRAM_URL", "ENGRAM_CLOUD_SERVER", "ENGRAM_CLOUD_TOKEN", "ENGRAM_CLOUD_SYNC",
                  "ENGRAM_PORT", "ENGRAM_BRIDGE_TOKEN_A", "ENGRAM_BRIDGE_CONFIG"):
            self.assertNotIn(k, call["env_keys"])
        self.assertEqual(call["data_dir"], self.src)

    def test_not_routed_uses_engram_alias_project(self):
        self.resolve(dict(GIT, project="other"))
        rc, doc, _ = self.cli_json("project", "--cwd", self.cwd)
        self.assertEqual((rc, doc["project"], doc["target"]), (0, "other", None))

    def test_human_output(self):
        self.resolve(GIT)
        rc, out, _ = self.cli("project", "--cwd", self.cwd)
        self.assertEqual((rc, out), (0, "my-proj -> alpha\n"))

    def test_default_cwd(self):
        here = os.getcwd()
        self.resolve(GIT, cwd=here)
        self.assertEqual(self.cli_json("project")[0], 0)
        self.assertEqual(self.calls()[-1]["argv"][-1], here)

    def test_unknown_exit_2(self):
        self.resolve(dict(GIT, project="unsorted", candidate=dict(GIT["candidate"], source="unknown")))
        rc, doc, _ = self.cli_json("project", "--cwd", self.cwd)
        self.assertEqual((rc, doc["ok"]), (2, False))

    def test_bad_output_exit_2(self):
        for bad in ("", "not json", "[]", '{"project":"x"}', '{"candidate":{"source":"git_root"},"project":"x"}',
                    json.dumps(dict(GIT, project="bad name!"))):
            self.resolve(bad)
            self.assertEqual(self.cli_json("project", "--cwd", self.cwd)[0], 2, bad)
        self.resolve("boom", rc=1)
        self.assertEqual(self.cli_json("project", "--cwd", self.cwd)[0], 2)

    def test_missing_config_exit_2(self):
        os.remove(self.cfg)
        self.assertEqual(self.cli_json("project")[0], 2)
