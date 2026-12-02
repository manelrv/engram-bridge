import os
import shutil
import tempfile
import unittest
from unittest import mock

from engram_bridge import tokens
from engram_bridge.errors import SecretError

TOKEN = "synthetic-secret-token-123456"


class Tokens(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        p = mock.patch.dict(os.environ, {"PATH": self.tmp, "USER": "tester"})
        p.start()
        self.addCleanup(p.stop)

    def exe(self, name, out=TOKEN + "\n", rc=0):
        path = os.path.join(self.tmp, name)
        with open(path, "w") as f:
            f.write("#!/bin/sh\necho \"$@\" > '%s.argv'\nprintf '%%s' '%s'\nexit %d\n" % (path, out, rc))
        os.chmod(path, 0o755)

    def argv(self, name):
        with open(os.path.join(self.tmp, name + ".argv")) as f:
            return f.read().split()

    def test_none_means_no_token(self):
        self.assertIsNone(tokens.resolve(None))

    def test_keychain_default_account_is_user(self):
        self.exe("security")
        self.assertEqual(tokens.resolve({"keychain": {"service": "svc"}}), TOKEN)
        self.assertEqual(self.argv("security"), ["find-generic-password", "-s", "svc", "-a", "tester", "-w"])

    def test_keychain_explicit_account(self):
        self.exe("security")
        tokens.resolve({"keychain": {"service": "svc", "account": "me"}})
        self.assertEqual(self.argv("security"), ["find-generic-password", "-s", "svc", "-a", "me", "-w"])

    def test_secret_tool(self):
        self.exe("secret-tool")
        spec = {"secret_tool": {"attributes": {"service": "engram-bridge", "target": "personal"}}}
        self.assertEqual(tokens.resolve(spec), TOKEN)
        self.assertEqual(self.argv("secret-tool"), ["lookup", "service", "engram-bridge", "target", "personal"])

    def test_env(self):
        with mock.patch.dict(os.environ, {"MY_TOKEN": TOKEN}):
            self.assertEqual(tokens.resolve({"env": "MY_TOKEN"}), TOKEN)

    def test_missing_secret_raises(self):
        self.exe("security", out="", rc=44)
        with self.assertRaises(SecretError) as cm:
            tokens.resolve({"keychain": {"service": "svc"}})
        self.assertIn("keychain:svc", str(cm.exception))

    def test_empty_secret_is_missing(self):
        self.exe("secret-tool", out="\n")
        with self.assertRaises(SecretError):
            tokens.resolve({"secret_tool": {"attributes": {"a": "b"}}})
        with mock.patch.dict(os.environ, {"EMPTY_TOKEN": ""}), self.assertRaises(SecretError):
            tokens.resolve({"env": "EMPTY_TOKEN"})

    def test_unset_env_and_missing_executable(self):
        with self.assertRaises(SecretError) as cm:
            tokens.resolve({"env": "NOPE_TOKEN_VAR"})
        self.assertIn("env:NOPE_TOKEN_VAR", str(cm.exception))
        with self.assertRaises(SecretError):
            tokens.resolve({"keychain": {"service": "svc"}})  # no `security` on PATH

    def test_describe(self):
        self.assertEqual(tokens.describe({"keychain": {"service": "s"}}), "keychain:s")
        self.assertEqual(tokens.describe({"env": "V"}), "env:V")
        self.assertEqual(tokens.describe({"secret_tool": {"attributes": {"a": "b"}}}), "secret-tool:a=b")
        self.assertEqual(tokens.describe(None), "none")


if __name__ == "__main__":
    unittest.main()
