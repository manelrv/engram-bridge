# engram-bridge contract (v1)

This document is the stable interface between the engine CLI, its configuration, and integrations such as the
Gentle Shell package. Anything not listed here is internal and may change.

## Concepts

- **Source store**: the Engram data directory your agents write to (the store served by your local Engram daemon).
  The bridge only *reads* it (`engram export --project` and `engram cloud status --project`, to refuse projects that
  the source store already replicates to its own cloud), unless a target has `pull` on: then, and only then, it also
  writes it with `engram import` of that target's routed projects (see *Pull-back* below).
- **Target**: a second Engram data directory with its own cloud server and token. Listed projects are copied from the
  source store into the target store and pushed to the target's cloud.
- A project belongs to **at most one target**.

## Configuration

Path: `$ENGRAM_BRIDGE_CONFIG` or `${XDG_CONFIG_HOME:-~/.config}/engram-bridge/config.json`.
State (last results, pending remirrors): `state.json` next to the config file. Mode 0600, directory 0700.

```json
{
  "version": 1,
  "source": { "store": "~/.engram", "keep_local": ["scratch-notes"] },
  "targets": [
    {
      "name": "personal",
      "store": "~/.engram-personal",
      "server": "https://engram.example.com",
      "token": { "keychain": { "service": "engram-bridge/personal" } },
      "projects": ["my-side-project"]
    }
  ]
}
```

- `source.keep_local` (optional, absent = empty): project names that stay in the main store on purpose; the "in no cloud" warning skips them. Parsed fail closed (exit `2`): each name must match the project-name pattern below, no duplicates, and a name must not also be in any target's `projects` (a kept-local project is not routed).

- `name`: `^[a-z0-9][a-z0-9_-]{0,31}$`.
- `store`: absolute path or `~`-prefixed. The source and targets must have distinct canonical paths (`realpath`)
  and, when they exist, distinct filesystem identities (including case aliases on case-insensitive filesystems).
- `server`: `https://` URL (or `http://127.0.0.1…`/`http://localhost…` for token-less labs). Engram refuses to send a
  bearer token over plain `http://`, even to localhost, so a target with a `token` and an `http://` server is a
  configuration error (exit `2`). The target store's `engram cloud status`, run without the token, must report
  exactly one `Server:` line equal to this value immediately before every write (import, sync, remirror, enroll).
- `token` (one of):
  - `{"keychain": {"service": "...", "account": "..."}}` — macOS Keychain generic password (`account` defaults to `$USER`).
  - `{"secret_tool": {"attributes": {"service": "engram-bridge", "target": "personal"}}}` — Linux Secret Service.
  - `{"env": "VAR_NAME"}` — read from the environment.
  - omitted / `null` — no token (server without auth).
- `projects`: Engram project names, `^[A-Za-z0-9][A-Za-z0-9._-]*$`.

## Commands

All commands accept `--json` (machine output on stdout, human output suppressed) and `--config PATH`. Only exact option names are accepted: abbreviations such as `--j` are usage errors (exit `2`).

