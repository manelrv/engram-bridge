"""Configuration: load, validate, save atomically (0600, directory 0700)."""
import json
import os
import re
import tempfile
from dataclasses import dataclass, field

from .errors import ConfigError, ConfigNotFound, SafetyError

NAME_RE = re.compile(r"[a-z0-9][a-z0-9_-]{0,31}")
PROJECT_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
ENV_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
SERVER_RE = re.compile(r"(https://[^\s/]+|http://(127\.0\.0\.1|localhost)(:\d+)?)(/\S*)?")


@dataclass
class Target:
    name: str
    store: str
    server: str
    token: dict | None
    projects: list
    pull: bool = False  # also bring the target's memories into the main store (`engram import`)


@dataclass
class Config:
    path: str
    raw: dict
    source: str
    targets: list = field(default_factory=list)
    keep_local: list = field(default_factory=list)  # projects that stay in the main store on purpose

    def target(self, name):
        for t in self.targets:
            if t.name == name:
                return t
        raise ConfigError("unknown target %r" % name)

    def owner(self, project):
        for t in self.targets:
            if project in t.projects:
                return t
        return None


def config_path(flag=None):
    if flag:
        return flag
    env = os.environ.get("ENGRAM_BRIDGE_CONFIG")
    if env:
        return env
    base = os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config")
    return os.path.join(base, "engram-bridge", "config.json")


def state_path(cfg_path):
    return os.path.join(os.path.dirname(os.path.abspath(cfg_path)), "state.json")


def _store(value, what):
    if not isinstance(value, str) or not value:
        raise ConfigError("%s: store must be a non-empty path" % what)
    path = os.path.expanduser(value)
    if not os.path.isabs(path):
        raise ConfigError("%s: store must be an absolute path or start with ~ (got %r)" % (what, value))
    return path


def _token(spec, what):
    if spec is None:
        return None
    if not isinstance(spec, dict) or len(spec) != 1:
        raise ConfigError("%s: token must have exactly one of keychain, secret_tool, env" % what)
    (kind, v), = spec.items()
    if kind == "keychain":
        ok = (isinstance(v, dict) and isinstance(v.get("service"), str) and v["service"]
              and isinstance(v.get("account", ""), str) and set(v) <= {"service", "account"})
    elif kind == "secret_tool":
        a = v.get("attributes") if isinstance(v, dict) and set(v) == {"attributes"} else None
        ok = isinstance(a, dict) and a and all(isinstance(k, str) and k and isinstance(x, str) for k, x in a.items())
    elif kind == "env":
        ok = isinstance(v, str) and ENV_RE.fullmatch(v)
    else:
        ok = False
    if not ok:
        raise ConfigError("%s: invalid token source %r" % (what, kind))
    return spec


def validate(raw):
    """Validate a raw config dict and return a Config. Raises ConfigError or SafetyError."""
    if not isinstance(raw, dict) or raw.get("version") != 1:
        raise ConfigError("config: unsupported or missing version (expected 1)")
    src = raw.get("source")
    if not isinstance(src, dict):
        raise ConfigError("config: missing source")
    cfg = Config(path="", raw=raw, source=_store(src.get("store"), "source"))
    targets = raw.get("targets")
    if not isinstance(targets, list):
        raise ConfigError("config: targets must be a list")
    seen_projects = {}
    for i, t in enumerate(targets):
        if not isinstance(t, dict):
            raise ConfigError("config: target #%d must be an object" % i)
        name = t.get("name")
        if not isinstance(name, str) or not NAME_RE.fullmatch(name):
            raise ConfigError("config: invalid target name %r" % (name,))
        if any(x.name == name for x in cfg.targets):
            raise ConfigError("config: duplicate target name %r" % name)
        what = "target %s" % name
        server = t.get("server")
        if not isinstance(server, str) or not SERVER_RE.fullmatch(server):
            raise ConfigError("%s: server must be an https:// URL (or http://localhost / 127.0.0.1)" % what)
        token = _token(t.get("token"), what)
        if token is not None and server.startswith("http://"):
            raise ConfigError("%s: Engram refuses to send a bearer token over plain http, even to localhost; use an "
                              "https:// server (http:// is only for lab servers without a token)" % what)
        projects = t.get("projects", [])
        if not isinstance(projects, list):
            raise ConfigError("%s: projects must be a list" % what)
        for p in projects:
            if not isinstance(p, str) or not PROJECT_RE.fullmatch(p):
                raise ConfigError("%s: invalid project name %r" % (what, p))
            if p in seen_projects:
                raise ConfigError("project %r is listed in targets %r and %r; a project belongs to one target"
                                  % (p, seen_projects[p], name))
            seen_projects[p] = name
        pull = t.get("pull", False)
        if not isinstance(pull, bool):
            raise ConfigError("%s: pull must be true or false" % what)
        cfg.targets.append(Target(name, _store(t.get("store"), what), server, token, list(projects), pull))
    kept = src.get("keep_local", [])
    if not isinstance(kept, list):
        raise ConfigError("config: source.keep_local must be a list")
    for p in kept:
        if not isinstance(p, str) or not PROJECT_RE.fullmatch(p):
            raise ConfigError("config: invalid keep_local project name %r" % (p,))
        if p in cfg.keep_local:
            raise ConfigError("config: keep_local lists %r twice" % p)
        if p in seen_projects:
            raise ConfigError("config: project %r is in keep_local and in target %r; a kept-local project is not routed"
                              % (p, seen_projects[p]))
        cfg.keep_local.append(p)
    seen = {}
    for label, path in [("source", cfg.source)] + [("target " + t.name, t.store) for t in cfg.targets]:
        real = os.path.realpath(path)
        keys = [real]
        try:
            st = os.stat(path)
        except FileNotFoundError:
            pass  # A store may not have been created yet; its canonical path still applies.
        except OSError as ex:
            raise SafetyError("%s: cannot check store identity: %s" % (label, ex)) from ex
        else:
            keys.append((st.st_dev, st.st_ino))
        for key in keys:
            if key in seen:
                raise SafetyError("%s and %s resolve to the same store (%s); refusing" % (seen[key], label, real))
            seen[key] = label
    return cfg


def token_env_names(path):
    """Names of env-token variables in a config file, even an invalid one. Best effort, used only to hide them."""
    try:
        with open(path) as f:
            raw = json.load(f)
        return [t["token"]["env"] for t in raw.get("targets", [])
                if isinstance(t, dict) and isinstance(t.get("token"), dict) and isinstance(t["token"].get("env"), str)]
    except (OSError, ValueError, AttributeError, TypeError):
        return []


def load(path):
    try:
        with open(path) as f:
            raw = json.load(f)
    except FileNotFoundError:
        raise ConfigNotFound("config not found at %s; run `engram-bridge init --source DIR`" % path)
    except (OSError, ValueError) as ex:
        raise ConfigError("cannot read config %s: %s" % (path, ex))
    cfg = validate(raw)
    cfg.path = path
    return cfg


def save(path, doc):
    """Atomically write JSON to `path` with mode 0600; create the directory with 0700 if missing."""
    d = os.path.dirname(os.path.abspath(path))
    if not os.path.isdir(d):
        os.makedirs(d, mode=0o700)
        os.chmod(d, 0o700)
    fd, tmp = tempfile.mkstemp(dir=d, prefix=".tmp-", suffix=".json")
    try:
        with os.fdopen(fd, "w") as f:
            json.dump(doc, f, indent=2, sort_keys=True)
            f.write("\n")
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
