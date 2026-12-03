"""Environment checks. Read-only: never pushes, enrolls or imports."""
import os
import shutil

from . import bridge, cloud, schedule
from . import config as cfgmod
from . import engram as eg
from . import tokens
from .errors import BridgeError, ConfigError, SafetyError, SecretError


PROBE_PROJECT = "engram-bridge-doctor-probe"
OVERRIDE_VARS = ("ENGRAM_CLOUD_SERVER", "ENGRAM_CLOUD_TOKEN", "ENGRAM_DATA_DIR", "ENGRAM_URL")
LOCAL_BIN_EXPORT = 'export PATH="$HOME/.local/bin:$PATH"'


def _is_executable_file(path):
    return os.path.isfile(path) and os.access(path, os.X_OK)


def _path_hint(binary):
    """When `engram` sits in ~/.local/bin but that directory is not on PATH, the line that fixes it."""
    local = os.path.expanduser("~/.local/bin")
    on_path = os.path.realpath(local) in [os.path.realpath(d) for d in os.environ.get("PATH", "").split(os.pathsep) if d]
    if binary == "engram" and not on_path and _is_executable_file(os.path.join(local, binary)):
        return "; engram exists in ~/.local/bin, which is not on PATH: %s" % LOCAL_BIN_EXPORT
    return ""


def _status(ok, message):
    return ("ok" if ok else "fail"), message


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
    eng = bridge.make_engram(cfg) if cfg else eg.Engram(extra_strip=cfgmod.token_env_names(cfg_path))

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
            "engram executable %r not found (set ENGRAM_BRIDGE_ENGRAM_BIN or put engram on PATH)%s"
            % (eng.bin, _path_hint(eng.bin)))

    set_vars = [n for n in OVERRIDE_VARS if n in os.environ]  # names only: the values may be secrets
    if set_vars:
        add("env.overrides", None, "warn", "%s set in the environment: engram-bridge ignores them, but `engram` "
            "commands you run by hand use them for every store" % ", ".join(set_vars))
    else:
        add("env.overrides", None, "ok", "no ENGRAM_* override set")

    if cfg is None:
        add("config.valid", None, "fail", cfg_error)
        return checks, False
    add("config.valid", None, "ok", "%s: %d target(s)" % (cfg_path, len(cfg.targets)))

    if os.path.isdir(cfg.source):
        add("source.store", None, "ok", cfg.source)
    else:
        add("source.store", None, "fail", "source store %s is not a directory" % cfg.source)

    sched_status, sched_message = schedule.check(eng.extra_strip)
    for t in cfg.targets:
        store_ok = os.path.isdir(t.store)
        if store_ok:
            add("target.store", t.name, "ok", t.store)
        else:
            add("target.store", t.name, "fail", "target store %s is not a directory" % t.store)
        token, token_error = None, None
        try:
            token = tokens.resolve(t.token, eng.extra_strip)
        except SecretError as ex:
            token_error = str(ex)
        engram_ok = have_bin and store_ok
        if engram_ok:
            try:
                server = eg.parse_server(eng.run(t.store, ["cloud", "status"], hide=[token]))
                if server == t.server:  # compare raw values; redact only the message
                    add("target.server", t.name, "ok", eg.redact(server, [token]))
                else:
                    shown = [eg.redact(v, [token]) for v in (server, t.server)]
                    add("target.server", t.name, "fail", "store reports server %r, expected %r" % tuple(shown))
            except BridgeError as ex:
                add("target.server", t.name, "fail", str(ex))
        health, health_message = _status(*cloud.health(t.server))
        add("target.server_health", t.name, health, eg.redact(health_message, [token]))
        if token_error:
            add("target.token", t.name, "fail", token_error)
        elif not t.token:
            add("target.token", t.name, "warn", "no token configured (server without auth)")
        else:
            ok, message = cloud.probe_token(t.server, token, t.projects[0] if t.projects else PROBE_PROJECT)
            message = eg.redact(message, [token])
            if not ok:
                add("target.token", t.name, "fail", message)
            elif "env" in t.token and sched_status == "ok":
                add("target.token", t.name, "warn", "scheduled runs do not inherit your shell environment; "
                    "use keychain/secret-tool (token available from %s)" % tokens.describe(t.token))
            else:
                add("target.token", t.name, "ok", "%s (from %s)" % (message, tokens.describe(t.token)))
        if not engram_ok:
            continue
        problems = []
        for p in t.projects:
            try:
                if not eg.parse_enrollment(eng.run(t.store, ["cloud", "status", "--project", p], hide=[token]), p):
                    problems.append("%s is not enrolled in the target store" % p)
                if bridge.source_enrolled(eng, cfg, p):
                    problems.append("%s is enrolled in the source store's cloud" % p)
            except BridgeError as ex:
                problems.append("%s: %s" % (p, ex))
        if problems:
            add("target.enrollment", t.name, "fail", "; ".join(problems))
        else:
            add("target.enrollment", t.name, "ok", "%d project(s) checked" % len(t.projects))
    add("schedule.installed", None, sched_status, sched_message)
    return checks, True
