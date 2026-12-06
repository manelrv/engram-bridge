"""Command line interface. Exit codes: 0 ok, 1 failure, 2 usage/config error, 3 safety refusal."""
import argparse
import copy
import json
import os
import sys
import unicodedata

from . import CONTRACT, __version__, bridge, doctor, schedule
from . import config as cfgmod
from . import engram as eg
from . import tokens
from .errors import BridgeError, ConfigError, SafetyError, SecretError


def _abs_store(value):
    return value if value.startswith("~") else os.path.abspath(value)


_usage_json = False  # set by main(): under --json a usage error is the contract envelope, not argparse text


class Parser(argparse.ArgumentParser):
    def error(self, message):
        if _usage_json:
            print(json.dumps({"contract": CONTRACT, "ok": False, "error": message}))
            self.exit(2)
        self.print_usage(sys.stderr)
        self.exit(2, "%s: error: %s\n" % (self.prog, message))


def build_parser():
    common = Parser(add_help=False, allow_abbrev=False)
    common.add_argument("--json", action="store_true", default=argparse.SUPPRESS,
                        help="machine-readable output on stdout")
    common.add_argument("--config", metavar="PATH", default=argparse.SUPPRESS, help="config file path")
    p = Parser(prog="engram-bridge", allow_abbrev=False, description="Route selected Engram projects to a second store and cloud "
                                                  "(unofficial companion tool).")
    p.add_argument("--json", action="store_true")
    p.add_argument("--config", metavar="PATH")
    sub = p.add_subparsers(dest="command", metavar="COMMAND", parser_class=Parser)
    sub.required = True

    def cmd(name, help):
        return sub.add_parser(name, parents=[common], help=help, description=help, allow_abbrev=False)

    c = cmd("init", "create the config file (refuses to overwrite)")
    c.add_argument("--source", metavar="DIR",
                   help="source Engram data directory (default: $ENGRAM_DATA_DIR, else ~/.engram)")

    t = cmd("target", "manage targets")
    tsub = t.add_subparsers(dest="target_command", metavar="ACTION", parser_class=Parser)
    tsub.required = True
    ta = tsub.add_parser("add", parents=[common], help="add a target", allow_abbrev=False)
    ta.add_argument("name")
    ta.add_argument("--store", metavar="DIR", help="target store directory (default: ~/.engram-NAME)")
    ta.add_argument("--server", required=True, metavar="URL")
    g = ta.add_mutually_exclusive_group()
    g.add_argument("--token-keychain", metavar="SERVICE")
    ta.add_argument("--token-keychain-account", metavar="ACCOUNT",
                    help="Keychain account for --token-keychain (default: $USER)")
    g.add_argument("--token-secret-tool", nargs="+", metavar="K=V")
    g.add_argument("--token-env", metavar="VAR")
    ta.add_argument("--token-stdin", action="store_true",
                    help="read the token from stdin (one line) and store it in the Keychain or secret-tool item "
                         "named by --token-keychain / --token-secret-tool; never passed in argv")
    ta.add_argument("--pull", action="store_true",
                    help="also bring this target's cloud memories into the MAIN store after each run (`engram import`; "
                         "this writes the main store; default off)")
    ta.add_argument("--no-configure-store", action="store_true",
                    help="do not run `engram cloud config --server URL` against the target store")
    tr = tsub.add_parser("remove", parents=[common], help="remove a target from the config (never deletes data)",
                        allow_abbrev=False)
    tr.add_argument("name")

    tp = tsub.add_parser("pull", parents=[common], allow_abbrev=False,
                         help="turn pull-back on or off for a target (writes the main store when on)",
                         description="Pull-back: when on, `run` also exports each routed project from the target store "
                                     "and imports it into the MAIN store with `engram import` (idempotent, "
                                     "last-writer-wins). This writes the main store. No Engram call is made here.")
    tp.add_argument("name")
    tp.add_argument("state", choices=["on", "off"])

    cmd("list", "projects per target, and the projects kept local on purpose")
    c = cmd("keep-local", "declare projects that stay in the main store only (no warning for them); no Engram call")
    c.add_argument("project", nargs="+")
    c.add_argument("--remove", action="store_true", help="stop keeping these projects local")
    c = cmd("add", "enroll a project in a target store and add it to the target's list")
    c.add_argument("project")
    c.add_argument("--target", required=True, metavar="NAME")
    c = cmd("remove", "remove a project from its target's list (never deletes data)")
    c.add_argument("project")
    c = cmd("run", "bridge the listed projects")
    c.add_argument("--target", metavar="NAME", action="append", default=[])
    c.add_argument("--project", metavar="P", action="append", default=[])
    c.add_argument("--dry-run", action="store_true")
    cmd("status", "last result per project, and the main-store projects that are in no cloud")
    cmd("doctor", "environment checks")
    c = cmd("install-schedule", "install the launchd agent (macOS) or systemd user timer (Linux)")
    c.add_argument("--interval", type=_interval, default=schedule.DEFAULT_INTERVAL, metavar="MINUTES",
                   help="minutes between runs (%d-%d, default %d)" % (schedule.MIN_INTERVAL, schedule.MAX_INTERVAL,
                                                                       schedule.DEFAULT_INTERVAL))
    c.add_argument("--dry-run", action="store_true", help="print the files and commands without applying them")
    c = cmd("uninstall-schedule", "remove the scheduled run")
    c.add_argument("--dry-run", action="store_true", help="print the files and commands without applying them")
    c = cmd("project", "the Engram project for a directory, as Engram resolves it, and its target")
    c.add_argument("--cwd", metavar="DIR", help="directory (default: current directory)")
    c = cmd("log", "tail of the scheduled-run log (launchd log file on macOS, user journal on Linux), redacted")
    c.add_argument("--lines", type=_log_lines, default=LOG_LINES_DEFAULT, metavar="N",
                   help="number of lines (1-%d, default %d)" % (LOG_LINES_MAX, LOG_LINES_DEFAULT))
    cmd("source", "the main (source) store's projects and cloud enrollment (read-only; managed by Engram, not by engram-bridge)")
    cmd("setup", "guided first run: main store, target, token, checks, schedule (human use; not part of the JSON contract)")
    cmd("tui", "interactive panel: targets, projects, last runs, sync, doctor (human use; not part of the JSON contract)")
    cmd("version", "tool version and supported Engram range")
    return p


