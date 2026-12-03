"""S9.2: `target add --token-stdin` stores the token through fake `security` / `secret-tool` helpers on PATH."""
import io
import json
import os
import shlex
import threading
import unittest
from unittest import mock

from engram_bridge import tokens
from tests.support import Base

TOKEN = "synthetic-stdin-token-AbC123_xyz"

FAKE_SECURITY = r'''#!/usr/bin/env python3
import json, os, shlex, sys
d = os.environ["FAKE_DIR"]
sp = os.path.join(d, "store.json")
store = json.load(open(sp)) if os.path.exists(sp) else {}
argv = sys.argv[1:]
stdin = sys.stdin.read() if argv == ["-i"] else None
open(os.path.join(d, "calls.jsonl"), "a").write(json.dumps({"tool": "security", "argv": argv, "stdin": stdin}) + "\n")
def opts(parts):
    o = {"-U": False}
    i = 0
    while i < len(parts):
        if parts[i] == "-U":
            o["-U"] = True
            i += 1
        else:
            o[parts[i]] = parts[i + 1]
            i += 2
    return o
if argv == ["-i"]:
    for line in stdin.splitlines():
        parts = shlex.split(line)
        assert parts[0] == "add-generic-password", parts
        o = opts(parts[1:])
        if os.environ.get("FAKE_FAIL"):
            sys.stderr.write("boom " + o["-w"] + "\n")
            sys.exit(1)
        key = o["-s"] + "|" + o["-a"]
        if key in store and not o["-U"]:
            sys.stderr.write("already exists\n")
            sys.exit(45)
        if not os.environ.get("FAKE_NOSTORE"):
            store[key] = o["-w"]
            json.dump(store, open(sp, "w"))
elif argv[0] == "find-generic-password":
    if os.environ.get("FAKE_LOOKUP_RC"):
        sys.stderr.write("locked or dismissed\\n")
        sys.exit(int(os.environ["FAKE_LOOKUP_RC"]))
    if os.environ.get("FAKE_LOOKUP_GARBAGE"):
        sys.stdout.buffer.write(b"\\xff\\xfe")
        sys.exit(0)
    if os.environ.get("FAKE_LOOKUP_SLEEP"):
        import time
        time.sleep(float(os.environ["FAKE_LOOKUP_SLEEP"]))
    o = {argv[i]: argv[i + 1] for i in range(1, len(argv) - 1, 2)}
    key = o["-s"] + "|" + o["-a"]
    if key not in store:
        sys.exit(44)
    print(store[key])
'''

FAKE_SECRET_TOOL = r'''#!/usr/bin/env python3
import json, os, sys
d = os.environ["FAKE_DIR"]
sp = os.path.join(d, "store.json")
store = json.load(open(sp)) if os.path.exists(sp) else {}
argv = sys.argv[1:]
stdin = sys.stdin.read() if argv[0] == "store" else None
open(os.path.join(d, "calls.jsonl"), "a").write(json.dumps({"tool": "secret-tool", "argv": argv, "stdin": stdin}) + "\n")
if argv[0] == "store":
    if os.environ.get("FAKE_FAIL"):
        sys.exit(1)
    if not os.environ.get("FAKE_NOSTORE"):
        store["|".join(a for a in argv[2:])] = stdin
        json.dump(store, open(sp, "w"))
else:
    if os.environ.get("FAKE_LOOKUP_RC"):
        sys.stderr.write("collection locked\\n")
        sys.exit(int(os.environ["FAKE_LOOKUP_RC"]))
    if os.environ.get("FAKE_LOOKUP_GARBAGE"):
        sys.stdout.buffer.write(b"\\xff\\xfe")
        sys.exit(0)
    if os.environ.get("FAKE_LOOKUP_SLEEP"):
        import time
        time.sleep(float(os.environ["FAKE_LOOKUP_SLEEP"]))
    key = "|".join(argv[1:])
    if key not in store:
        sys.exit(1)
    sys.stdout.write(store[key])
'''


