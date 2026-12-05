"""`engram-bridge setup`: a guided first run. Plain line prompts; every write goes through the same command
functions the CLI uses (init, target add --token-stdin, add, install-schedule), so their guards all apply."""
import argparse
import contextlib
import getpass
import io
import json
import os
import sys

from . import cli, schedule
from . import config as cfgmod
from .errors import BridgeError, ConfigError, SafetyError


class _Abort(Exception):
    pass


def _exit_code(ex):
    return 3 if isinstance(ex, SafetyError) else 2 if isinstance(ex, ConfigError) else 1


def _ns(config, **kw):
    return argparse.Namespace(config=config, json=False, **kw)


def run(config=None, ask=input, secret=getpass.getpass):
    """Run the wizard; returns the exit code. `ask(prompt)` and `secret(prompt)` read a line (the second one hidden)."""
    return run_detailed(config, ask, secret)[0]


def run_detailed(config=None, ask=input, secret=getpass.getpass):
    """Like `run`, returning (exit code, True when the only failures were the optional project/schedule steps)."""
    out = cli.Out(False)
    done = []
    running = []  # the writing step in progress, if any: an interrupt there may leave it partly applied

    def line(prompt, default=None):
        try:
            text = ask("%s%s: " % (prompt, " [%s]" % default if default else "")).strip()
        except (EOFError, KeyboardInterrupt):
            raise _Abort()
        return text or default or ""

    def yes(prompt, default):
        while True:
            answer = line("%s [%s]" % (prompt, "Y/n" if default else "y/N")).lower()
            if not answer:
                return default
            if answer in ("y", "yes", "n", "no"):
                return answer[0] == "y"

    try:
        return _steps(config, out, done, line, yes, secret, running)
    except (_Abort, KeyboardInterrupt) as ex:  # a prompt (EOF or Ctrl-C), or Ctrl-C while a step runs
        so_far = "Done so far: %s." % "; ".join(done) if done else "Nothing was changed."
        if isinstance(ex, KeyboardInterrupt) and running:  # a writing step was cut short: it may be partly applied
            so_far = "Done so far: %s." % ("; ".join(done) if done else "nothing")
            tail = "It was interrupted %s." % running[0]
        else:
            tail = "Nothing else was changed." if done else ""
        print("\naborted. %s" % " ".join(x for x in (so_far, tail) if x), file=sys.stderr)
        return 1, False
    except BridgeError as ex:
        print("error: %s" % ex, file=sys.stderr)
        print("Done so far: %s." % "; ".join(done) if done else "Nothing was changed.", file=sys.stderr)
        return _exit_code(ex), False


def _steps(config, out, done, line, yes, secret, running):
    path = cfgmod.config_path(config)
    print("engram-bridge setup: press Enter to accept the value in [brackets]; Ctrl-C aborts.\n")
    if os.path.exists(path):
        cfgmod.load(path)
        print("1. main store: config already exists at %s; skipping init." % path)
    else:
        default = os.environ.get("ENGRAM_DATA_DIR") or "~/.engram"
        while True:
            main_store = line("1. main Engram store (the one `engram` writes to)", default)
            if cli.is_engram_store(main_store):
                break
            print("   %s is not an initialized Engram store (no engram.db). Run `engram` once so it creates it, "
                  "or enter another directory." % main_store)
        running[:] = ["while creating the config: it may already exist"]
        cli.cmd_init(_ns(config, source=main_store), out)
        running.clear()
        done.append("config created at %s (main store %s)" % (path, main_store))

    name = line("2. target name", "personal")
    server = ""
    while not server:
        server = line("   server URL (https://...)")
    target_store = line("   store directory for this target", "~/.engram-%s" % name)
    mac = schedule.platform() == "darwin"
    backend = line("3. keep the token in the %s (or `none` for a tokenless localhost server)"
                   % ("macOS Keychain" if mac else "Secret Service (secret-tool)"), "keychain" if mac else "secret-tool")
    while backend not in ("none", "keychain" if mac else "secret-tool"):
        backend = line("   answer %s or none" % ("keychain" if mac else "secret-tool"))
    args = _ns(config, name=name, store=target_store, server=server, token_keychain=None, token_keychain_account=None,
               token_secret_tool=None, token_env=None, token_stdin=False, no_configure_store=False, pull=False)
    stdin_text = None
    if backend != "none":
        if mac:
            args.token_keychain = "engram-bridge/%s" % name
        else:
            args.token_secret_tool = ["service=engram-bridge", "target=%s" % name]
        args.token_stdin = True
        try:
            stdin_text = secret("   token (hidden): ") + "\n"
        except (EOFError, KeyboardInterrupt):
            raise _Abort()
    real_stdin = sys.stdin
    try:
        if stdin_text is not None:  # the existing `--token-stdin` path reads one line from a piped stdin
            sys.stdin = io.StringIO(stdin_text)
        running[:] = ["while adding target %s: the secret item and the target store may already exist; check with "
                      "`engram-bridge doctor`" % name]
        cli.cmd_target_add(args, out)
        running.clear()
    finally:
        sys.stdin = real_stdin
    done.append("target %s added (token stored in %s)" % (name, "the Keychain" if args.token_keychain
                                                          else "secret-tool" if args.token_secret_tool else "none"))

    if yes("Also bring this target's cloud memories into this machine's main store?", False):
        running[:] = ["while turning pull on for target %s" % name]
        cli.cmd_target_pull(_ns(config, name=name, state="on"), out)  # the same path as `target pull NAME on`
        running.clear()
        done.append("pull on for target %s" % name)

    print("\n4. checks:")
    cli.cmd_doctor(_ns(config), out)

    failed = False
    if yes("\n5. add the current directory's project to %s?" % name, False):
        failed |= not _add_current_project(config, name, done, running)
    if yes("   install the schedule (every %d min)?" % schedule.DEFAULT_INTERVAL, True):
        try:
            running[:] = ["while installing the schedule: it may be partly installed; check with "
                          "`engram-bridge doctor`"]
            cli.cmd_install_schedule(_ns(config, interval=schedule.DEFAULT_INTERVAL, dry_run=False), out)
            running.clear()
            done.append("schedule installed")
        except BridgeError as ex:
            running.clear()
            print("error: schedule not installed: %s" % ex, file=sys.stderr)
            failed = True

    print("\n6. summary:\n  - %s" % "\n  - ".join(done))
    print("next: `engram-bridge tui` for the dashboard, `/engram-route` in Gentle Shell, "
          "`engram-bridge add PROJECT --target %s` to route more projects." % name)
    return (1, True) if failed else (0, False)


def _add_current_project(config, target, done, running):
    buf = io.StringIO()
    try:
        with contextlib.redirect_stdout(buf):
            cli.cmd_project(_ns(config, cwd=None), cli.Out(True))
        project = json.loads(buf.getvalue())["project"]
        running[:] = ["while adding project %s: it may already be enrolled in the target store; check with "
                      "`engram-bridge list`" % project]
        cli.cmd_add(_ns(config, project=project, target=target), cli.Out(False))
        running.clear()
    except BridgeError as ex:
        running.clear()
        print("error: project not added: %s" % ex, file=sys.stderr)
        return False
    done.append("project %s routed to %s" % (project, target))
    return True
