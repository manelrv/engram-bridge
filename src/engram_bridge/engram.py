"""Run the engram CLI with a sanitized environment and parse its human-readable output (fail closed).

The binary is $ENGRAM_BRIDGE_ENGRAM_BIN, else `engram` on PATH. Some setups export an ENGRAM_BIN wrapper
(for example one that pins a data directory); this tool deliberately ignores it and uses its own variable."""
import os
import re
import subprocess

from .errors import BridgeError, ParseError

STRIP_ENV = ("ENGRAM_URL", "ENGRAM_CLOUD_SERVER", "ENGRAM_CLOUD_TOKEN", "ENGRAM_CLOUD_SYNC",
             "ENGRAM_PORT", "ENGRAM_DATA_DIR")
OWN_PREFIX = "ENGRAM_BRIDGE_"
TIMEOUT = 900
SUPPORTED = ">=3.7,<4"

_SERVER = re.compile(r"^Server: (.*)$", re.M)
_ENROLL = re.compile(r"^Project enrollment: (.*)$", re.M)
_ENROLL_VALUE = re.compile(r"^(not enrolled|enrolled)(?:\s|$)")
_VERSIONS = re.compile(r"^Versions: server (\S+); installed CLI (\S+)\s*$", re.M)
_IMPORT = re.compile(r"(\d+) imported, (\d+) updated, (\d+) skipped")
_BEARER = re.compile(r"(?i)(bearer\s+)\S+")


def redact(text, tokens=()):
    """Remove known token values and bearer tokens. Always call this before truncating."""
    text = str(text)
    for t in tokens:
        if t:
            text = text.replace(t, "[REDACTED]")
    return _BEARER.sub(r"\1[REDACTED]", text)


def parse_server(out):
    found = _SERVER.findall(out)
    if len(found) != 1:
        raise ParseError("expected exactly one 'Server:' line, found %d" % len(found))
    return found[0]  # deliberately not stripped: the comparison must be exact


def parse_enrollment(out):
    values = set()
    for line in _ENROLL.findall(out):
        m = _ENROLL_VALUE.match(line)
        if not m:
            raise ParseError("unrecognized 'Project enrollment:' line")
        values.add(m.group(1))
    if len(values) != 1:
        raise ParseError("missing or conflicting 'Project enrollment:' lines")
    return values == {"enrolled"}


def parse_versions(out):
    found = _VERSIONS.findall(out)
    if len(found) != 1:
        raise ParseError("expected exactly one 'Versions: server X; installed CLI Y' line, found %d" % len(found))
    return found[0]


def parse_import(out):
    found = _IMPORT.findall(out)
    if len(found) != 1:
        raise ParseError("expected exactly one 'N imported, M updated, K skipped' line, found %d" % len(found))
    return tuple(int(x) for x in found[0])


def parse_cli_version(out):
    m = re.match(r"\s*engram v?(\d+\.\d+(?:\.\d+)?)", out)
    if not m:
        raise ParseError("cannot read the engram version")
    return m.group(1)


def supported(version):
    m = re.match(r"v?(\d+)\.(\d+)", version)
    if not m:
        return False
    return int(m.group(1)) == 3 and int(m.group(2)) >= 7


class Engram:
    def __init__(self, bin=None, extra_strip=()):
        self.bin = bin or os.environ.get("ENGRAM_BRIDGE_ENGRAM_BIN") or "engram"
        self.extra_strip = frozenset(extra_strip)

    def env(self, store, token=None):
        env = {k: v for k, v in os.environ.items()
               if k not in STRIP_ENV and k not in self.extra_strip and not k.startswith(OWN_PREFIX)}
        if store is not None:
            env["ENGRAM_DATA_DIR"] = store
        env["ENGRAM_NO_UPDATE_CHECK"] = "1"
        if token:
            env["ENGRAM_CLOUD_TOKEN"] = token
        return env

    def run(self, store, args, token=None):
        """Run engram against `store`. The token is exposed to this call only. Returns stdout+stderr."""
        hidden = [token] if token else []
        name = " ".join(args[:2]) if args[0] == "cloud" else args[0]
        try:
            p = subprocess.run([self.bin, *args], env=self.env(store, token), capture_output=True,
                               text=True, timeout=TIMEOUT)
        except (OSError, subprocess.TimeoutExpired) as ex:
            raise BridgeError(redact("engram %s failed to run: %s" % (name, ex), hidden))
        out = (p.stdout or "") + (p.stderr or "")
        if p.returncode != 0:
            raise BridgeError("engram %s exited %d: %s" % (name, p.returncode, redact(out.strip(), hidden)[-300:]))
        return out