class TokenStdin(Base):
    def setUp(self):
        super().setUp()
        self.cli("init", "--source", self.src)
        self.fake = os.path.join(self.tmp, "fake")
        os.mkdir(self.fake)
        for name, body in (("security", FAKE_SECURITY), ("secret-tool", FAKE_SECRET_TOOL)):
            path = os.path.join(self.fake, name)
            with open(path, "w") as f:
                f.write(body)
            os.chmod(path, 0o755)
        p = mock.patch.dict(os.environ, {"PATH": self.fake + os.pathsep + os.environ["PATH"], "FAKE_DIR": self.fake,
                                         "USER": "tester"})
        p.start()
        self.addCleanup(p.stop)

    def add(self, stdin, *extra, kind="tA", name="alpha", json_out=False):
        with mock.patch("sys.stdin", io.StringIO(stdin)):
            return self.cli("target", "add", name, "--store", self.stores[kind], "--server", self.SERVERS[kind],
                            *extra, *(["--json"] if json_out else []))

    def load(self):
        with open(self.cfg) as f:
            return json.load(f)

    def helper_calls(self):
        try:
            with open(os.path.join(self.fake, "calls.jsonl")) as f:
                return [json.loads(l) for l in f]
        except FileNotFoundError:
            return []

    def stored(self):
        try:
            with open(os.path.join(self.fake, "store.json")) as f:
                return json.load(f)
        except FileNotFoundError:
            return {}

    def store_calls(self):
        return [c for c in self.helper_calls() if c["argv"][:1] in (["-i"], ["store"])]

    def test_non_utf8_store_failure_returns_redacted_envelope(self):
        path = os.path.join(self.fake, "security")
        with open(path, "w") as f:
            f.write("#!/usr/bin/env python3\nimport sys\nif sys.argv[1] == 'find-generic-password':\n    sys.exit(44)\nsys.stderr.buffer.write(sys.stdin.buffer.read() + b'\\xff')\nsys.exit(7)\n")
        rc, out, err = self.add(TOKEN + "\n", "--token-keychain", "svc/alpha", "--token-stdin", json_out=True)
        self.assertEqual((rc, err), (3, ""))
        self.assertEqual(json.loads(out), {"contract": 1, "ok": False, "error": "token store keychain:svc/alpha failed (exit 7)"})
        self.assert_nothing_saved()

    def test_an_existing_item_with_a_different_value_is_refused_and_left_alone(self):
        for flags, key in ((("--token-keychain", "svc/alpha"), "svc/alpha|tester"),
                           (("--token-secret-tool", "service=engram", "target=alpha"), "service|engram|target|alpha")):
            with self.subTest(flags=flags):
                with open(os.path.join(self.fake, "store.json"), "w") as f:
                    json.dump({key: "the-old-token"}, f)
                before = self.load()
                rc, out, err = self.add(TOKEN + "\n", *flags, "--token-stdin")
                self.assertEqual((rc, out), (3, ""))
                self.assertIn("error: token source", err)
                self.assertIn("already holds a different token", err)
                self.assertIn(flags[1] if flags[0] == "--token-keychain" else "secret-tool:service=engram", err)
                self.assertNotIn(TOKEN, err + out)
                self.assertNotIn("the-old-token", err + out)
                self.assertEqual(self.load(), before)
                self.assertEqual(self.stored(), {key: "the-old-token"})
                self.assertEqual(self.store_calls(), [])
                self.assertEqual([c for c in self.log() if c["argv"][0] == "cloud"], [])

    def test_an_existing_item_with_the_same_value_proceeds_and_an_absent_one_is_stored(self):
        with open(os.path.join(self.fake, "store.json"), "w") as f:
            json.dump({"svc/alpha|tester": TOKEN}, f)
        rc, _, err = self.add(TOKEN + "\n", "--token-keychain", "svc/alpha", "--token-stdin")
        self.assertEqual((rc, err), (0, ""))
        self.assertEqual(self.stored(), {"svc/alpha|tester": TOKEN})
        self.assertEqual([t["name"] for t in self.load()["targets"]], ["alpha"])
        rc, _, err = self.add(TOKEN + "\n", "--token-secret-tool", "service=engram", "target=beta",
                              "--token-stdin", name="beta", kind="tB")
        self.assertEqual((rc, err), (0, ""))
        self.assertEqual(self.stored()["service|engram|target|beta"], TOKEN)

    def test_an_unreadable_existing_item_is_refused_not_overwritten(self):
        cases = (("other exit", {"FAKE_LOOKUP_RC": "128"}), ("exit 1 on keychain", {"FAKE_LOOKUP_RC": "1"}),
                 ("undecodable output", {"FAKE_LOOKUP_GARBAGE": "1"}), ("timeout", {"FAKE_LOOKUP_SLEEP": "5"}))
        for flags, key in ((("--token-keychain", "svc/alpha"), "svc/alpha|tester"),
                           (("--token-secret-tool", "service=engram", "target=alpha"), "service|engram|target|alpha")):
            for label, env in cases:
                if label == "exit 1 on keychain" and flags[0] != "--token-keychain":
                    continue  # exit 1 is secret-tool's not-found result
                with self.subTest(flags=flags[0], case=label), mock.patch.dict(os.environ, env), \
                        mock.patch.object(tokens, "TIMEOUT", 1):
                    with open(os.path.join(self.fake, "store.json"), "w") as f:
                        json.dump({key: "the-old-token"}, f)
                    rc, out, err = self.add(TOKEN + "\n", *flags, "--token-stdin")
                    self.assertEqual((rc, out), (3, ""))
                    self.assertIn("error: ", err)
                    self.assertIn(flags[1] if flags[0] == "--token-keychain" else "secret-tool:service=engram", err)
                    self.assertIn("refusing", err)
                    self.assertTrue("Unlock or repair it" in err or "Rotate it yourself" in err, err)  # a next action
                    self.assertNotIn(TOKEN + "", err)
                    self.assertNotIn("the-old-token", err)
                    self.assertEqual(self.load()["targets"], [])
                    self.assertEqual(self.stored(), {key: "the-old-token"})
                    self.assertEqual(self.store_calls(), [])

    def test_a_not_found_result_is_stored_for_both_helpers(self):
        for flags, key in ((("--token-keychain", "svc/new"), "svc/new|tester"),
                           (("--token-secret-tool", "service=engram", "target=new"), "service|engram|target|new")):
            with self.subTest(flags=flags[0]):
                rc, _, err = self.add(TOKEN + "\n", *flags, "--token-stdin", name="new")
                self.assertEqual((rc, err), (0, ""))
                self.assertEqual(self.stored()[key], TOKEN)
                self.cli("target", "remove", "new")

    def assert_nothing_saved(self):
        self.assertEqual(self.load()["targets"], [])
        self.assertEqual(self.stored(), {})

    def everything_written(self):
        blobs = []
        for root, _, files in os.walk(self.cfgdir):
            for f in files:
                with open(os.path.join(root, f), errors="replace") as fh:
                    blobs.append(fh.read())
        return "".join(blobs)

    # keychain
    def test_keychain_stores_via_security_stdin_and_never_in_argv_or_output(self):
        rc, out, err = self.add(TOKEN + "\n", "--token-keychain", "svc/alpha", "--token-stdin")
        self.assertEqual((rc, out.strip(), err), (0, "added target alpha", ""))
        self.assertEqual(self.stored(), {"svc/alpha|tester": TOKEN})
        self.assertEqual(self.load()["targets"][0]["token"], {"keychain": {"service": "svc/alpha"}})
        calls = self.store_calls()
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]["argv"], ["-i"])
        self.assertEqual(shlex.split(calls[0]["stdin"]),
                         ["add-generic-password", "-U", "-s", "svc/alpha", "-a", "tester", "-w", TOKEN])
        for c in self.helper_calls():
            self.assertNotIn(TOKEN, " ".join(c["argv"]))
        for r in self.log():
            self.assertNotIn(TOKEN, json.dumps(r["argv"]))
        self.assertNotIn(TOKEN, self.everything_written())
        self.assertEqual(tokens.resolve({"keychain": {"service": "svc/alpha"}}), TOKEN)

    def test_keychain_account_and_json_output(self):
        rc, doc, err = self.cli_json_add("--token-keychain", "svc/alpha", "--token-keychain-account", "bob")
        self.assertEqual((rc, doc), (0, {"ok": True, "contract": 1}))
        self.assertEqual(self.stored(), {"svc/alpha|bob": TOKEN})
        self.assertNotIn(TOKEN, err)

    def cli_json_add(self, *extra):
        rc, out, err = self.add(TOKEN + "\n", *extra, "--token-stdin", json_out=True)
        self.assertNotIn(TOKEN, out)
        return rc, json.loads(out), err

    def test_update_semantics_replaces_an_existing_item(self):
        self.assertEqual(self.add("old-token-1\n", "--token-keychain", "svc/alpha", "--token-stdin")[0], 0)
        self.assertEqual(self.cli("target", "remove", "alpha")[0], 0)
        self.assertEqual(self.add("old-token-1\n", "--token-keychain", "svc/alpha", "--token-stdin")[0], 0)
        self.assertEqual(self.stored(), {"svc/alpha|tester": "old-token-1"})
        for c in self.store_calls():
            self.assertIn(" -U ", c["stdin"])

    def test_trailing_crlf_is_stripped(self):
        self.assertEqual(self.add(TOKEN + "\r\n", "--token-keychain", "svc/alpha", "--token-stdin")[0], 0)
        self.assertEqual(self.stored(), {"svc/alpha|tester": TOKEN})

    # secret-tool
    def test_secret_tool_stores_with_token_on_stdin_only(self):
        rc, out, err = self.add(TOKEN + "\n", "--token-secret-tool", "service=engram-bridge", "target=alpha",
                                "--token-stdin")
        self.assertEqual((rc, out.strip(), err), (0, "added target alpha", ""))
        calls = self.store_calls()
        self.assertEqual(calls[0]["argv"], ["store", "--label=engram-bridge", "service", "engram-bridge", "target", "alpha"])
        self.assertEqual(calls[0]["stdin"], TOKEN)
        for c in self.helper_calls():
            self.assertNotIn(TOKEN, " ".join(c["argv"]))
        self.assertNotIn(TOKEN, self.everything_written())
        spec = {"secret_tool": {"attributes": {"service": "engram-bridge", "target": "alpha"}}}
        self.assertEqual(tokens.resolve(spec), TOKEN)

    def test_secret_tool_accepts_characters_security_cannot_quote(self):
        odd = "a b\"c'd$e\\f"
        self.assertEqual(self.add(odd + "\n", "--token-secret-tool", "k=v", "--token-stdin")[0], 0)
        self.assertEqual(self.store_calls()[0]["stdin"], odd)

    # refusals
    def test_empty_and_control_character_tokens_refused_with_nothing_saved(self):
        for bad in ("", "\n", "ab\x01cd\n", "ab\x7fcd\n"):
            for src in (("--token-keychain", "svc/alpha"), ("--token-secret-tool", "k=v")):
                rc, out, err = self.add(bad, *src, "--token-stdin")
                self.assertEqual(rc, 3, (bad, src))
                self.assertIn("refus", err)
                self.assertNotIn("ab\x01cd", err + out)
                self.assert_nothing_saved()
        self.assertEqual(self.store_calls(), [])
        self.assertEqual([r for r in self.log() if r["argv"][:2] == ["cloud", "config"]], [])

    def test_security_fails_closed_on_tokens_it_cannot_quote(self):
        for bad in ("a b", 'a"b', "a'b", "a\\b", "a$b", "a;b", "a#b", "-leading", "tok`x", "ünï"):
            rc, out, err = self.add(bad + "\n", "--token-keychain", "svc/alpha", "--token-stdin")
            self.assertEqual(rc, 3, bad)
            self.assertIn("security -i", err)
            self.assertNotIn(bad, err + out)
            self.assert_nothing_saved()
        self.assertEqual(self.store_calls(), [])

    def test_security_fails_closed_on_service_or_account_it_cannot_quote(self):
        for extra in (("--token-keychain", "my svc"), ("--token-keychain", "svc", "--token-keychain-account", 'a"b')):
            rc, _, err = self.add(TOKEN + "\n", *extra, "--token-stdin")
            self.assertEqual(rc, 3)
            self.assertIn("security -i", err)
            self.assert_nothing_saved()
        self.assertEqual(self.store_calls(), [])

    def test_stdin_with_token_env_is_a_usage_error(self):
        rc, out, err = self.add(TOKEN + "\n", "--token-env", "X", "--token-stdin")
        self.assertEqual(rc, 2)
        self.assertIn("--token-stdin cannot be combined with --token-env", err)
        self.assertNotIn(TOKEN, err + out)
        self.assert_nothing_saved()
        rc, out, _ = self.add(TOKEN + "\n", "--token-env", "X", "--token-stdin", json_out=True)
        self.assertEqual(rc, 2)
        doc = json.loads(out)
        self.assertEqual((doc["contract"], doc["ok"]), (1, False))
        self.assertEqual(doc["error"], "--token-stdin cannot be combined with --token-env")
        self.assertEqual(self.helper_calls(), [])

    def test_stdin_without_a_token_source_is_a_usage_error(self):
        rc, out, err = self.add(TOKEN + "\n", "--token-stdin")
        self.assertEqual(rc, 2)
        self.assertIn("--token-stdin requires --token-keychain or --token-secret-tool", err)
        self.assert_nothing_saved()
        rc, out, _ = self.add(TOKEN + "\n", "--token-stdin", json_out=True)
        self.assertEqual(rc, 2)
        doc = json.loads(out)
        self.assertEqual((doc["contract"], doc["ok"]), (1, False))
        self.assertEqual(doc["error"], "--token-stdin requires --token-keychain or --token-secret-tool")
        self.assertEqual(self.helper_calls(), [])

    def test_store_failure_saves_nothing_and_message_is_redacted(self):
        for src in (("--token-keychain", "svc/alpha"), ("--token-secret-tool", "k=v")):
            with mock.patch.dict(os.environ, {"FAKE_FAIL": "1"}):
                rc, out, err = self.add(TOKEN + "\n", *src, "--token-stdin")
            self.assertEqual(rc, 3)
            self.assertIn("token store", err)
            self.assertNotIn(TOKEN, out + err)
            self.assert_nothing_saved()

    def test_unverifiable_store_saves_nothing(self):
        for src in (("--token-keychain", "svc/alpha"), ("--token-secret-tool", "k=v")):
            with mock.patch.dict(os.environ, {"FAKE_NOSTORE": "1"}):
                rc, out, err = self.add(TOKEN + "\n", *src, "--token-stdin")
            self.assertEqual(rc, 3)
            self.assertNotIn(TOKEN, out + err)
            self.assertEqual(self.load()["targets"], [])

    def test_rejected_target_does_not_touch_the_secret_store(self):
        self.assertEqual(self.add(TOKEN + "\n", "--token-keychain", "svc/alpha", "--token-stdin")[0], 0)
        before = self.stored()
        rc, _, _ = self.add("other-token\n", "--token-keychain", "svc/alpha", "--token-stdin")  # duplicate name
        self.assertEqual(rc, 2)
        self.assertEqual(self.stored(), before)

    # one line, no EOF wait
    def test_reads_exactly_one_line_and_does_not_wait_for_eof(self):
        r, w = os.pipe()
        self.addCleanup(lambda: [os.close(fd) for fd in (r, w) if fd >= 0])
        os.write(w, (TOKEN + "\nsecond-line\n").encode())  # the write end stays open: no EOF
        result = {}

        def run():
            with mock.patch("sys.stdin", os.fdopen(os.dup(r), "r")):
                result["r"] = self.cli("target", "add", "alpha", "--store", self.stores["tA"], "--server",
                                       self.SERVERS["tA"], "--token-keychain", "svc/alpha", "--token-stdin")

        th = threading.Thread(target=run, daemon=True)
        th.start()
        th.join(10)
        self.assertFalse(th.is_alive(), "target add --token-stdin waited for EOF")
        self.assertEqual(result["r"][0], 0, result["r"])
        self.assertEqual(self.stored(), {"svc/alpha|tester": TOKEN})
        self.assertNotIn("second-line", json.dumps(self.helper_calls()))

    # another target's secret
    def test_existing_tokenless_target_does_not_block_storing_a_distinct_secret(self):
        rc, _, err = self.cli("target", "add", "tokenless", "--store", self.stores["tA"],
                              "--server", self.SERVERS["tA"], "--no-configure-store")
        self.assertEqual((rc, err), (0, ""))
        for flags, key in [(("--token-keychain", "svc/distinct"), "svc/distinct|tester"),
                           (("--token-secret-tool", "purpose=sync"), "purpose|sync")]:
            with self.subTest(flags=flags):
                rc, out, err = self.add(TOKEN + "\n", *flags, "--token-stdin", kind="tB", name="beta", json_out=True)
                self.assertEqual((rc, json.loads(out), err), (0, {"contract": 1, "ok": True}, ""))
                self.assertEqual(self.stored()[key], TOKEN)
                self.assertEqual(self.cli("target", "remove", "beta")[0], 0)

    def test_refuses_a_keychain_item_another_target_uses(self):
        self.assertEqual(self.add("tok-one\n", "--token-keychain", "svc/shared", "--token-stdin")[0], 0)
        before_cfg, before_store, before_calls = self.load(), self.stored(), self.helper_calls()
        for extra in (("--token-keychain", "svc/shared"),
                      ("--token-keychain", "svc/shared", "--token-keychain-account", "tester")):
            rc, out, err = self.add("tok-two\n", *extra, "--token-stdin", name="beta", kind="tB")
            self.assertEqual((rc, out), (3, ""), extra)
            self.assertIn("alpha", err)
            self.assertNotIn("tok-", err)
            self.assertEqual(self.load(), before_cfg)
            self.assertEqual(self.stored(), before_store)
            self.assertEqual(self.helper_calls(), before_calls)

    def test_other_keychain_account_or_service_is_allowed(self):
        self.assertEqual(self.add("tok-one\n", "--token-keychain", "svc/shared", "--token-stdin")[0], 0)
        rc = self.add("tok-two\n", "--token-keychain", "svc/shared", "--token-keychain-account", "bob",
                      "--token-stdin", name="beta", kind="tB")[0]
        self.assertEqual(rc, 0)
        self.assertEqual(self.stored(), {"svc/shared|tester": "tok-one", "svc/shared|bob": "tok-two"})

    def test_refuses_a_secret_tool_attribute_set_another_target_uses(self):
        self.assertEqual(self.add("tok-one\n", "--token-secret-tool", "service=eb", "target=x", "--token-stdin")[0], 0)
        before_cfg, before_store, before_calls = self.load(), self.stored(), self.helper_calls()
        rc, out, err = self.add("tok-two\n", "--token-secret-tool", "target=x", "service=eb", "--token-stdin",
                                name="beta", kind="tB")
        self.assertEqual((rc, out), (3, ""))
        self.assertIn("alpha", err)
        self.assertNotIn("tok-", err)
        self.assertEqual((self.load(), self.stored(), self.helper_calls()), (before_cfg, before_store, before_calls))
        rc = self.add("tok-two\n", "--token-secret-tool", "service=eb", "target=y", "--token-stdin",
                      name="beta", kind="tB")[0]
        self.assertEqual(rc, 0)

    def test_same_name_is_still_a_usage_error(self):
        self.assertEqual(self.add("tok-one\n", "--token-keychain", "svc/alpha", "--token-stdin")[0], 0)
        rc, _, err = self.add("tok-two\n", "--token-keychain", "svc/alpha", "--token-stdin")
        self.assertEqual(rc, 2)
        self.assertEqual(self.stored(), {"svc/alpha|tester": "tok-one"})

    # F1: an interactive terminal would echo the token
    def test_interactive_stdin_is_refused_before_anything_is_stored(self):
        class Tty(io.StringIO):
            def isatty(self):
                return True

        for src in (("--token-keychain", "svc/alpha"), ("--token-secret-tool", "k=v")):
            with mock.patch("sys.stdin", Tty(TOKEN + "\n")):
                rc, out, err = self.cli("target", "add", "alpha", "--store", self.stores["tA"], "--server",
                                        self.SERVERS["tA"], *src, "--token-stdin")
            self.assertEqual((rc, out), (2, ""))
            self.assertIn("--token-stdin needs a piped token, not an interactive terminal", err)
            self.assertNotIn(TOKEN, err)
            self.assert_nothing_saved()
        self.assertEqual(self.helper_calls(), [])
        with mock.patch("sys.stdin", Tty(TOKEN + "\n")):
            rc, out, _ = self.cli("target", "add", "alpha", "--store", self.stores["tA"], "--server",
                                  self.SERVERS["tA"], "--token-keychain", "svc/alpha", "--token-stdin", "--json")
        self.assertEqual(rc, 2)
        self.assertEqual(json.loads(out), {"contract": 1, "ok": False,
                                           "error": "--token-stdin needs a piped token, not an interactive terminal"})

    # F3: secret-tool keeps only the last of a repeated key
    def test_duplicate_secret_tool_keys_are_a_usage_error(self):
        for extra in (("--token-stdin",), ()):
            rc, out, err = self.add(TOKEN + "\n", "--token-secret-tool", "service=alpha", "service=beta", *extra)
            self.assertEqual((rc, out), (2, ""), extra)
            self.assertIn("duplicate attribute 'service'", err)
            self.assert_nothing_saved()
        self.assertEqual(self.helper_calls(), [])

    # preserve
    def test_without_the_flag_nothing_is_stored(self):
        self.assertEqual(self.add("ignored\n", "--token-keychain", "svc/alpha")[0], 0)
        self.assertEqual(self.store_calls(), [])
        self.assertEqual(self.stored(), {})


if __name__ == "__main__":
    unittest.main()
