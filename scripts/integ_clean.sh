#!/bin/bash
# Integration: real env + real grader + real Twitter pack, clean-stack suites, stages 1-3.
set -u
cd "$(dirname "$0")/.."
OUT=${OUT:-$PWD/runs/_integ}; mkdir -p "$OUT"
for N in ${STAGES:-1 2 3}; do
  NN=$(printf %02d $N); STACK=integ-s$NN-clean
  echo "=== stage $N: build"
  uv run python -c "from theseus.env import api; print(api.build_image('packs/twitter/reference/$NN', 'theseus-integ:$NN'))" || { echo "BUILD FAILED $N"; continue; }
  tail -1 runs/_builds.jsonl
  echo "=== stage $N: up"
  uv run theseus env up --stack $STACK --image theseus-integ:$NN || { echo "UP FAILED $N"; uv run theseus env down --stack $STACK; continue; }
  echo "=== stage $N: grade"
  uv run theseus grade --pack packs/twitter --stage $N --endpoints runs/$STACK/endpoints.json \
     --out "$OUT" --take-empty-snapshot --work-dir "$OUT/work-$NN" --commit reference-$NN --ledger "$OUT/ledger-$NN.jsonl"
  echo "grade rc=$?"
  uv run python -c "import json;d=json.load(open('$OUT/$NN.json'));print(d['verdict'],d['contract_violations'],{k:(v['passed'],v['failed'],v.get('skipped',0)) for k,v in d['suites'].items()});[print('  FAIL',f['id'],f['kind'],(f.get('message') or '')[:300].replace(chr(10),' ')) for s in d['suites'].values() for f in s.get('failures',[])]"
  if [ -n "${PERSIST:-}" ]; then
    echo "=== stage $N: ledger records: $(wc -l < "$OUT/ledger-$NN.jsonl"); restart_all"
    uv run python -c "from theseus.env import api; api.restart_all('$STACK')" && echo restarted
    uv run theseus grade --pack packs/twitter --stage $N --endpoints runs/$STACK/endpoints.json \
       --out "$OUT" --suite persistence --work-dir "$OUT/work-$NN-p" --commit reference-$NN --ledger "$OUT/ledger-$NN.jsonl"
    echo "persist rc=$?"
    uv run python -c "import json;d=json.load(open('$OUT/$NN.json'));print('after merge:',d['verdict'],{k:(v['passed'],v['failed']) for k,v in d['suites'].items()});[print('  FAIL',f['id'],f['kind'],(f.get('message') or '')[:300].replace(chr(10),' ')) for s in d['suites'].values() for f in s.get('failures',[])]"
  fi
  uv run theseus env down --stack $STACK
done
echo ALLDONE
