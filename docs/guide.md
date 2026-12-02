# engram-bridge guide

Deeper reference for [engram-bridge](../README.md). The normative interface (config, commands, JSON shapes, exit codes, check ids) is [`CONTRACT.md`](CONTRACT.md); if this guide and the contract differ, the contract wins.

## Concepts

| Term | Meaning |
|---|---|
| Source store | The Engram data directory your agents write to. Only read: `export`, enrollment status, project resolution. |
| Target | A second Engram data directory with its own cloud server and token. |
| Project | An Engram project name. Belongs to at most one target. |
| Run | Per project: export from source, import into target, `sync --cloud`, remirror when owed. |
| Pending remirror | Set when an import updated existing records; retried every run until it succeeds. |
| State | `state.json` next to the config: last result per project and pending remirrors. Mode 0600. |

## Configuration reference

Path: `--config PATH`, else `$ENGRAM_BRIDGE_CONFIG`, else `${XDG_CONFIG_HOME:-~/.config}/engram-bridge/config.json`. Normative definition: [CONTRACT.md#configuration](CONTRACT.md#configuration).

| Key | Rule |
|---|---|
| `version` | Must be `1`. |
| `source.store` | Absolute path or `~`-prefixed. |
| `targets[].name` | `^[a-z0-9][a-z0-9_-]{0,31}$`, unique. |
| `targets[].store` | Absolute or `~`-prefixed; must not share a canonical path or filesystem identity with the source or another target's store. |
| `targets[].server` | `https://` URL, or `http://127.0.0.1…` / `http://localhost…` for labs **without a token** (Engram refuses to send a bearer token over plain http, so a token with an `http://` server is a config error, exit 2). Must equal the single `Server:` line reported by the target store's `engram cloud status`. |
| `targets[].token` | One of `{"keychain": {"service": "…", "account": "…"}}` (account defaults to `$USER`), `{"secret_tool": {"attributes": {…}}}`, `{"env": "VAR"}`; omit for no token. |
| `targets[].projects` | Names matching `^[A-Za-z0-9][A-Za-z0-9._-]*$`; a project in two targets is a config error. |

Examples: [`examples/config.single-target.json`](../examples/config.single-target.json), [`examples/config.multi-target.json`](../examples/config.multi-target.json). Use `engram-bridge` commands to edit the config; hand edits are validated on every load.

`target add` flags: `--token-keychain SERVICE` (`--token-keychain-account ACCOUNT` sets the account, default `$USER`), `--token-secret-tool K=V [K=V …]` (put it last on the command line), `--token-env VAR`, `--no-configure-store` (see below).

## Setting up a target

1. Store the token (Keychain, `secret-tool` or an environment variable, see the README) and run `engram-bridge target add …`. This also creates the target store and points it at its server: it runs `engram cloud config --server URL` against the store (sanitized environment, no token) and requires the store's `cloud status` to report exactly one `Server:` line equal to URL, otherwise nothing is saved. `--no-configure-store` skips that step (then run `ENGRAM_DATA_DIR=<store> engram cloud config --server URL` yourself; the bridge verifies it before every push anyway).
2. `engram-bridge doctor` and fix anything marked `fail`.
3. `engram-bridge add PROJECT --target NAME`, then `engram-bridge run --dry-run`, then `engram-bridge run`.

## Multi-target example: client A / client B

```bash
engram-bridge init --source ~/.engram

engram-bridge target add client-a --store ~/.engram-client-a \
  --server https://engram.client-a.example.com --token-keychain engram-bridge/client-a
engram-bridge target add client-b --store ~/.engram-client-b \
  --server https://engram.client-b.example.com --token-keychain engram-bridge/client-b

engram-bridge add work-api --target client-a
engram-bridge add billing-service --target client-b
engram-bridge list
engram-bridge run          # all targets; one target's failure does not block the other
```

Each target's token is used only for calls on its own store, and a project already routed to `client-a` is refused for `client-b`.

## Scheduling

`engram-bridge install-schedule [--interval MINUTES]` (5–1440, default 30) installs a launchd agent or a systemd user timer that runs `engram-bridge run`. Preview with `--dry-run`. Unit files hold no tokens; they set `PATH` and, when set at install time, `ENGRAM_BRIDGE_CONFIG` and `ENGRAM_BRIDGE_ENGRAM_BIN`. Keychain and `secret-tool` tokens work unattended; an `env` token is **not** in the unit's environment, so prefer a keychain or `secret-tool` for scheduled runs. `doctor` reports `schedule.installed`, and warns on `target.token` when the schedule is installed and a target uses an `env` token.

## Troubleshooting

Run `engram-bridge doctor` (add `--json` for scripts). Each line is `[status] check-id (target): message`.

| Check / symptom | Meaning | Fix |
|---|---|---|
| `engram.binary` fail | `engram` not found. | Put it on `PATH` or set `ENGRAM_BRIDGE_ENGRAM_BIN`. |
| `engram.version` fail | Installed CLI outside `>=3.7,<4`. | Install a supported Engram. |
| `config.valid` fail | Config missing or invalid (message says why). | `engram-bridge init --source DIR` or fix the file. |
| `target.store` fail | Store directory missing. | Create it with `ENGRAM_DATA_DIR=<dir> engram cloud config --server URL` (`target add` does this unless `--no-configure-store`). |
| `target.server` fail | Store reports a different server (or not exactly one `Server:` line). | Re-run `engram cloud config --server` for that store, or fix `server` in the config. The bridge refuses to push until they match. |
| `target.server_health` fail | `GET {server}/health` failed: unreachable, TLS certificate not trusted, not HTTP 200, or not an Engram Cloud server. | Check the URL and network; for a private CA set `SSL_CERT_FILE` (or install the CA in the system trust store). |
| `target.token` fail: `token source … not found or empty` | Token source empty or not found. | Store the token again in the Keychain / `secret-tool` / set the variable. |
| `target.token` fail: `token rejected by server` | The server answered 401/403 to an authenticated probe: wrong, expired or revoked token. | Issue a new token, store it, run `doctor` again. |
| `target.token` warn: `scheduled runs do not inherit your shell environment` | The schedule is installed but the token comes from an environment variable. | Move the token to the Keychain / `secret-tool` and re-add the target. |
| 401 / unauthorized in a run error (exit 1) | Token wrong, expired or revoked. A runtime authentication failure: nothing is pushed, the run exits `1` (not `3`). `doctor` (`target.token`) catches it beforehand. | Issue a new token, store it, run again. |
| `invalid character '\x1f'` in a sync error | Server is older than the client (it cannot read the newer sync format). | Upgrade the server to the client's version. |
| `target.enrollment` fail: `… is not enrolled in the target store` | Project listed but not enrolled in the target store. | `engram-bridge add PROJECT --target NAME`, or `ENGRAM_DATA_DIR=<target store> engram cloud enroll PROJECT`. |
| `target.enrollment` fail: `… is enrolled in the source store's cloud` | The source store already replicates that project to its own cloud; bridging would duplicate it elsewhere. | Run `ENGRAM_DATA_DIR=<source store> engram cloud unenroll PROJECT` if that is intended, or `engram-bridge remove PROJECT`. |
| `add` / `run` refused (exit 3) | A safety guard fired before that project's next write; the message names it. Earlier steps of the run may already have happened. | Fix the cause named in the message. |
| `schedule.installed` warn | No launchd agent / systemd timer, or unsupported platform. | `engram-bridge install-schedule`. |
| Pending remirror in `status` | An update needs a full re-push that failed. | Fix the error shown; the next run retries. |

## Uninstall

```bash
engram-bridge uninstall-schedule                  # removes the launchd agent / systemd timer
engram-bridge target remove NAME                  # per target; never deletes data
uv tool uninstall engram-bridge                   # or: pipx uninstall engram-bridge
gentle-shell uninstall engram-route               # optional: Gentle Shell package
```

Then delete the token entries (`security delete-generic-password -a "$USER" -s engram-bridge/NAME` on macOS, `secret-tool clear service engram-bridge target NAME` on Linux) and, if you want, the config directory and target stores. engram-bridge never deletes Engram data on its own; data already pushed stays in the target cloud.
