"""Token backends: macOS Keychain, Linux Secret Service (secret-tool), environment."""
import getpass
import os
import subprocess
import unicodedata

from .engram import scrubbed_env
from .errors import SecretError

TIMEOUT = 30


def describe(spec):
    """Human description of a token source. Never includes the token value."""
    if not spec:
        return "none"
    if "keychain" in spec:
        return "keychain:%s" % spec["keychain"]["service"]
    if "secret_tool" in spec:
        return "secret-tool:" + ",".join("%s=%s" % kv for kv in spec["secret_tool"]["attributes"].items())
    return "env:%s" % spec["env"]


def _run(argv, spec, hide):
    try:
        p = subprocess.run(argv, env=scrubbed_env(hide), capture_output=True, text=True, timeout=TIMEOUT)
    except (OSError, subprocess.TimeoutExpired) as ex:
        raise SecretError("token source %s unavailable: %s" % (describe(spec), type(ex).__name__))
    if p.returncode != 0:
        raise SecretError("token source %s not found" % describe(spec))
    return p.stdout


def resolve(spec, hide=()):
    """Return the token for a validated token spec, None when no token is configured.

    Helper processes (security, secret-tool) never see ENGRAM_* variables or the `hide` names, which are the
    environment variables holding other configured tokens. Raises SecretError when the source is missing or empty."""
    if not spec:
        return None
    if "keychain" in spec:
        k = spec["keychain"]
        account = k.get("account") or os.environ.get("USER") or getpass.getuser()
        value = _run(["security", "find-generic-password", "-s", k["service"], "-a", account, "-w"], spec, hide)
    elif "secret_tool" in spec:
        argv = ["secret-tool", "lookup"]
        for key, val in spec["secret_tool"]["attributes"].items():
            argv += [key, val]
        value = _run(argv, spec, hide)
    else:
        value = os.environ.get(spec["env"], "")
    value = value.rstrip("\r\n")
    if not value:
        raise SecretError("token source %s not found or empty" % describe(spec))
    if any(unicodedata.category(c) == "Cc" for c in value):
        raise SecretError("token source %s holds a value with a control character; refusing" % describe(spec))
    return value
