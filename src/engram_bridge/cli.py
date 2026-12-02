"""Command line interface. Exit codes: 0 ok, 1 failure, 2 usage/config error, 3 safety refusal."""
import argparse
import copy
import json
import os
import sys

from . import CONTRACT, __version__, bridge, doctor
from . import config as cfgmod
from . import engram as eg
from . import tokens
from .errors import BridgeError, ConfigError, SafetyError


def _abs_store(value):
    return value if value.startswith("~") else os.path.abspath(value)


class Parser(argparse.ArgumentParser):
    def error(self, message):
        self.print_usage(sys.stderr)
        self.exit(2, "%s: error: %s\n" % (self.prog, message))


def build_parser():
    common = Parser(add_help=False)
    common.add_argument("--json", action="store_true", default=argparse.SUPPRESS,
                        help="machine-readable output on stdout")
    common.add_argument("--config", metavar="PATH", default=argparse.SUPPRESS, help="config file path")
    p = Parser(prog="engram-bridge", description="Route selected Engram projects to a second store and cloud "
                                                  "(unofficial companion tool).")
    p.add_argument("--json", action="store_true")
    p.add_argument("--config", metavar="PATH")
    sub = p.add_subparsers(dest="command", metavar="COMMAND", parser_class=Parser)
    sub.required = True

    def cmd(name, help):
        return sub.add_parser(name, parents=[common], help=help, description=help)

    c = cmd("init", "create the config file (refuses to overwrite)")
    c.add_argument("--source", required=True, metavar="DIR", help="source Engram data directory")

    t = cmd("target", "manage targets")
    tsub = t.add_subparsers(dest="target_command", metavar="ACTION", parser_class=Parser)
    tsub.required = True
    ta = tsub.add_parser("add", parents=[common], help="add a target")
    ta.add_argument("name")
    ta.add_argument("--store", required=True, metavar="DIR")
    ta.add_argument("--server", required=True, metavar="URL")
    g = ta.add_mutually_exclusive_group()
    g.add_argument("--token-keychain", metavar="SERVICE")
    g.add_argument("--token-secret-tool", nargs="+", metavar="K=V")
    g.add_argument("--token-env", metavar="VAR")
    tr = tsub.add_parser("remove", parents=[common], help="remove a target from the config (never deletes data)")
    tr.add_argument("name")

    cmd("list", "projects per target")
    c = cmd("add", "enroll a project in a target store and add it to the target's list")
    c.add_argument("project")
    c.add_argument("--target", required=True, metavar="NAME")
    c = cmd("remove", "remove a project from its target's list (never deletes data)")
    c.add_argument("project")
    c = cmd("run", "bridge the listed projects")
    c.add_argument("--target", metavar="NAME")
    c.add_argument("--project", metavar="P")
    c.add_argument("--dry-run", action="store_true")
    cmd("status", "last result per project")
    cmd("doctor", "environment checks")
    cmd("version", "tool version and supported Engram range")
    return p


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
    if not cfgmod.PROJECT_RE.match(project):
        raise ConfigError("invalid project name %r (letters, digits, . _ -)" % project)


def _write(cfg_path, raw):
    """Validate the edited config, then save it atomically."""
    cfgmod.validate(raw)
    cfgmod.save(cfg_path, raw)


def cmd_init(args, out):
    path = cfgmod.config_path(args.config)
    if os.path.exists(path):
        raise ConfigError("config already exists at %s; refusing to overwrite" % path)
    raw = {"version": 1, "source": {"store": _abs_store(args.source)}, "targets": []}
    cfgmod.validate(raw)
    cfgmod.save(path, raw)
    out.emit({"ok": True, "path": path}, "created %s" % path)
    return 0


