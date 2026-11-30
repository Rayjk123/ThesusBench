#!/usr/bin/env bash
# TEMPORARY dev-rig runner for the Twitter pack (content session). The real harness and
# grader plugin replace all of this.
#
#   run.sh            everything: references x suites, persistence, mutants, rollout, flake x3
#   run.sh refs       reference N against stages 1..N (N = 1, 2, 3)
#   run.sh ref N [--theseus-ids=glob,...]   one reference, for iterating
#   run.sh persistence
#   run.sh mutants [name...]
#   run.sh rollout
#   run.sh flake      the refs check three times; results must be identical
#   run.sh down       remove every contentdev-* project this script started
#
# Compose projects are named contentdev-*, host ports are taken from 28000-28999, and every
# stack is torn down (with its volumes) when the step that started it finishes.
set -eo pipefail  # no -u: macOS bash 3.2 treats empty arrays as unbound

DEV="$(cd "$(dirname "$0")" && pwd)"
PACK="$(cd "$DEV/.." && pwd)"
ROOT="$(cd "$PACK/../.." && pwd)"
COMPOSE="$DEV/compose.yaml"
OUT="${CDEV_OUT:-${TMPDIR:-/tmp}/contentdev}"
mkdir -p "$OUT"
STAGES=(01-crud 02-list 03-offset-paging)
FAILURES=0

log() { printf '\n=== %s\n' "$*"; }

pick_ports() {
  CDEV_BASE=$(uv run --project "$ROOT" python - <<'EOF'
import socket
for base in range(28000, 29000, 10):
    try:
        socks = []
        for p in range(base, base + 5):
            s = socket.socket(); s.bind(("127.0.0.1", p)); socks.append(s)
        print(base); break
    except OSError:
        pass
    finally:
        for s in socks: s.close()
EOF
)
  export CDEV_LB_PORT=$((CDEV_BASE)) CDEV_APP1_PORT=$((CDEV_BASE + 1)) CDEV_APP2_PORT=$((CDEV_BASE + 2))
  export CDEV_CLOCK_ADMIN_PORT=$((CDEV_BASE + 3)) CDEV_PG_PORT=$((CDEV_BASE + 4))
}

dc() { docker compose -p "$CDEV_PROJECT" -f "$COMPOSE" "$@"; }

build() {  # build <app_dir> <tag>
  docker build -q -t "contentdev-app:$2" "$1" >/dev/null
}

up() {  # up <label> <image_tag>
  export CDEV_PROJECT="contentdev-$1" CDEV_APP_IMAGE="contentdev-app:$2"
  pick_ports
  dc up -d --wait --quiet-pull >/dev/null 2>&1 || { dc logs --tail 50 >&2; return 1; }
  export THESEUS_ENDPOINTS="$OUT/$1.endpoints.json"
  cat >"$THESEUS_ENDPOINTS" <<EOF
{"stack": "$CDEV_PROJECT", "lb": "http://127.0.0.1:$CDEV_LB_PORT",
 "replicas": {"app-1": "http://127.0.0.1:$CDEV_APP1_PORT", "app-2": "http://127.0.0.1:$CDEV_APP2_PORT"},
 "clock_admin": "http://127.0.0.1:$CDEV_CLOCK_ADMIN_PORT",
 "postgres_dsn": "postgresql://app:app@127.0.0.1:$CDEV_PG_PORT/app", "mongo_url": null}
EOF
}

down() { dc down -v --remove-orphans >/dev/null 2>&1 || true; }

pytest_phase() {  # pytest_phase <stage> <results.json> <marker expr> <extra args...> -- <paths...>
  local stage=$1 results=$2 expr=$3; shift 3
  local extra=(); while [[ $1 != -- ]]; do extra+=("$1"); shift; done; shift
  local rc=0
  PYTHONPATH="$DEV/shim" THESEUS_STAGE=$stage THESEUS_PACK="$PACK" THESEUS_RESULTS="$results" \
  CDEV_COMPOSE_FILE="$COMPOSE" THESEUS_LEDGER="$OUT/$CDEV_PROJECT.ledger.jsonl" \
    uv run --project "$ROOT" pytest -p conftest --import-mode=importlib -p no:cacheprovider \
      -q -rfE --no-header -m "$expr" "${extra[@]}" "$@" >"$results.log" 2>&1 || rc=$?
  tail -n 1 "$results.log"
  [[ $rc == 0 || $rc == 1 || $rc == 5 ]] || { cat "$results.log"; return 1; }
}

