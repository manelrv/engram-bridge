# engram-route — Gentle Shell package for engram-bridge

Manage [engram-bridge](../README.md) routing from inside Gentle Shell (Pi) with `/engram-route`.
Unofficial. No model calls, no tokens: the extension only runs the `engram-bridge` CLI and shows its output. New to engram-bridge? Start with the [usage guide](../docs/guide.md).

## Requirements

- Gentle Shell / Pi with extension support.
- The engine installed and configured: `uv tool install engram-bridge` (or `pipx install engram-bridge`; latest from main: `uv tool install git+https://github.com/manelrv/engram-bridge`), then `engram-bridge setup` (guided: main store, target, token, doctor, schedule) or `/engram-route setup` from inside Gentle Shell.
- Binary lookup: `$ENGRAM_BRIDGE_BIN`, otherwise `engram-bridge` on `PATH`. It is spawned with an argv array, never through a shell, and inherits Pi's environment, so `ENGRAM_BRIDGE_CONFIG` (a non-default config) applies to it too. Queries time out after 30 s (Tab completion of target names after 5 s), `sync` after 15 min.

If `ENGRAM_BRIDGE_BIN` is set (non-empty) but does not point to an existing executable file, every command answers `ENGRAM_BRIDGE_BIN does not point to an executable file: <path>. Unset it to use engram-bridge from PATH, or fix the path.` instead (a stale variable from an old shell is the usual cause). If it is unset or empty and the engine is not on `PATH`, `/engram-route …` answers "engram-bridge not installed" with the install command (`uv tool install engram-bridge`, or pipx; the git URL installs the latest from main) and a pointer to `engram-bridge setup`. At session start the package stays silent.

## Install

The repository root is a Pi package (root `package.json`: `keywords: ["pi-package"]`, `pi.extensions` →
`./gentle-shell/extensions/engram-route/index.js`). Pi loads only that manifest's extension; the Python engine is not needed by Pi
and is installed separately (see Requirements).

```bash
gentle-shell install git:github.com/manelrv/engram-bridge   # or: pi install git:github.com/manelrv/engram-bridge
gentle-shell install /path/to/engram-bridge                 # local checkout (repository root)
pi -e /path/to/engram-bridge                                # try for one run
```

To remove it: `gentle-shell remove git:github.com/manelrv/engram-bridge` (the same source you installed).

Verified with a real `pi install <repo root>` into a throwaway `PI_CODING_AGENT_DIR`: `/engram-route` is registered. The `git:` source
is not verifiable before the repository is public.

## Usage

| Command | Effect |
|---|---|
| `/engram-route` | Table: current project and the target it routes to (or "source only"), plus the last run per routed project. |
| `/engram-route add <target>` | `engram-bridge add <project> --target <target>`. Tab completes target names from `engram-bridge list --json`. |
| `/engram-route remove` | `engram-bridge remove <project>` (data is never deleted). |
| `/engram-route sync` | `engram-bridge run --project <project>`; `sync --all` runs every routed project. |
| `/engram-route tui` | Interactive panel (see below). Takes no other arguments. |
| `/engram-route setup` | Guided first run when there is no config (see below). Interactive UI only; takes no other arguments. |

A project without memories in the main store yet is shown as `waiting (no memories yet)` (the optional boolean `waiting`; never a failure, no startup notice), and an `add` reply's optional string `warning` is shown after the confirmation; a non-boolean `waiting` or non-string `warning` is rejected like any malformed reply.

**Pull-back (S15.6, display only):** a target the engine marks `pull: true` in `list --json` shows as `<name> [pull]` in the status table and in the `tui` panel's Status. The last-run cell appends ` [pulled <i> new, <u> upd, <s> already present]` from the optional `last_run.pull` (`{imported, updated, skipped}`), and `sync` result lines append `, pulled <i> new, <u> upd, <s> already present` (a waiting line: `waiting (no memories yet); pulled <i> new, <u> upd, <s> already present`) from the result's `pull`. Pull writes into the main store through the engine only; this package adds no pull command or question (`/engram-route setup` creates the config and the target without pull; turn it on afterwards with `engram-bridge target pull <name> on`). Absent or invalid optional fields (non-boolean `pull`, a `pull` object that is not three non-negative integers) are ignored, so older engines keep working. A result with `ok: false` is always shown as `FAILED` (and in the session-start notice), even if `waiting` is also `true`.

`--project NAME` overrides the current project for status, add, remove, or sync. `--all` is only valid with `sync`, is mutually exclusive with `--project`, and neither flag may be repeated.

**Current project rule:** `--project NAME` uses the given name and `sync --all` does not need a project lookup. Otherwise,
the package runs `engram-bridge project --cwd <Pi cwd> --json` and uses the returned `project` (resolved by Engram itself,
so its aliases and git-root rules apply) and `target` (shown in the table). If Engram cannot resolve a project (exit `2`),
the package asks you to use `--project <name>`. Names must match `^[A-Za-z0-9][A-Za-z0-9._-]*$` and targets
`^[a-z0-9][a-z0-9_-]{0,31}$`; invalid values never reach a mutating command.