def cmd_target_add(args, out):
    cfg = _load(args)
    raw = copy.deepcopy(cfg.raw)
    t = {"name": args.name, "store": _abs_store(args.store), "server": args.server, "projects": []}
    if args.token_keychain:
        t["token"] = {"keychain": {"service": args.token_keychain}}
    elif args.token_env:
        t["token"] = {"env": args.token_env}
    elif args.token_secret_tool:
        attrs = {}
        for kv in args.token_secret_tool:
            k, sep, v = kv.partition("=")
            if not sep or not k:
                raise ConfigError("--token-secret-tool expects K=V pairs, got %r" % kv)
            attrs[k] = v
        t["token"] = {"secret_tool": {"attributes": attrs}}
    raw["targets"].append(t)
    _write(cfg.path, raw)
    out.emit({"ok": True}, "added target %s" % args.name)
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
    out.emit({"targets": [{"name": t.name, "server": t.server, "projects": t.projects} for t in cfg.targets]},
             "\n".join("%s (%s): %s" % (t.name, t.server, ", ".join(t.projects) or "-") for t in cfg.targets))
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
    token = tokens.resolve(target.token)
    bridge.check_server(eng, target, token)
    bridge.ensure_not_source_enrolled(eng, cfg, args.project)
    eng.run(target.store, ["cloud", "enroll", args.project], token)
    raw = copy.deepcopy(cfg.raw)
    next(t for t in raw["targets"] if t["name"] == target.name)["projects"].append(args.project)
    _write(cfg.path, raw)
    out.emit({"ok": True}, "added %s to target %s" % (args.project, target.name))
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


def cmd_run(args, out):
    cfg = _load(args)
    results = bridge.run(cfg, bridge.make_engram(cfg), args.target, args.project, args.dry_run)
    ok = all(r.ok for r in results)
    doc = {"ok": ok, "results": [r.to_json() for r in results]}
    if args.dry_run:
        doc["dry_run"] = True
    lines = []
    for r in results:
        if args.dry_run:
            lines.append("%s/%s: would export (source) -> import -> sync --cloud (target)" % (r.target, r.project))
        elif r.ok:
            lines.append("%s/%s: %d imported, %d updated, %d skipped" % (r.target, r.project, r.imported,
                                                                         r.updated, r.skipped))
    out.emit(doc, "\n".join(lines))
    if not out.json:
        for r in results:
            if not r.ok:
                print("%s/%s: %s: %s" % (r.target, r.project, "REFUSED" if r.refused else "FAILED", r.error),
                      file=sys.stderr)
    if any(r.refused for r in results):
        return 3
    return 0 if ok else 1


def cmd_status(args, out):
    cfg = _load(args)
    state = bridge.read_state(cfg.path)
    targets = [{"name": t.name, "projects": [{"name": p, "last_run": bridge.last_run(state, t.name, p)}
                                             for p in t.projects]} for t in cfg.targets]
    lines = []
    for t in targets:
        for p in t["projects"]:
            r = p["last_run"]
            what = "never run" if not r else "%s at %s%s" % ("ok" if r["ok"] else "FAILED (%s)" % r["error"], r["time"],
                                                              " [remirror pending]" if r["pending_remirror"] else "")
            lines.append("%s/%s: %s" % (t["name"], p["name"], what))
    out.emit({"targets": targets}, "\n".join(lines))
    return 0


def cmd_doctor(args, out):
    checks, valid = doctor.run(cfgmod.config_path(args.config))
    ok = all(c["status"] != "fail" for c in checks)
    out.emit({"ok": ok, "checks": checks},
             "\n".join("[%s] %s%s: %s" % (c["status"], c["id"], " (%s)" % c["target"] if c["target"] else "",
                                          c["message"]) for c in checks))
    return 0 if ok else (1 if valid else 2)


def cmd_version(args, out):
    out.emit({"version": __version__, "supported_engram": eg.SUPPORTED}, "engram-bridge %s (supported Engram %s)"
             % (__version__, eg.SUPPORTED))
    return 0


COMMANDS = {"init": cmd_init, "list": cmd_list, "add": cmd_add, "remove": cmd_remove, "run": cmd_run,
            "status": cmd_status, "doctor": cmd_doctor, "version": cmd_version}


def main(argv=None):
    args = build_parser().parse_args(argv)
    args.json = getattr(args, "json", False)
    args.config = getattr(args, "config", None)
    out = Out(args.json)
    if args.command == "target":
        fn = cmd_target_add if args.target_command == "add" else cmd_target_remove
    else:
        fn = COMMANDS[args.command]
    try:
        return fn(args, out)
    except BridgeError as ex:
        code = 3 if isinstance(ex, SafetyError) else 2 if isinstance(ex, ConfigError) else 1
        if args.json:
            print(json.dumps({"contract": CONTRACT, "ok": False, "error": str(ex)}))
        else:
            print("error: %s" % ex, file=sys.stderr)
        return code


if __name__ == "__main__":
    sys.exit(main())
