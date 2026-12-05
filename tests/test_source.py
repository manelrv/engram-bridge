"""S11.1: `engram-bridge source` reads the main store's projects and cloud enrollment, never writing."""
import json
import os

from tests.support import Base, status_out

LIST = ("Projects (4):\n  alpha  3 obs  1 sessions  0 prompts\n  beta  10 obs  2 sessions  1 prompts\n"
        "  gamma  1 obs  1 sessions  0 prompts\n  delta  0 obs  0 sessions  0 prompts\n")
BAD = "cannot read the main store's project list (unsupported Engram output)"
SRC = "https://main.example"


class Source(Base):
    def setUp(self):
        super().setUp()
        open(os.path.join(self.src, "engram.db"), "w").close()  # an initialized Engram store
        self.write_config([self.target("alpha", "tA", ["beta"])])
        self.set("src projects list", LIST)
        self.set("src cloud status --project", status_out(SRC, False))
        self.set("src cloud status --project alpha", status_out(SRC, True))
        self.set("src cloud status --project delta", "Cloud status: configured\nServer: %s\nProject enrollment: "
                                                    "something odd (delta)\n" % SRC)

    def test_json_lists_enrolled_unknown_routed_and_local_only(self):
        rc, doc, _ = self.cli_json("source")
        self.assertEqual(rc, 0)
        self.assertEqual(doc, {"ok": True, "store": self.src, "server": SRC, "enrolled": ["alpha"],
                               "unknown": ["delta"], "routed": 1, "local_only": 1, "total": 4,
                               "unrouted": ["gamma"], "contract": 1})

    def test_only_reads_on_the_source_store_without_any_token(self):
        self.cli_json("source")
        calls = self.log()
        self.assertEqual([c["argv"] for c in calls],
                         [["projects", "list"]] + [["cloud", "status", "--project", p]
                                                   for p in ("alpha", "beta", "gamma", "delta")])
        for c in calls:
            self.assertEqual(c["data_dir"], self.src)
            self.assertIsNone(c["token"])
            self.assertEqual(c["no_update"], "1")
            for k in ("ENGRAM_URL", "ENGRAM_CLOUD_SERVER", "ENGRAM_CLOUD_TOKEN", "ENGRAM_BRIDGE_TOKEN_A"):
                self.assertNotIn(k, c["env_keys"])
        self.assert_no_pushes()
        self.assertEqual(self.http, [])

    def test_text_mode_is_a_short_list_with_the_ownership_note(self):
        rc, out, err = self.cli("source")
        self.assertEqual((rc, err), (0, ""))
        self.assertIn("managed by Engram (engram cloud enroll), not by engram-bridge", out)
        self.assertIn("alpha", out)
        self.assertIn("1 local-only", out)
        self.assertIn("delta", out)

    def test_server_is_null_when_no_status_line_names_one(self):
        for p in ("", " alpha", " delta"):
            self.set("src cloud status --project" + p, "Cloud status: not configured\nProject enrollment: "
                                                       "not enrolled ({project})\n")
        rc, doc, _ = self.cli_json("source")
        self.assertEqual((rc, doc["server"], doc["enrolled"], doc["local_only"]), (0, None, [], 3))

    def test_a_failing_status_call_makes_only_that_project_unknown(self):
        self.set("src cloud status --project gamma", "", rc=1, err="boom")
        rc, doc, _ = self.cli_json("source")
        self.assertEqual((rc, doc["unknown"], doc["local_only"]), (0, ["gamma", "delta"], 0))

    def test_empty_store_is_zero_projects(self):
        self.set("src projects list", "No projects found.\n")
        rc, doc, _ = self.cli_json("source")
        self.assertEqual((rc, doc["total"], doc["enrolled"], doc["server"]), (0, 0, [], None))
        self.assertEqual([c["argv"] for c in self.log()], [["projects", "list"]])

    def test_unsupported_project_list_fails_closed_with_no_partial_data(self):
        for text in ("", "Projects (2):\n  a  1 obs  1 sessions  0 prompts\n",  # count mismatch
                     "Projects (1):\n  a  1 obs\n", "Projects:\n  a  1 obs  1 sessions  0 prompts\n",
                     "Projects (1):\n  bad/name  1 obs  1 sessions  0 prompts\n",
                     "Projects (2):\n  a  1 obs  1 sessions  0 prompts\n  a  1 obs  1 sessions  0 prompts\n",
                     "Projects (1):\n  a  1 obs  1 sessions  0 prompts\nextra\n"):
            self.set("src projects list", text)
            self.set("none version", "engram 3.7.2\n")
            rc, out, err = self.cli("source", "--json")
            self.assertEqual(rc, 1, text)
            self.assertEqual(json.loads(out), {"ok": False, "error": BAD, "contract": 1}, text)
            self.assertEqual(err, "")
        self.assertEqual({tuple(c["argv"]) for c in self.log()}, {("projects", "list")})

    def test_text_mode_error_goes_to_stderr(self):
        self.set("src projects list", "garbage\n")
        rc, out, err = self.cli("source")
        self.assertEqual((rc, out, err), (1, "", "error: %s\n" % BAD))

    def test_a_failing_projects_list_reports_its_exit_and_output(self):
        self.set("src projects list", "", rc=1, err="boom\x1b[2Jtail ENGRAM_CLOUD_TOKEN=x Bearer abc123")
        rc, doc, err = self.cli_json("source")
        self.assertEqual(rc, 1)
        self.assertEqual(doc, {"ok": False, "contract": 1,
                               "error": "engram projects exited 1: boom?[2Jtail ENGRAM_CLOUD_TOKEN=x Bearer [REDACTED]"})
        self.assertEqual(err, "")
        self.assertEqual([c["argv"] for c in self.log()], [["projects", "list"]])

    def test_a_missing_engram_binary_is_reported_like_doctor(self):
        import os
        from unittest import mock
        empty = os.path.join(self.tmp, "empty-path")
        os.mkdir(empty)
        env = {k: v for k, v in os.environ.items() if k != "ENGRAM_BRIDGE_ENGRAM_BIN"}
        env["PATH"] = empty
        with mock.patch.dict(os.environ, env, clear=True):
            rc, out, err = self.cli("source", "--json")
            rc_text, out_text, err_text = self.cli("source")
        msg = "engram executable 'engram' not found (set ENGRAM_BRIDGE_ENGRAM_BIN or put engram on PATH)"
        self.assertEqual(rc, 1)
        self.assertEqual(json.loads(out), {"ok": False, "error": msg, "contract": 1})
        self.assertEqual(err, "")
        self.assertEqual((rc_text, out_text, err_text), (1, "", "error: %s\n" % msg))

    def test_engram_372_aligned_singular_project_row(self):
        self.set("src projects list", "Projects (1):\n  sample.project                    1 obs     1 session      0 prompts\n")
        rc, doc, _ = self.cli_json("source")
        self.assertEqual(rc, 0)
        self.assertEqual((doc["total"], doc["local_only"]), (1, 1))

    def test_final_project_row_must_fullmatch(self):
        self.set("src projects list", "Projects (1):\n  alpha  1 obs  1 session  0 prompts \n")
        rc, doc, _ = self.cli_json("source")
        self.assertEqual((rc, doc), (1, {"ok": False, "error": BAD, "contract": 1}))

    def test_an_uninitialized_source_store_is_total_zero_and_engram_never_runs(self):
        import os
        os.remove(os.path.join(self.src, "engram.db"))  # leaves an empty directory
        rc, doc, _ = self.cli_json("source")
        self.assertEqual((rc, doc), (0, {"ok": True, "store": self.src, "server": None, "enrolled": [],
                                         "unknown": [], "routed": 0, "local_only": 0, "total": 0, "unrouted": [],
                                         "contract": 1}))
        self.assertEqual(self.log(), [])
        self.assertEqual(os.listdir(self.src), [])

    def test_help_lists_source(self):
        rc, out, _ = self.cli("--help")
        self.assertIn("source", out)
