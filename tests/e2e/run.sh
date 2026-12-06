#!/usr/bin/env bash
# End-to-end lab: real Engram 3.7.2 against TWO real Engram Cloud servers ("company" and "personal") in Docker.
#
#   tests/e2e/run.sh
#
# Environment:
#   E2E_RUNNER          native | container. Engram only sends a bearer token over https and Go verifies the lab's
#                       self-signed certificate through SSL_CERT_FILE, which only works on Linux. "native"
#                       (default on Linux, what CI runs) uses `engram` from ENGRAM_BIN_E2E (or PATH; must be 3.7.x) and
#                       reaches the servers on 127.0.0.1. "container" (default elsewhere, e.g. macOS) runs every
#                       engram/engram-bridge call inside a python:3.12-slim Linux container on the compose network
#                       (repo mounted read-only, servers reached by their service names), using the engram
#                       linux_<arch> 3.7.2 release binary downloaded from GitHub and verified against the release
#                       checksums.txt.
#   E2E_LAB_ROOT       where the throwaway lab directory is created (default /tmp; $HOME/.cache in container mode,
#                      which must be a path Docker shares with its VM).
#   E2E_COMPANY_PORT / E2E_PERSONAL_PORT   host ports on 127.0.0.1 (default 18181 / 18182).
#
# Never touches ~/.engram, a real Engram server, port 7437 or the keychain: HOME/XDG and every store live in a
# throwaway directory, all tokens are generated here, and everything is removed on exit.
set -euo pipefail

HERE=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
REPO=$(cd "$HERE/../.." && pwd)
ENGRAM_VERSION=3.7.2

# Nothing from the caller's environment may reach a real server or store.
unset ENGRAM_URL ENGRAM_CLOUD_SERVER ENGRAM_CLOUD_TOKEN ENGRAM_BIN ENGRAM_DATA_DIR ENGRAM_CLOUD_SYNC \
      ENGRAM_CLOUD_AUTOSYNC ENGRAM_HTTP_TOKEN ENGRAM_TOKEN ENGRAM_BRIDGE_CONFIG ENGRAM_BRIDGE_ENGRAM_BIN \
      ENGRAM_PROJECT ENGRAM_SOCKET
export ENGRAM_NO_UPDATE_CHECK=1
export ENGRAM_PORT=18999 # an unused port: direct calls must never find the default 7437 daemon

command -v docker >/dev/null || { echo "docker is required" >&2; exit 2; }
command -v openssl >/dev/null || { echo "openssl is required" >&2; exit 2; }
command -v curl >/dev/null || { echo "curl is required" >&2; exit 2; }
RUNNER=${E2E_RUNNER:-$([ "$(uname -s)" = Linux ] && echo native || echo container)}
case "$RUNNER" in native | container) ;; *) echo "E2E_RUNNER must be native or container" >&2; exit 2 ;; esac
if [ "$RUNNER" = native ]; then
  ENGRAM_REAL=${ENGRAM_BIN_E2E:-$(command -v engram || true)}
  [ -n "$ENGRAM_REAL" ] && [ -x "$ENGRAM_REAL" ] || { echo "engram not found (set ENGRAM_BIN_E2E)" >&2; exit 2; }
  case "$(ENGRAM_NO_UPDATE_CHECK=1 "$ENGRAM_REAL" version)" in
    "engram 3.7."*) ;;
    *) echo "engram 3.7.x required, got: $("$ENGRAM_REAL" version)" >&2; exit 2 ;;
  esac
fi

# In container mode the lab is bind-mounted into the runner, so it must live where Docker shares files with its VM
# (the home directory); E2E_LAB_ROOT overrides. Otherwise /tmp.
if [ "$RUNNER" = container ]; then LAB_ROOT=${E2E_LAB_ROOT:-$HOME/.cache}; else LAB_ROOT=${E2E_LAB_ROOT:-/tmp}; fi
mkdir -p "$LAB_ROOT"
LAB=$(cd "$(mktemp -d "$LAB_ROOT/engram-bridge-e2e.XXXXXX")" && pwd -P)
chmod 755 "$LAB" # the engram image runs as a non-root user that must be able to enter it
export E2E_PROJECT_NAME="ebe2e-$(basename "$LAB" | tr -c 'a-z0-9\n' '-' | tr 'A-Z' 'a-z' | tail -c 12)"
COMPOSE=(docker compose -f "$HERE/docker-compose.yml")