def _interval(value):
    try:
        n = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError("invalid minutes %r" % value)
    if not schedule.MIN_INTERVAL <= n <= schedule.MAX_INTERVAL:
        raise argparse.ArgumentTypeError("interval must be between %d and %d minutes"
                                         % (schedule.MIN_INTERVAL, schedule.MAX_INTERVAL))
    return n


LOG_LINES_DEFAULT, LOG_LINES_MAX = 50, 500


def _log_lines(value):
    try:
        n = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError("invalid --lines %r" % value)
    if not 1 <= n <= LOG_LINES_MAX:
        raise argparse.ArgumentTypeError("--lines must be between 1 and %d" % LOG_LINES_MAX)
    return n


class Out:
    def __init__(self, as_json):
        self.json = as_json

    def emit(self, doc, human=None):
        if self.json:
            print(json.dumps(dict(doc, contract=CONTRACT)))
        elif human:
            print(human)


def _load(args):
    return cfgmod.load(cfgmod.config_path(getattr(args, "config", None)))


def _check_name(project):
    if not cfgmod.PROJECT_RE.fullmatch(project):
        raise ConfigError("invalid project name %r (letters, digits, . _ -)" % project)


def _write(cfg_path, raw):
    """Validate the edited config, then save it atomically."""
    cfgmod.validate(raw)
    cfgmod.save(cfg_path, raw)


def is_engram_store(directory):
    """True when `directory` is an initialized Engram data directory (Engram has created its engram.db)."""
    return os.path.isfile(os.path.join(os.path.expanduser(directory), "engram.db"))


def _not_empty(flag, value):
    if value == "":  # an explicit empty value is a mistake, never a request for the default
        raise ConfigError("%s must not be empty" % flag)


