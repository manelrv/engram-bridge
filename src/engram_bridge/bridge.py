"""Run algorithm: source export -> target import -> target sync -> remirror when owed."""
import json
import os
import shutil
import tempfile
import unicodedata
from dataclasses import asdict, dataclass
from datetime import datetime

from . import config as cfgmod
from . import engram as eg
from . import tokens
from .errors import BridgeError, CommandFailed, ConfigError, ParseError, SafetyError

ERROR_LIMIT = 300
PULL_KEYS = ("imported", "updated", "skipped")


@dataclass
class Result:
    target: str
    project: str
    ok: bool = True
    imported: int = 0
    updated: int = 0
    skipped: int = 0
    remirrored: bool = False
    pending_remirror: bool = False
    error: str | None = None
    refused: bool = False
    waiting: bool = False  # the project has no memories in the main store yet
    pull: dict | None = None  # counts of the pull into the main store; set only when that step ran

    def to_json(self):
        d = asdict(self)
        del d["refused"]
        if d.pop("pull") is not None:  # optional fields exist only when they apply: other replies are unchanged
            d["pull"] = dict(self.pull)
        if d.pop("waiting"):
            d["waiting"] = True
        return d


def make_engram(cfg):
    """An Engram runner that also strips the environment variables holding the configured tokens."""
    names = [t.token["env"] for t in cfg.targets if t.token and "env" in t.token]
    return eg.Engram(extra_strip=names)


def read_state(cfg_path):
    try:
        with open(cfgmod.state_path(cfg_path)) as f:
            state = json.load(f)
    except (OSError, ValueError):
        return {"targets": {}}
    if not isinstance(state, dict) or not isinstance(state.get("targets"), dict):
        return {"targets": {}}
    return state


def last_run(state, target, project, pull_target=False):
    entry = state["targets"].get(target, {}).get(project)
    if not isinstance(entry, dict):
        return None
    doc = {"time": entry.get("time"), "ok": bool(entry.get("ok")), "imported": entry.get("imported", 0),
           "updated": entry.get("updated", 0), "skipped": entry.get("skipped", 0),
           "pending_remirror": bool(entry.get("pending_remirror")),
           "error": eg.redact(entry["error"])[:ERROR_LIMIT] if entry.get("error") else None}
    if entry.get("waiting") is True and doc["ok"]:  # waiting is a success state: a failure is never "waiting"
        doc["waiting"] = True
    pull = entry.get("pull")  # shown only while the target still has pull on
    if pull_target and isinstance(pull, dict) and all(type(pull.get(k)) is int for k in PULL_KEYS):
        doc["pull"] = {k: pull[k] for k in PULL_KEYS}
    return doc


def check_server(eng, target, token=None):
    """Guard before every write: the target store must report exactly one Server line equal to the configured
    server. Runs without the token, so nothing is sent before the destination is known; the token is only used to
    redact diagnostics."""
    try:
        server = eg.parse_server(eng.run(target.store, ["cloud", "status"], hide=[token]))
    except BridgeError as ex:
        raise SafetyError("cannot verify the server of target %s: %s" % (target.name, ex))
    if server != target.server:  # compare raw values; redact each value before quoting it in the message
        shown = [eg.redact(v, [token]) for v in (server, target.server)]
        raise SafetyError("target %s store reports server %r, expected %r; refusing" % (target.name, *shown))


def ensure_supported(eng):
    """Refuse to write with an engram outside the supported range: its output format is not known."""
    try:
        version = eg.parse_cli_version(eng.run(None, ["version"]))
    except BridgeError as ex:
        raise SafetyError("cannot read the engram version; refusing (%s)" % ex)
    if not eg.supported(version):
        raise SafetyError("engram %s is outside the supported range %s; refusing" % (version, eg.SUPPORTED))


def source_enrolled(eng, cfg, project):
    """Fail closed: any failure or ambiguity is a refusal."""
    try:
        return eg.parse_enrollment(eng.run(cfg.source, ["cloud", "status", "--project", project]), project)
    except BridgeError as ex:
        raise SafetyError("cannot determine the source cloud enrollment of %s; refusing (%s)" % (project, ex))