cleanup() {
  local rc=$?
  [ "$RUNNER" = container ] && docker rm -f "${E2E_PROJECT_NAME}-runner" >/dev/null 2>&1
  "${COMPOSE[@]}" down -v --remove-orphans >/dev/null 2>&1 || true
  rm -rf "$LAB"
  exit $rc
}
trap cleanup EXIT
trap 'exit 130' INT TERM

# ---- throwaway credentials and TLS certificate ---------------------------------------------------------------
gen() { openssl rand -hex 24; }
export E2E_PG_COMPANY_PASSWORD=$(gen) E2E_PG_PERSONAL_PASSWORD=$(gen)
export E2E_COMPANY_TOKEN=$(gen) E2E_COMPANY_ADMIN=$(gen) E2E_COMPANY_JWT=$(gen)
export E2E_PERSONAL_TOKEN=$(gen) E2E_PERSONAL_ADMIN=$(gen) E2E_PERSONAL_JWT=$(gen)
export E2E_COMPANY_PORT=${E2E_COMPANY_PORT:-18181} E2E_PERSONAL_PORT=${E2E_PERSONAL_PORT:-18182}
openssl req -x509 -newkey rsa:2048 -nodes -keyout "$LAB/tls.priv" -out "$LAB/ca.crt" -days 2 -subj "/CN=engram-bridge-e2e" \
  -addext "subjectAltName=DNS:tls-company,DNS:tls-personal,DNS:localhost,IP:127.0.0.1" >/dev/null 2>&1
export E2E_TLS_CRT=$(cat "$LAB/ca.crt") E2E_TLS_PRIV=$(cat "$LAB/tls.priv")

echo "== starting two Engram 3.7.2 cloud servers (runner: $RUNNER)"
"${COMPOSE[@]}" up -d --wait >/dev/null 2>"$LAB/compose.log" || { cat "$LAB/compose.log" >&2; exit 2; }
for port in "$E2E_COMPANY_PORT" "$E2E_PERSONAL_PORT"; do
  curl -fsS --cacert "$LAB/ca.crt" "https://127.0.0.1:$port/health" >/dev/null
done

# ---- engram client -------------------------------------------------------------------------------------------
mkdir -p "$LAB/home" "$LAB/xdg" "$LAB/stores" "$LAB/tmp"
SRC=$LAB/stores/source TGT=$LAB/stores/target VER=$LAB/stores/verify
if [ "$RUNNER" = container ]; then
  case "$(uname -m)" in x86_64 | amd64) ARCH=amd64 ;; arm64 | aarch64) ARCH=arm64 ;; *) echo "unsupported arch $(uname -m)" >&2; exit 2 ;; esac
  base="https://github.com/Gentleman-Programming/engram/releases/download/v$ENGRAM_VERSION"
  archive="engram_${ENGRAM_VERSION}_linux_${ARCH}.tar.gz"
  mkdir -p "$LAB/dl" "$LAB/bin"
  curl -fsSL -o "$LAB/dl/$archive" "$base/$archive"
  curl -fsSL -o "$LAB/dl/checksums.txt" "$base/checksums.txt"
  want=$(awk -v f="$archive" '$2 == f {print $1}' "$LAB/dl/checksums.txt")
  have=$(openssl dgst -sha256 "$LAB/dl/$archive" | awk '{print $NF}')
  [ -n "$want" ] && [ "$want" = "$have" ] || { echo "checksum mismatch for $archive" >&2; exit 2; }
  tar -xzf "$LAB/dl/$archive" -C "$LAB/bin" engram
  # Docker Desktop/Colima map file ownership themselves; on Linux run as the caller so cleanup can remove the files.
  USER_FLAG=(); [ "$(uname -s)" = Linux ] && USER_FLAG=(-u "$(id -u):$(id -g)")
  docker run -d --name "${E2E_PROJECT_NAME}-runner" --network "${E2E_PROJECT_NAME}_default" ${USER_FLAG[@]+"${USER_FLAG[@]}"} \
    -v "$REPO:/repo:ro" -v "$LAB:$LAB" -w "$LAB" python:3.12-slim sleep infinity >/dev/null
  ENGRAM=$LAB/bin/engram
  # Every client call runs in the runner with a clean environment; only what the lab needs is passed through.
  sandbox() {
    docker exec -w "$LAB" -e HOME="$LAB/home" -e XDG_CONFIG_HOME="$LAB/xdg" -e TMPDIR="$LAB/tmp" \
      -e SSL_CERT_FILE="$LAB/ca.crt" -e ENGRAM_NO_UPDATE_CHECK=1 -e ENGRAM_PORT -e PYTHONDONTWRITEBYTECODE=1 \
      -e E2E_PERSONAL_TOKEN "${E2E_PROJECT_NAME}-runner" "$@"
  }
  REPO_IN=/repo
  [ "$(sandbox "$ENGRAM" version)" = "engram $ENGRAM_VERSION" ] || { echo "engram $ENGRAM_VERSION not working in the runner" >&2; exit 2; }
  COMPANY=https://tls-company PERSONAL=https://tls-personal