| Command | Effect |
|---|---|
| `engram-bridge init [--source DIR]` | Create the config file (refuses to overwrite). `--source` defaults to `$ENGRAM_DATA_DIR`, else `~/.engram`, only when the option is omitted: an explicit empty `--source=` is a usage error (exit `2`). The directory must be an initialized Engram store (it holds `engram.db`), otherwise exit `2` and nothing is written. The text output names the store only when it was defaulted (`created PATH (source store: DIR)`; with `--source DIR` it is `created PATH`) and the JSON has `"source": "<store>"` (additive, contract 1). |
| `engram-bridge target add NAME [--store DIR] --server URL [--token-keychain SERVICE [--token-keychain-account ACCOUNT] \| --token-secret-tool K=V... \| --token-env VAR] [--token-stdin] [--no-configure-store]` | Add a target. `--store` defaults to `~/.engram-NAME` only when omitted; an explicit empty `--store=` is a usage error (exit `2`, nothing written). Unless `--no-configure-store`, first runs `engram cloud config --server URL` against the target store (sanitized environment, no token) and requires its `cloud status` to report exactly one `Server:` line equal to URL; otherwise nothing is saved (exit `3`). `--token-keychain-account` sets the keychain `account` (default `$USER`); it requires `--token-keychain` (exit `2`). `--token-stdin` reads the token from stdin (exactly one line: up to the first line break, which is dropped; it does not wait for EOF and nothing after that line is used), stores it in the Keychain item (`security -i` fed on stdin with `add-generic-password -U`) or the `secret-tool` item (`secret-tool store --label=engram-bridge K V...`, token on stdin) that the other flag names, reads it back to verify, then continues as above. It requires `--token-keychain` or `--token-secret-tool`, cannot be combined with `--token-env`, and refuses an interactive terminal on stdin (the token would be echoed: pipe it; usage error, exit `2`, nothing stored). `--token-secret-tool` with a repeated key (`service=a service=b`) is a usage error (exit `2`, before any helper runs). An empty token, one with a control character, one that `security -i` cannot take unquoted (anything outside letters, digits and `. _ ~ + / = : @ -`, or starting with `-`; also applied to the service and account), a helper failure or a failed read-back is refused with exit `3` and the target is not saved; the message never contains the token or helper output. The target is validated before the secret store is touched, and `--token-stdin` is refused with exit `3` (nothing stored or saved, message names the other target, never the token) when another configured target already references the same Keychain service and account (account default `$USER`) or the same `secret-tool` attribute set, and with exit `3` (nothing stored or saved, message names the item as `keychain:SERVICE` / `secret-tool:K=V,...`, never a token) when that item already exists with a different value (the same value proceeds); the existing item must be provably absent (`security` exit 44, `secret-tool lookup` exit 1 with no output) or readable: a timeout, dismissed prompt, locked store, other exit code or undecodable output is refused the same way (exit `3`, nothing stored or saved). Rotation is manual: update the item with `security` / `secret-tool`, then run `target add` without `--token-stdin`. A later failure (for example the server check) leaves the stored secret in place. The token never appears in argv, stdout, stderr, config or state. |
| `engram-bridge target pull NAME on\|off` | Turn pull-back on or off for a target: writes the optional boolean `pull` through the normal config write (`on` sets `true`, `off` removes the key). Unknown target: exit `2`, nothing written. Already in that state: no write, still exit `0`. No `engram` call, no token. Text `pull on for target NAME` / `pull off for target NAME`; JSON `{"ok": true, "contract": 1}`. A `pull` that is not a boolean in the config is a config error (exit `2`). `target add ... --pull` sets it on the new target. |
| `engram-bridge target remove NAME` | Remove a target from the config (never deletes data). |
| `engram-bridge list` | Projects per target (text: `NAME (SERVER) [pull]: a, b`, the marker only for pull targets), and the projects kept local on purpose (text: a last line `kept local: a, b`, or `kept local: -`). |
| `engram-bridge keep-local PROJECT... [--remove]` | Add one or more names to `source.keep_local` (names are validated first; a name already kept is a no-op; a name listed in a target is refused with exit `3`, `PROJECT is routed to target NAME; remove it there first`; nothing is written when any name is refused). With `--remove` it removes them; a name that is not kept is a usage/config error (exit `2`, `PROJECT is not kept local`, nothing written). No `engram` call and no token. Text: `kept local: a, b` / `no longer kept local: a, b`; JSON `{"ok": true, "contract": 1}`. `add` of a kept project removes it from `keep_local` in the same config write. |
| `engram-bridge add PROJECT --target NAME` | Enroll PROJECT in the target store and add it to the target's list. Refused if the source store's cloud has it enrolled, if it already belongs to another target, or if the target's server check fails. After a successful add it reads the main store's project list (the same fail-closed parser as `source`); when the list was read and does not contain PROJECT it adds the note `PROJECT has no memories in the main store yet; engram-bridge will copy it once it has some` (text: a second line; JSON: the optional `warning` string). When the list cannot be read there is no note, and the add never fails because of it. |
| `engram-bridge remove PROJECT` | Remove PROJECT from its target's list (never deletes data). |
| `engram-bridge run [--target NAME] [--project P] [--dry-run]` | Bridge the listed projects. Explicitly empty selectors exit `2` before invoking Engram. For a **pull target** it also pulls each routed project back into the **main store** (see *Pull-back* below); `--dry-run` lines for pull targets end with ` -> sync --cloud --import (target) -> export (target) -> import (main)`. |
| `engram-bridge status` | Last result per project (`waiting: no memories yet at TIME` for a waiting project). It also reads the `source` view (read-only, no token); when that succeeds and `unrouted` is not empty, text output ends with the warning `! N project(s) in no cloud: NAMES` (at most 10 names, then `, …`), `  route:      engram-bridge add FIRST --target TARGET` (the first target, `<target>` without targets) and `  keep local: engram-bridge keep-local FIRST`. A failure reading the main store never changes `status`'s output or exit code. |
| `engram-bridge doctor` | Environment checks (engram binary/version, stores, servers, tokens, schedule). |
| `engram-bridge install-schedule [--interval MINUTES]` / `uninstall-schedule` | launchd agent (macOS) or systemd user timer (Linux). |
| `engram-bridge project [--cwd DIR]` | The Engram project name for DIR (default: current directory), as Engram itself resolves it, plus the target it routes to. |
| `engram-bridge log [--lines N]` | Tail of the scheduled-run log: the launchd log file `~/Library/Logs/engram-bridge.log` (macOS) or the user journal of `engram-bridge.service` (Linux). `--lines` is 1-500 (default 50); anything else is a usage error (exit `2`). JSON: `{"ok": true, "lines": ["..."], "source": "<log path or journalctl command>", "contract": 1}`. A log that does not exist yet (macOS) is `ok` with `lines: []`; an unreadable log or a failing `journalctl` is exit `1`. Lines are redacted with every configured target token (best effort; a missing config or secret only means fewer values) and bearer tokens, and control characters other than tab are removed. |
| `engram-bridge source` | Read-only view of the main (source) store's projects and cloud enrollment. These projects are managed by Engram (`engram cloud enroll`), not by engram-bridge. Runs only `engram projects list` and `engram cloud status --project P` on the source store, with the sanitized environment and no token. |
| `engram-bridge setup` | Guided first run for humans (plain line prompts, defaults in brackets): main store (`$ENGRAM_DATA_DIR` or `~/.engram`, must hold `engram.db`; skipped when a config exists), target name/server/store, token (hidden prompt, stored through the `--token-stdin` path with all its guards), `doctor`, optional current-directory project and schedule. Not part of the JSON contract: consumers must not call it. Without a TTY on stdin and stdout, or with `--json`, it is a usage error (exit `2`; with `--json` the usual error envelope). Ctrl-C or EOF at a prompt exits `1` after saying which steps were already completed; a refused step exits with the code of the command it ran (`2`, `3`, `1`); Ctrl-C while a step runs gives the same report; a failed optional step (project, schedule) exits `1` after the rest is done. |
| `engram-bridge tui` | Interactive terminal panel for humans (stdlib `curses`). Not part of the JSON contract: it prints nothing machine-readable and consumers must not call it. Without a TTY on stdin and stdout, or with `--json`, it is a usage error (exit `2`; with `--json` the usual error envelope). With no config file it runs `setup` first and opens the panel when that succeeds or when only an optional step (project, schedule) failed. Under the targets it shows a read-only, dimmed `Main cloud` section (the main store's projects enrolled in Engram's own cloud, a `◇` marker, `#` in ASCII; `?` when enrollment is unknown; `n local-only`), read with `source` at startup and on refresh, never selectable. When `unrouted` is not empty, one yellow warning line closes that section: `! N in no cloud: NAMES • keep local: engram-bridge keep-local FIRST` (names cut to the width). Its actions run the commands above (`run`, `add`, `remove`, `project`, `doctor`, `log`, `target add --token-stdin`), so the same guards and exit codes apply. |
| `engram-bridge version` | Tool version and supported Engram range. |

