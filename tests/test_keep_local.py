"""S17: projects in no cloud. `source.keep_local`, `keep-local`, `unrouted` in source/status, the status warning."""
import json
import os

from tests.support import Base, status_out

SRC = "https://main.example"
LIST = ("Projects (5):\n  alpha  3 obs  1 sessions  0 prompts\n  beta  10 obs  2 sessions  1 prompts\n"
        "  gamma  1 obs  1 sessions  0 prompts\n  delta  0 obs  0 sessions  0 prompts\n"
        "  eps  1 obs  1 sessions  0 prompts\n")


class KeepLocalBase(Base):
    def read(self):
        with open(self.cfg) as f:
            return f.read()

    def raw(self):
        return json.loads(self.read())

    def source_reads(self, enrolled=("alpha",), unknown=("delta",)):
        self.set("src projects list", LIST)
        self.set("src cloud status --project", status_out(SRC, False))
        for p in enrolled:
            self.set("src cloud status --project " + p, status_out(SRC, True))
        for p in unknown:
            self.set("src cloud status --project " + p, "Cloud status: configured\nServer: %s\nProject enrollment: "
                                                        "something odd (%s)\n" % (SRC, p))


class ConfigKeyS171(KeepLocalBase):
    def test_keep_local_is_optional_and_listed_and_invalid_values_fail_closed(self):
        self.write_config()
        rc, doc, _ = self.cli_json("list")
        self.assertEqual((rc, doc["keep_local"]), (0, []))
        self.write_config(keep_local=["x", "y.z"])
        rc, doc, _ = self.cli_json("list")
        self.assertEqual((rc, doc["keep_local"]), (0, ["x", "y.z"]))
        cases = [("not-a-list", "config: source.keep_local must be a list"),
                 (["bad/name"], "config: invalid keep_local project name 'bad/name'"),
                 ([3], "config: invalid keep_local project name 3"),
                 (["x", "x"], "config: keep_local lists 'x' twice"),
                 (["a"], "config: project 'a' is in keep_local and in target 'alpha'; a kept-local project is not routed")]
        for value, message in cases:
            with self.subTest(value=value):
                self.write_config(keep_local=value if isinstance(value, list) else [])
                if not isinstance(value, list):
                    raw = self.raw()
                    raw["source"]["keep_local"] = value
                    with open(self.cfg, "w") as f:
                        json.dump(raw, f)
                before = self.read()
                rc, out, err = self.cli("list")
                self.assertEqual((rc, out, err), (2, "", "error: %s\n" % message))
                self.assertEqual(self.read(), before)


class CommandS172(KeepLocalBase):
    def setUp(self):
        super().setUp()
        self.write_config(keep_local=["k"])

    def test_adds_names_in_order_without_duplicates_and_calls_nothing(self):
        rc, out, err = self.cli("keep-local", "x", "y", "x", "k")
        self.assertEqual((rc, out, err), (0, "kept local: x, y, k\n", ""))
        self.assertEqual(self.raw()["source"]["keep_local"], ["k", "x", "y"])
        self.assertEqual(self.log(), [])
        rc, doc, err = self.cli_json("keep-local", "x")
        self.assertEqual((rc, doc, err), (0, {"ok": True, "contract": 1}, ""))
        self.assertEqual(self.raw()["source"]["keep_local"], ["k", "x", "y"])

    def test_already_kept_does_not_replace_config(self):
        before = self.read(), os.stat(self.cfg).st_ino
        self.assertEqual(self.cli("keep-local", "k"), (0, "kept local: k\n", ""))
        self.assertEqual((self.read(), os.stat(self.cfg).st_ino), before)

    def test_an_invalid_name_writes_nothing(self):
        before = self.read()
        rc, out, err = self.cli("keep-local", "x", "bad/name")
        self.assertEqual((rc, out, err), (2, "", "error: invalid project name 'bad/name' (letters, digits, . _ -)\n"))
        self.assertEqual(self.read(), before)

    def test_a_routed_name_is_refused_like_add_and_writes_nothing(self):
        before = self.read()
        rc, out, err = self.cli("keep-local", "x", "a")
        self.assertEqual((rc, out, err), (3, "", "error: a is routed to target alpha; remove it there first\n"))
        self.assertEqual(self.read(), before)

    def test_remove_drops_names_and_a_name_not_kept_is_a_config_error(self):
        self.cli("keep-local", "x")
        rc, out, err = self.cli("keep-local", "--remove", "k", "x")
        self.assertEqual((rc, out, err), (0, "no longer kept local: k, x\n", ""))
        self.assertEqual(self.raw()["source"]["keep_local"], [])
        self.cli("keep-local", "k")
        before = self.read()
        rc, out, err = self.cli("keep-local", "--remove", "k", "nope")
        self.assertEqual((rc, out, err), (2, "", "error: nope is not kept local\n"))
        self.assertEqual(self.read(), before)
        rc, doc, _ = self.cli_json("keep-local", "--remove", "k")
        self.assertEqual((rc, doc), (0, {"ok": True, "contract": 1}))

    def test_add_of_a_kept_project_removes_it_from_keep_local_in_the_same_write(self):
        self.set("tA cloud status --project k", status_out("https://a.example", False))
        self.set("src cloud status --project k", status_out(SRC, False))
        rc, out, err = self.cli("add", "k", "--target", "alpha")
        self.assertEqual((rc, err), (0, ""))
        raw = self.raw()
        self.assertEqual(raw["source"]["keep_local"], [])
        self.assertEqual(raw["targets"][0]["projects"], ["a", "k"])

    def test_list_shows_kept_projects_in_text(self):
        rc, out, err = self.cli("list")
        self.assertEqual((rc, err), (0, ""))
        self.assertIn("alpha (https://a.example): a\n", out)
        self.assertTrue(out.endswith("kept local: k\n"))
        self.cli("keep-local", "--remove", "k")
        self.assertTrue(self.cli("list")[1].endswith("kept local: -\n"))

    def test_help_lists_the_command_and_its_option(self):
        self.assertIn("keep-local", self.cli("--help")[1])
        out = self.cli("keep-local", "--help")[1]
        self.assertIn("--remove", out)
        self.assertIn("project [project ...]", out)


