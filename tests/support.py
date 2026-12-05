"""Shared fixtures: a fake `engram` executable that records calls and returns canned output."""
import io
import json
import os
import shutil
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest import mock

from engram_bridge import cli

STUB = r'''#!/usr/bin/env python3
import json, os, sys
d = os.environ["STUB_DIR"]
data = os.environ.get("ENGRAM_DATA_DIR")
kind = os.path.basename(data) if data else "none"
rec = {"kind": kind, "argv": sys.argv[1:], "data_dir": data,
       "token": os.environ.get("ENGRAM_CLOUD_TOKEN"),
       "no_update": os.environ.get("ENGRAM_NO_UPDATE_CHECK"),
       "env_keys": sorted(os.environ)}
open(os.path.join(d, "log.jsonl"), "a").write(json.dumps(rec) + "\n")
if sys.argv[1] == "export":
    open(sys.argv[2], "w").write("{}")
    t = os.path.dirname(sys.argv[2])
    open(os.path.join(d, "tmpdirs"), "a").write(t + " " + oct(os.stat(t).st_mode & 0o777) + "\n")
canned = json.load(open(os.path.join(d, "canned.json")))
key = kind + " " + " ".join(sys.argv[1:])
best = None
for k in canned:
    if key.startswith(k) and (best is None or len(k) > len(best)):
        best = k
project = sys.argv[sys.argv.index("--project") + 1] if "--project" in sys.argv[1:-1] else ""
only = "%s %s@%s" % (kind, sys.argv[1], project)  # a reply for one project, e.g. "src export@notes"
if project and only in canned:
    best = only
r = canned.get(best, {"out": "", "rc": 0})
if isinstance(r, list):  # a sequence: one reply per call, the last one repeats
    cp = os.path.join(d, "counters.json")
    counters = json.load(open(cp)) if os.path.exists(cp) else {}
    i = counters.get(best, 0)
    counters[best] = i + 1
    json.dump(counters, open(cp, "w"))
    r = r[min(i, len(r) - 1)]
if "hex" in r:  # raw bytes, for output that is not valid UTF-8
    sys.stdout.flush()
    sys.stdout.buffer.write(bytes.fromhex(r["hex"]))
else:
    sys.stdout.write(r.get("out", "").replace("{project}", project))
sys.stdout.flush()
sys.stderr.write(r.get("err", ""))
sys.exit(r.get("rc", 0))
'''


def status_out(server, enrolled=None, versions="Versions: server 3.7.2; installed CLI 3.7.2\n"):
    s = "Cloud status: configured\nServer: %s\n" % server
    s += versions
    if enrolled is not None:
        s += "Project enrollment: %s ({project})\n" % ("enrolled" if enrolled else "not enrolled")
    return s


