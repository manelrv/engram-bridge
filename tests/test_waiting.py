"""S14: a project without memories in the main store is WAITING, not failed; `add` notes it; replies otherwise unchanged."""
import json
import os

from tests.support import Base, status_out

UNKNOWN = "engram: unknown project: {project}\n"
NOTE = "%s has no memories in the main store yet; engram-bridge will copy it once it has some"
LISTING = "Projects (2):\n  notes  3 obs  1 session  0 prompts\n  dotfiles  1 obs  1 session  0 prompts\n"


class Waiting(Base):
    def setUp(self):
        super().setUp()
        self.write_config()

    def pushes(self):
        return [r["argv"] for r in self.log() if r["kind"] != "src" and r["argv"][0] in ("import", "sync", "cloud")
                and r["argv"][:2] not in (["cloud", "status"], ["cloud", "config"])]

    def waiting_export(self, project="a", out=UNKNOWN, rc=1, err=""):
        self.set("src export@" + project, out, rc=rc, err=err)

    def test_exact_unknown_project_line_is_waiting(self):
        self.waiting_export("a")
        rc, doc, _ = self.cli_json("run", "--target", "alpha")
        self.assertEqual(rc, 0)
        self.assertIs(doc["ok"], True)
        r = doc["results"][0]
        self.assertEqual((r["ok"], r["waiting"], r["imported"], r["updated"], r["skipped"], r["error"]),
                         (True, True, 0, 0, 0, None))
        self.assertEqual((r["remirrored"], r["pending_remirror"]), (False, False))
        self.assertEqual(self.pushes(), [])
        self.assertNotIn("import", [x["argv"][0] for x in self.log()])
        self.assertIs(self.state()["targets"]["alpha"]["a"]["waiting"], True)
        _, st, _ = self.cli_json("status")
        lr = st["targets"][0]["projects"][0]["last_run"]
        self.assertEqual((lr["ok"], lr["waiting"], lr["error"]), (True, True, None))

    def test_real_engram_writes_the_line_to_stderr(self):
        self.waiting_export("a", out="", err="engram: unknown project: a\n")
        rc, doc, _ = self.cli_json("run", "--target", "alpha")
        self.assertEqual((rc, doc["results"][0]["waiting"]), (0, True))

    def test_text_output_and_exit_code(self):
        self.waiting_export("a")
        rc, out, err = self.cli("run", "--target", "alpha")
        self.assertEqual((rc, err), (0, ""))
        self.assertEqual(out, "alpha/a: waiting: no memories yet in the main store\n")
        rc, out, _ = self.cli("status")
        self.assertRegex(out, r"alpha/a: waiting: no memories yet at \d{4}-")
        self.assertIn("beta/b: never run", out)

    def test_other_failures_stay_failures(self):
        cases = {"other text": ("engram: unknown project: a (typo)\n", 1),
                 "extra line": ("engram: unknown project: a\nmore\n", 1),
                 "other project": ("engram: unknown project: zzz\n", 1),
                 "other exit code": ("engram: unknown project: a\n", 2),
                 "leading space": (" engram: unknown project: a\n", 1),
                 "unrelated": ("boom\n", 1)}
        for label, (out, rc_) in cases.items():
            with self.subTest(label):
                self.waiting_export("a", out=out, rc=rc_)
                rc, doc, _ = self.cli_json("run", "--target", "alpha")
                r = doc["results"][0]
                self.assertEqual((rc, r["ok"]), (1, False))
                self.assertNotIn("waiting", r)
                self.assertIn("engram export exited", r["error"])
                self.assertNotIn("waiting", self.state()["targets"]["alpha"]["a"])

    def test_waiting_in_stdout_and_stderr_together_is_a_failure(self):
        self.waiting_export("a", out="engram: unknown project: a\n", err="engram: unknown project: a\n")
        rc, doc, _ = self.cli_json("run", "--target", "alpha")
        self.assertEqual((rc, doc["results"][0]["ok"]), (1, False))

    def test_a_failing_project_still_fails_the_run_next_to_a_waiting_one(self):
        self.write_config([self.target("alpha", "tA", ["a", "c"])])
        self.waiting_export("a")
        self.set("src export@c", "boom", rc=1)
        rc, doc, _ = self.cli_json("run")
        self.assertEqual((rc, doc["ok"]), (1, False))
        self.assertEqual([(r["project"], r["ok"], r.get("waiting")) for r in doc["results"]],
                         [("a", True, True), ("c", False, None)])

    def test_the_project_leaves_waiting_when_memories_appear(self):
        self.waiting_export("a")
        self.cli("run", "--target", "alpha")
        self.set("src export@a", "")
        rc, doc, _ = self.cli_json("run", "--target", "alpha")
        self.assertEqual(rc, 0)
        self.assertNotIn("waiting", doc["results"][0])
        self.assertEqual(doc["results"][0]["imported"], 3)
        self.assertNotIn("waiting", self.state()["targets"]["alpha"]["a"])
        self.assertNotIn("waiting", self.cli_json("status")[1]["targets"][0]["projects"][0]["last_run"])

    def test_owed_remirror_survives_a_waiting_run(self):
        self.set("tA import", "0 imported, 1 updated, 0 skipped\n")
        self.set("tA cloud upgrade remirror", "interrupted", rc=1)
        self.cli("run", "--target", "alpha")
        self.waiting_export("a")
        rc, doc, _ = self.cli_json("run", "--target", "alpha")
        self.assertEqual((rc, doc["results"][0]["pending_remirror"]), (0, True))

    def test_normal_replies_are_unchanged(self):
        """Pin: no `waiting` key anywhere unless the project is waiting."""
        rc, doc, _ = self.cli_json("run")
        self.assertEqual(set(doc["results"][0]), {"target", "project", "ok", "imported", "updated", "skipped",
                                                  "remirrored", "pending_remirror", "error"})
        self.assertEqual(set(self.state()["targets"]["alpha"]["a"]),
                         {"time", "ok", "imported", "updated", "skipped", "pending_remirror", "error"})
        rc, out, _ = self.cli("run")
        self.assertEqual(out, "alpha/a: 3 imported, 0 updated, 1 already present\nbeta/b: 3 imported, 0 updated, 1 already present\n")
        self.set("src export@a", "boom", rc=1)
        rc, doc, _ = self.cli_json("run", "--target", "alpha")
        self.assertEqual(rc, 1)
        self.assertEqual(set(doc["results"][0]), {"target", "project", "ok", "imported", "updated", "skipped",
                                                  "remirrored", "pending_remirror", "error"})
        rc, out, _ = self.cli("status")
        self.assertRegex(out, r"alpha/a: FAILED \(engram export exited 1: boom\) at \d{4}-\S+\n")
        self.assertRegex(out, r"beta/b: ok at \d{4}-\S+\n")


