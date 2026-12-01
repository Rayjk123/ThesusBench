"""Data integration on real Docker stacks (not collected by pytest; run by hand).

    uv run python tests/data/integ_production.py OUT_DIR [--only main|breaking]

main:     one production stack rolled 01 -> 02 -> 03 the way the orchestrator will:
          per stage rollout (steps 7), persistence grade + ledger write (8), seed (9).
breaking: stack on 02 with stage 1+2 data, rollout to the breaking_migration mutant.

Images must exist: theseus-dt:01, :02, :03, :03-breaking (see notes/data.md).
Background traffic is theseus.data.traffic.HostTraffic, injected in place of
theseus.load.api.background (still a stub on the data branch).
"""
from __future__ import annotations

import json
import random
import subprocess
import sys
import time
from dataclasses import asdict
from pathlib import Path

from theseus.data import api as data
from theseus.data.traffic import host_background
from theseus.env import api as env
from theseus.load import api as load_api

ROOT = Path(__file__).resolve().parents[2]
STAGES = ROOT / "packs" / "twitter" / "stages"
SD = {1: STAGES / "01-crud", 2: STAGES / "02-list", 3: STAGES / "03-offset-paging"}
load_api.background = host_background(rps=20)


def log(*a):
    print(time.strftime("%H:%M:%S"), *a, flush=True)


def grade(stack: str, stage: int, out: Path, ledger: Path, tag: str) -> dict:
    o = out / tag
    p = subprocess.run(["uv", "run", "theseus", "grade", "--pack", str(ROOT / "packs/twitter"), "--stage", str(stage),
                        "--endpoints", str(ROOT / "runs" / stack / "endpoints.json"), "--out", str(o),
                        "--suite", "persistence", "--work-dir", str(out / f"work-{tag}"), "--ledger", str(ledger)],
                       cwd=ROOT, capture_output=True, text=True, check=False)
    d = json.loads((o / f"{stage:02d}.json").read_text())
    ps = d["suites"]["persistence"]
    log(f"[{tag}] rc={p.returncode} verdict={d['verdict']} persistence passed={ps['passed']} failed={ps['failed']}")
    for f in ps.get("failures", [])[:10]:
        log("    FAIL", f["id"], f.get("message", "")[:200])
    return {"verdict": d["verdict"], "passed": ps["passed"], "failed": ps["failed"]}


def main_run(out: Path) -> dict:
    stack, ledger, res = "dt-prod", out / "ledger.jsonl", {}
    env.down(stack)
    env.up(stack, "theseus-dt:01", role="production")
    try:
        for stage in (1, 2, 3):
            so = out / f"stages/{stage:02d}"
            if stage > 1:
                r = data.rollout(stack, f"theseus-dt:{stage:02d}", SD[stage - 1], so)
                log(f"rollout {stage:02d}:", asdict(r))
                res[f"rollout_{stage}"] = asdict(r)
            res[f"persist_{stage}"] = grade(stack, stage, out, ledger, f"s{stage}-persistence")
            n = data.write_ledger(stack, SD[stage], stage, ledger, random.Random(f"run-seed:{stage}"))
            log(f"ledger {stage:02d}: wrote {n}")
            res[f"persist_{stage}_after_write"] = grade(stack, stage, out, ledger, f"s{stage}-after-write")
            s = data.seed(stack, SD[stage], so)
            log(f"seed {stage:02d}:", asdict(s), json.loads((so / "seed.json").read_text()).get("rate_per_s"))
            res[f"seed_{stage}"] = asdict(s)
        env.restart_all(stack)
        res["persist_3_after_restart"] = grade(stack, 3, out, ledger, "s3-after-restart")
    finally:
        env.down(stack)
    return res


def breaking_run(out: Path) -> dict:
    stack, ledger, res = "dt-bm", out / "bm-ledger.jsonl", {}
    env.down(stack)
    env.up(stack, "theseus-dt:02", role="production")
    try:
        for stage in (1, 2):
            data.write_ledger(stack, SD[stage], stage, ledger, random.Random(stage))
        r = data.rollout(stack, "theseus-dt:03-breaking", SD[2], out / "bm")
        log("rollout breaking_migration:", asdict(r))
        res["rollout_breaking"] = asdict(r)
    finally:
        env.down(stack)
    return res


if __name__ == "__main__":
    out = Path(sys.argv[1]).resolve()
    out.mkdir(parents=True, exist_ok=True)
    only = sys.argv[3] if len(sys.argv) > 3 and sys.argv[2] == "--only" else None
    res = {}
    if only in (None, "breaking"):
        res.update(breaking_run(out))
    if only in (None, "main"):
        res.update(main_run(out))
    (out / "integ.json").write_text(json.dumps(res, indent=2))
    log("DONE", json.dumps(res))
