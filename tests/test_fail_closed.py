"""S8/T7: refuse malformed Engram output before unsafe writes."""
import json
from pathlib import Path
import subprocess
from unittest import mock

from tests.support import Base


class FailClosed(Base):
    def setUp(self):
        super().setUp()
        self.write_config()
        self.run_args = ("run", "--target", "alpha")
        self.add_args = ("add", "new", "--target", "alpha")
        self.target_args = ("target", "add", "gamma", "--store", str(Path(self.tmp) / "gamma"),
                            "--server", "https://gamma.example")

    def assert_version_refusal(self, args):
        cfg = Path(self.cfg)
        state = cfg.with_name("state.json")
        config_bytes = cfg.read_bytes()
        state_bytes = state.read_bytes() if state.exists() else None
        offset = len(self.log())
        rc, out, err = self.cli(*args, "--json")
        self.assertEqual(cfg.read_bytes(), config_bytes)
        self.assertEqual(state.read_bytes() if state.exists() else None, state_bytes)
        self.assertEqual((rc, err), (3, ""))
        self.assertFalse(json.loads(out)["ok"])
        self.assertTrue(all(c["argv"] == ["version"] for c in self.log()[offset:]))

    def test_version_refuses_malformed_or_conflicting_output(self):
        for version in ("engram 3.7.2broken\n", "engram 3.7.2\nengram 4.0.0\n"):
            self.set("none version", version)
            for args in (self.run_args, self.add_args, self.target_args):
                self.write_config()
                with self.subTest(version=version, args=args):
                    self.assert_version_refusal(args)

    def test_version_with_undecodable_output_is_a_safety_refusal(self):
        real_run = subprocess.run

        def run(argv, **kwargs):
            if argv[1:] == ["version"]:
                raise UnicodeDecodeError("utf-8", b"\xff", 0, 1, "invalid start byte")
            return real_run(argv, **kwargs)

        with mock.patch("engram_bridge.engram.subprocess.run", side_effect=run):
            for args in (self.run_args, self.add_args, self.target_args):
                self.write_config()
                with self.subTest(args=args):
                    self.assert_version_refusal(args)

    def test_target_add_no_configure_refuses_unsupported_version(self):
        self.set("none version", "engram 4.0.0\n")
        self.assert_version_refusal((*self.target_args, "--no-configure-store"))

    def test_status_fields_cannot_be_hidden_by_unterminated_stdout(self):
        real_run = subprocess.run
        for split_store in (self.stores["tA"], self.src):
            def run(argv, **kwargs):
                args = argv[1:]
                if args[:2] != ["cloud", "status"] or kwargs["env"]["ENGRAM_DATA_DIR"] != split_store:
                    return real_run(argv, **kwargs)
                stdout = "Server: " + self.SERVERS["tA"] + "\n"
                stderr = "Server:https://wrong.example\n"
                if split_store == self.src:
                    stdout += "Project enrollment: not enrolled (%s)\n" % args[-1]
                    stderr = "Project enrollment: enrolled (%s)\n" % args[-1]
                return subprocess.CompletedProcess(argv, 0, stdout + "Server source: cloud.json", stderr)

            for args in (self.run_args, self.add_args):
                self.write_config()
                with self.subTest(store=split_store, args=args):
                    with mock.patch("engram_bridge.engram.subprocess.run", side_effect=run):
                        rc, _, err = self.cli(*args, "--json")
                    self.assertEqual((rc, err), (3, ""))
                    self.assert_no_pushes()
                    self.assertNotIn("export", [call["argv"][0] for call in self.log()])