class AddNote(Base):
    def setUp(self):
        super().setUp()
        self.write_config()
        self.set("tA cloud status --project newp", status_out("x", False))
        self.set("src projects list", LISTING)

    def test_note_when_the_project_is_not_in_the_main_store(self):
        rc, out, err = self.cli("add", "newp", "--target", "alpha")
        self.assertEqual((rc, err), (0, ""))
        self.assertEqual(out, "added newp to target alpha\n" + NOTE % "newp" + "\n")
        self.assertEqual(self.load_projects(), ["a", "newp"])

    def test_json_warning(self):
        rc, doc, _ = self.cli_json("add", "newp", "--target", "alpha")
        self.assertEqual(doc, {"ok": True, "warning": NOTE % "newp", "contract": 1})

    def test_no_note_when_the_project_is_listed(self):
        self.set("tA cloud status --project notes", status_out("x", False))
        rc, out, _ = self.cli("add", "notes", "--target", "alpha")
        self.assertEqual((rc, out), (0, "added notes to target alpha\n"))
        self.assertEqual(self.cli_json("add", "dotfiles", "--target", "alpha")[1], {"ok": True, "contract": 1})

    def test_no_note_and_add_succeeds_when_the_list_cannot_be_read(self):
        for label, kw in {"fails": dict(out="boom", rc=1), "unsupported": dict(out="nonsense\n"),
                          "count mismatch": dict(out="Projects (3):\n  notes  3 obs  1 session  0 prompts\n")}.items():
            with self.subTest(label):
                self.write_config()
                self.set("src projects list", **kw)
                rc, out, err = self.cli("add", "newp", "--target", "alpha")
                self.assertEqual((rc, out, err), (0, "added newp to target alpha\n", ""))
                self.assertEqual(self.load_projects(), ["a", "newp"])

    def test_already_listed_has_no_note(self):
        rc, out, _ = self.cli("add", "a", "--target", "alpha")
        self.assertEqual(out, "a is already in target alpha\n")

    def test_a_refused_add_runs_no_listing(self):
        self.set("src cloud status --project q", "nothing")
        self.assertEqual(self.cli("add", "q", "--target", "alpha")[0], 3)
        self.assertNotIn(["projects", "list"], [r["argv"] for r in self.log()])

    def load_projects(self):
        with open(self.cfg) as f:
            return json.load(f)["targets"][0]["projects"]
