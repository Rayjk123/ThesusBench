#!/usr/bin/env bash
set -euo pipefail

release_id=${1:?usage: scripts/check-release.sh RELEASE_ID}
if [[ ! $release_id =~ ^[a-z0-9][a-z0-9-]{0,21}$ ]]; then
  echo "Release ID must be 1–22 lowercase letters, digits, or hyphens." >&2
  exit 2
fi

cd "$(dirname "$0")/.."
export THESEUS_RUNS_DIR="${THESEUS_RUNS_DIR:-$PWD/runs}"
for run_id in "vp-$release_id" "vp-$release_id-ref" "vp-$release_id-2" "vp-$release_id-3" \
    "rn-$release_id-2" "rn-$release_id-3"; do
  if [[ -e "$THESEUS_RUNS_DIR/$run_id" ]]; then
    echo "Release output already exists for $run_id. Choose a new release ID." >&2
    exit 2
  fi
done

setups=$(docker ps --format '{{.Label "com.docker.compose.project"}}')
if printf '%s\n' "$setups" | rg -q '^(rn-|vp-)'; then
  echo "Another benchmark stack is active. Release measurements need a dedicated host." >&2
  exit 2
fi

# The first validator run includes one full trajectory plus mutants and clean-stack repeats.
uv run --locked --python 3.12 theseus validate-pack twitter --stages 1-5 --repeat 3 --jobs 1 \
  --run-id "vp-$release_id"
for trial in 2 3; do
  run_id="rn-$release_id-$trial"
  run_status=0
  uv run --locked --python 3.12 theseus run twitter --stages 1-5 --agent reference --keep-going \
    --run-id "$run_id" || run_status=$?
  uv run --locked --python 3.12 theseus validate-pack twitter --stages 1-5 --repeat 1 --jobs 1 --skip-mutants \
    --reference-run "$THESEUS_RUNS_DIR/$run_id" --run-id "vp-$release_id-$trial"
  if ((run_status != 0)); then
    exit "$run_status"
  fi
done
