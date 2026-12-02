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

Every safety invariant listed in [`SECURITY.md`](SECURITY.md) must keep a test. Fix a bug by adding the failing test first. An end-to-end lab (two real Engram cloud servers in Docker) is planned and is not part of the repository yet.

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
