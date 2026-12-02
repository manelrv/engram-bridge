"""Scheduled runs: launchd agent (macOS) or systemd user timer (Linux). Never embeds tokens."""
import os
import plistlib
import shutil
import subprocess
import sys
import unicodedata

from . import config as cfgmod
from .engram import redact, scrubbed_env
from .errors import BridgeError, ConfigError

LABEL = "io.github.manelrv.engram-bridge"
SERVICE = "engram-bridge.service"
TIMER = "engram-bridge.timer"
MIN_INTERVAL, MAX_INTERVAL, DEFAULT_INTERVAL = 5, 1440, 30


def platform():
    """'darwin', 'linux' or the raw sys.platform. Tests patch this."""
    return "darwin" if sys.platform == "darwin" else "linux" if sys.platform.startswith("linux") else sys.platform


def _supported():
    p = platform()
    if p not in ("darwin", "linux"):
        raise ConfigError("scheduling is not supported on %s (macOS and Linux only)" % p)
    return p


def run_tool(argv, hide=()):
    """Run launchctl/systemctl (found via PATH) with the scrubbed environment of secret helpers: no ENGRAM_*
    variable and none of the `hide` token variables. Returns (returncode, output). Tests stub it via PATH."""
    try:
        p = subprocess.run(argv, env=scrubbed_env(hide), capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired) as ex:
        return 127, str(ex)
    return p.returncode, ((p.stdout or "") + (p.stderr or "")).strip()


def _refuse_control_characters(values):
    for v in values:
        if any(unicodedata.category(c) == "Cc" or c in "\u2028\u2029" for c in v):
            raise ConfigError("refusing to write a unit file: %r contains a control character" % v)


def exe_path():
    argv0 = sys.argv[0] if sys.argv else ""
    _refuse_control_characters([argv0])
    if os.path.basename(argv0) == "engram-bridge" and os.path.isfile(argv0):
        return os.path.abspath(argv0)
    found = shutil.which("engram-bridge")
    if not found:
        raise ConfigError("cannot locate the engram-bridge executable (is it on PATH?)")
    return os.path.abspath(found)


def _env_vars(config_flag):
    engram_bin = os.environ.get("ENGRAM_BRIDGE_ENGRAM_BIN")
    cfg = config_flag or os.environ.get("ENGRAM_BRIDGE_CONFIG")
    # Raw values first: abspath/expanduser/dirname would normalize a hidden control character away.
    _refuse_control_characters([v for v in (engram_bin, cfg, os.environ.get("PATH")) if v])
    found = shutil.which(engram_bin or "engram")
    dirs = [os.path.dirname(os.path.abspath(found))] if found else []
    dirs += [d for d in os.environ.get("PATH", "").split(os.pathsep) if d]
    path = os.pathsep.join(dict.fromkeys(dirs))
    env = {"PATH": path}
    if cfg:
        env["ENGRAM_BRIDGE_CONFIG"] = os.path.abspath(os.path.expanduser(cfg))
    if engram_bin:
        env["ENGRAM_BRIDGE_ENGRAM_BIN"] = engram_bin
    return env


def _home():
    return os.path.expanduser("~")


def log_path():
    """The launchd run log (macOS)."""
    return os.path.join(_home(), "Library", "Logs", "engram-bridge.log")


def paths(plat=None):
    plat = plat or _supported()
    if plat == "darwin":
        return [os.path.join(_home(), "Library", "LaunchAgents", LABEL + ".plist")]
    base = os.environ.get("XDG_CONFIG_HOME") or os.path.join(_home(), ".config")
    return [os.path.join(base, "systemd", "user", n) for n in (SERVICE, TIMER)]


def _q(value):
    """Quote for a systemd unit value."""
    v = value.replace("\\", "\\\\").replace('"', '\\"').replace("%", "%%").replace("$", "$$")
    return '"%s"' % v


def render(plat, exe, interval, env):
    """Return {path: file bytes}."""
    files = paths(plat)
    _refuse_control_characters([exe, _home(), *files, *env.keys(), *env.values()])
    if plat == "darwin":
        log = log_path()
        doc = {"Label": LABEL, "ProgramArguments": [exe, "run"], "StartInterval": interval * 60,
               "RunAtLoad": True, "StandardOutPath": log, "StandardErrorPath": log,
               "EnvironmentVariables": env}
        return {files[0]: plistlib.dumps(doc)}
    envlines = "".join("Environment=%s\n" % _q("%s=%s" % kv) for kv in env.items())
    service = ("[Unit]\nDescription=engram-bridge: route Engram projects to secondary stores\n\n"
               "[Service]\nType=oneshot\nExecStart=%s run\n%s" % (_q(exe), envlines))
    timer = ("[Unit]\nDescription=Run engram-bridge every %d minutes\n\n[Timer]\nOnBootSec=2min\n"
             "OnUnitActiveSec=%dmin\nPersistent=true\n\n[Install]\nWantedBy=timers.target\n" % (interval, interval))
    return {files[0]: service.encode(), files[1]: timer.encode()}


