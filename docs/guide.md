# engram-bridge usage guide

How to route selected [Engram](https://github.com/Gentleman-Programming/engram) projects to a second cloud with [engram-bridge](../README.md), from install to a scheduled, monitored setup. The normative interface (config, commands, JSON shapes, exit codes, check ids) is [`CONTRACT.md`](CONTRACT.md); if this guide and the contract differ, the contract wins.

All names, servers and paths below are placeholders (`personal`, `https://memory.example.com`, `~/.engram-personal`): replace them with yours.

## Quick path

0. **Fastest:** [install](#2-install), then run [`engram-bridge setup`](#guided-setup) and answer the prompts. Steps 1-4 below are what it does for you, and stay the scriptable alternative.
1. [Install](#2-install) the tool and [create the config](#3-create-the-config).
2. [Add a target](#4-add-a-target-and-store-its-token): a second store plus its cloud server and token.
3. [Route a project](#5-route-projects) and [run the bridge](#6-run-it).
4. [Schedule it](#7-schedule-it) and [check its health](#8-check-health) now and then.

Prefer menus to commands? `engram-bridge tui` with no config runs `setup` first; once a config exists it covers syncing, adding, removing and moving projects, adding a target, doctor, the log and the main cloud view ([terminal panel](#9-the-terminal-panel)). `install-schedule` and uninstalling stay on the command line (`init` is done by `setup`).

## 1. The notebook model

Engram keeps your memories in a **store** (a data directory) and can replicate **one** store to **one** cloud. Think of a store as a notebook:

```text
 your agents write here
          │
   ┌──────▼───────┐   engram cloud enroll    ┌───────────────┐
   │  MAIN store  │ ───────────────────────▶ │  MAIN cloud   │   managed by Engram
   │  ~/.engram   │   (Engram's own sync)    └───────────────┘
   └──────┬───────┘
          │ engram-bridge run: export the projects you listed
          │ (read only; written only by `engram import` if a target has pull on)
          ▼
   ┌───────────────────┐  engram sync --cloud  ┌──────────────────────┐
   │ TARGET store      │ ────────────────────▶ │ TARGET cloud         │
   │ ~/.engram-personal│   (with that target's │ memory.example.com   │
   └───────────────────┘    token only)        └──────────────────────┘
```

- The **main store** is the notebook your agents already use. Its projects can be enrolled in the main cloud with Engram's own `engram cloud enroll`. That is **not** the bridge's job.
- A **target** is a second notebook with its own cloud server and token. The bridge copies the projects you list into it (`export` from main, `import` into the target store) and pushes it to the target's cloud.
- A project is routed to **one place only**: the main cloud *or* one target. That is a routing rule, not a recall: the bridge refuses a project that the main store already replicates to its own cloud and a project already listed in another target, but copies already pushed stay where they are (`remove` never deletes data or the target store's enrollment).
- Several targets work the same way (for example one per client): each has its own store, server and token.

| Term | Meaning |
|---|---|
| Source (main) store | The Engram data directory your agents write to. Read only for the bridge (`export`, enrollment status, project list, project resolution), except `engram import` for a target with pull-back on. |
| Target | A second Engram data directory with its own cloud server and token. |
| Project | An Engram project name. Belongs to at most one target. |
| Run | Per project: export from the main store, import into the target store, `sync --cloud`, remirror when owed. |
| Pending remirror | Set when an import updated existing records; retried on every run until it succeeds. |
| State | `state.json` next to the config: last result per project and pending remirrors. Mode 0600. |

### The same project on several machines

By default the bridge copies in **one direction only**: main store → target store → target cloud. It never writes the main store, so memories that another machine pushed to the target cloud do not reach the agents of this machine through the bridge, unless you opt in to [pull-back](#pull-back) for the target.

- **The other machine has no main cloud of its own** (a personal laptop, a VM): do not route the project there. Point that machine's Engram at your target cloud (`engram cloud config --server URL`, with its token), enroll the project (`engram cloud enroll PROJECT`) and push it with `engram sync --cloud --project PROJECT`. That command only pushes; to download what other machines pushed run `engram sync --cloud --import --project PROJECT` (a [pull target](#pull-back) does this for you on every `run`). Engram's background autosync (`ENGRAM_CLOUD_AUTOSYNC=1` plus `ENGRAM_CLOUD_SERVER` and `ENGRAM_CLOUD_TOKEN` for its daemon) is the other option.
- **Both machines have a main store that replicates elsewhere** (for example two work laptops): route the project on each machine; each one pushes its own memories, but neither pulls the other's into its main store, unless the target has pull-back on (below).

#### Pull-back

**Pull-back writes your main store.** It is off by default and opt-in per target (`target pull NAME on`, or `target add --pull`). When on, after the normal push `run` downloads the project's cloud chunks into the TARGET store (`sync --cloud --import --project P`; plain `sync --cloud` only pushes, it does not download), exports it from there and imports it into the MAIN store with Engram's own `engram import`: idempotent by sync id, last writer wins by `updated_at`, no merge. **This writes the main store**, so it is off unless you ask for it.

```bash
engram-bridge target pull personal on     # or: target add personal ... --pull
engram-bridge target pull personal off
```

`target pull` only edits the config (no `engram` call, no token); asking for the state the target is already in writes nothing. With pull on, for each routed project `run` does: push as usual (main export → target import → target `sync --cloud`), then download the project's cloud chunks into the target store (`sync --cloud --import --project P`, same token and server check), `export` it from the target store and `engram import` it into the main store. Counts appear in `run` (`pulled N new, M upd, K already present`), `status` and the JSON `pull` object.

Guards: only routed projects, from their owner target only; a project enrolled in the main store's cloud is refused first (exit `3`, checked again right before the import) and never pulled; the main store is written only by `engram import` (sanitized environment, no token) and never created (a store without `engram.db` is refused by the enrollment check exactly as without pull-back: exit `3`, nothing imported); a pull failure marks the project failed and the next run retries; the bridge never deletes anything and rolls nothing back; a pull reported as failed after the import already ran (for example an unparseable import summary) may already have imported memories, which is safe because Engram's import is idempotent. On a new machine the project is *waiting* (not in the main store yet): `run` skips the main export and the target import (there is nothing to export), still runs the target `sync --cloud`, downloads the project from the cloud into the target store (`sync --cloud --import`) and pulls it, so it appears in the main store. If the same memory was edited on two machines, Engram keeps the newest `updated_at` (no merge).

## 2. Install

Requirements: Python 3.11+, the `engram` CLI 3.x from 3.7 on `PATH`, and a reachable Engram cloud server per target.

```bash
uv tool install engram-bridge
# or: pipx install engram-bridge
# latest from main: uv tool install git+https://github.com/manelrv/engram-bridge
engram-bridge version     # engram-bridge 0.2.3 (supported Engram >=3.7,<4)
engram version            # must be inside that range
```

### Guided setup

```bash
engram-bridge setup
```

Plain prompts, each with its default in brackets (Enter accepts it):

1. **Main store**: `$ENGRAM_DATA_DIR` or `~/.engram`. It must already be an Engram store (it holds `engram.db`); otherwise `setup` explains and asks again. If a config already exists, this step is skipped and `setup` says so.
2. **Target**: name (`personal`), server URL (required; `https://`, or `http://` only for a token-less `localhost`), store directory (`~/.engram-NAME`).
3. **Token**: macOS Keychain (service `engram-bridge/NAME`, account `$USER`) or, on Linux, Secret Service (`service=engram-bridge target=NAME`); answer `none` for a token-less localhost server. The token is typed hidden and stored through the same code path as `target add --token-stdin`, with all its guards (empty or control-character tokens, an item another target already uses, one line); it never reaches a command line, the output or the config.
   Once the target is added it asks `Also bring this target's cloud memories into this machine's main store? [y/N]` (default no). Yes turns `pull` on through the same code path as `engram-bridge target pull NAME on` (it writes the main store on `run`; see [pull-back](#pull-back)). Ctrl-C/EOF there aborts like any prompt: the target stays added, `pull` stays off.
4. **Checks**: `doctor` runs and is shown.
5. **Optional**: route the current directory's project (default no) and install the schedule (default yes).
6. **Summary** and the next commands (`engram-bridge tui`, `/engram-route`).

Ctrl-C (or EOF) at any prompt aborts cleanly and states which steps were already completed; nothing else is written. A refused step (for example a token that fails a guard) prints its error and exits with the usual code. `setup` needs a TTY; without one, or with `--json`, it exits `2`. It is for people: scripts use the commands below.

## 3. Create the config

```bash
engram-bridge init --source ~/.engram
# created /home/you/.config/engram-bridge/config.json (source store: ~/.engram)
```

`--source` is optional: it defaults to `$ENGRAM_DATA_DIR`, else `~/.engram`, and the command says which it used. The directory must be an initialized Engram store (it holds `engram.db`; run `engram` once if it does not), otherwise `init` refuses (exit 2) and writes nothing; an explicit empty `--source=` is a usage error too. `init` refuses to overwrite an existing file. The path is `--config PATH`, else `$ENGRAM_BRIDGE_CONFIG`, else `${XDG_CONFIG_HOME:-~/.config}/engram-bridge/config.json`. Edit it with `engram-bridge` commands; hand edits are validated on every load.

## 4. Add a target and store its token

A target needs a **store directory** (the bridge creates it; `--store` defaults to `~/.engram-NAME`; an explicit empty `--store=` is a usage error), the **https server URL** of its Engram cloud, and a **token** from that server. Pick **one** way to keep the token; it never goes on a command line, into the config or into a log.

**a) Let engram-bridge store it** (token piped on stdin, saved in the Keychain on macOS or with `secret-tool` on Linux, then read back to verify):

```bash
read -rs TOKEN                      # type or paste the token; nothing is echoed
printf '%s' "$TOKEN" | engram-bridge target add personal --store ~/.engram-personal \
  --server https://memory.example.com --token-keychain engram-bridge/personal --token-stdin
unset TOKEN
# Linux: replace --token-keychain … with
#   --token-secret-tool service=engram-bridge target=personal
```

`--token-stdin` refuses an interactive terminal (a typed token would be echoed): pipe it, or use the [terminal panel](#9-the-terminal-panel). On macOS only tokens, services and accounts made of letters, digits and `. _ ~ + / = : @ -` (not starting with `-`) are accepted this way; `secret-tool` takes any printable token. If the Keychain / `secret-tool` item already holds a *different* token, `--token-stdin` refuses (exit 3, naming the item, nothing stored or saved) instead of overwriting it, so a second config can never silently replace another's token. Rotation is manual: update the item yourself (`security add-generic-password -U …` / `secret-tool store …`), then run `target add` without `--token-stdin`. The same token is accepted.

**b) Store it yourself, then register the target:**

```bash
# macOS Keychain (-w without a value asks for the token)
security add-generic-password -a "$USER" -s engram-bridge/personal -w
engram-bridge target add personal --store ~/.engram-personal \
  --server https://memory.example.com --token-keychain engram-bridge/personal
# --token-keychain-account ACCOUNT sets the account (default: $USER)

# Linux Secret Service
secret-tool store --label="engram-bridge personal" service engram-bridge target personal
engram-bridge target add personal --store ~/.engram-personal \
  --server https://memory.example.com --token-secret-tool service=engram-bridge target=personal
```

**c) Environment variable** (any OS; **not** available to [scheduled runs](#7-schedule-it), `doctor` warns about it):

```bash
export MY_TARGET_TOKEN='…'
engram-bridge target add personal --store ~/.engram-personal \
  --server https://memory.example.com --token-env MY_TARGET_TOKEN
```

No token flag at all means a server without auth. A token needs an `https://` server (Engram never sends it over plain http); plain `http://` is accepted only for token-less servers on `localhost` or `127.0.0.1` (any other `http://` host is a usage error, exit 2).

`target add` also points the target store at its server (`engram cloud config --server URL`, sanitized environment, no token) and requires the store's `cloud status` to report exactly one `Server:` line equal to that URL, otherwise no target registration is saved (exit 3). With `--token-stdin` the secret is stored *before* this server check and is not rolled back when it fails (see [`CONTRACT.md`](CONTRACT.md)). `--no-configure-store` skips this step; then run `ENGRAM_DATA_DIR=<store> engram cloud config --server URL` yourself (the bridge re-checks it before every write anyway).

Then check the setup:

```bash
engram-bridge doctor
# [ok] engram.binary: found /usr/local/bin/engram
# [ok] target.server_health (personal): https://memory.example.com answers as engram-cloud
# [ok] target.token (personal): token accepted by server (from keychain:engram-bridge/personal)
# …
```

Fix anything marked `fail` ([troubleshooting](#troubleshooting)).

## 5. Route projects

```bash
engram-bridge add my-side-project --target personal   # enroll in the target store + add to its list
engram-bridge list                                     # projects per target
engram-bridge project                                  # which project is this directory? "name -> personal" or "name -> not routed"
engram-bridge project --cwd ~/code/notes               # …for another directory
```

If the project has no memories in the main store yet, `add` still succeeds and says so (`my-side-project has no memories in the main store yet; engram-bridge will copy it once it has some`). Until it has some, `run` shows it as `waiting: no memories yet` (not a failure, exit code unaffected, and the dashboard counts it as `k WAITING`, not failed); the first run after Engram records a memory copies it.

`add` stops with exit 3 if the main store's cloud already has the project enrolled, if another target lists it, or if the target's server check fails. Project names are letters, digits, `.`, `_`, `-` (not starting with a symbol). The bridge never lists projects for you to pick: you route the current directory's project or type a name.

### Projects in no cloud

A project in the main store that is not enrolled in Engram's own cloud, not routed to a target and not declared local on purpose is easy to forget. `engram-bridge status` (text and `--json`), the dashboard and the Gentle Shell session start name them:

```
! 2 projects in no cloud: foo, bar
  route:      engram-bridge add foo --target personal
  keep local: engram-bridge keep-local foo
```

Route a project with `add`, or declare that it stays local with `keep-local` (several names at once; `keep-local --remove NAME` undoes it; `list` shows the kept ones). A kept project is listed in the config as `source.keep_local`, can't also be routed (`add` of a kept project takes it off the list), and `keep-local` never calls `engram`. The warning appears only when the main store could be read; `status` is otherwise unchanged. `source --json` has the same list as `unrouted`.

Several targets (client A / client B):

```bash
engram-bridge target add client-a --store ~/.engram-client-a \
  --server https://cloud.client-a.example.com --token-keychain engram-bridge/client-a --token-stdin < token-a.txt
engram-bridge target add client-b --store ~/.engram-client-b \
  --server https://cloud.client-b.example.com --token-keychain engram-bridge/client-b --token-stdin < token-b.txt
engram-bridge add billing-api --target client-a
engram-bridge add reports     --target client-b
```

(`token-a.txt` holds the token on one line; delete it afterwards.) Each target's token is used only for calls on its own store, and a project routed to `client-a` is refused for `client-b`. Example configs: [`examples/config.single-target.json`](../examples/config.single-target.json), [`examples/config.multi-target.json`](../examples/config.multi-target.json).

## 6. Run it

```bash
engram-bridge run --dry-run     # preview, nothing is written
engram-bridge run               # every target and project
engram-bridge run --target personal
engram-bridge run --project my-side-project
# personal/my-side-project: 3 imported, 0 updated, 41 already present
```

`--target` and `--project` may each be given once. A failure is printed on stderr (`client-a/billing-api: FAILED: …`, or `REFUSED:` for a safety refusal) and exits non-zero; one target's failure does not block the others, and failed projects are retried on the next run. When an import *updates* existing records, the bridge re-pushes the project in full (`remirror`) and retries that until it succeeds (`status` shows `[remirror pending]`).

To stop routing a project (the config entry only; data and the target store's enrollment stay):

```bash
engram-bridge remove my-side-project
```

## 7. Schedule it

```bash
engram-bridge install-schedule --dry-run    # show the files and commands
engram-bridge install-schedule              # every 30 minutes (--interval 5-1440)
engram-bridge uninstall-schedule
```

launchd agent (macOS) or systemd user timer (Linux). Unit files hold no tokens; they set `PATH` and, when set at install time, `ENGRAM_BRIDGE_CONFIG` and `ENGRAM_BRIDGE_ENGRAM_BIN`. Keychain and `secret-tool` tokens work unattended; an environment-variable token does **not**, so prefer Keychain or `secret-tool` for scheduled runs.

## 8. Check health

| Command | Shows |
|---|---|
| `engram-bridge status` | Last result per project: `personal/notes: ok at 2026-12-03T09:30:12+01:00`, `client-a/billing-api: FAILED (context deadline exceeded) at …`, `[remirror pending]`, `never run`; then, when there are any, the warning for [projects in no cloud](#projects-in-no-cloud). |
| `engram-bridge doctor` | Environment checks, one per line as `[ok\|warn\|fail] check-id (target): message`: engram binary and version, `ENGRAM_*` environment overrides (a warning that names them), config, stores, server, `/health`, token, enrollment, schedule. |
| `engram-bridge log [--lines N]` | Redacted tail of the scheduled-run log (macOS: `~/Library/Logs/engram-bridge.log`; Linux: the user journal), 50 lines by default, 1-500. |
| `engram-bridge source` | Read-only list of the **main** store's projects: which are enrolled in Engram's own cloud, which are unknown, and only a count of how many are routed by the bridge and how many are local-only. Managed by Engram (`engram cloud enroll`), not by engram-bridge. |

Every command except `tui` takes `--json` for scripts (see [`CONTRACT.md`](CONTRACT.md)).

## 9. The terminal panel

`engram-bridge tui` is an interactive dashboard (stdlib `curses`, macOS and Linux). It needs a real terminal: without a TTY, or with `--json`, it exits `2`. Every action runs the same commands and guards as the command line.

![The engram-bridge dashboard on a 100x52 terminal: banner with BRIDGE DEGRADED, SYNC: 1 FAILED and 1 PENDING, a stats card, the personal target with three projects marked ok and one with a remirror pending, the client-a target with billing-api failed with a timeout cause, the Actions menu with its letter keys, and a Main cloud preview of five projects.](images/dashboard-full.png)

From top to bottom: the status banner (`BRIDGE ONLINE`, or `BRIDGE DEGRADED` in red when a project's last run failed or the config cannot be read, in which case it says `SYNC: ERROR`), a stats card, the **Targets** with each project's last run (`✓ ok`, `✗ failed` with its cause, `! remirror pending`, `never run`), the **Actions** menu and the read-only **Main cloud** section. The numbers come from the last runs, not from `doctor`. When projects are in no cloud, a yellow `! n in no cloud: … • keep local: engram-bridge keep-local NAME` line closes the section (on small terminals it sits under the one-line summary). The Main cloud section is read from the main store at startup and on `g` (read only: one `engram projects list` plus one `cloud status --project` call per project, as `engram-bridge source` does). Nothing is synced until you ask.

| Key | Action |
|---|---|
| `j` / `k` (or arrows) | move the cursor |
| `Tab` / `Shift-Tab` | switch between Targets and Actions |
| `Enter` | on a project: make it the Actions context; on an action: run it |
| `s` / `S` | sync the selected project (or target) / sync everything |
| `a` / `A` | add the current directory's project / a typed project name to the selected target |
| `r` | remove the selected project from its target (asks; no data is deleted) |
| `m` | move the selected project to another target (remove + add; if the add is refused the config is put back, best effort: the message says if it could not be) |
| `t` | add a target (see below) |
| `c` | Main cloud panel |
| `d` | doctor panel |
| `l` | scheduled-run log |
| `g` | refresh (also re-reads the Main cloud section) |
| `q` / `Esc` | quit, go back, or cancel a prompt |

**Pull targets.** A target with pull-back on shows `⇣ pull` next to its name (`pull` in ASCII), and a project's last-run text appends the pulled counts of its last run, for example `3 new, 1 upd, 9 present, ⇣ 2 new, 1 upd, 5 present` (`pulled 2 new, 1 upd, 5 present` in ASCII). Display only: turn pull on or off with `engram-bridge target pull NAME on|off`.

**Small terminals.** On 80x24 the header is one line, the stats sit on the Targets heading, the lists scroll (`n/m`) and the Main cloud section is one line. The full banner needs at least 39 rows by 77 columns.

![The dashboard on an 80x24 terminal: a one-line header, the personal target with three projects, the Actions menu and the line Main cloud (Engram): 12 enrolled, 8 local-only.](images/dashboard-compact.png)

**Main cloud.** The projects of your main store that are enrolled in Engram's own cloud are listed dimmed and cannot be selected: they are managed by Engram, not by the bridge. The dashboard previews up to five names (fewer when space is short); `c` opens the full list (enrolled `◇`, unknown `?`, and how many are local-only).

![The Main cloud panel: the note "managed by Engram, engram cloud enroll", twelve enrolled projects work-01 to work-12, and "8 local-only (not in any cloud)".](images/main-cloud.png)

**Doctor.** `d` runs the same checks as `engram-bridge doctor`; `✓` ok, `!` warning, `✗` failure.

![The doctor panel: engram binary and version, config and stores are ok; the personal target is healthy; for client-a the server health and token checks fail with "timed out"; the schedule is not installed (warning).](images/doctor.png)

**Add a target.** `t` asks for the name, store directory, server URL, Keychain service and account (macOS) or `secret-tool` attributes (Linux, `K=V K=V`), then the token. The token is masked (only `*` is shown), goes to the engine on stdin and is never in argv, config, logs or the screen. `Esc` on a later prompt (Keychain service, account, attributes, token) cancels at once. `Esc` on one of the first three prompts (name, store, server) still shows the remaining ones of those three before the whole thing is cancelled. Nothing is written until you press `Enter` on the token prompt.

![The add-target prompt at the bottom of the dashboard: "Token (hidden)" with a row of asterisks, and the hint "enter: confirm, esc: cancel".](images/add-target.png)

The look is the Rosé Pine palette of the Engram and Gentle AI TUIs (exact colours when the terminal can redefine them, 256 colours otherwise, plain bold/dim/reverse with fewer; ASCII glyphs with a non-UTF-8 locale).

## 10. Gentle Shell: `/engram-route`

The Gentle Shell (Pi) package gives you the same from the chat prompt. It only runs the `engram-bridge` CLI (no model calls, no tokens).

```bash
gentle-shell install git:github.com/manelrv/engram-bridge
```

| Command | Effect |
|---|---|
| `/engram-route` | Table: the current project and its target, plus the last run per routed project. |
| `/engram-route add personal` | Route the current project to `personal` (Tab completes target names). |
| `/engram-route remove` | Stop routing the current project. |
| `/engram-route sync` | Sync the current project now; `sync --all` syncs everything. |
| `/engram-route tui` | Interactive panel: status (with doctor and the Main cloud block), sync, add, remove, move, log, add a target with a masked token. |

`--project NAME` overrides the current project for the table, `add`, `remove` and `sync` (it is rejected by `/engram-route tui`). If a sync fails (expired token, server down, old Engram), you get a short warning when a session starts instead of a silent failure. More: [`gentle-shell/README.md`](../gentle-shell/README.md).

## Configuration reference

Normative definition: [CONTRACT.md#configuration](CONTRACT.md#configuration).

| Key | Rule |
|---|---|
| `version` | Must be `1`. |
| `source.store` | Absolute path or `~`-prefixed. |
| `targets[].name` | `^[a-z0-9][a-z0-9_-]{0,31}$`, unique. |
| `targets[].store` | Absolute or `~`-prefixed; must not share a canonical path or filesystem identity with the source or another target's store. |
| `targets[].server` | `https://` URL, or `http://127.0.0.1…` / `http://localhost…` for labs **without a token** (a token with an `http://` server is a config error, exit 2). Must equal the single `Server:` line reported by the target store's `engram cloud status`. |
| `targets[].token` | One of `{"keychain": {"service": "…", "account": "…"}}` (account defaults to `$USER`), `{"secret_tool": {"attributes": {…}}}`, `{"env": "VAR"}`; omit for no token. |
| `targets[].projects` | Names matching `^[A-Za-z0-9][A-Za-z0-9._-]*$`; a project in two targets is a config error. |

## Troubleshooting

Start with `engram-bridge doctor` (add `--json` for scripts). Each line is `[status] check-id (target): message`.

| Check / symptom | Meaning | Fix |
|---|---|---|
| `engram.binary` fail | `engram` not found. | Put it on `PATH` or set `ENGRAM_BRIDGE_ENGRAM_BIN`. |
| `engram.version` fail, or `add`/`run` refused with an unsupported version | Installed CLI outside `>=3.7,<4` (prereleases too). **Old Engram.** | Install a supported Engram. |
| `config.valid` fail | Config missing or invalid (the message says why). | `engram-bridge init --source DIR` or fix the file. |
| `target.store` fail | Store directory missing. | `ENGRAM_DATA_DIR=<dir> engram cloud config --server URL` (`target add` does this unless `--no-configure-store`). |
| `target.server` fail | The store reports a different server (or not exactly one `Server:` line). | Re-run `engram cloud config --server` for that store, or fix `server` in the config. The bridge refuses to push until they match (exit 3). |
| `target.server_health` fail: `cannot reach …: timed out` | **Server down or timing out** (network, firewall, origin offline). Nothing is lost: failed projects show `✗ failed` / `FAILED (…context deadline exceeded)` and are retried on every run. | Open `https://SERVER/health` (it must answer `engram-cloud`), check the server and the network, then `engram-bridge run`. |
| `target.server_health` fail: `returned HTTP 403` | The server's edge (for example a **Cloudflare** bot or WAF rule) blocks the request, not your token. The probes identify themselves as `engram-bridge/<version>`, not the generic `Python-urllib`. | Allow that User-Agent and the `/health` and `/sync/` paths in the WAF rule. Check this **before** suspecting the token: a 403 on an authenticated probe is also reported as "token rejected". |
| `target.server_health` fail: TLS or certificate error | Certificate not trusted. | Check the URL; for a private CA set `SSL_CERT_FILE` (or add the CA to the system trust store). |
| `target.token` fail: `token source … not found or empty` | Token source empty or missing. | Store the token again (Keychain, `secret-tool`, or the variable). |
| `target.token` fail: `token rejected by server` | The server answered 401/403 to an authenticated probe: wrong, expired or revoked token. | Issue a new token, overwrite the stored item (macOS: `security add-generic-password -U -a "$USER" -s SERVICE -w`; Linux: `secret-tool store …` with the same attributes), run `doctor` again. |
| `target.token` warn: `scheduled runs do not inherit your shell environment` | The schedule is installed but the token comes from an environment variable. | Store the token in the Keychain / `secret-tool`, then change `targets[].token` in the config to `{"keychain": {"service": "…"}}` (or `secret_tool`): this keeps the project list. Re-running `target add` for the same name fails (`duplicate target name`, exit 2); `target remove NAME` first drops the target's project list, so run `engram-bridge list` beforehand and `engram-bridge add PROJECT --target NAME` each project again afterwards. |
| 401 / unauthorized in a run error (exit 1) | Runtime authentication failure: that project's sync to the cloud is rejected (exit 1; under `--json` the message is in `results[].error`). Other targets and projects still run and may succeed. `doctor` (`target.token`) catches it beforehand. | New token, as above. |
| `invalid character '\x1f'` in a sync error | The cloud server is older than the client and cannot read the newer sync format. **Old Engram server.** | Upgrade the server to the client's version (3.7+). |
| `target.enrollment` fail: `… is not enrolled in the target store` | Project listed but not enrolled in the target store. | `add` does nothing for a project that is already routed (it exits 0 with `… is already in target NAME`). Run `engram-bridge remove PROJECT`, then `engram-bridge add PROJECT --target NAME` (this runs `engram cloud enroll` on the target store), or enroll directly: `ENGRAM_DATA_DIR=<target store> engram cloud enroll PROJECT`. |
| `target.enrollment` fail: `… is enrolled in the source store's cloud` | The main store already replicates that project to its own cloud; bridging would duplicate it elsewhere. | `ENGRAM_DATA_DIR=<main store> engram cloud unenroll PROJECT` if that is intended, or `engram-bridge remove PROJECT`. |
| `add` / `run` refused (exit 3) | A safety guard fired before that project's next write; the message names it. Earlier steps of the run may already have happened. | Fix the cause named in the message. |
| `--token-stdin needs a piped token, not an interactive terminal` (exit 2) | The token would be echoed. | Pipe it (`printf '%s' "$TOKEN" \| …`) or use `engram-bridge tui`. |
| `token source … is already used by target …` (exit 3) | Another target uses the same Keychain service and account (or `secret-tool` attributes); storing would overwrite its token. | Use a different service name or attributes for this target. |
| `tui needs an interactive terminal` (exit 2); `terminal too small` | No TTY, or the window is too small. | Run it in a real terminal; enlarge the window (39 rows by 77 columns for the full banner). |
| Windows: `No module named '_curses'`, no scheduler, no secret store | Windows is **not supported natively**: the panel needs `curses` and the schedule and token storage need launchd/systemd and the Keychain / Secret Service. | Use WSL (Ubuntu) and follow the Linux path inside it. `secret-tool` needs a keyring there (for example `gnome-keyring` with a D-Bus session); without one, use an environment-variable token, which scheduled runs do not inherit (see [Schedule it](#7-schedule-it)). |
| `schedule.installed` warn | No launchd agent / systemd timer, one installed but not loaded or enabled, or an unsupported platform. | `engram-bridge install-schedule`. |
| `waiting: no memories yet` in `run`, `status` or the panel | The project is routed but has no memories in the main store yet (Engram answers `engram: unknown project: NAME`). Not a failure. | Nothing: it is copied on the first run after a memory is saved for it. If you expected memories, check the project name with `engram-bridge source` and `engram projects list`. |
| Pending remirror in `status` | An update needs a full re-push that failed. | Fix the error shown; the next run retries. |

## Exit codes

| Code | Meaning |
|---|---|
| `0` | Success. |
| `1` | At least one project failed (a runtime error such as a timeout or a rejected token; per-project errors are printed). `doctor` also exits `1` when any check is `fail`. |
| `2` | Usage or configuration error (bad flags, invalid or missing config, `tui` without a TTY, unknown project or target to remove). `doctor` exits `2` when the config itself is invalid. |
| `3` | Safety refusal: a guard stopped that project before its next write (wrong server, project enrolled elsewhere, unsupported Engram, secret already used…). Earlier steps of the run may already have happened. For `run`, `3` wins over `1`. |

Under `--json`, usage, configuration and safety errors are one JSON document on stdout: `{"contract": 1, "ok": false, "error": "…"}`. `run` failures are reported per project in `results[].error`, and `doctor` returns its `checks` also with exits 1 and 2.

## Uninstall

```bash
engram-bridge uninstall-schedule                  # removes the launchd agent / systemd timer
engram-bridge target remove NAME                  # per target; never deletes data
uv tool uninstall engram-bridge                   # or: pipx uninstall engram-bridge
gentle-shell remove git:github.com/manelrv/engram-bridge   # optional: the Gentle Shell package (same source you installed)
```

Then delete the token entries (`security delete-generic-password -a "$USER" -s engram-bridge/NAME` on macOS, `secret-tool clear service engram-bridge target NAME` on Linux) and, if you want, the config directory and target stores. engram-bridge never deletes Engram data on its own; data already pushed stays in the target cloud.
