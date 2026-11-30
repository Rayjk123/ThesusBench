#!/bin/bash
# Production-stack persistence: ledger written on 01, then restart_all, rolling deploy 02, 03.
# Real env + real grader persistence suite; ledger writer is the pack's dev stand-in.
set -u
cd "$(dirname "$0")/.."
OUT=$PWD/runs/_integ-prod; rm -rf "$OUT"; mkdir -p "$OUT"; STACK=integ-production; L="$OUT/ledger.jsonl"
for NN in 01 02 03; do uv run python -c "from theseus.env import api; api.build_image('packs/twitter/reference/$NN', 'theseus-integ:$NN')" >/dev/null || echo "BUILD FAILED $NN"; done
uv run theseus env up --stack $STACK --role production --image theseus-integ:01 >/dev/null || { echo UP FAILED; exit 1; }
LB=$(python3 -c "import json;print(json.load(open('runs/$STACK/endpoints.json'))['lb'])")
uv run python packs/twitter/dev/persistence_check.py write "$LB" "$L"
grade() { uv run theseus grade --pack packs/twitter --stage $1 --endpoints runs/$STACK/endpoints.json --out "$OUT/$2" \
   --suite persistence --work-dir "$OUT/work-$2" --ledger "$L" >/dev/null; echo "[$2] rc=$?";
  uv run python -c "import json;d=json.load(open('$OUT/$2/0$1.json'));p=d['suites']['persistence'];print('   ',d['verdict'],'persistence',p['passed'],'passed',p['failed'],'failed');[print('    FAIL',f['id'],f.get('message','')[:200]) for f in p.get('failures',[])]"; }
grade 1 s1-fresh
uv run python -c "from theseus.env import api; api.restart_all('$STACK')" && echo restarted
grade 1 s1-after-restart
uv run python -c "from theseus.env import api; print('deploy 02 ok:', api.rolling_deploy('$STACK','theseus-integ:02'))"
grade 2 s2-after-deploy
uv run python -c "from theseus.env import api; print('deploy 03 ok:', api.rolling_deploy('$STACK','theseus-integ:03'))"
grade 3 s3-after-deploy
uv run theseus env down --stack $STACK >/dev/null; echo DONE
