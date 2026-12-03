"""Run the engram CLI with a sanitized environment and parse its human-readable output (fail closed).

The binary is $ENGRAM_BRIDGE_ENGRAM_BIN, else `engram` on PATH. Some setups export an ENGRAM_BIN wrapper
(for example one that pins a data directory); this tool deliberately ignores it and uses its own variable."""
import os
import re
import subprocess

from .errors import BridgeError, CommandFailed, ParseError

ENV_PREFIX = "ENGRAM_"  # every inherited Engram control, and this tool's own ENGRAM_BRIDGE_* variables
TIMEOUT = 900
SUPPORTED = ">=3.7,<4"

_SERVER = re.compile(r"^Server:(.*)$", re.M)  # any 'Server:' line counts, even without the space
_ENROLL = re.compile(r"^Project enrollment:(.*)$", re.M)
_ENROLL_VALUE = re.compile(r" (enrolled|not enrolled) \((.*)\)")
# The summary is a whole line; Engram 3.7.2 prints it as '  Observations: N imported, M updated, K skipped stale'.
_IMPORT = re.compile(r"^[ \t]*(?:Observations:[ \t]+)?(\d+) imported, (\d+) updated, (\d+) skipped(?: stale)?[ \t]*\r?$", re.M)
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
    if len(found) != 1 or not found[0].startswith(" "):
        raise ParseError("expected exactly one 'Server: URL' line, found %d 'Server:' line(s)" % len(found))
    return found[0][1:]  # deliberately not stripped: the comparison must be exact


def has_server(out):
    return bool(_SERVER.search(out))


def parse_enrollment(out, project):
    """True/False from exactly one 'Project enrollment: enrolled|not enrolled (PROJECT)' line naming `project`."""
    found = _ENROLL.findall(out)
    if len(found) != 1:
        raise ParseError("expected exactly one 'Project enrollment:' line, found %d" % len(found))
    m = _ENROLL_VALUE.fullmatch(found[0])
    if not m or m.group(2) != project:
        raise ParseError("unrecognized 'Project enrollment:' line for %s" % project)
    return m.group(1) == "enrolled"


_PROJECT_LINE = re.compile(r"  (\S+) +\d+ obs +\d+ sessions? +\d+ prompts?")
_PROJECT_HEADER = re.compile(r"Projects \((\d+)\):")


def parse_projects(out, valid_name):
    """Names from `engram projects list`, fail closed: the `Projects (N):` header, every line in the exact format
    with a valid, unique name, and N lines. An empty store prints 'No projects found.'."""
    lines = out.split("\n")
    if lines[-1] == "":  # only the final line terminator is dropped; any other whitespace must fullmatch
        lines.pop()
    if lines == ["No projects found."]:
        return []
    m = _PROJECT_HEADER.fullmatch(lines[0]) if lines else None
    if not m:
        raise ParseError("no 'Projects (N):' header")
    names = []
    for line in lines[1:]:
        lm = _PROJECT_LINE.fullmatch(line)
        if not lm or not valid_name(lm.group(1)):
            raise ParseError("unrecognized project line")
        names.append(lm.group(1))
    if len(names) != int(m.group(1)) or len(set(names)) != len(names):
        raise ParseError("project count does not match the header")
    return names


def parse_import(out):
    found = _IMPORT.findall(out)
    if len(found) != 1:
        raise ParseError("expected exactly one 'N imported, M updated, K skipped' line, found %d" % len(found))
    return tuple(int(x) for x in found[0])


def parse_cli_version(out):
    m = re.fullmatch(r"\s*engram v?(\d+\.\d+(?:\.\d+)?(?:-[0-9A-Za-z.]+)?)\s*", out)  # whole output, one version
    if not m:
        raise ParseError("cannot read the engram version")
    return m.group(1)


def scrubbed_env(hide=()):
    """The current environment without any ENGRAM_* variable and without the `hide` names (token variables)."""
    hide = frozenset(hide)
    return {k: v for k, v in os.environ.items() if not k.startswith(ENV_PREFIX) and k not in hide}


def supported(version):
    m = re.fullmatch(r"v?(\d+)\.(\d+)(?:\.\d+)?", version)  # a prerelease suffix never matches
    if not m:
        return False
    return int(m.group(1)) == 3 and int(m.group(2)) >= 7


NOT_FOUND = "engram executable %r not found (set ENGRAM_BRIDGE_ENGRAM_BIN or put engram on PATH)"


class Engram:
    def __init__(self, bin=None, extra_strip=()):
        self.bin = bin or os.environ.get("ENGRAM_BRIDGE_ENGRAM_BIN") or "engram"
        self.extra_strip = frozenset(extra_strip)

    def env(self, store, token=None):
        env = scrubbed_env(self.extra_strip)
        if store is not None:
            env["ENGRAM_DATA_DIR"] = store
        env["ENGRAM_NO_UPDATE_CHECK"] = "1"
        if token:
            env["ENGRAM_CLOUD_TOKEN"] = token
        return env

    def run(self, store, args, token=None, hide=()):
        """Run engram against `store`. The token is exposed to this call only; it and the `hide` values are
        redacted from any diagnostic. Returns stdout+stderr."""
        hidden = [t for t in (token, *hide) if t]
        name = " ".join(args[:2]) if args[0] == "cloud" else args[0]
        try:
            p = subprocess.run([self.bin, *args], env=self.env(store, token), capture_output=True,
                               encoding="utf-8", timeout=TIMEOUT)  # strict: any invalid byte is a refusal
        except FileNotFoundError:
            raise BridgeError(NOT_FOUND % self.bin)
        except (OSError, subprocess.TimeoutExpired, UnicodeDecodeError) as ex:
            raise BridgeError(redact("engram %s failed to run: %s" % (name, ex), hidden))
        stdout, stderr = p.stdout or "", p.stderr or ""
        # Keep stderr on its own lines so it can never complete a stdout line the parsers read.
        out = stdout + ("\n" if stdout and stderr and not stdout.endswith("\n") else "") + stderr
        if p.returncode != 0:
            raise CommandFailed("engram %s exited %d: %s" % (name, p.returncode, redact(out.strip(), hidden)[-300:]),
                                p.returncode, out)
        return out