else
  # HOME/XDG/TMPDIR are redirected per call so the caller's environment is untouched.
  sandbox() { HOME=$LAB/home XDG_CONFIG_HOME=$LAB/xdg TMPDIR=$LAB/tmp "$@"; }
  ENGRAM=$ENGRAM_REAL
  export SSL_CERT_FILE=$LAB/ca.crt
  REPO_IN=$REPO
  COMPANY=https://127.0.0.1:$E2E_COMPANY_PORT PERSONAL=https://127.0.0.1:$E2E_PERSONAL_PORT
fi
mkdir -p "$SRC" "$TGT" "$VER"
eg() { local store=$1; shift; sandbox env ENGRAM_DATA_DIR="$store" "$ENGRAM" "$@"; }
egt() { local store=$1 token=$2; shift 2; sandbox env ENGRAM_DATA_DIR="$store" ENGRAM_CLOUD_TOKEN="$token" "$ENGRAM" "$@"; }
bridge() { sandbox env PYTHONPATH="$REPO_IN/src" ENGRAM_BRIDGE_ENGRAM_BIN="$ENGRAM" python3 -m engram_bridge.cli --config "$LAB/xdg/engram-bridge/config.json" "$@"; }

# ---- assertions ----------------------------------------------------------------------------------------------
PASS=0 FAIL=0
ok() { PASS=$((PASS + 1)); echo "  PASS  $1"; }
bad() { FAIL=$((FAIL + 1)); echo "  FAIL  $1${2:+ -- $2}"; }
check() { local name=$1; shift; if "$@" >/dev/null 2>&1; then ok "$name"; else bad "$name"; fi; }
# jpy 'python expression on d' < json -> exit 0 when truthy
jpy() { python3 -I -c 'import json,sys; d=json.load(sys.stdin); sys.exit(0 if eval(sys.argv[1]) else 1)' "$1" 2>/dev/null; }
# run_bridge VAR_PREFIX args...: sets ${P}_OUT and ${P}_RC without tripping set -e
run_bridge() { local p=$1; shift; local out rc=0; out=$(bridge "$@" 2>"$LAB/stderr.$p") || rc=$?; printf -v "${p}_OUT" '%s' "$out"; printf -v "${p}_RC" '%s' "$rc"; }
titles() { python3 -I -c 'import json,sys; d=json.load(open(sys.argv[1])); print("\n".join(sorted("%s|%s" % (o["title"], o["content"]) for o in d["observations"] if not o.get("deleted_at"))))' "$1"; }
# Data tables only, without pg_dump's random \restrict lines (the auth audit log legitimately records rejected requests).
dump_db() { "${COMPOSE[@]}" exec -T "$1" pg_dump -U engram --data-only --inserts -t cloud_chunks -t cloud_mutations engram | grep -v '^\\' || true; }
# pull_chunks DIR [PROJECT [STORE]]: download every chunk of PROJECT (default `side`) from the personal cloud (Engram's
# documented HTTP sync API) and import it into STORE (default: the verify store).
pull_chunks() {
  local dir=$1 project=${2:-side} store=${3:-$VER} id
  mkdir -p "$dir"
  curl -fsS --cacert "$LAB/ca.crt" -H "Authorization: Bearer $E2E_PERSONAL_TOKEN" \
    "https://127.0.0.1:$E2E_PERSONAL_PORT/sync/pull?project=$project" >"$dir/manifest.json" || return 1
  for id in $(python3 -I -c 'import json,sys; print(" ".join(c["id"] for c in json.load(open(sys.argv[1]))["chunks"]))' "$dir/manifest.json"); do
    curl -fsS --cacert "$LAB/ca.crt" -H "Authorization: Bearer $E2E_PERSONAL_TOKEN" \
      "https://127.0.0.1:$E2E_PERSONAL_PORT/sync/pull/$id?project=$project" >"$dir/$id.json" || return 1
    eg "$store" import "$dir/$id.json" >>"$dir/import.log" 2>&1 || return 1
  done
}
count_in() { dump_db "$1" | grep -c -- "$2" || true; }
count_obs() { python3 -I -c 'import json,sys; print(len(json.load(open(sys.argv[1]))["observations"] or []))' "$1"; }

