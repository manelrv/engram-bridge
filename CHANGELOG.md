# Changelog

Format: [Keep a Changelog](https://keepachangelog.com/en/1.1.0/). Versioning: [SemVer](https://semver.org/). The JSON/CLI contract has its own version (`contract`), see [`docs/CONTRACT.md`](docs/CONTRACT.md).

## 0.1.0 (unreleased)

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
- `engram-bridge source [--json]`: read-only view of the main store's projects and cloud enrollment (`projects list` + `cloud status --project`, source store only, no token); fail-closed project-list parser.
- `engram-bridge tui`: interactive curses panel (stdlib only) with targets, projects, last runs, doctor and the scheduled-run log; sync one/all, add the current or a typed project, remove, move, add a target (masked token via `--token-stdin`). Human-only: a usage error without a TTY or with `--json`. A dimmed, read-only `Main cloud` section (managed by Engram) lists the main store's enrolled projects, `?` for unknown ones and the local-only count, loaded at startup and on `g`.
- `engram-bridge tui` Gentleman look: Rosé Pine palette (exact when the terminal can redefine colours, nearest xterm-256, 8 colours, or bold/dim/reverse only), the terminal's own background, `▸` cursor, header with rule, mauve target sections, `✓ ok` / `✗ failed` / `never run` rows with the cause and a right-aligned time, bordered prompts, doctor and log panels, `key: action • …` help bar, `j`/`k` movement (ASCII glyphs when the locale is not UTF-8).
- TUI polish: the header shows the config path actually in use (`--config` > `ENGRAM_BRIDGE_CONFIG` > default), FAILED rows (and the Gentle Shell panel Status) show the last line of the recorded error, and the key footer wraps instead of being cut on narrow terminals.
- `engram-bridge tui` Engram-style dashboard: painted Rosé Pine background on 256-colour terminals (nothing painted with fewer colours), a framed `BRIDGE` banner with a `⇄ BRIDGE ONLINE` / `DEGRADED` status row and `SYNC: OK n/m` / `n FAILED` / `n PENDING` (from last-run data only), a stats card, the Targets list and an Actions menu (`Tab` switches focus, `Enter` on an action runs its letter key, `Enter` on a project makes it the menu's context), a shorter `key: action` help bar, and a one-line header with inline stats on terminals under 36x60 so 80x24 still shows the list (it scrolls). Plain `BRIDGE` banner in ASCII mode.
- TUI banner and margin: the `BRIDGE` letters are five rows of solid full blocks only (two columns per pixel, bands pink/lavender/blue/teal/teal, a blank row above and below, like the Engram logo; no half blocks), and the whole dashboard has an Engram-like outer margin (1 row on top, 2 columns on each side, painted with the base colour). The size thresholds (full banner at 38 rows x 73 columns, "terminal too small") and the footer wrapping count the room inside the margin.
- Scheduled runs: launchd agent (macOS) and systemd user timer (Linux).
- Gentle Shell (Pi) package `/engram-route`: list, add, remove, sync, session-start failure notice.
- Documentation: README, guide, SECURITY, CONTRIBUTING, example configs, draft upstream comment.

### Fixed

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