def cmd_init(args, out):
    _not_empty("--source", args.source)
    path = cfgmod.config_path(args.config)
    if os.path.exists(path):
        raise ConfigError("config already exists at %s; refusing to overwrite" % path)
    defaulted = args.source is None
    source = _abs_store(args.source or os.environ.get("ENGRAM_DATA_DIR") or "~/.engram")
    if not is_engram_store(source):
        raise ConfigError("%s is not an initialized Engram store (no engram.db): run `engram` once so it creates "
                          "it, or pass --source with the directory Engram writes to" % source)
    raw = {"version": 1, "source": {"store": source}, "targets": []}
    cfgmod.validate(raw)
    cfgmod.save(path, raw)
    out.emit({"ok": True, "path": path, "source": source},
             "created %s%s" % (path, " (source store: %s)" % source if defaulted else ""))
    return 0


def _read_stdin_token():
    try:
        data = sys.stdin.readline()  # one line: never wait for EOF, never use what follows
    except (OSError, UnicodeDecodeError):
        raise SecretError("cannot read the token from stdin; refusing")
    return data[:-2] if data.endswith("\r\n") else data[:-1] if data.endswith("\n") else data


def cmd_target_add(args, out):
    _not_empty("--store", args.store)
    cfg = _load(args)
    raw = copy.deepcopy(cfg.raw)
    t = {"name": args.name, "store": _abs_store("~/.engram-%s" % args.name if args.store is None else args.store),
         "server": args.server, "projects": []}
    for flag, value in (("--token-keychain", args.token_keychain), ("--token-env", args.token_env)):
        if value == "":
            raise ConfigError("%s must not be empty" % flag)
    if args.token_keychain_account and not args.token_keychain:
        raise ConfigError("--token-keychain-account requires --token-keychain")
    if args.token_stdin and args.token_env:
        raise ConfigError("--token-stdin cannot be combined with --token-env")
    if args.token_stdin and not (args.token_keychain or args.token_secret_tool):
        raise ConfigError("--token-stdin requires --token-keychain or --token-secret-tool")
    if args.token_stdin and sys.stdin.isatty():  # an interactive terminal would echo the token
        raise ConfigError("--token-stdin needs a piped token, not an interactive terminal")
    if args.token_keychain:
        t["token"] = {"keychain": {"service": args.token_keychain}}
        if args.token_keychain_account:
            t["token"]["keychain"]["account"] = args.token_keychain_account
    elif args.token_env:
        t["token"] = {"env": args.token_env}
    elif args.token_secret_tool:
        attrs = {}
        for kv in args.token_secret_tool:
            k, sep, v = kv.partition("=")
            if not sep or not k:
                raise ConfigError("--token-secret-tool expects K=V pairs, got %r" % kv)
            if k in attrs:  # secret-tool would silently keep only the last value
                raise ConfigError("--token-secret-tool: duplicate attribute %r" % k)
            attrs[k] = v
        t["token"] = {"secret_tool": {"attributes": attrs}}
    if args.pull:
        t["pull"] = True
    raw["targets"].append(t)
    new_cfg = cfgmod.validate(raw)
    new = new_cfg.target(args.name)
    eng = bridge.make_engram(new_cfg)
    bridge.ensure_supported(eng)  # also with --no-configure-store: the saved target will drive writes
    token = None
    if args.token_stdin:  # everything above passed: only now touch the secret store
        for other in new_cfg.targets:
            if other.name != new.name and tokens.same_secret(new.token, other.token):
                raise SafetyError("token source %s is already used by target %s; refusing to overwrite its secret"
                                  % (tokens.describe(new.token), other.name))
        token = _read_stdin_token()
        try:
            existing = tokens.existing(new.token, eng.extra_strip)  # None only when the item is known not to exist
        except SecretError as ex:
            raise SafetyError("%s; refusing to replace an item whose current value cannot be checked. Unlock or repair it "
                              "(or delete it with `security delete-generic-password` / `secret-tool clear`), "
                              "then rerun" % ex)
        if existing is not None and existing != token:
            raise SafetyError("token source %s already holds a different token; refusing to overwrite it. Rotate it "
                              "yourself with `security` or `secret-tool`, then run target add without --token-stdin"
                              % tokens.describe(new.token))
        tokens.store(new.token, token, eng.extra_strip)
    elif not args.no_configure_store:  # only the Engram status calls need a value to redact; it is never sent
        try:
            token = tokens.resolve(new.token, eng.extra_strip)
        except Exception:  # best effort: any failure just means nothing to redact
            pass
    if not args.no_configure_store:
        try:
            eng.run(new.store, ["cloud", "config", "--server", new.server], hide=[token])
        except BridgeError as ex:
            raise SafetyError("cannot configure the cloud of target %s: %s" % (new.name, ex))
        bridge.check_server(eng, new, token)
    _write(cfg.path, raw)
    out.emit({"ok": True}, "added target %s" % args.name)
    return 0