WORK_MARK=MARK-WORK-$(openssl rand -hex 6) SIDE_MARK=MARK-SIDE-$(openssl rand -hex 6)

SOURCE_PROBE_CFG="$LAB/source-probe.json"
printf '{"version":1,"source":{"store":"%s"},"targets":[]}\n' "$SRC" >"$SOURCE_PROBE_CFG"
if out=$(sandbox env PYTHONPATH="$REPO_IN/src" ENGRAM_BRIDGE_ENGRAM_BIN="$ENGRAM" python3 -m engram_bridge.cli --config "$SOURCE_PROBE_CFG" source --json) && jpy 'd["ok"] and d["total"] == 0' <<<"$out" && [ -z "$(ls -A "$SRC")" ]; then ok "source leaves an empty source directory untouched"; else bad "source leaves an empty source directory untouched"; fi

echo "== seeding the source store (work: $WORK_MARK..., side: $SIDE_MARK...)"
for i in 1 2 3; do
  eg "$SRC" save "work note $i" "$WORK_MARK body $i" --project work --topic "work/$i" >/dev/null
  eg "$SRC" save "side note $i" "$SIDE_MARK body $i" --project side --topic "side/$i" >/dev/null
done
eg "$SRC" cloud config --server "$COMPANY" >/dev/null
egt "$SRC" "$E2E_COMPANY_TOKEN" cloud enroll work >/dev/null
egt "$SRC" "$E2E_COMPANY_TOKEN" sync --cloud --project work >/dev/null # the normal company flow: work -> company cloud

mkdir -p "$LAB/xdg/engram-bridge"
bridge init --source "$SRC" >/dev/null
bridge target add personal --store "$TGT" --server "$PERSONAL" --token-env E2E_PERSONAL_TOKEN >/dev/null

echo "== assertions"
# 1. add side -> ok
run_bridge a add side --target personal --json
{ [ "$a_RC" = 0 ] && jpy 'd["ok"] is True' <<<"$a_OUT"; } && ok "add side --target personal: exit 0, ok" || bad "add side --target personal" "rc=$a_RC out=$a_OUT"

# 2. add work -> refused (enrolled in the source cloud)
run_bridge b add work --target personal --json
{ [ "$b_RC" = 3 ] && jpy 'd["ok"] is False and "enrolled in the source" in d["error"]' <<<"$b_OUT"; } \
  && ok "add work refused: exit 3, enrolled in the source store's cloud" || bad "add work refused" "rc=$b_RC out=$b_OUT"
run_bridge b2 list --json
jpy 'd["targets"][0]["projects"] == ["side"]' <<<"$b2_OUT" && ok "list: only side is routed" || bad "list" "$b2_OUT"

# 3. run -> ok
run_bridge c run --json
{ [ "$c_RC" = 0 ] && jpy 'd["ok"] is True and len(d["results"]) == 1 and d["results"][0]["project"] == "side" and d["results"][0]["imported"] == 3' <<<"$c_OUT"; } \
  && ok "run: exit 0, side imported 3" || bad "run" "rc=$c_RC out=$c_OUT stderr=$(cat "$LAB/stderr.c")"

# 4. pull into the verify store from the personal cloud and compare with the source
pull_chunks "$LAB/pull1" || bad "verify store pulls side from the personal cloud" "$(tail -3 "$LAB/pull1/import.log")"
eg "$SRC" export "$LAB/src-side.json" --project side >/dev/null
eg "$VER" export "$LAB/ver-side.json" --project side >/dev/null
[ "$(count_obs "$LAB/ver-side.json")" = 3 ] && ok "verify store has 3 side memories" || bad "verify store has 3 side memories" "got $(count_obs "$LAB/ver-side.json")"
[ "$(titles "$LAB/src-side.json")" = "$(titles "$LAB/ver-side.json")" ] && ok "verify store titles and content equal the source's" || bad "titles/content differ"

