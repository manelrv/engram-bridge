# Changelog

Format: [Keep a Changelog](https://keepachangelog.com/en/1.1.0/). Versioning: [SemVer](https://semver.org/). The JSON/CLI contract has its own version (`contract`), see [`docs/CONTRACT.md`](docs/CONTRACT.md).

## 0.1.0 (unreleased)

### Added

- Engine CLI `engram-bridge`: `init`, `target add|remove`, `list`, `add`, `remove`, `run` (`--dry-run`), `status`, `doctor`, `install-schedule`, `uninstall-schedule`, `project`, `version`; `--json` and `--config` on every command (contract v1).
- Generic JSON configuration: one source store and N targets, each with its own store, server, token source and project list.
- Token backends: macOS Keychain, Linux `secret-tool`, environment variable.
- Safety guards: sanitized environment per `engram` call, per-target token isolation, `realpath` store-alias refusal, exact single `Server:` check, fail-closed source-cloud enrollment check, redaction before truncation, project-name validation, retried pending remirror.
- Fail-closed parsing of Engram's text output; supported Engram range `>=3.7,<4`.
- `doctor` checks with stable ids (`engram.binary`, `engram.version`, `config.valid`, `source.store`, `target.store`, `target.server`, `target.server_version`, `target.token`, `target.enrollment`, `schedule.installed`).
- Scheduled runs: launchd agent (macOS) and systemd user timer (Linux).
- Gentle Shell (Pi) package `/engram-route`: list, add, remove, sync, session-start failure notice.
- Documentation: README, guide, SECURITY, CONTRIBUTING, example configs, draft upstream comment.