def cmd_target_pull(args, out):
    cfg = _load(args)
    want = args.state == "on"
    if cfg.target(args.name).pull != want:  # already in that state: no write
        raw = copy.deepcopy(cfg.raw)
        t = next(t for t in raw["targets"] if t["name"] == args.name)
        if want:
            t["pull"] = True
        else:
            del t["pull"]
        _write(cfg.path, raw)
    out.emit({"ok": True}, "pull %s for target %s" % (args.state, args.name))
    return 0


def cmd_target_remove(args, out):
    cfg = _load(args)
    cfg.target(args.name)
    raw = copy.deepcopy(cfg.raw)
    raw["targets"] = [t for t in raw["targets"] if t["name"] != args.name]
    _write(cfg.path, raw)
    out.emit({"ok": True}, "removed target %s from the config (no data deleted)" % args.name)
    return 0


def cmd_list(args, out):
    cfg = _load(args)
    out.emit({"targets": [{"name": t.name, "server": t.server, "pull": t.pull, "projects": t.projects}
                          for t in cfg.targets],
              "keep_local": cfg.keep_local},
             "\n".join(["%s (%s)%s: %s" % (t.name, t.server, " [pull]" if t.pull else "", ", ".join(t.projects) or "-")
                        for t in cfg.targets]
                       + ["kept local: %s" % (", ".join(cfg.keep_local) or "-")]))
    return 0


def cmd_keep_local(args, out):
    names = list(dict.fromkeys(args.project))
    for name in names:
        _check_name(name)
    cfg = _load(args)
    raw = copy.deepcopy(cfg.raw)
    if args.remove:
        for name in names:
            if name not in cfg.keep_local:
                raise ConfigError("%s is not kept local" % name)
        kept = [n for n in cfg.keep_local if n not in names]
    else:
        for name in names:
            owner = cfg.owner(name)
            if owner:
                raise SafetyError("%s is routed to target %s; remove it there first" % (name, owner.name))
        kept = cfg.keep_local + [n for n in names if n not in cfg.keep_local]
    if kept != cfg.keep_local:  # every name already kept: nothing to write
        raw["source"]["keep_local"] = kept
        _write(cfg.path, raw)
    out.emit({"ok": True}, "%s: %s" % ("no longer kept local" if args.remove else "kept local", ", ".join(names)))
    return 0


def cmd_add(args, out):
    _check_name(args.project)
    cfg = _load(args)
    target = cfg.target(args.target)
    owner = cfg.owner(args.project)
    if owner and owner.name != target.name:
        raise SafetyError("%s already belongs to target %s; remove it there first" % (args.project, owner.name))
    if owner:
        out.emit({"ok": True}, "%s is already in target %s" % (args.project, target.name))
        return 0
    eng = bridge.make_engram(cfg)
    token = tokens.resolve(target.token, eng.extra_strip)
    bridge.ensure_supported(eng)
    bridge.ensure_not_source_enrolled(eng, cfg, args.project)
    bridge.check_server(eng, target, token)
    eng.run(target.store, ["cloud", "enroll", args.project], token)
    raw = copy.deepcopy(cfg.raw)
    next(t for t in raw["targets"] if t["name"] == target.name)["projects"].append(args.project)
    if args.project in cfg.keep_local:  # routing it ends "stays local on purpose"
        raw["source"]["keep_local"] = [n for n in cfg.keep_local if n != args.project]
    _write(cfg.path, raw)
    note = bridge.waiting_note(args.project) if bridge.source_lacks(eng, cfg, args.project) else None
    out.emit(dict({"ok": True}, **({"warning": note} if note else {})),
             "added %s to target %s%s" % (args.project, target.name, "\n" + note if note else ""))
    return 0


