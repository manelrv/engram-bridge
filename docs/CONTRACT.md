# engram-bridge contract (v1)

This document is the stable interface between the engine CLI, its configuration, and integrations such as the
Gentle Shell package. Anything not listed here is internal and may change.

## Concepts

- **Source store**: the Engram data directory your agents write to (the store served by your local Engram daemon).
  The bridge only *reads* it: `engram export --project` and `engram cloud status --project` (to refuse projects that
  the source store already replicates to its own cloud).
- **Target**: a second Engram data directory with its own cloud server and token. Listed projects are copied from the
  source store into the target store and pushed to the target's cloud.
- A project belongs to **at most one target**.

## Configuration

Path: `$ENGRAM_BRIDGE_CONFIG` or `${XDG_CONFIG_HOME:-~/.config}/engram-bridge/config.json`.
State (last results, pending remirrors): `state.json` next to the config file. Mode 0600, directory 0700.

```json
{
  "version": 1,
  "source": { "store": "~/.engram" },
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

- `name`: `^[a-z0-9][a-z0-9_-]{0,31}$`.
- `store`: absolute path or `~`-prefixed; must not resolve (realpath) to the source store or to another target's store.
- `server`: `https://` URL (or `http://127.0.0.1…`/`http://localhost…` for labs). The target store's
  `engram cloud status` must report exactly one `Server:` line equal to this value before any push or enroll.
- `token` (one of):
  - `{"keychain": {"service": "...", "account": "..."}}` — macOS Keychain generic password (`account` defaults to `$USER`).
  - `{"secret_tool": {"attributes": {"service": "engram-bridge", "target": "personal"}}}` — Linux Secret Service.
  - `{"env": "VAR_NAME"}` — read from the environment.
  - omitted / `null` — no token (server without auth).
- `projects`: Engram project names, `^[A-Za-z0-9][A-Za-z0-9._-]*$`.

## Commands

All commands accept `--json` (machine output on stdout, human output suppressed) and `--config PATH`.

| Command | Effect |
|---|---|
| `engram-bridge init --source DIR` | Create the config file (refuses to overwrite). |
| `engram-bridge target add NAME --store DIR --server URL [--token-keychain SERVICE \| --token-secret-tool K=V... \| --token-env VAR]` | Add a target. |
| `engram-bridge target remove NAME` | Remove a target from the config (never deletes data). |
| `engram-bridge list` | Projects per target. |
| `engram-bridge add PROJECT --target NAME` | Enroll PROJECT in the target store and add it to the target's list. Refused if the source store's cloud has it enrolled, if it already belongs to another target, or if the target's server check fails. |
| `engram-bridge remove PROJECT` | Remove PROJECT from its target's list (never deletes data). |
| `engram-bridge run [--target NAME] [--project P] [--dry-run]` | Bridge the listed projects. |
| `engram-bridge status` | Last result per project. |
| `engram-bridge doctor` | Environment checks (engram binary/version, stores, servers, tokens, schedule). |
| `engram-bridge install-schedule [--interval MINUTES]` / `uninstall-schedule` | launchd agent (macOS) or systemd user timer (Linux). |
| `engram-bridge project [--cwd DIR]` | The Engram project name for DIR (default: current directory), as Engram itself resolves it, plus the target it routes to. |
| `engram-bridge version` | Tool version and supported Engram range. |

### Exit codes

`0` success · `1` at least one project failed · `2` usage or configuration error · `3` safety refusal (nothing pushed).

- `run`: if any target or project was refused for safety, the exit code is `3` even when other projects failed with `1`;
  refused items appear as failed results with their reason.
- `remove` of a project that is not listed, `target remove` of an unknown target, and `run --project` with a project
  that is not listed exit `2`.
- `doctor` exits `1` when any check is `fail`, `2` when the configuration itself is invalid, otherwise `0`.
- Under `--json`, every error still prints one JSON document on stdout: `{"contract": 1, "ok": false, "error": "…"}`.

### JSON shapes

Every JSON document has `"contract": 1`.

`list`:
```json
{"contract": 1, "targets": [{"name": "personal", "server": "https://…", "projects": ["a", "b"]}]}
```

`status`:
```json
{"contract": 1, "targets": [{"name": "personal", "projects": [
  {"name": "a", "last_run": {"time": "2026-12-02T10:29:10+01:00", "ok": true, "imported": 0, "updated": 1,
   "skipped": 11, "pending_remirror": false, "error": null}}]}]}
```
`last_run` is `null` when the project never ran.

`run`:
```json
{"contract": 1, "ok": false, "results": [
  {"target": "personal", "project": "a", "ok": false, "imported": 0, "updated": 0, "skipped": 0,
   "remirrored": false, "pending_remirror": true, "error": "engram sync exited 1: …"}]}
```

`project`:
```json
{"contract": 1, "project": "my-side-project", "source": "git_root", "directory": "/path/to/repo", "target": "personal"}
```
`project` is resolved with `engram projects alias resolve --cwd DIR` against the source store (honouring Engram's own
aliases); `source` is Engram's candidate source (`git_root`, `unknown`, …); `target` is `null` when the project is not
routed. When Engram cannot resolve a project (`source` = `unknown`), or `engram` fails or prints no valid JSON, the
command exits `2`.

`doctor` always ends with `schedule.installed`: `ok` when the launchd agent / systemd timer exists and is
loaded/enabled, `warn` otherwise (including unsupported platforms).

`install-schedule` / `uninstall-schedule`:
```json
{"contract": 1, "ok": true, "platform": "darwin", "files": ["~/Library/LaunchAgents/io.github.manelrv.engram-bridge.plist"],
 "commands": ["launchctl bootout gui/501/io.github.manelrv.engram-bridge", "launchctl bootstrap gui/501 …"]}
```
`--dry-run` adds `"dry_run": true` and writes nothing. Unit files never contain tokens; they set `PATH` (engram's
directory first) and, when set, `ENGRAM_BRIDGE_CONFIG` and `ENGRAM_BRIDGE_ENGRAM_BIN`. On Linux the units live in
`${XDG_CONFIG_HOME:-~/.config}/systemd/user/`. Unsupported platforms exit `2`.

`doctor`:
```json
{"contract": 1, "ok": false, "checks": [
  {"id": "engram.version", "target": null, "status": "ok", "message": "engram 3.7.2 (supported >=3.7,<4)"},
  {"id": "target.token", "target": "personal", "status": "fail", "message": "token source keychain:engram-bridge/personal not found"}]}
```
`status` is one of `ok`, `warn`, `fail`. Check ids are stable: `engram.binary`, `engram.version`, `config.valid`,
`source.store`, `target.store`, `target.server`, `target.server_version`, `target.token`, `target.enrollment`,
`schedule.installed`.

Errors and diagnostics never contain token values (redaction happens before any truncation).

## Engram compatibility

Supported Engram CLI and server: `>=3.7,<4`. The engine parses these human-readable lines and fails closed if they are
missing or ambiguous: `Server: <url>` and `Project enrollment: enrolled|not enrolled (<project>)` from
`engram cloud status`, `Versions: server X; installed CLI Y`, and `N imported, M updated, K skipped` from `engram import`.