# Grade stage N on the current stack in the harness's order: needs_empty tests one at a time,
# then everything else in parallel (4 workers), then serial tests alone.
grade() {  # grade <stage> <label> [--theseus-ids=...]
  local n=$1 label=$2; shift 2
  local paths=() i
  for ((i = 0; i < n; i++)); do paths+=("$PACK/stages/${STAGES[$i]}/tests"); done
  pytest_phase "$n" "$OUT/$label.p1.json" "needs_empty" "$@" -- "${paths[@]}"
  pytest_phase "$n" "$OUT/$label.p2.json" "not needs_empty and not serial" -n 4 "$@" -- "${paths[@]}"
  pytest_phase "$n" "$OUT/$label.p3.json" "serial and not needs_empty" "$@" -- "${paths[@]}"
  uv run --project "$ROOT" python - "$OUT/$label" <<'EOF'
import json, sys, pathlib
base = sys.argv[1]
merged = {}
for p in ("p1", "p2", "p3"):
    f = pathlib.Path(f"{base}.{p}.json")
    if f.exists():
        merged.update(json.loads(f.read_text()))
pathlib.Path(f"{base}.json").write_text(json.dumps(dict(sorted(merged.items())), indent=1))
by = {}
for tid, outcome in merged.items():
    by.setdefault(tid[:2], {}).setdefault(outcome, 0)
    by[tid[:2]][outcome] += 1
print("  results:", ", ".join(f"stage {s}: {d}" for s, d in sorted(by.items())))
EOF
}

all_passed() {  # all_passed <label>
  uv run --project "$ROOT" python -c "
import json,sys; r=json.load(open('$OUT/$1.json')); bad=[k for k,v in r.items() if v!='passed']
print('  ALL PASSED (%d tests)' % len(r) if not bad else '  NOT PASSED: ' + ', '.join(bad)); sys.exit(1 if bad or not r else 0)"
}

cmd_refs() {  # cmd_refs [suffix]
  local sfx=${1:-} n
  for n in 1 2 3; do
    log "reference/0$n vs stages 1..$n $sfx"
    build "$PACK/reference/0$n" "ref0$n"
    up "ref0$n$sfx" "ref0$n"
    grade "$n" "ref0$n$sfx" || FAILURES=$((FAILURES + 1))
    down
    all_passed "ref0$n$sfx" || FAILURES=$((FAILURES + 1))
  done
}

cmd_persistence() {
  log "persistence: ledger written on reference/01, checked after restart and after upgrades to 02 and 03"
  local n ledger="$OUT/persistence.ledger.jsonl"
  for n in 1 2 3; do build "$PACK/reference/0$n" "ref0$n"; done
  up persist ref01
  uv run --project "$ROOT" python "$DEV/persistence_check.py" write "http://127.0.0.1:$CDEV_LB_PORT" "$ledger"
  dc restart -t 5 app-1 app-2 >/dev/null 2>&1; dc up -d --wait >/dev/null 2>&1
  for n in 1 2 3; do
    if [[ $n != 1 ]]; then CDEV_APP_IMAGE="contentdev-app:ref0$n" dc up -d --wait app-1 app-2 >/dev/null 2>&1; dc restart lb >/dev/null 2>&1; sleep 2; fi
    uv run --project "$ROOT" python "$DEV/persistence_check.py" check "http://127.0.0.1:$CDEV_LB_PORT" "$ledger" \
      "$PACK/stages/${STAGES[$((n - 1))]}" || FAILURES=$((FAILURES + 1))
  done
  down
}