def cmd_remove(args, out):
    cfg = _load(args)
    owner = cfg.owner(args.project)
    if not owner:
        raise ConfigError("%s is not listed in any target" % args.project)
    raw = copy.deepcopy(cfg.raw)
    projects = next(t for t in raw["targets"] if t["name"] == owner.name)["projects"]
    projects.remove(args.project)
    _write(cfg.path, raw)
    out.emit({"ok": True}, "removed %s from target %s (no data deleted; it stays enrolled in the target store)"
             % (args.project, owner.name))
    return 0


def _pulled(pull, sep):
    """The pulled counts for a run line or status, empty when the pull step did not run."""
    return "%spulled %d new, %d upd, %d already present" % (sep, pull["imported"], pull["updated"], pull["skipped"]) if pull else ""


def cmd_run(args, out):
    for flag, values in (("--target", args.target), ("--project", args.project)):
        if "" in values:
            raise ConfigError("%s must not be empty" % flag)
        if len(values) > 1:
            raise ConfigError("%s may be given only once" % flag)
    cfg = _load(args)
    target = args.target[-1] if args.target else None
    project = args.project[-1] if args.project else None
    results = bridge.run(cfg, bridge.make_engram(cfg), target, project, args.dry_run)
    ok = all(r.ok for r in results)
    doc = {"ok": ok, "results": [r.to_json() for r in results]}
    if args.dry_run:
        doc["dry_run"] = True
    lines = []
    for r in results:
        if args.dry_run:
            lines.append("%s/%s: would export (source) -> import -> sync --cloud (target)%s" % (
                r.target, r.project, " -> sync --cloud --import (target) -> export (target) -> import (main)" if cfg.target(r.target).pull else ""))
        elif r.ok and r.waiting:
            lines.append("%s/%s: waiting: no memories yet in the main store%s" % (r.target, r.project, _pulled(r.pull, "; ")))
        elif r.ok:
            lines.append("%s/%s: %d imported, %d updated, %d already present%s" % (r.target, r.project, r.imported, r.updated,
                                                                           r.skipped, _pulled(r.pull, ", ")))
    out.emit(doc, "\n".join(lines))
    if not out.json:
        for r in results:
            if not r.ok:
                print("%s/%s: %s: %s" % (r.target, r.project, "REFUSED" if r.refused else "FAILED", r.error),
                      file=sys.stderr)
    if any(r.refused for r in results):
        return 3
    return 0 if ok else 1


UNROUTED_LIMIT = 10  # names the status warning lists


def status_targets(cfg):
    """Targets with each project's last run, from the config and state only (no Engram call). Shared by `status`
    and the TUI, which must not read the main store on every refresh."""
    state = bridge.read_state(cfg.path)
    return [{"name": t.name, "projects": [{"name": p, "last_run": bridge.last_run(state, t.name, p, t.pull)}
                                          for p in t.projects]} for t in cfg.targets]


def cmd_status(args, out):
    cfg = _load(args)
    targets = status_targets(cfg)
    lines = []
    for t in targets:
        for p in t["projects"]:
            r = p["last_run"]
            what = "never run" if not r else "%s at %s%s" % (
                "FAILED (%s)" % r["error"] if not r["ok"] else "waiting: no memories yet" if r.get("waiting") else "ok",
                r["time"], (" [remirror pending]" if r["pending_remirror"] else "")
                + (" [%s]" % _pulled(r["pull"], "") if "pull" in r else ""))
            lines.append("%s/%s: %s" % (t["name"], p["name"], what))
    doc = {"targets": targets}
    unrouted = None  # stays None (key omitted) unless the main store was actually read
    if bridge.source_initialized(cfg):
        try:  # the warning is extra: reading the main store must never change status's output or exit code
            unrouted = bridge.source_view(bridge.make_engram(cfg), cfg)["unrouted"]
        except Exception:
            pass
    if unrouted is not None:
        doc["unrouted"] = unrouted
    if unrouted:
        shown = ", ".join(unrouted[:UNROUTED_LIMIT]) + (", \u2026" if len(unrouted) > UNROUTED_LIMIT else "")
        lines += ["! %d project%s in no cloud: %s" % (len(unrouted), "" if len(unrouted) == 1 else "s", shown),
                  "  route:      engram-bridge add %s --target %s" % (unrouted[0], cfg.targets[0].name
                                                                      if cfg.targets else "<target>"),
                  "  keep local: engram-bridge keep-local %s" % unrouted[0]]
    out.emit(doc, "\n".join(lines))
    return 0


