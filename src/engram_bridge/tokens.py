"""Token backends: macOS Keychain, Linux Secret Service (secret-tool), environment."""
import getpass
import os
import re
import subprocess
import unicodedata

from .engram import scrubbed_env
from .errors import SecretError

TIMEOUT = 30
# `security -i` reads shell-like command lines; only values made of these characters are passed through
# unquoted, so there is no quoting to get wrong. Anything else is refused (fail closed).
_SECURITY_SAFE = re.compile(r"[A-Za-z0-9._~+/=:@][A-Za-z0-9._~+/=:@-]*")


def describe(spec):
    """Human description of a token source. Never includes the token value."""
    if not spec:
        return "none"
    if "keychain" in spec:
        return "keychain:%s" % spec["keychain"]["service"]
    if "secret_tool" in spec:
        return "secret-tool:" + ",".join("%s=%s" % kv for kv in spec["secret_tool"]["attributes"].items())
    return "env:%s" % spec["env"]


def keychain_account(k):
    return k.get("account") or os.environ.get("USER") or getpass.getuser()


def same_secret(a, b):
    """True when two token specs name the same Keychain service+account or the same secret-tool attribute set."""
    if not a or not b:  # a tokenless target shares no secret
        return False
    if "keychain" in a and "keychain" in b:
        return (a["keychain"]["service"], keychain_account(a["keychain"])) == \
               (b["keychain"]["service"], keychain_account(b["keychain"]))
    if "secret_tool" in a and "secret_tool" in b:
        return a["secret_tool"]["attributes"] == b["secret_tool"]["attributes"]
    return False


def _run(argv, spec, hide):
    try:
        p = subprocess.run(argv, env=scrubbed_env(hide), capture_output=True, text=True, timeout=TIMEOUT)
    except (OSError, subprocess.TimeoutExpired, UnicodeDecodeError) as ex:
        raise SecretError("token source %s unavailable: %s" % (describe(spec), type(ex).__name__))
    if p.returncode != 0:
        raise SecretError("token source %s not found" % describe(spec))
    return p.stdout


def existing(spec, hide=()):
    """The value already stored for a keychain or secret-tool spec, None only when the helper explicitly says the
    item does not exist (`security` exit 44; `secret-tool lookup` exit 1 with no output at all).

    Any other outcome (timeout, dismissed prompt, locked store, other exit code, undecodable or empty or
    control-character output) raises SecretError: the caller must not treat an unreadable item as absent."""
    if "keychain" in spec:
        k = spec["keychain"]
        argv = ["security", "find-generic-password", "-s", k["service"], "-a", keychain_account(k), "-w"]
        absent = lambda p: p.returncode == 44
    else:
        argv = ["secret-tool", "lookup"]
        for key, val in spec["secret_tool"]["attributes"].items():
            argv += [key, val]
        absent = lambda p: p.returncode == 1 and not p.stdout and not p.stderr
    try:
        p = subprocess.run(argv, env=scrubbed_env(hide), capture_output=True, timeout=TIMEOUT)
    except (OSError, subprocess.TimeoutExpired) as ex:
        raise SecretError("token source %s cannot be read: %s" % (describe(spec), type(ex).__name__))
    if absent(p):
        return None
    if p.returncode != 0:
        raise SecretError("token source %s cannot be read (helper exit %d)" % (describe(spec), p.returncode))
    try:
        value = p.stdout.decode("utf-8").rstrip("\r\n")
    except UnicodeDecodeError:
        raise SecretError("token source %s holds a value that cannot be read" % describe(spec))
    if not value or any(unicodedata.category(c) == "Cc" for c in value):
        raise SecretError("token source %s holds an empty value or a control character" % describe(spec))
    return value


def resolve(spec, hide=()):
    """Return the token for a validated token spec, None when no token is configured.

    Helper processes (security, secret-tool) never see ENGRAM_* variables or the `hide` names, which are the
    environment variables holding other configured tokens. Raises SecretError when the source is missing or empty."""
    if not spec:
        return None
    if "keychain" in spec:
        k = spec["keychain"]
        account = keychain_account(k)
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


def _check_token(value):
    if not value:
        raise SecretError("the token read from stdin is empty; refusing")
    if any(unicodedata.category(c) == "Cc" for c in value):
        raise SecretError("the token read from stdin holds a control character; refusing")


def _run_store(argv, stdin, spec, hide):
    """Run a store helper with the token on stdin only. Its output is never shown: it could echo the token."""
    try:
        p = subprocess.run(argv, input=stdin.encode("utf-8"), env=scrubbed_env(hide), capture_output=True,
                           timeout=TIMEOUT)
    except (OSError, subprocess.TimeoutExpired) as ex:
        raise SecretError("token store %s failed: %s" % (describe(spec), type(ex).__name__))
    if p.returncode != 0:
        raise SecretError("token store %s failed (exit %d)" % (describe(spec), p.returncode))


def store(spec, token, hide=()):
    """Store `token` for a keychain or secret-tool token spec, then read it back to prove it is there.

    The token only travels on the helper's stdin, never in argv. Raises SecretError (nothing usable stored) when
    the token is empty, has a control character, cannot be represented safely for `security -i`, or the helper
    fails. Keychain items are updated in place (`-U`)."""
    _check_token(token)
    if "keychain" in spec:
        k = spec["keychain"]
        account = keychain_account(k)
        if not all(_SECURITY_SAFE.fullmatch(v) for v in (token, k["service"], account)):
            raise SecretError("the token, keychain service or account cannot be passed safely to `security -i` "
                              "(allowed: letters, digits and . _ ~ + / = : @ -, not starting with -); refusing. "
                              "Use --token-secret-tool, or add the Keychain item yourself and omit --token-stdin")
        line = "add-generic-password -U -s %s -a %s -w %s\n" % (k["service"], account, token)
        _run_store(["security", "-i"], line, spec, hide)
    else:
        argv = ["secret-tool", "store", "--label=engram-bridge"]
        for key, val in spec["secret_tool"]["attributes"].items():
            argv += [key, val]
        _run_store(argv, token, spec, hide)
    try:
        ok = resolve(spec, hide) == token
    except SecretError:
        ok = False
    if not ok:
        raise SecretError("token store %s could not be verified after storing" % describe(spec))