class UnroutedS173(KeepLocalBase):
    def setUp(self):
        super().setUp()
        self.write_config([self.target("alpha", "tA", ["beta"])], keep_local=["eps"])
        self.source_reads()

    def test_unrouted_excludes_enrolled_unknown_routed_and_kept_but_local_only_counts_kept(self):
        rc, doc, _ = self.cli_json("source")
        self.assertEqual(rc, 0)
        self.assertEqual(doc["unrouted"], ["gamma"])
        self.assertEqual((doc["local_only"], doc["routed"], doc["total"], doc["enrolled"], doc["unknown"]),
                         (2, 1, 5, ["alpha"], ["delta"]))

    def test_unrouted_keeps_the_order_listed_by_engram(self):
        self.write_config([self.target("alpha", "tA", ["beta"])])
        rc, doc, _ = self.cli_json("source")
        self.assertEqual(doc["unrouted"], ["gamma", "eps"])

    def test_an_uninitialized_store_has_no_unrouted(self):
        import os
        os.remove(os.path.join(self.src, "engram.db"))
        rc, doc, _ = self.cli_json("source")
        self.assertEqual((rc, doc["unrouted"], doc["local_only"]), (0, [], 0))


class StatusS174(KeepLocalBase):
    WARN = ("! 2 projects in no cloud: gamma, eps\n"
            "  route:      engram-bridge add gamma --target alpha\n"
            "  keep local: engram-bridge keep-local gamma\n")

    def setUp(self):
        super().setUp()
        self.write_config([self.target("alpha", "tA", ["beta"])])
        self.source_reads()

    def test_json_has_unrouted_only_when_the_source_view_was_read(self):
        rc, doc, err = self.cli_json("status")
        self.assertEqual((rc, err, doc["unrouted"]), (0, "", ["gamma", "eps"]))
        self.assertEqual(doc["targets"], [{"name": "alpha", "projects": [{"name": "beta", "last_run": None}]}])
        self.assertEqual(set(doc), {"contract", "targets", "unrouted"})

    def test_missing_source_database_omits_status_field(self):
        db = os.path.join(self.src, "engram.db")
        os.unlink(db)
        rc, doc, stderr = self.cli_json("status")
        self.assertEqual((rc, stderr, self.log()), (0, "", []))
        self.assertNotIn("unrouted", doc)
        self.assertFalse(os.path.exists(db))

    def test_a_failure_reading_the_source_view_changes_nothing(self):
        self.set("src projects list", "garbage\n")
        rc, doc, err = self.cli_json("status")
        self.assertEqual((rc, err), (0, ""))
        self.assertEqual(doc, {"contract": 1, "targets": [{"name": "alpha",
                                                           "projects": [{"name": "beta", "last_run": None}]}]})
        rc, out, err = self.cli("status")
        self.assertEqual((rc, out, err), (0, "alpha/beta: never run\n", ""))
        self.set("src projects list", "", rc=1, err="boom")
        self.assertEqual(self.cli_json("status")[:2], (0, doc))

    def test_text_appends_the_warning_in_the_preview_format(self):
        rc, out, err = self.cli("status")
        self.assertEqual((rc, err), (0, ""))
        self.assertEqual(out, "alpha/beta: never run\n" + self.WARN)

    def test_singular_nothing_when_empty_and_placeholder_without_targets(self):
        self.write_config([self.target("alpha", "tA", ["beta"])], keep_local=["eps"])
        out = self.cli("status")[1]
        self.assertEqual(out, "alpha/beta: never run\n! 1 project in no cloud: gamma\n"
                              "  route:      engram-bridge add gamma --target alpha\n"
                              "  keep local: engram-bridge keep-local gamma\n")
        self.write_config([self.target("alpha", "tA", ["beta"])], keep_local=["eps", "gamma"])
        rc, out, _ = self.cli("status")
        self.assertEqual(out, "alpha/beta: never run\n")
        self.assertEqual(self.cli_json("status")[1]["unrouted"], [])
        self.write_config([])
        out = self.cli("status")[1]
        self.assertIn("  route:      engram-bridge add beta --target <target>\n", out)
        self.assertIn("! 3 projects in no cloud: beta, gamma, eps\n", out)

    def test_at_most_ten_names_then_an_ellipsis(self):
        names = ["p%02d" % i for i in range(12)]
        self.set("src projects list", "Projects (12):\n" + "".join("  %s  1 obs  1 sessions  0 prompts\n" % n
                                                                    for n in names))
        rc, out, _ = self.cli("status")
        self.assertIn("! 12 projects in no cloud: %s, …\n" % ", ".join(names[:10]), out)
        self.assertEqual(self.cli_json("status")[1]["unrouted"], names)

    def test_status_still_never_writes_or_sends_a_token(self):
        self.cli("status")
        for c in self.log():
            self.assertIn(c["argv"][0], ("projects", "cloud"))
            self.assertEqual((c["data_dir"], c["token"]), (self.src, None))
        self.assert_no_pushes()