def cmd_doctor(args, out):
    checks, valid = doctor.run(cfgmod.config_path(args.config))
    ok = all(c["status"] != "fail" for c in checks)
    out.emit({"ok": ok, "checks": checks},
             "\n".join("[%s] %s%s: %s" % (c["status"], c["id"], " (%s)" % c["target"] if c["target"] else "",
                                          c["message"]) for c in checks))
    return 0 if ok else (1 if valid else 2)


def _schedule_out(args, out, plat, files, cmds, done, contents=None):
    doc = {"ok": True, "platform": plat, "files": files, "commands": [" ".join(c) for c in cmds]}
    if args.dry_run:
        doc["dry_run"] = True
    lines = []
    if args.dry_run:
        for path, data in (contents or {}).items():
            lines.append("# %s\n%s" % (path, data.decode()))
        if contents is None:
            lines += ["# would remove %s" % f for f in files]
        lines += ["# would run: %s" % c for c in doc["commands"]]
    out.emit(doc, "\n".join(lines) if args.dry_run else done)


def cmd_install_schedule(args, out):
    plat, files, cmds, contents = schedule.install(args.interval, args.config, args.dry_run)
    _schedule_out(args, out, plat, files, cmds, "installed %s (every %d min)" % (", ".join(files), args.interval),
                  contents)
    return 0


def cmd_uninstall_schedule(args, out):
    plat, files, cmds = schedule.uninstall(args.dry_run, args.config)
    _schedule_out(args, out, plat, files, cmds, "removed %s" % ", ".join(files))
    return 0


def _parse_resolve(text):
    candidates = [text.strip()] + [l.strip() for l in text.splitlines() if l.strip().startswith("{")]
    for c in candidates:
        try:
            doc = json.loads(c)
        except ValueError:
            continue
        if isinstance(doc, dict) and isinstance(doc.get("candidate"), dict):
            return doc
    raise ConfigError("engram projects alias resolve returned no usable JSON")


def cmd_project(args, out):
    cfg = _load(args)
    cwd = os.path.abspath(os.path.expanduser(args.cwd or os.getcwd()))
    try:
        text = bridge.make_engram(cfg).run(cfg.source, ["projects", "alias", "resolve", "--cwd", cwd])
    except BridgeError as ex:
        raise ConfigError(str(ex))
    doc = _parse_resolve(text)
    source, directory, project = doc["candidate"].get("source"), doc["candidate"].get("directory"), doc.get("project")
    if not isinstance(source, str) or not isinstance(directory, str) or not isinstance(project, str):
        raise ConfigError("engram projects alias resolve: unexpected JSON shape")
    if source == "unknown":
        raise ConfigError("Engram cannot resolve a project for %s" % cwd)
    if not cfgmod.PROJECT_RE.fullmatch(project):
        raise ConfigError("engram resolved an invalid project name %r" % project)
    owner = cfg.owner(project)
    out.emit({"project": project, "source": source, "directory": directory,
              "target": owner.name if owner else None},
             "%s -> %s" % (project, owner.name if owner else "not routed"))
    return 0