SOURCE_LIST_ERROR = "cannot read the main store's project list (unsupported Engram output)"


def source_projects(eng, cfg):
    """The main store's project names through the fail-closed parser; any failure is a BridgeError."""
    try:
        out = eng.run(cfg.source, ["projects", "list"])
    except BridgeError as ex:  # engram could not run: report why, not "unsupported output"
        raise BridgeError("".join("?" if unicodedata.category(c) == "Cc" else c for c in str(ex)))
    try:
        return eg.parse_projects(out, cfgmod.PROJECT_RE.fullmatch)
    except ParseError:
        raise BridgeError(SOURCE_LIST_ERROR)


def waiting_note(project):
    return "%s has no memories in the main store yet; engram-bridge will copy it once it has some" % project


def source_lacks(eng, cfg, project):
    """True only when the main store's project list was read and does not contain `project`."""
    if not os.path.exists(os.path.join(cfg.source, "engram.db")):
        return False
    try:
        return project not in source_projects(eng, cfg)
    except BridgeError:
        return False


def source_initialized(cfg):
    """True when the source directory holds Engram's engram.db; otherwise engram would create a store there."""
    return os.path.exists(os.path.join(cfg.source, "engram.db"))


def source_view(eng, cfg):
    """Read-only view of the source store: its projects and their cloud enrollment. Only `projects list` and
    `cloud status --project P` run, on the source store, without any token."""
    if not source_initialized(cfg):
        return {"ok": True, "store": cfg.source, "server": None, "enrolled": [], "unknown": [], "routed": 0,
                "local_only": 0, "total": 0, "unrouted": []}
    names = source_projects(eng, cfg)
    enrolled, unknown, server = [], [], None
    for name in names:
        try:
            out = eng.run(cfg.source, ["cloud", "status", "--project", name])
            state = eg.parse_enrollment(out, name)
            if server is None and eg.has_server(out):
                server = eg.redact(eg.parse_server(out))
        except BridgeError:
            unknown.append(name)
            continue
        if state:
            enrolled.append(name)
    rest = [n for n in names if n not in enrolled and n not in unknown]
    return {"ok": True, "store": cfg.source, "server": server, "enrolled": enrolled, "unknown": unknown,
            "routed": sum(1 for n in names if cfg.owner(n)), "local_only": sum(1 for n in rest if not cfg.owner(n)),
            "total": len(names),
            "unrouted": [n for n in rest if not cfg.owner(n) and n not in cfg.keep_local]}


def ensure_not_source_enrolled(eng, cfg, project):
    if source_enrolled(eng, cfg, project):
        raise SafetyError("%s is enrolled in the source store's cloud; refusing" % project)


def import_counts(out, token=None):
    """(imported, updated, skipped) from an `engram import` reply, fail closed."""
    try:
        return eg.parse_import(out)
    except ParseError as ex:
        raise BridgeError("cannot parse import output (%s): %s" % (ex, eg.redact(out.strip(), [token])[-200:]))


def unknown_project(ex, p):
    """True only for exactly Engram's `unknown project` failure: the project has no memories in that store yet."""
    return ex.returncode == 1 and ex.output in ("engram: unknown project: %s\n" % p, "engram: unknown project: %s" % p)


def pull_project(eng, cfg, target, token, r, tmp):
    """Pull-back (target opted in): download the project's cloud chunks into the TARGET store (`sync --cloud
    --import`; plain `sync --cloud` only pushes), export it from the target store and import it into the MAIN store
    with `engram import` (idempotent by sync_id, last-writer-wins). The main store is never created and nothing else
    is written to it; only the download carries the target's token. Any failure is reported as `pull: ...`."""
    p = r.project
    try:
        if not source_initialized(cfg):
            raise BridgeError("the main store %s has no engram.db; refusing to create it" % cfg.source)
        check_server(eng, target, token)
        eng.run(target.store, ["sync", "--cloud", "--import", "--project", p], token)
        path = os.path.join(tmp, p + ".pull.json")
        try:
            eng.run(target.store, ["export", path, "--project", p])
        except CommandFailed as ex:
            if not (r.waiting and unknown_project(ex, p)):  # only a waiting project may have nothing anywhere yet
                raise
            r.pull = dict.fromkeys(PULL_KEYS, 0)
            return
        ensure_not_source_enrolled(eng, cfg, p)  # the sync above can be long: re-check right before the write
        out = eng.run(cfg.source, ["import", path])
        r.pull = dict(zip(PULL_KEYS, import_counts(out)))
    except SafetyError:
        raise  # the refusal keeps its own message and exit code 3
    except BridgeError as ex:
        raise BridgeError("pull: %s" % ex)