### Exit codes

`0` success · `1` at least one project failed · `2` usage or configuration error · `3` safety refusal: a safety check stopped that project before its next write; earlier steps of the run may already have happened.

- `run --target` and `run --project` may each be given once; repeating one (any values) is a usage error (exit `2`).
- `target add --token-env=` / `--token-keychain=` with an empty value is a usage error (exit `2`, config unchanged).
- A token value that contains a control character (line break, tab, …) is refused like a missing token.
- `run`: if any target or project was refused for safety, the exit code is `3` even when other projects failed with `1`;
  refused items appear as failed results with their reason.
- `remove` of a project that is not listed, `target remove` of an unknown target, and `run --project` with a project
  that is not listed exit `2`.
- A wrong or revoked token at `run` is a runtime authentication failure reported by the server: exit `1`, nothing
  pushed (the project fails with the server's error). `doctor`'s `target.token` probe detects it beforehand.
- `doctor` exits `1` when any check is `fail`, `2` when the configuration itself is invalid, otherwise `0`.
- Under `--json`, every error still prints one JSON document on stdout: `{"contract": 1, "ok": false, "error": "…"}`,
  including usage errors (exit `2`, nothing on stderr). Without `--json`, usage errors keep argparse's text on stderr.
- A config file that does not exist (any command that loads the config) adds a stable `"code": "config_not_found"` to
  that envelope (additive, contract 1; other errors carry no `code`). Consumers should match the code, not the message.
  Text output is unchanged (`error: config not found at PATH; run \`engram-bridge init --source DIR\``).

### JSON shapes

Every JSON document has `"contract": 1`.

`list`:
```json
{"contract": 1, "targets": [{"name": "personal", "server": "https://…", "projects": ["a", "b"]}],
 "keep_local": ["scratch-notes"]}
```

`list` targets also carry the boolean `pull`: `{"name": "personal", "server": "https://…", "pull": false, "projects": []}`.

`status`:
```json
{"contract": 1, "targets": [{"name": "personal", "projects": [
  {"name": "a", "last_run": {"time": "2026-12-02T10:29:10+01:00", "ok": true, "imported": 0, "updated": 1,
   "skipped": 11, "pending_remirror": false, "error": null}}]}]}
```
`status` adds the optional `"unrouted": ["x", "y"]` (the `source` field of the same name) only when the main store's view could be read; it is absent otherwise (older engines never have it).

`last_run` is `null` when the project never ran. It has the optional boolean `waiting`, present (and `true`) only when the last run found the project without memories in the main store (see `run`).

`last_run` also has the optional `pull` object `{"imported": n, "updated": n, "skipped": n}` (see *Pull-back*); status text appends ` [pulled N new, M upd, K already present]`.

`run`:
```json
{"contract": 1, "ok": false, "results": [
  {"target": "personal", "project": "a", "ok": false, "imported": 0, "updated": 0, "skipped": 0,
   "remirrored": false, "pending_remirror": true, "error": "engram sync exited 1: …"}]}
```

A project that has no memories in the main store yet is **waiting**, not failed: when the export from the source store
fails with exit code 1 and the output is exactly the single line `engram: unknown project: <the requested project>`
(Engram 3.7.2), nothing is imported, synced or remirrored for it (a pull target still downloads it from the cloud and pulls it, see *Pull-back*) and its result is `"ok": true` with zero counts and
the optional field `"waiting": true` (absent otherwise; the state's `last_run` gets the same field). The exit code is
not affected, and a pending remirror owed from an earlier run stays owed. Any other export failure (other text, extra
lines, another project name, another exit code) is a failure as before. The next run that finds memories clears it.

### Pull-back (opt-in, writes the main store)

A target with `"pull": true` (default `false`; set with `target pull NAME on` or `target add --pull`) makes `run` do, per routed project (respecting `--target` and `--project`), after the normal push (main export → target import → target `sync --cloud`, which only pushes): the server check, then `sync --cloud --import --project P` on the target store (the download; plain `sync --cloud` only pushes) with the target's token, then `engram export` of that project from the **target** store, then `engram import` of that file into the **main** store (Engram's own import: idempotent by sync id, last writer wins by `updated_at`, no merge). **This writes the main store.** A waiting project skips the main export and the target import but still runs the target `sync --cloud`, the download and the pull; if it is waiting and the cloud has nothing for it either, the pull counts are all `0`. A failed download is a pull failure (`pull: …`). A failed result is never shown as waiting in text output (`FAILED`), and `status` shows `pull` only while the target has pull on.

Guards: only projects routed to the target, pulled only from their owner target; the source-cloud enrollment refusal (exit `3`) runs first, is checked again immediately before the import (the sync can be long), and blocks the pull; the main store is written only by `engram import` (sanitized environment, `ENGRAM_DATA_DIR` = main store, no token) and is never created: Engram reports a store without `engram.db` as `Project enrollment: unavailable`, which the enrollment guard refuses as before (exit `3`, nothing imported), and the pull step checks `engram.db` again as defense in depth; a pull failure (including `engram: unknown project` from the target store of a project that is not waiting) marks that project failed with an `error` starting `pull: ` (exit `1`) and the next run retries (no state is kept for it); the bridge never deletes anything and rolls nothing back; a pull reported as failed after the import already ran (for example an unparseable import summary) may already have imported memories, which is safe because Engram's import is idempotent. A result carries `waiting` only when it succeeded: a failed pull, sync or server check of a waiting project is `ok: false` without `waiting`.

The result gains the optional `"pull": {"imported": n, "updated": n, "skipped": n}`, only for pull targets and only when the pull step ran (the state's `last_run` gets the same field); other results are unchanged. Text: `NAME/P: 3 imported, 0 updated, 1 already present, pulled 2 new, 1 upd, 3 already present`, or `NAME/P: waiting: no memories yet in the main store; pulled 2 new, 1 upd, 3 already present`. Additive, contract stays `1`.

`add` (when the main store lacks the project): `{"contract": 1, "ok": true, "warning": "my-side-project has no memories in the main store yet; engram-bridge will copy it once it has some"}`; `warning` is absent otherwise.

`project`:
```json
{"contract": 1, "project": "my-side-project", "source": "git_root", "directory": "/path/to/repo", "target": "personal"}
```
`project` is resolved with `engram projects alias resolve --cwd DIR` against the source store (honouring Engram's own
aliases); `source` is Engram's candidate source (`git_root`, `unknown`, …); `target` is `null` when the project is not
routed. When Engram cannot resolve a project (`source` = `unknown`), or `engram` fails or prints no valid JSON, the
command exits `2`.

`source`:
```json
{"contract": 1, "ok": true, "store": "/path/to/source", "server": "https://main.example", "enrolled": ["a"],
 "unknown": ["c"], "routed": 1, "local_only": 2, "total": 4, "unrouted": ["d"]}
```
`server` is the single `Server:` line the source store reports (redacted), `null` when no status output names one.
`enrolled` are the listed projects whose `Project enrollment:` line says enrolled; `unknown` are those whose
enrollment could not be determined (failed call or unrecognized line); `routed` counts listed projects that a target
lists; `local_only` counts listed projects that are neither enrolled, routed nor unknown (kept-local projects included); `unrouted` names, in Engram's order, the listed projects that are neither enrolled, unknown, routed nor in `source.keep_local`. The project list is parsed
fail closed: the `Projects (N):` header (an empty store prints `No projects found.`, read as zero projects), every
line in Engram's format with a valid unique name, and exactly N lines. Otherwise the command exits `1` with
`{"contract": 1, "ok": false, "error": "cannot read the main store's project list (unsupported Engram output)"}` and
no partial data. When `engram projects list` could not run at all, the command also exits `1` with no partial data but
reports the real cause instead: `engram executable 'engram' not found (set ENGRAM_BRIDGE_ENGRAM_BIN or put engram on PATH)`,
`engram projects exited N: <redacted output tail>` or `engram projects failed to run: <reason>` (cannot execute,
timeout), control characters replaced by `?`; "unsupported Engram output" is kept for output that ran but did not parse. Nothing is written: when the source directory holds no `engram.db` (not an initialized store) the command answers `total` 0 with empty lists without running `engram`, so it never creates a store. Rows are matched as `  <name> +<n> obs +<n> sessions? +<n> prompts?` (aligned columns, any run of spaces).

`doctor` ends with `schedule.installed` when the configuration is valid (with an invalid configuration it stops at `config.valid`): `ok` when the launchd agent / systemd timer exists and is
loaded/enabled, `warn` otherwise (including unsupported platforms).

`install-schedule` / `uninstall-schedule`:
```json
{"contract": 1, "ok": true, "platform": "darwin", "files": ["~/Library/LaunchAgents/io.github.manelrv.engram-bridge.plist"],
 "commands": ["launchctl bootout gui/501/io.github.manelrv.engram-bridge", "launchctl bootstrap gui/501 …"]}
```
`--dry-run` adds `"dry_run": true` and writes nothing. Unit files never contain tokens; they set `PATH` (engram's
directory first) and, when set, `ENGRAM_BRIDGE_CONFIG` and `ENGRAM_BRIDGE_ENGRAM_BIN`. On Linux the units live in
`${XDG_CONFIG_HOME:-~/.config}/systemd/user/`. A path or environment value containing a control character (line break, tab, …) is refused (exit `2`, nothing written), checked on the raw value before any path normalization. Unsupported platforms exit `2`.

`doctor`:
```json
{"contract": 1, "ok": false, "checks": [
  {"id": "engram.version", "target": null, "status": "ok", "message": "engram 3.7.2 (supported >=3.7,<4)"},
  {"id": "target.token", "target": "personal", "status": "fail", "message": "token source keychain:engram-bridge/personal not found"}]}
```
`status` is one of `ok`, `warn`, `fail`. Check ids are stable: `engram.binary`, `engram.version`, `env.overrides`, `config.valid`,
`source.store`, `target.store`, `target.server`, `target.server_health`, `target.token`, `target.enrollment`,
`schedule.installed`.

- `env.overrides` (no target; reported even with an invalid config): `warn` when any of `ENGRAM_CLOUD_SERVER`, `ENGRAM_CLOUD_TOKEN`, `ENGRAM_DATA_DIR` or `ENGRAM_URL` is set in the environment, listing the names only (never values): "engram-bridge ignores them, but `engram` commands you run by hand use them for every store"; `ok` otherwise. Always `ok` or `warn`, so it never changes the exit code. A failing `engram.binary` also says, when `engram` exists in `~/.local/bin` but that directory is not on `PATH`, to run `export PATH="$HOME/.local/bin:$PATH"`.
- `target.server_health`: `GET {server}/health` over HTTPS (TLS verified with the system trust store and
  `SSL_CERT_FILE`; 10 s timeout; redirects not followed) is `ok` only for HTTP 200 with JSON `service` equal to
  `engram-cloud`.
- `target.token`: `fail` when the secret cannot be resolved or is empty; `warn` when no token is configured; otherwise
  an authenticated `GET {server}/sync/pull?project=P` (P is the target's first project, else a sentinel name) must not
  answer 401/403 (`fail`, "token rejected by server"); 2xx and 404 are `ok`, a network error or any other status is
  `fail`. It is `warn` when the probe succeeds but the token backend is `env` and the schedule is installed: scheduled
  runs do not inherit your shell environment; use keychain/secret-tool.
- Engram's own `Versions:` line of `engram cloud status` describes the *local* daemon, not the cloud server, so it is
  not used.

Output from `engram` that is not valid UTF-8: in the version check and in every status check (source enrollment and
the target `Server:` check, including the recheck before sync and remirror) it is a safety refusal (exit `3`), like any
other failed check, and nothing further is written. In the output of a write command itself (export, import, sync,
remirror, enroll) it is a failure of that step: `run` and `add` exit `1` and write nothing further; `project` exits `2`. `run` records the
refused or failed result in `state.json` as for any other failure.

Errors and diagnostics never contain token values (redaction happens before any truncation).

## Engram compatibility

Supported Engram CLI and server: `>=3.7,<4`. The engine parses these human-readable lines and fails closed if they are
missing or ambiguous: `Server: <url>` and `Project enrollment: enrolled|not enrolled (<project>)` from
`engram cloud status`, and `N imported, M updated, K skipped` from `engram import`.
