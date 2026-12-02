"""Environment checks. Read-only: never pushes, enrolls or imports."""
import os
import shutil

from . import bridge, schedule
from . import config as cfgmod
from . import engram as eg
from . import tokens
from .errors import BridgeError, ConfigError, SafetyError, SecretError


def run(cfg_path):
    """Return (checks, config_valid). Check order follows the contract's id list."""
    checks = []

    def add(cid, target, status, message):
        checks.append({"id": cid, "target": target, "status": status, "message": message})

    try:
        cfg = cfgmod.load(cfg_path)
        cfg_error = None
    except (ConfigError, SafetyError) as ex:
        cfg, cfg_error = None, str(ex)
    eng = bridge.make_engram(cfg) if cfg else eg.Engram()

    have_bin = shutil.which(eng.bin) is not None
    if have_bin:
        add("engram.binary", None, "ok", "found %s" % shutil.which(eng.bin))
        try:
            v = eg.parse_cli_version(eng.run(None, ["version"]))
            ok = eg.supported(v)
            add("engram.version", None, "ok" if ok else "fail",
                "engram %s (supported %s)" % (v, eg.SUPPORTED) if ok
                else "engram %s is outside the supported range %s" % (v, eg.SUPPORTED))
        except BridgeError as ex:
            add("engram.version", None, "fail", str(ex))
    else:
        add("engram.binary", None, "fail",
            "engram executable %r not found (set ENGRAM_BRIDGE_ENGRAM_BIN or put engram on PATH)" % eng.bin)

    if cfg is None:
        add("config.valid", None, "fail", cfg_error)
        return checks, False
    add("config.valid", None, "ok", "%s: %d target(s)" % (cfg_path, len(cfg.targets)))

    if os.path.isdir(cfg.source):
        add("source.store", None, "ok", cfg.source)
    else:
        add("source.store", None, "fail", "source store %s is not a directory" % cfg.source)

    for t in cfg.targets:
        store_ok = os.path.isdir(t.store)
        if store_ok:
            add("target.store", t.name, "ok", t.store)
        else:
            add("target.store", t.name, "fail", "target store %s is not a directory" % t.store)
        token = None
        try:
            token = tokens.resolve(t.token)
            if t.token:
                add("target.token", t.name, "ok", "token available from %s" % tokens.describe(t.token))
            else:
                add("target.token", t.name, "warn", "no token configured (server without auth)")
        except SecretError as ex:
            add("target.token", t.name, "fail", str(ex))
        if not (have_bin and store_ok):
            continue
        try:
            out = eng.run(t.store, ["cloud", "status"], token)
            server = eg.parse_server(out)
            if server == t.server:
                add("target.server", t.name, "ok", server)
            else:
                add("target.server", t.name, "fail", "store reports server %r, expected %r" % (server, t.server))
            srv, cli = eg.parse_versions(out)
            good = eg.supported(srv) and eg.supported(cli)
            add("target.server_version", t.name, "ok" if good else "fail",
                "server %s, CLI %s (supported %s)" % (srv, cli, eg.SUPPORTED))
        except BridgeError as ex:
            if not any(c["id"] == "target.server" and c["target"] == t.name for c in checks):
                add("target.server", t.name, "fail", str(ex))
            add("target.server_version", t.name, "fail", str(ex))
        problems = []
        for p in t.projects:
            try:
                if not eg.parse_enrollment(eng.run(t.store, ["cloud", "status", "--project", p], token)):
                    problems.append("%s is not enrolled in the target store" % p)
                if bridge.source_enrolled(eng, cfg, p):
                    problems.append("%s is enrolled in the source store's cloud" % p)
            except BridgeError as ex:
                problems.append("%s: %s" % (p, ex))
        if problems:
            add("target.enrollment", t.name, "fail", "; ".join(problems))
        else:
            add("target.enrollment", t.name, "ok", "%d project(s) checked" % len(t.projects))
    add("schedule.installed", None, *schedule.check())
    return checks, True