class Base(unittest.TestCase):
    SERVERS = {"tA": "https://a.example", "tB": "https://b.example"}

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.stub = os.path.join(self.tmp, "stub")
        os.mkdir(self.stub)
        self.engram = os.path.join(self.stub, "engram")
        with open(self.engram, "w") as f:
            f.write(STUB)
        os.chmod(self.engram, 0o755)
        self.canned = {}
        self.src = os.path.join(self.tmp, "src")
        self.stores = {k: os.path.join(self.tmp, k) for k in self.SERVERS}
        for d in [self.src, *self.stores.values()]:
            os.mkdir(d)
        open(os.path.join(self.src, "engram.db"), "w").close()  # an initialized Engram store
        self.cfgdir = os.path.join(self.tmp, "cfg")
        self.cfg = os.path.join(self.cfgdir, "config.json")
        env = {
            "ENGRAM_BRIDGE_ENGRAM_BIN": self.engram, "STUB_DIR": self.stub,
            "ENGRAM_BRIDGE_CONFIG": self.cfg, "ENGRAM_BRIDGE_TOKEN_A": "env-token-A",
            "ENGRAM_BRIDGE_TOKEN_B": "env-token-B",
            "ENGRAM_CLOUD_SERVER": "https://hostile.example", "ENGRAM_CLOUD_TOKEN": "hostile-token",
            "ENGRAM_URL": "http://127.0.0.1:7437", "ENGRAM_CLOUD_SYNC": "1", "ENGRAM_PORT": "7437",
            "ENGRAM_DATA_DIR": "/should/be/overridden",
            # Never read the developer's real scheduled agent/timer (schedule.installed).
            "HOME": os.path.join(self.tmp, "home"), "XDG_CONFIG_HOME": os.path.join(self.tmp, "home", ".config"),
        }
        p = mock.patch.dict(os.environ, env)
        p.start()
        self.addCleanup(p.stop)
        # Cloud HTTP is faked: GET /health answers like Engram Cloud; GET /sync/pull needs the target's token.
        self.http = []
        self.tokens_ok = {"https://a.example": "env-token-A", "https://b.example": "env-token-B"}
        self.http_down = set()
        self.http_override = {}  # (base, "health" | "pull") -> (status, body)
        hp = mock.patch("engram_bridge.cloud._get", side_effect=self._fake_get)
        hp.start()
        self.addCleanup(hp.stop)
        self.set("none version", "engram 3.7.2\n")
        self.set("src cloud status --project", status_out("x", False))
        for k, server in self.SERVERS.items():
            self.set(k + " cloud status", status_out(server, True))
            self.set(k + " cloud config", "\u2713 Cloud server set to %s\n" % server)
            self.set(k + " import", "3 imported, 0 updated, 1 skipped\n")

    def _fake_get(self, url, token=None):
        import urllib.error
        self.http.append({"url": url, "token": token})
        base, _, path = url.partition("/sync/pull")
        if not path:
            base = url[:-len("/health")]
        if base in self.http_down:
            raise urllib.error.URLError("connection refused")
        kind = "health" if url.endswith("/health") else "pull"
        if (base, kind) in self.http_override:
            return self.http_override[(base, kind)]
        if kind == "health":
            return 200, json.dumps({"service": "engram-cloud", "status": "ok"})
        if token != self.tokens_ok.get(base):
            return 401, "unauthorized: unknown token"
        return 200, json.dumps({"version": 2, "chunks": []})

    def set(self, key, out="", rc=0, err=""):
        self.canned[key] = {"out": out, "rc": rc, "err": err}
        with open(os.path.join(self.stub, "canned.json"), "w") as f:
            json.dump(self.canned, f)

    def set_raw(self, key, data, rc=0):
        self.canned[key] = {"hex": data.hex(), "rc": rc}
        with open(os.path.join(self.stub, "canned.json"), "w") as f:
            json.dump(self.canned, f)

    def set_seq(self, key, outs):
        self.canned[key] = [{"out": o, "rc": 0} for o in outs]
        with open(os.path.join(self.stub, "canned.json"), "w") as f:
            json.dump(self.canned, f)

    def target(self, name, kind, projects=(), token="env", server=None):
        tok = {"env": {"env": "ENGRAM_BRIDGE_TOKEN_" + kind[-1]}}.get(token, token) if isinstance(token, (str, type(None))) \
            else token
        t = {"name": name, "store": self.stores[kind], "server": server or self.SERVERS[kind],
             "projects": list(projects)}
        if tok is not None:
            t["token"] = tok
        return t

    def write_config(self, targets=None, source=None, keep_local=None):
        if targets is None:
            targets = [self.target("alpha", "tA", ["a"]), self.target("beta", "tB", ["b"])]
        os.makedirs(self.cfgdir, exist_ok=True)
        with open(self.cfg, "w") as f:
            src = {"store": source or self.src}
            if keep_local is not None:
                src["keep_local"] = list(keep_local)
            json.dump({"version": 1, "source": src, "targets": targets}, f)

    def log(self):
        try:
            with open(os.path.join(self.stub, "log.jsonl")) as f:
                return [json.loads(l) for l in f]
        except FileNotFoundError:
            return []

    def calls(self, kind=None):
        return [r for r in self.log() if kind is None or r["kind"] == kind]

    def cli(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            try:
                rc = cli.main(list(args))
            except SystemExit as ex:
                rc = ex.code
        return rc, out.getvalue(), err.getvalue()

    def cli_json(self, *args):
        rc, out, err = self.cli(*args, "--json")
        return rc, json.loads(out), err

    def state(self):
        with open(os.path.join(self.cfgdir, "state.json")) as f:
            return json.load(f)

    def assert_no_pushes(self):
        for r in self.log():
            a = r["argv"]
            self.assertNotEqual(a[0], "sync")
            self.assertNotIn(a[:2], (["cloud", "enroll"], ["cloud", "upgrade"]))
            self.assertNotEqual(a[0], "import")