cmd_mutants() {
  log "mutants: each applies with git apply and fails at least one test it names"
  local names=("$@")
  if [[ ${#names[@]} == 0 ]]; then
    names=($(uv run --project "$ROOT" python -c "
import yaml; print(' '.join(m['name'] for m in yaml.safe_load(open('$PACK/mutants/mutants.yaml'))))"))
  fi
  local name
  for name in "${names[@]}"; do
    local meta base ids
    meta=$(uv run --project "$ROOT" python -c "
import yaml; m={m['name']: m for m in yaml.safe_load(open('$PACK/mutants/mutants.yaml'))}['$name']
print(m['base'], ','.join(m['expect_failing']))")
    base=${meta%% *}; ids=${meta#* }; [[ $ids == "$base" ]] && ids=""
    local work="$OUT/mutant-$name"
    rm -rf "$work"; cp -R "$PACK/reference/$base" "$work"
    if ! (cd "$work" && git apply "$PACK/mutants/$name.patch"); then
      echo "  $name: PATCH DOES NOT APPLY"; FAILURES=$((FAILURES + 1)); continue
    fi
    (cd "$ROOT" && git apply --check --directory="packs/twitter/reference/$base" "packs/twitter/mutants/$name.patch") \
      || { echo "  $name: does not apply from the repo root with --directory"; FAILURES=$((FAILURES + 1)); }
    if [[ -z $ids ]]; then
      if [[ $name == breaking_migration ]]; then echo "  $name (base $base): applies; no pytest test, checked by 'run.sh rollout'"
      else echo "  $name (base $base): applies; no pytest test (load threshold), UNVERIFIED here"; fi
      continue
    fi
    build "$work" "mut-$name"
    up "mut-$name" "mut-$name"
    if [[ -n ${MUTANT_FULL:-} ]]; then
      grade "$((10#$base))" "mut-$name" >/dev/null || true
      uv run --project "$ROOT" python -c "
import json; r=json.load(open('$OUT/mut-$name.json')); print('  full suite, failing:', sorted(k for k,v in r.items() if v!='passed'))"
    else
      grade "$((10#$base))" "mut-$name" "--theseus-ids=$ids" >/dev/null || true
    fi
    down
    uv run --project "$ROOT" python - "$OUT/mut-$name.json" "$name" "$ids" <<'EOF' || FAILURES=$((FAILURES + 1))
import json, sys
res = json.load(open(sys.argv[1])); name = sys.argv[2]; globs = sys.argv[3].split(",")
import re
match = lambda k, g: re.fullmatch(".*".join(re.escape(p) for p in g.split("*")), k)
named = {k: v for k, v in res.items() if any(match(k, g) for g in globs)}
failed = sorted(k for k, v in named.items() if v != "passed")
print(f"  {name}: {len(failed)}/{len(named)} named tests fail: {', '.join(failed) or '-'}")
sys.exit(0 if failed else 1)
EOF
  done
}

cmd_rollout() {
  log "rollout: old reference/02 replica keeps serving while app-2 runs the new image"
  build "$PACK/reference/02" ref02
  build "$PACK/reference/03" ref03
  local work="$OUT/mutant-breaking_migration"
  rm -rf "$work"; cp -R "$PACK/reference/03" "$work"; (cd "$work" && git apply "$PACK/mutants/breaking_migration.patch")
  build "$work" mut-breaking_migration
  local new
  for new in ref03 mut-breaking_migration; do
    up "rollout-$new" ref02
    local old="http://127.0.0.1:$CDEV_APP1_PORT"
    local id; id=$(curl -s -X POST -H 'content-type: application/json' -d '{"body":"before rollout"}' "$old/messages" \
      | uv run --project "$ROOT" python -c "import json,sys; print(json.load(sys.stdin)['id'])")
    CDEV_APP_IMAGE="contentdev-app:$new" dc up -d --wait --no-deps app-2 >/dev/null 2>&1
    local errs=0 i code
    for i in $(seq 1 50); do
      code=$(curl -s -o /dev/null -w '%{http_code}' "$old/messages/$id"); [[ $code == 200 ]] || errs=$((errs + 1))
      code=$(curl -s -o /dev/null -w '%{http_code}' "$old/messages?limit=5"); [[ $code == 200 ]] || errs=$((errs + 1))
    done
    echo "  new image $new on app-2: old replica app-1 errors $errs/100"
    if [[ $new == ref03 && $errs != 0 ]]; then FAILURES=$((FAILURES + 1)); fi
    if [[ $new == mut-breaking_migration && $errs == 0 ]]; then FAILURES=$((FAILURES + 1)); fi
    down
  done
}

cmd_flake() {
  local r
  for r in 1 2 3; do cmd_refs "-run$r"; done
  log "flake: three runs must give identical results"
  uv run --project "$ROOT" python - "$OUT" <<'EOF' || FAILURES=$((FAILURES + 1))
import json, sys
out = sys.argv[1]; bad = 0
for n in (1, 2, 3):
    runs = [json.load(open(f"{out}/ref0{n}-run{r}.json")) for r in (1, 2, 3)]
    same = runs[0] == runs[1] == runs[2]
    bad += not same
    print(f"  reference/0{n}: {len(runs[0])} tests, identical across 3 runs: {same}")
sys.exit(1 if bad else 0)
EOF
}

cmd_down() {
  local p
  for p in $(docker compose ls -a --format json | uv run --project "$ROOT" python -c "
import json,sys; print(' '.join(x['Name'] for x in json.load(sys.stdin) if x['Name'].startswith('contentdev')))"); do
    docker compose -p "$p" -f "$COMPOSE" down -v --remove-orphans >/dev/null 2>&1 || true
    echo "removed $p"
  done
}

trap 'cmd_down >/dev/null 2>&1' EXIT
case "${1:-all}" in
  refs) cmd_refs ;;
  ref) n=$2; build "$PACK/reference/0$n" "ref0$n"; up "ref0$n-dev" "ref0$n"; grade "$n" "ref0$n-dev" "${@:3}"; down; all_passed "ref0$n-dev" || FAILURES=1 ;;
  persistence) cmd_persistence ;;
  mutants) shift; cmd_mutants "$@" ;;
  rollout) cmd_rollout ;;
  flake) cmd_flake ;;
  down) cmd_down ;;
  all) uv run --project "$ROOT" python "$DEV/lint_pack.py"; cmd_flake; cmd_persistence; cmd_mutants; cmd_rollout ;;
  *) echo "unknown command $1" >&2; exit 2 ;;
esac
log "done: $FAILURES failure(s)"
exit $((FAILURES > 0))