def _domain():
    return "gui/%d" % os.getuid()


def install_commands(plat):
    if plat == "darwin":
        return [["launchctl", "bootout", "%s/%s" % (_domain(), LABEL)],
                ["launchctl", "bootstrap", _domain(), paths(plat)[0]]]
    return [["systemctl", "--user", "daemon-reload"], ["systemctl", "--user", "enable", "--now", TIMER]]


def uninstall_commands(plat):
    if plat == "darwin":
        return [["launchctl", "bootout", "%s/%s" % (_domain(), LABEL)]]
    return [["systemctl", "--user", "disable", "--now", TIMER], ["systemctl", "--user", "daemon-reload"]]


def _write(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "wb") as f:
        f.write(data)
    os.replace(tmp, path)


def _fail(argv, rc, output):
    raise BridgeError("%s exited %d: %s" % (" ".join(argv[:3]), rc, output[-300:]))


def install(interval, config_flag, dry_run):
    """Returns (platform, files, commands, contents)."""
    plat = _supported()
    hide = cfgmod.token_env_names(cfgmod.config_path(config_flag))
    exe = exe_path()
    contents = render(plat, exe, interval, _env_vars(config_flag))
    cmds = install_commands(plat)
    if not dry_run:
        for path, data in contents.items():
            _write(path, data)
        if plat == "darwin":
            os.makedirs(os.path.join(_home(), "Library", "Logs"), exist_ok=True)
            run_tool(cmds[0], hide)  # not loaded is fine
            todo = cmds[1:]
        else:
            todo = cmds
        for argv in todo:
            rc, output = run_tool(argv, hide)
            if rc != 0:
                _fail(argv, rc, output)
    return plat, list(contents), cmds, contents


def uninstall(dry_run, config_flag=None):
    plat = _supported()
    hide = cfgmod.token_env_names(cfgmod.config_path(config_flag))
    files, cmds = paths(plat), uninstall_commands(plat)
    if not dry_run:
        run_tool(cmds[0], hide)  # bootout/disable: not loaded is fine
        for path in files:
            try:
                os.unlink(path)
            except FileNotFoundError:
                pass
        for argv in cmds[1:]:
            rc, output = run_tool(argv, hide)
            if rc != 0:
                _fail(argv, rc, output)
    return plat, files, cmds


def check(hide=()):
    """(status, message) for doctor."""
    plat = platform()
    if plat not in ("darwin", "linux"):
        return "warn", "scheduling is not supported on %s" % plat
    files = paths(plat)
    missing = [f for f in files if not os.path.exists(f)]
    if missing:
        return "warn", "not installed (run `engram-bridge install-schedule`)"
    argv = (["launchctl", "print", "%s/%s" % (_domain(), LABEL)] if plat == "darwin"
            else ["systemctl", "--user", "is-enabled", TIMER])
    rc, _ = run_tool(argv, hide)
    if rc != 0:
        return "warn", "installed at %s but not loaded/enabled" % files[0]
    return "ok", "%s loaded (%s)" % ("launchd agent" if plat == "darwin" else "systemd timer", files[-1])


def log_source():
    """Where log_tail reads from: the launchd log path (macOS) or the journalctl command (Linux)."""
    if _supported() == "darwin":
        return log_path()
    return "journalctl --user -u %s" % SERVICE


def log_missing():
    """True on macOS when the scheduled run has not written its log yet."""
    return _supported() == "darwin" and not os.path.lexists(log_path())


def log_tail(lines=200, hide=(), known=()):
    """Last lines of the scheduled-run log: the launchd log file (macOS) or the user journal of the service
    (Linux). Raises BridgeError when there is none."""
    plat = _supported()
    if plat == "darwin":
        try:
            with open(log_path(), encoding="utf-8", errors="replace") as f:
                return "".join(f.readlines()[-lines:])
        except OSError as ex:
            raise BridgeError("cannot read %s: %s" % (log_path(), ex.strerror or type(ex).__name__))
    rc, output = run_tool(["journalctl", "--user", "-u", SERVICE, "-n", str(lines), "--no-pager"], hide)
    if rc != 0:
        raise BridgeError("journalctl exited %d: %s" % (rc, redact(output[-300:], known)))
    return output