def _log_tokens(args):
    """(Every configured target token, the token variable names to hide from helpers), best effort: a missing or broken config or secret just means fewer values."""
    found = []
    try:
        cfg = _load(args)
        extra = bridge.make_engram(cfg).extra_strip
    except Exception:  # still hide the token variables a broken config names, as doctor does
        return found, tuple(cfgmod.token_env_names(cfgmod.config_path(getattr(args, "config", None))))
    for t in cfg.targets:
        try:
            found.append(tokens.resolve(t.token, extra))
        except Exception:
            pass
    return found, extra


def cmd_log(args, out):
    source = schedule.log_source()
    known, hide = _log_tokens(args)
    text = "" if schedule.log_missing() else schedule.log_tail(args.lines, hide, known)
    lines = ["".join(c for c in eg.redact(l, known) if c == "\t" or unicodedata.category(c) != "Cc")
             for l in text.splitlines()[-args.lines:]]
    out.emit({"ok": True, "lines": lines, "source": source},
             "\n".join(lines) if lines else "no log yet (%s)" % source)
    return 0


def cmd_source(args, out):
    cfg = _load(args)
    doc = bridge.source_view(bridge.make_engram(cfg), cfg)
    lines = ["main cloud: managed by Engram (engram cloud enroll), not by engram-bridge",
             "enrolled (%d): %s" % (len(doc["enrolled"]), ", ".join(doc["enrolled"]) or "-")]
    if doc["unknown"]:
        lines.append("unknown (%d): %s" % (len(doc["unknown"]), ", ".join(doc["unknown"])))
    lines.append("%d local-only (not in any cloud), %d routed by bridge targets, %d total"
                 % (doc["local_only"], doc["routed"], doc["total"]))
    out.emit(doc, "\n".join(lines))
    return 0


def _need_tty(args, name):
    if args.json:
        raise ConfigError("%s is interactive and does not support --json" % name)
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        raise ConfigError("%s needs an interactive terminal (stdin and stdout must be a TTY)" % name)


def cmd_setup(args, out):
    _need_tty(args, "setup")
    from . import setup
    return setup.run_detailed(args.config)[0]


def cmd_tui(args, out):
    _need_tty(args, "tui")
    if not os.path.exists(cfgmod.config_path(args.config)):  # first run: set up before opening the dashboard
        from . import setup
        rc, optional_only = setup.run_detailed(args.config)
        if rc and not optional_only:  # a failed project or schedule step leaves a usable config: open the dashboard
            return rc
    from . import tui  # curses is only needed here
    return tui.run(args.config)


def cmd_version(args, out):
    out.emit({"version": __version__, "supported_engram": eg.SUPPORTED}, "engram-bridge %s (supported Engram %s)"
             % (__version__, eg.SUPPORTED))
    return 0


COMMANDS = {"init": cmd_init, "list": cmd_list, "keep-local": cmd_keep_local, "add": cmd_add, "remove": cmd_remove, "run": cmd_run,
            "status": cmd_status, "doctor": cmd_doctor, "version": cmd_version,
            "install-schedule": cmd_install_schedule, "uninstall-schedule": cmd_uninstall_schedule,
            "project": cmd_project, "log": cmd_log, "source": cmd_source, "setup": cmd_setup, "tui": cmd_tui}


def main(argv=None):
    global _usage_json
    given = sys.argv[1:] if argv is None else list(argv)
    _usage_json = "--json" in given[:given.index("--")] if "--" in given else "--json" in given
    args = build_parser().parse_args(given)  # `given` is a list: argv may be a one-shot iterator
    args.json = getattr(args, "json", False)
    args.config = getattr(args, "config", None)
    out = Out(args.json)
    if args.command == "target":
        fn = {"add": cmd_target_add, "pull": cmd_target_pull, "remove": cmd_target_remove}[args.target_command]
    else:
        fn = COMMANDS[args.command]
    try:
        return fn(args, out)
    except BridgeError as ex:
        code = 3 if isinstance(ex, SafetyError) else 2 if isinstance(ex, ConfigError) else 1
        if args.json:
            doc = {"contract": CONTRACT, "ok": False, "error": str(ex)}
            if getattr(ex, "code", None):
                doc["code"] = ex.code
            print(json.dumps(doc))
        else:
            print("error: %s" % ex, file=sys.stderr)
        return code


if __name__ == "__main__":
    sys.exit(main())
