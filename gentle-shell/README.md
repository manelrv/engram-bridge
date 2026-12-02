# engram-route — Gentle Shell package for engram-bridge

Manage [engram-bridge](../README.md) routing from inside Gentle Shell (Pi) with `/engram-route`.
Unofficial. No model calls, no tokens: the extension only runs the `engram-bridge` CLI and shows its output.

## Requirements

- Gentle Shell / Pi with extension support.
- The engine installed and configured: `uv tool install engram-bridge` (or `pipx install engram-bridge`), then `engram-bridge init` and `engram-bridge target add …`.
- Binary lookup: `$ENGRAM_BRIDGE_BIN`, otherwise `engram-bridge` on `PATH`. It is spawned with an argv array, never through a shell.

If the engine is missing, `/engram-route …` answers "engram-bridge not installed". At session start the package stays silent.

## Install

```bash
gentle-shell install git:github.com/manelrv/engram-bridge   # see "Package layout" below
gentle-shell install /path/to/engram-bridge/gentle-shell    # works today: local path
pi -e /path/to/engram-bridge/gentle-shell                   # try for one run
```

### Package layout (verified against Pi's `docs/packages.md`)

The package lives in `gentle-shell/` (`package.json` with `pi.extensions`, extension in `extensions/engram-route/`).
Pi's docs describe git sources as "cloned and reconciled to the selected ref" with the package rooted at the repository root;
they document **no way to install a package from a subdirectory of a git repo**. So `git:github.com/manelrv/engram-bridge`
only works if the repository root is itself a Pi package. Options (publishing decision, not made here):

1. Add a root `package.json` to the repo with `"keywords": ["pi-package"]` and
   `"pi": {"extensions": ["./gentle-shell/extensions/engram-route/index.js"]}` (+ the `@earendil-works/pi-coding-agent: "*"` peer dependency).
   The git install command above then works unchanged. Recommended.
2. Publish `gentle-shell/` as its own repo or npm package (`npm:engram-route`).

Until then, install from the local path.

## Usage

| Command | Effect |
|---|---|
| `/engram-route` | Table: current project and the target it routes to (or "source only"), plus the last run per routed project. |
| `/engram-route add <target>` | `engram-bridge add <project> --target <target>`. Tab completes target names from `engram-bridge list --json`. |
| `/engram-route remove` | `engram-bridge remove <project>` (data is never deleted). |
| `/engram-route sync` | `engram-bridge run --project <project>`; `sync --all` runs every routed project. |

Every subcommand accepts `--project NAME` to override the project.

**Current project rule:** the basename of Pi's working directory (e.g. `~/work/my-app` → `my-app`), unless `--project NAME` is
given. Names must match `^[A-Za-z0-9][A-Za-z0-9._-]*$` (as in the engine contract); otherwise nothing is spawned and you are
asked to pass `--project`. Targets must match `^[a-z0-9][a-z0-9_-]{0,31}$`. If your Engram project name differs from the
directory name, use `--project`.

### Failure notice at session start

On `session_start` the package runs `engram-bridge status --json` and `doctor --json` in the background (8 s timeout, never
blocks Pi). If any project has `last_run.ok === false` or `pending_remirror`, or a doctor check has status `fail`, it shows one
short warning (at most 5 lines). All fine, engine missing, timeout or unparseable output → silence.

### Exit codes

`0` ok · `1` some project failed (per-project errors are shown) · `2` usage/config error · `3` safety refusal (nothing pushed).
Only the engine's JSON `error` fields are shown; stderr is never printed.

## Development

```bash
cd gentle-shell && npm test   # node --test, Node ≥ 22, no dependencies
```

Tests use a fake `engram-bridge` executable and a fake Pi API; they do not need Pi or the real engine.