The package only consumes JSON with `contract: 1`. An unsupported project response stops the command before mutation.
An operation already sent is confirmed only by a `contract: 1` reply: an empty, malformed or other-version reply is
reported as not verified, never as success. Error messages keep the meaning of the exit code and never show text from an
unverified reply.

### Interactive panel: `/engram-route tui`

A menu loop built on Pi's `select`/`input`/`confirm`/`custom` dialogs. Every action runs the same engine commands as the subcommands above, with the same contract 1 validation: a mutation is confirmed only by `ok === true`; successful `list`, `status` and `project` replies need not carry `ok` (if present it must be `true`); the doctor view accepts any well-formed report, including `ok: false`, and shows every check; Esc leaves a dialog, and `Quit` (or Esc on the menu) closes the panel.

- **Status**: the routed table (targets → projects → last run), the `doctor` checks, and a read-only **Main cloud — managed by Engram (engram cloud enroll)** block: the main store's enrolled projects, unknown ones marked `?`, and `n local-only`, from `engram-bridge source --json` (same v1 validation: `contract 1`, `ok === true`, valid project names, numeric counts). Any failure or malformed reply shows the single line `main cloud: unavailable`, never text from the reply. The bridge does not manage these projects; plain `/engram-route` output is unchanged.
- **Sync a project** / **Sync all**.
- **Add a project to a target**: pick a routed project, the current directory's project (`engram-bridge project`) or type a name (validated like the CLI), then a target.
- **Remove a project**, **Move a project** (remove, then add; a failed remove never adds, and if the add is refused the project is put back in its original target; if that restore also fails you get an error saying the project "is now unrouted" and the `/engram-route add` command that fixes it).
- **View log**: the last 50 lines of the scheduled-run log (`engram-bridge log --json`: redacted by the engine, control characters removed; an empty log is reported as such).
- **Add a target**: name, store directory, server URL, then Keychain (macOS: service and optional account) or `secret-tool` attributes (Linux: `KEY=VALUE …`), and the token in a masked input (only `*` is rendered; paste works; Esc cancels). Runs `engram-bridge target add NAME --store DIR --server URL (--token-keychain … | --token-secret-tool …) --token-stdin --json` with the token written to the engine's **stdin only**: it never appears in argv, notices, errors or logs. Nothing is sent until you confirm.

Without an interactive UI (print/JSON mode; RPC has no masked input) it answers with one short notice and calls nothing.

### First run: `/engram-route setup`

The same questions as `engram-bridge setup` except the pull question (turn pull on afterwards with `engram-bridge target pull <name> on`), asked with Pi's own prompts. It first runs `engram-bridge list --json`: if a config already exists it says so and offers the Add target flow instead; if the engine reports a missing config (`code: "config_not_found"`, or the old `config not found` text from older engines) it continues; any other failure is shown and nothing else runs. Then: target name (default `personal`), server URL (required, http(s)), token backend (macOS: Keychain with service `engram-bridge/<name>`; Linux: `secret-tool` with `service=engram-bridge target=<name>`; or no token, for tokenless localhost), and the token in the masked input. After one confirmation it runs `engram-bridge init --json` (no `--source`: the engine uses `$ENGRAM_DATA_DIR` or `~/.engram`) and `engram-bridge target add NAME --server URL <token flags> --token-stdin --json` (no `--store`: the engine defaults to `~/.engram-NAME`), the token on **stdin only**. Then it offers to route the current project to the new target and to install the schedule (`install-schedule --json`). Every reply goes through the same contract 1 validation as the other actions; Esc at any prompt answers `Cancelled.` and makes no further engine call. Without an interactive UI it answers with one short notice.

### Failure notice at session start

On `session_start` the package runs `engram-bridge status --json` and `doctor --json` in the background (8 s timeout, override with
`ENGRAM_ROUTE_STARTUP_TIMEOUT_MS=<milliseconds>`; never blocks Pi). If any project has `last_run.ok === false` or `pending_remirror`, or a doctor check has status `fail`, it shows one
short warning (at most 8 lines: a count line, at most 5 problems, `…`, and a hint). The two replies are used independently: if one times out or cannot be parsed it is ignored and a valid reply from the other can still warn. No problem found, engine missing, or nothing usable → silence.

It also adds one line when `status --json` has an optional, non-empty `unrouted` array (projects in no cloud that are not declared local): `<N> project(s) in no cloud: <first 3 names>[, …] — route with /engram-route add <target>, or keep local with 'engram-bridge keep-local <project>'`. It counts as a problem (same cap and format), and alone it is enough to show the notice. An absent or malformed `unrouted` (not an array of valid project names, as from older engines) is ignored.

### Exit codes

`0` ok · `1` some project failed (per-project errors are shown) · `2` usage/config error · `3` safety refusal (a safety check stopped that project before its next write; earlier steps of the run may already have happened).
Only the engine's JSON text is shown (`error`, and per-project `results[].error` for `sync`); stderr is never printed.

## Development

```bash
npm test   # from the repo root: node --test "gentle-shell/**/*.test.mjs", Node ≥ 22, no dependencies
```

Tests use a fake `engram-bridge` executable and a fake Pi API; they do not need Pi or the real engine.