# 5. edit a side memory in the source -> run -> the update arrives (remirror)
eg "$SRC" save "side note 2" "$SIDE_MARK body 2 EDITED" --project side --topic side/2 >/dev/null
run_bridge d run --json
{ [ "$d_RC" = 0 ] && jpy 'd["ok"] is True and d["results"][0]["updated"] == 1 and d["results"][0]["remirrored"] is True and d["results"][0]["pending_remirror"] is False' <<<"$d_OUT"; } \
  && ok "run after edit: exit 0, updated 1, remirrored" || bad "run after edit" "rc=$d_RC out=$d_OUT stderr=$(cat "$LAB/stderr.d")"
pull_chunks "$LAB/pull2" || bad "verify store pulls the update" "$(tail -3 "$LAB/pull2/import.log")"
eg "$VER" export "$LAB/ver-side2.json" --project side >/dev/null
eg "$SRC" export "$LAB/src-side2.json" --project side >/dev/null
[ "$(titles "$LAB/src-side2.json")" = "$(titles "$LAB/ver-side2.json")" ] && grep -q "body 2 EDITED" "$LAB/ver-side2.json" \
  && ok "the edit arrived in the verify store" || bad "the edit arrived in the verify store"

# 6. doctor: everything ok except the schedule warning; the server health and the authenticated token probe pass.
run_bridge e doctor --json
{ [ "$e_RC" = 0 ] && jpy '[c["id"] for c in d["checks"] if c["status"] != "ok"] == ["schedule.installed"] and [c["status"] for c in d["checks"] if c["id"] == "schedule.installed"] == ["warn"]' <<<"$e_OUT"; } \
  && ok "doctor: exit 0, every check ok except schedule.installed=warn" || bad "doctor" "rc=$e_RC out=$e_OUT"
jpy '[c["status"] for c in d["checks"] if c["id"] == "target.server_health"] == ["ok"] and [c["status"] for c in d["checks"] if c["id"] == "target.token"] == ["ok"]' <<<"$e_OUT" \
  && ok "doctor: target.server_health and target.token are ok" || bad "doctor health/token" "$e_OUT"

# 7. isolation: markers appear only where they belong (positive controls first)
[ "$(count_in pg-personal "$SIDE_MARK")" -gt 0 ] && ok "personal cloud holds side data" || bad "personal cloud holds side data"
[ "$(count_in pg-personal "$WORK_MARK")" = 0 ] && ok "personal cloud never received work" || bad "personal cloud never received work"
[ "$(count_in pg-company "$SIDE_MARK")" = 0 ] && ok "company cloud never received side" || bad "company cloud never received side"
[ "$(count_in pg-company "$WORK_MARK")" -gt 0 ] && ok "company cloud holds work data" || bad "company cloud holds work data"

# 7b. pull-back: a memory that exists only in the target store reaches the main store after `run` on a pull target
PULL_MARK=MARK-PULL-$(openssl rand -hex 6)
eg "$TGT" save "pulled note" "$PULL_MARK body" --project side --topic side/pulled >/dev/null
run_bridge j run --json
eg "$SRC" export "$LAB/src-side-nopull.json" --project side >/dev/null
{ [ "$j_RC" = 0 ] && jpy '"pull" not in d["results"][0]' <<<"$j_OUT" && ! grep -q "$PULL_MARK" "$LAB/src-side-nopull.json"; } \
  && ok "non-pull target: the target-only memory does not reach the main store" || bad "non-pull target stays one-way" "rc=$j_RC out=$j_OUT"
run_bridge k target pull personal on --json
{ [ "$k_RC" = 0 ] && jpy 'd["ok"] is True' <<<"$k_OUT"; } && ok "target pull personal on: exit 0" || bad "target pull on" "rc=$k_RC out=$k_OUT"
run_bridge l run --json
eg "$SRC" export "$LAB/src-side-pull.json" --project side >/dev/null
{ [ "$l_RC" = 0 ] && jpy 'd["ok"] is True and d["results"][0]["pull"]["imported"] == 1' <<<"$l_OUT" && grep -q "$PULL_MARK" "$LAB/src-side-pull.json"; } \
  && ok "pull target: run imports the target-only memory into the main store (imported 1)" || bad "pull target run" "rc=$l_RC out=$l_OUT stderr=$(cat "$LAB/stderr.l")"
