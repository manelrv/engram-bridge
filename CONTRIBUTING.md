# Contributing

Thanks for helping. This is an unofficial companion to Engram; keep changes small and tested.

## Dev setup

Requirements: Python 3.11+ (standard library only, no dependencies), Node >= 22 (Gentle Shell package tests only), the `engram` 3.7.x CLI for manual checks.

```bash
git clone https://github.com/manelrv/engram-bridge && cd engram-bridge
PYTHONPATH=src python3 -m engram_bridge.cli --help    # run from source
```

## Tests

```bash
PYTHONPATH=src python3 -m unittest discover -s tests -t .   # engine unit tests (use a fake engram, no network)
npm test                                                     # Gentle Shell package (node --test, fake engine and Pi API)
```

Every safety invariant listed in [`SECURITY.md`](SECURITY.md) must keep a test. Fix a bug by adding the failing test first.

## End-to-end lab

`tests/e2e/run.sh` runs the real `engram` 3.7.2 against two real Engram Cloud servers (3.7.2, each with Postgres, behind a throwaway self-signed TLS front) in Docker. Everything (stores, `HOME`, tokens, certificate) lives in a throwaway directory removed on exit; it never touches `~/.engram`, port 7437, the keychain or a real server.

```bash
tests/e2e/run.sh                        # Linux: native; macOS: inside a Linux container (default)
E2E_RUNNER=container tests/e2e/run.sh   # force the container runner on Linux
```

- Requirements: Docker with Compose v2, `curl`, `openssl`, Python 3. Native mode (Linux, what CI runs) also needs `engram` 3.7.x on `PATH` or in `ENGRAM_BIN_E2E`. Container mode downloads the `linux_<arch>` release binary and verifies it against the release `checksums.txt`; it needs network access for it and for the Docker images.
- Why a container on macOS: Engram only sends a bearer token over https, and Go trusts the lab CA through `SSL_CERT_FILE` only on Linux. The runner is a `python:3.12-slim` container on the compose network (repo mounted read-only, servers reached by service name), so `engram` and the Python doctor probe both trust the lab CA.
- Asserts: `add` of an allowed project and refusal of one enrolled in the source cloud; `run` imports and a later edit is remirrored; the target cloud holds the routed project and neither cloud receives the other's data; the target store content equals the source's; `doctor` is ok apart from `schedule.installed=warn`, including `target.server_health` and the authenticated `target.token` probe; `doctor` with an empty or wrong token fails with the documented messages and never prints the token; `run` with an empty (exit 3) or wrong (exit 1) token pushes nothing.
- `E2E_LAB_ROOT` sets where the lab directory is created (in container mode it must be shared with the Docker VM; default `$HOME/.cache`); `E2E_COMPANY_PORT` / `E2E_PERSONAL_PORT` change the host ports (18181 / 18182).

## Contract change policy

[`docs/CONTRACT.md`](docs/CONTRACT.md) is the normative interface for the CLI, config and JSON output; the Gentle Shell package depends on it.

- Additive, backwards-compatible changes (new optional field, new command) update the document and tests.
- Breaking changes (removed or renamed field, command, check id or exit code; changed meaning) require bumping the contract version (`CONTRACT` in `src/engram_bridge/__init__.py`, `"contract"` in every JSON document, `"version"` in the config) and a CHANGELOG entry.
- Change code, contract, tests and the consumer package together.

## Commits

[Conventional Commits](https://www.conventionalcommits.org/): `feat(engine): …`, `fix(gentle-shell): …`, `docs: …`, `test: …`, `chore: …`. Mention breaking changes with `!` or a `BREAKING CHANGE:` footer. Add user-visible changes to [`CHANGELOG.md`](CHANGELOG.md).

## Privacy

Never commit real hostnames, tokens, company or project names, or Engram data. Use neutral examples (`engram.example.com`, `my-side-project`, `work-api`).

## Reporting security issues

See [`SECURITY.md`](SECURITY.md). Do not open public issues for vulnerabilities.
