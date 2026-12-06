# Changelog

Format: [Keep a Changelog](https://keepachangelog.com/en/1.1.0/). Versioning: [SemVer](https://semver.org/). The JSON/CLI contract has its own version (`contract`), see [`docs/CONTRACT.md`](docs/CONTRACT.md).

## 0.2.3 (2026-12-06)

### Added

- Releases are published to PyPI with Trusted Publishing (`.github/workflows/publish.yml`, no token): `uv tool install engram-bridge` (or `pipx install engram-bridge`) is now the primary install; the git URL stays as the "latest from main" alternative. PyPI metadata: project URLs, classifiers, sdist excludes, absolute README links and images.

### Changed

- The Gentle Shell not-installed hint and the README, guide and Gentle Shell README install texts show `uv tool install engram-bridge` first.

## 0.2.2 (2026-12-06)

### Changed

- `run --dry-run` lines for pull targets now show the cloud download step: they end with ` -> sync --cloud --import (target) -> export (target) -> import (main)` instead of ` -> export (target) -> import (main)`. Non-pull lines are unchanged and dry-run still makes no Engram calls.

## 0.2.1 (2026-12-06)

### Fixed

- Gentle Shell: when `ENGRAM_BRIDGE_BIN` is set but does not point to an executable file (for example a variable left over from an old shell), `/engram-route` says `ENGRAM_BRIDGE_BIN does not point to an executable file: <path>. Unset it to use engram-bridge from PATH, or fix the path.` instead of the generic not-installed text. Unset or empty: unchanged.

### Changed

- Human text calls Engram's "skipped stale" count `already present` (memories the destination already had in the same or a newer version): `run` prints `P/T: <i> imported, <u> updated, <s> already present` and `, pulled <i> new, <u> upd, <s> already present` (the pulled third count is now shown, also on the waiting line), `status` prints `[pulled <i> new, <u> upd, <s> already present]`, and the dashboard shows `<i> new, <u> upd, <s> present` and `⇣ <i> new, <u> upd, <s> present` (ASCII `pulled …`). JSON keys (`skipped`) and contract 1 are unchanged.

## 0.2.0 (2026-12-06)

### Added

- Pull-back (opt-in, **writes the main store**): a target with `"pull": true` (`engram-bridge target pull NAME on|off`, `target add --pull`, or the new `engram-bridge setup` question `Also bring this target's cloud memories into this machine's main store? [y/N]`, default no) makes `run`, after the push, download the cloud into the target store (`engram sync --cloud --import --project P`; plain `sync --cloud` only pushes), export each routed project from the target store and `engram import` it into the main store (idempotent, last writer wins). A project that exists only in the cloud (a new machine, `waiting`) is pulled too, so the waiting state resolves itself. Guards: routed projects only, from their owner target; a project enrolled in the main store's own cloud is refused first and again right before the import (exit 3); the main store is written only by `engram import`, with a sanitized environment and no token, and is never created; a failure is reported as `pull: …` and retried next run (a pull reported as failed after the import ran may already have imported memories; nothing is deleted or rolled back). Output is additive, contract 1: `pull` on `list` targets, an optional `pull` counts object on `run` results and `status` `last_run`, and `[pull]` / `pulled N new, M upd` / ` -> export (target) -> import (main)` in text. The dashboard marks pull targets (`⇣ pull`, ASCII `pull`) and shows the pulled counts; the Gentle Shell package shows `[pull]` and the counts in its status, panel and sync lines. A result is `waiting` only when it succeeded, so a failed sync or pull is always shown as a failure. Targets without pull behave as before. Covered by the e2e lab, including the real new-machine case.
- Warning for projects in no cloud: main-store projects that are not enrolled in Engram's own cloud, not routed to a target and not declared local on purpose. New optional `source.keep_local` config key and `engram-bridge keep-local PROJECT... [--remove]` (no `engram` call; `add` of a kept project takes it off the list; `list` shows `keep_local`). `source` gains `unrouted`; `status` reads it and, when it is not empty, prints `! N project(s) in no cloud: …` with the `add` and `keep-local` commands (JSON: optional `unrouted`, absent when the main store could not be read; `status` never fails because of it). The dashboard shows one yellow warning line in its Main cloud section, and the Gentle Shell package adds a session-start notice for the same projects (older engines without `unrouted` show none). All additive, contract 1.
- JSON error envelope: a missing config file adds a stable `"code": "config_not_found"` (additive, contract 1; text output unchanged). The Gentle Shell `/engram-route setup` detects a missing config by that code and keeps the old `config not found` text prefix as a fallback for older engines.
- Docs: Windows is not supported natively; use WSL (Ubuntu). README compatibility table and guide troubleshooting.

### Changed

- CI actions moved to their node24 releases (`actions/checkout` v7.0.1, `actions/setup-python` v7.1.0, `actions/setup-node` v7.2.0), still SHA-pinned.
- `doctor` reuses the engine's `engram` not-found message for `engram.binary` (same text).

## 0.1.0 (2026-12-03)

### Added

- Engine CLI `engram-bridge`: `init`, `target add|remove`, `list`, `add`, `remove`, `run` (`--dry-run`), `status`, `doctor`, `install-schedule`, `uninstall-schedule`, `project`, `version`; `--json` and `--config` on every command (contract v1).
- Generic JSON configuration: one source store and N targets, each with its own store, server, token source and project list.
- Token backends: macOS Keychain, Linux `secret-tool`, environment variable.
- Safety guards: sanitized environment per `engram` call, per-target token isolation, `realpath` store-alias refusal, exact single `Server:` check, fail-closed source-cloud enrollment check, redaction before truncation, project-name validation, retried pending remirror.
- Fail-closed parsing of Engram's text output; supported Engram range `>=3.7,<4`.
- `doctor` checks with stable ids (`engram.binary`, `engram.version`, `config.valid`, `source.store`, `target.store`, `target.server`, `target.server_health`, `target.token`, `target.enrollment`, `schedule.installed`).
- `doctor` `target.server_health` (HTTPS `GET /health`, TLS verified, must answer as `engram-cloud`) and an authenticated `target.token` probe (`GET /sync/pull?project=P`: 401/403 → "token rejected by server"); `warn` when the schedule is installed and the token comes from an environment variable.
- `target add` runs `engram cloud config --server URL` against the target store and requires the exact `Server:` line (`--no-configure-store` skips it); `--token-keychain-account ACCOUNT`.
- Configuration rejects an `http://` server for a target with a token (Engram refuses bearer tokens over plain http); `http://localhost` stays allowed for token-less labs.
- `target add --token-stdin`: reads the token from stdin and stores it in the Keychain (`security -i`, `add-generic-password -U`) or `secret-tool`, verifies it by reading it back, never exposes it in argv, output, config or state; refuses tokens that `security -i` cannot take unquoted; reads exactly one stdin line (no wait for EOF) and refuses a Keychain service+account or `secret-tool` attribute set that another target already uses. The TUI validates each `secret-tool` attribute as `K=V` data before calling the engine.
- `engram-bridge log [--lines N]`: redacted tail of the scheduled-run log as JSON or text (launchd log file on macOS, user journal on Linux); shown by the Gentle Shell panel as "View log".
- `engram-bridge setup`: guided first run (main store, target, hidden token stored through the `--token-stdin` path, `doctor`, optional current project and schedule, summary); human-only (exit `2` without a TTY or with `--json`); `engram-bridge tui` with no config runs it first.
- `init` without `--source` uses `$ENGRAM_DATA_DIR` or `~/.engram` and says which (JSON gains `source`); `target add` without `--store` uses `~/.engram-NAME`.
- Guided-setup hardening: an explicit empty `--source=` / `--store=` is a usage error (exit `2`; defaults apply only when the option is omitted) and `init --source DIR` prints `created PATH` as before; `init` refuses a source directory without `engram.db` (exit `2`, nothing written); `target add --token-stdin` refuses (exit `3`) to overwrite an existing Keychain / `secret-tool` item holding a different token (rotation is manual); the `engram.binary` PATH hint needs an executable file; Ctrl-C while a `setup` step runs prints the same done-so-far report; `tui` opens the dashboard when only an optional setup step failed. `--token-stdin` fails closed when the existing item cannot be read (only an explicit not-found counts as absent); a Ctrl-C during a writing `setup` step reports it as possibly partial.
- `doctor` check `env.overrides` (warn, names only) for `ENGRAM_CLOUD_SERVER`, `ENGRAM_CLOUD_TOKEN`, `ENGRAM_DATA_DIR` and `ENGRAM_URL` in the environment, and an `export PATH=...` hint on `engram.binary` when `engram` is in `~/.local/bin` but that directory is not on `PATH`.
- `engram-bridge source [--json]`: read-only view of the main store's projects and cloud enrollment (`projects list` + `cloud status --project`, source store only, no token); fail-closed project-list parser.
- `engram-bridge tui`: interactive curses panel (stdlib only) with targets, projects, last runs, doctor and the scheduled-run log; sync one/all, add the current or a typed project, remove, move, add a target (masked token via `--token-stdin`). Human-only: a usage error without a TTY or with `--json`. A dimmed, read-only `Main cloud` section (managed by Engram) below the Actions menu previews up to 5 of the main store's enrolled projects (`?` for unknown ones), `…and n more • c: view all` and the local-only count, loaded at startup and on `g`; key `c` (also the Actions item "Main cloud") opens a scrollable panel with all of them. The Actions menu scrolls with the cursor (`n/m`) when it has fewer rows than items.
- `engram-bridge tui` Gentleman look: Rosé Pine palette (exact when the terminal can redefine colours, nearest xterm-256, 8 colours, or bold/dim/reverse only), the terminal's own background, `▸` cursor, header with rule, mauve target sections, `✓ ok` / `✗ failed` / `never run` rows with the cause and a right-aligned time, bordered prompts, doctor and log panels, `key: action • …` help bar, `j`/`k` movement (ASCII glyphs when the locale is not UTF-8).
- TUI polish: the header shows the config path actually in use (`--config` > `ENGRAM_BRIDGE_CONFIG` > default), FAILED rows (and the Gentle Shell panel Status) show the last line of the recorded error, and the key footer wraps instead of being cut on narrow terminals.
- `engram-bridge tui` Engram-style dashboard: painted Rosé Pine background on 256-colour terminals (nothing painted with fewer colours), a framed `BRIDGE` banner with a `⇄ BRIDGE ONLINE` / `DEGRADED` status row and `SYNC: OK n/m` / `n FAILED` / `n PENDING` (from last-run data only), a stats card, the Targets list and an Actions menu (`Tab` switches focus, `Enter` on an action runs its letter key, `Enter` on a project makes it the menu's context), a shorter `key: action` help bar, and a one-line header with inline stats on terminals under 36x60 so 80x24 still shows the list (it scrolls). Plain `BRIDGE` banner in ASCII mode.
- TUI banner and margin: the `BRIDGE` letters are five rows of solid full blocks only (two columns per pixel, bands pink/lavender/blue/teal/teal, a blank row above and below, like the Engram logo; no half blocks), and the whole dashboard has an Engram-like outer margin (1 row on top, 2 columns on each side, painted with the base colour). The size thresholds (full banner at 38 rows x 73 columns, "terminal too small") and the footer wrapping count the room inside the margin.
- Projects without memories yet (waiting): when the source export fails with exactly `engram: unknown project: <project>`, `run` treats the project as waiting (nothing is imported or synced, `ok: true`, zero counts, optional `waiting: true` in `run` results and `status` `last_run`, exit code unaffected) instead of failing; any other export failure still fails. `add` (CLI, setup step, panels) notes when the main store's project list was read and lacks the project (optional JSON `warning`; no note, and no failure, when the list cannot be read). `status`, `engram-bridge tui` (`waiting: no memories yet`, `SYNC: OK n/m  k WAITING`, a `waiting` stats line) and the Gentle Shell status/panel (`waiting (no memories yet)`, the add warning) show it; replies without waiting are unchanged.
- Scheduled runs: launchd agent (macOS) and systemd user timer (Linux).
- Gentle Shell (Pi) package `/engram-route`: list, add, remove, sync, session-start failure notice.
- Documentation: README, guide, SECURITY, CONTRIBUTING, example configs, draft upstream comment.
- Documentation audit: README, guide and Gentle Shell README checked against the commands' `--help` and the contract (the notebook model, exit codes, `tui` and `--json`, the full-banner size 39x77, `gentle-shell remove`); a task-oriented usage guide (`docs/guide.md`) and five screenshots of the real terminal panel rendered from a synthetic fixture (`docs/images/`).
- Documentation verification fixes: the guide quick start keeps a project to run, enrollment and token-source repairs describe procedures that work, JSON/exit-code and Gentle Shell behaviour details match the code.

### Fixed

- `source` (and so the TUI and Pi "main cloud: unavailable" line) reports why `engram projects list` could not run (binary not found, non-zero exit, timeout) instead of "unsupported Engram output", which is now only for output that ran but does not parse. A missing `engram` binary reads the same in `run`.
- Cloud checks send an `engram-bridge/<version>` User-Agent (the default `Python-urllib` one is blocked by Cloudflare's bot protection, making `doctor` report a healthy server as HTTP 403).
- `target add` never fails on its best-effort token lookup (and skips it with `--no-configure-store`); the import summary must be a whole line (`[Observations: ]N imported, M updated, K skipped[ stale]`); Pi validates nested v1 names and `results` entries. Pi also rejects wrongly typed nested v1 fields (`last_run`, run `ok`/counts/`time`/`error`).
- Security review fixes: `--token-stdin` refuses an interactive terminal (usage error, nothing stored); `log` hides token variables named by an invalid config from `journalctl`; duplicate `--token-secret-tool` keys are a usage error; the TUI footer wraps long labels and shows "terminal too small" instead of crashing; the guide describes exit 3 like the contract.
- TUI resize fixes: the "terminal too small" message replaces the whole screen (no header or error remnants), and resizing the terminal while a prompt is open redraws it at the new bottom row, or cancels it (nothing written) when the terminal is too small.
- Final review: a token with a control character is refused (SecretError, never printed) and `doctor` maps a failed probe request to a failed check instead of a traceback; `launchctl`/`systemctl` run with the scrubbed environment; empty `--token-env=`/`--token-keychain=` are usage errors; `target add` redacts diagnostics with the new target's token; Engram prereleases are refused and the import summary must start its line; Pi confirms a mutation only on `ok === true` and survives malformed `targets`; exit 3 is documented as a safety stop before the next write; every name regex uses a full match; repeated `run --target`/`--project` is a usage error.
- `run` rejects explicitly empty target and project selectors instead of treating them as omitted.
- Store validation refuses filesystem aliases that canonical paths alone cannot detect.
- Every inherited `ENGRAM_*` variable (not only six known ones) is removed before calling `engram`, and secret helpers no longer inherit `ENGRAM_*` variables or other targets' token variables.
- The target server is checked without the token and again immediately before every write, so a store reconfigured during a run stops before the next write.
- Fail-closed parsing: every `Server:` line counts (one without the space is refused), the enrollment line must name the requested project exactly once, and writes are refused with an unsupported Engram version. `doctor` health and token messages are redacted.
- The version output must be exactly one `engram X.Y[.Z][-pre]` line; output that is not valid UTF-8 is never a traceback: a refusal (exit 3) in the version check and every status check, including the recheck before sync and remirror, and a failed step (exit 1; `project` exit 2) in the output of a write command; stderr is kept on its own lines so it can never complete a stdout line the parsers read. `target add --no-configure-store` also checks the Engram version.
- Under `--json` every usage error is the contract envelope on stdout (exit 2); `install-schedule` refuses control characters in paths and environment values instead of writing them into unit files.
- CI: actions pinned to commit SHAs, `persist-credentials: false`.
- Option abbreviations (`--j`, `--tar`) are no longer accepted, so `--json` is always recognized; control characters are detected in raw values before path normalization.