run_bridge m run --json
{ [ "$m_RC" = 0 ] && jpy 'd["results"][0]["pull"]["imported"] == 0 and d["results"][0]["pull"]["updated"] == 0' <<<"$m_OUT"; } \
  && ok "pull target: a second run imports nothing new (idempotent)" || bad "pull idempotent" "rc=$m_RC out=$m_OUT"
[ "$(count_in pg-company "$PULL_MARK")" = 0 ] && ok "company cloud never received the pulled memory" || bad "company cloud never received the pulled memory"
run_bridge n target pull personal off --json
{ [ "$n_RC" = 0 ] && jpy 'd["ok"] is True' <<<"$n_OUT"; } && ok "target pull personal off: exit 0" || bad "target pull off" "rc=$n_RC out=$n_OUT"

# 7c. new machine: the project exists only in the personal cloud (seeded from another, separate store and pushed with
# `sync --cloud`); on fresh initialized main and target stores it is enrolled in the target store and a waiting `run`
# on a pull target imports the cloud memory into the main store.
NEW_MARK=MARK-NEW-$(openssl rand -hex 6)
SEED=$LAB/stores/seed NEWMAIN=$LAB/stores/newmain NEWTGT=$LAB/stores/newtarget
mkdir -p "$SEED" "$NEWMAIN" "$NEWTGT"
for i in 1 2 3; do eg "$SEED" save "new note $i" "$NEW_MARK body $i" --project newbox --topic "newbox/$i" >/dev/null; done
eg "$SEED" cloud config --server "$PERSONAL" >/dev/null
egt "$SEED" "$E2E_PERSONAL_TOKEN" cloud enroll newbox >/dev/null
egt "$SEED" "$E2E_PERSONAL_TOKEN" sync --cloud --project newbox >/dev/null
[ "$(count_in pg-personal "$NEW_MARK")" -gt 0 ] && ok "new machine: newbox exists only in the personal cloud (seeded elsewhere)" || bad "seeding newbox into the personal cloud"
eg "$NEWMAIN" save "other note" "unrelated body" --project other --topic other/1 >/dev/null # an initialized main store without newbox
bridge_new() { sandbox env PYTHONPATH="$REPO_IN/src" ENGRAM_BRIDGE_ENGRAM_BIN="$ENGRAM" python3 -m engram_bridge.cli --config "$LAB/xdg/engram-bridge/new.json" "$@"; }
run_new() { local p=$1; shift; local out rc=0; out=$(bridge_new "$@" 2>"$LAB/stderr.$p") || rc=$?; printf -v "${p}_OUT" '%s' "$out"; printf -v "${p}_RC" '%s' "$rc"; }
bridge_new init --source "$NEWMAIN" >/dev/null
run_new o target add newp --store "$NEWTGT" --server "$PERSONAL" --token-env E2E_PERSONAL_TOKEN --pull --json
{ [ "$o_RC" = 0 ] && jpy 'd["ok"] is True' <<<"$o_OUT"; } && ok "new machine: target add --pull on a fresh target store" || bad "new machine target add" "rc=$o_RC out=$o_OUT stderr=$(cat "$LAB/stderr.o")"
run_new q add newbox --target newp --json
{ [ "$q_RC" = 0 ] && jpy 'd["ok"] is True' <<<"$q_OUT"; } && ok "new machine: add newbox enrolls the absent project in the target store" \
  || bad "new machine add newbox" "rc=$q_RC out=$q_OUT stderr=$(cat "$LAB/stderr.q")"
# Engram 3.7.2: plain `sync --cloud --project P` only pushes ("Nothing new to sync ... all memories already exported")
# and leaves a store that never saw P without it; the download is `sync --cloud --import --project P`, which the
# bridge runs first in the pull step of a pull target.
egt "$NEWTGT" "$E2E_PERSONAL_TOKEN" sync --cloud --project newbox >/dev/null 2>&1
{ listing=$(eg "$NEWTGT" projects list) && ! grep -q newbox <<<"$listing"; } && ok "new machine: plain sync --cloud does not download newbox (push only)" || bad "plain sync --cloud unexpectedly downloaded newbox"
run_new r run --json
{ [ "$r_RC" = 0 ] && jpy 'd["ok"] is True and d["results"][0]["waiting"] is True and d["results"][0]["pull"] == {"imported": 3, "updated": 0, "skipped": 0}' <<<"$r_OUT"; } \
  && ok "new machine: waiting run on a pull target downloads the cloud memories and imports 3 into the main store" \
  || bad "new machine waiting run" "rc=$r_RC out=$r_OUT stderr=$(cat "$LAB/stderr.r")"