def bridge_project(eng, cfg, target, token, r, tmp):
    p = r.project
    ensure_not_source_enrolled(eng, cfg, p)
    path = os.path.join(tmp, p + ".json")
    try:
        eng.run(cfg.source, ["export", path, "--project", p])
    except CommandFailed as ex:
        if not unknown_project(ex, p):
            raise
        r.waiting = True  # exactly Engram's "no such project" line, nothing else: no memories yet
        if target.pull:  # a new machine gets the project from the cloud: sync it into the target store, then pull
            check_server(eng, target, token)
            eng.run(target.store, ["sync", "--cloud", "--project", p], token)
            pull_project(eng, cfg, target, token, r, tmp)
        return
    check_server(eng, target, token)
    out = eng.run(target.store, ["import", path], token)
    r.imported, r.updated, r.skipped = import_counts(out, token)
    if r.updated > 0:
        r.pending_remirror = True
    check_server(eng, target, token)
    eng.run(target.store, ["sync", "--cloud", "--project", p], token)
    if r.pending_remirror:
        check_server(eng, target, token)
        eng.run(target.store, ["cloud", "upgrade", "remirror", "--project", p], token)
        r.pending_remirror = False
        r.remirrored = True
    if target.pull:
        pull_project(eng, cfg, target, token, r, tmp)


def select(cfg, target=None, project=None):
    targets = [cfg.target(target)] if target else list(cfg.targets)
    if project and not any(project in t.projects for t in targets):
        raise ConfigError("project %r is not listed%s" % (project, " in target %s" % target if target else ""))
    return [(t, [p for p in t.projects if not project or p == project]) for t in targets]


def run(cfg, eng, target=None, project=None, dry_run=False):
    selection = select(cfg, target, project)
    state = read_state(cfg.path)
    results = []
    if dry_run:
        return [Result(t.name, p) for t, projects in selection for p in projects]
    if any(projects for _, projects in selection):
        ensure_supported(eng)
    now = datetime.now().astimezone().isoformat(timespec="seconds")
    tmp = tempfile.mkdtemp(prefix="engram-bridge-")
    try:
        for t, projects in selection:
            if not projects:
                continue
            owed = {p: bool(state["targets"].get(t.name, {}).get(p, {}).get("pending_remirror")) for p in projects}
            try:
                token = tokens.resolve(t.token, eng.extra_strip)
                check_server(eng, t, token)  # fail fast for the whole target; rechecked before every write
            except SafetyError as ex:
                results += [Result(t.name, p, False, pending_remirror=owed[p], error=str(ex)[:ERROR_LIMIT],
                                   refused=True) for p in projects]
                continue
            for p in projects:
                r = Result(t.name, p, pending_remirror=owed[p])
                try:
                    bridge_project(eng, cfg, t, token, r, tmp)
                except SafetyError as ex:
                    r.ok, r.refused, r.error = False, True, str(ex)[:ERROR_LIMIT]
                except BridgeError as ex:
                    r.ok, r.error = False, str(ex)[:ERROR_LIMIT]
                r.waiting = r.waiting and r.ok  # waiting is reported only for a successful result
                results.append(r)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
        for r in results:
            state["targets"].setdefault(r.target, {})[r.project] = {
                "time": now, "ok": r.ok, "imported": r.imported, "updated": r.updated,
                "skipped": r.skipped, "pending_remirror": r.pending_remirror, "error": r.error,
                **({"waiting": True} if r.waiting else {}), **({"pull": r.pull} if r.pull else {})}
        if results:
            cfgmod.save(cfgmod.state_path(cfg.path), state)
    return results