eg "$NEWMAIN" export "$LAB/newmain-newbox2.json" --project newbox >/dev/null
{ [ "$(count_obs "$LAB/newmain-newbox2.json")" = 3 ] && grep -q "$NEW_MARK" "$LAB/newmain-newbox2.json"; } \
  && ok "new machine: the main store holds the 3 cloud memories" || bad "main store content"
run_new t run --json
{ [ "$t_RC" = 0 ] && jpy 'd["ok"] is True and d["results"][0]["pull"] == {"imported": 0, "updated": 0, "skipped": 3}' <<<"$t_OUT"; } \
  && ok "new machine: a second run does not re-import them (0 new, 3 already present), and it is no longer waiting" \
  || bad "new machine second run" "rc=$t_RC out=$t_OUT"
jpy '"waiting" not in d["results"][0]' <<<"$t_OUT" && ok "new machine: the second run is not waiting" || bad "second run still waiting"
[ "$(count_in pg-company "$NEW_MARK")" = 0 ] && ok "new machine: company cloud never received newbox" || bad "company cloud never received newbox"

# 8. misconfigured token -> exit 3 and nothing pushed
before=$(dump_db pg-personal | python3 -I -c 'import hashlib,sys; print(hashlib.md5(sys.stdin.buffer.read()).hexdigest())')
eg "$SRC" save "side note 3" "$SIDE_MARK body 3 NOT-PUSHED" --project side --topic side/3 >/dev/null
E2E_PERSONAL_TOKEN="" run_bridge h doctor --json
{ [ "$h_RC" = 1 ] && jpy '[c for c in d["checks"] if c["id"] == "target.token" and c["status"] == "fail" and "not found or empty" in c["message"]] != []' <<<"$h_OUT"; } \
  && ok "doctor with an empty token: exit 1, target.token fail 'not found or empty'" || bad "doctor empty token" "rc=$h_RC out=$h_OUT"
E2E_PERSONAL_TOKEN="" run_bridge f run --json
{ [ "$f_RC" = 3 ] && jpy 'd["ok"] is False and "token" in d["results"][0]["error"]' <<<"$f_OUT"; } \
  && ok "empty token: exit 3 (safety refusal)" || bad "empty token" "rc=$f_RC out=$f_OUT"
WRONG=$(gen)
E2E_PERSONAL_TOKEN=$WRONG run_bridge i doctor --json
{ [ "$i_RC" = 1 ] && jpy '[c for c in d["checks"] if c["id"] == "target.token" and c["status"] == "fail" and "token rejected by server" in c["message"]] != [] and [c["status"] for c in d["checks"] if c["id"] == "target.server_health"] == ["ok"]' <<<"$i_OUT"; } \
  && ok "doctor with a wrong token: exit 1, target.token fail 'token rejected by server', server_health ok" || bad "doctor wrong token" "rc=$i_RC out=$i_OUT"
case "$i_OUT$(cat "$LAB/stderr.i")" in *"$WRONG"*) bad "wrong token absent from doctor output" ;; *) ok "wrong token absent from doctor output" ;; esac
E2E_PERSONAL_TOKEN=$WRONG run_bridge g run --json
{ [ "$g_RC" = 1 ] && jpy 'd["ok"] is False' <<<"$g_OUT"; } && ok "wrong token: exit 1 (rejected by the server)" || bad "wrong token" "rc=$g_RC out=$g_OUT"
after=$(dump_db pg-personal | python3 -I -c 'import hashlib,sys; print(hashlib.md5(sys.stdin.buffer.read()).hexdigest())')
[ "$before" = "$after" ] && [ "$(count_in pg-personal NOT-PUSHED)" = 0 ] && ok "nothing was pushed with a bad token" || bad "nothing was pushed with a bad token"

echo "== $PASS passed, $FAIL failed"
[ "$FAIL" = 0 ]
