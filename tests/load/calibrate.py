"""Calibration driver: build a reference (or mutant), bring up an ld-* stack, seed it,
run the stage's load with theseus.load.api.run, print the per-window numbers, take it down.

    uv run python -m tests.load.calibrate --stage 1
    uv run python -m tests.load.calibrate --stage 2 --mutant no_index
    uv run python -m tests.load.calibrate --stage 1 --mutant in_memory_store --keep
"""
from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import tempfile
import time
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
PACK = ROOT / "packs" / "twitter"
STAGES = {1: "01-crud", 2: "02-list", 3: "03-offset-paging"}
SEED = {1: 10_000, 2: 100_000, 3: 100_000}


def image_for(stage: int, mutant: str | None) -> str:
    from theseus.env import api as env
    if mutant is None:
        tag = f"ld-ref:{stage:02d}"
        env.build_image(PACK / "reference" / f"{stage:02d}", tag)
        return tag
    m = next(m for m in yaml.safe_load((PACK / "mutants" / "mutants.yaml").read_text()) if m["name"] == mutant)
    work = Path(tempfile.mkdtemp(prefix=f"ld-{mutant}-"))
    shutil.copytree(PACK / "reference" / m["base"], work / "app")
    subprocess.run(["git", "apply", str(PACK / "mutants" / f"{mutant}.patch")], cwd=work / "app", check=True)
    tag = f"ld-mut:{mutant}"
    env.build_image(work / "app", tag)
    return tag


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--stage", type=int, required=True)
    ap.add_argument("--mutant")
    ap.add_argument("--stack")
    ap.add_argument("--seed", type=int)
    ap.add_argument("--no-chaos", action="store_true")
    ap.add_argument("--keep", action="store_true", help="leave the stack up")
    ap.add_argument("--reuse", action="store_true", help="stack already up and seeded")
    ap.add_argument("--out")
    ap.add_argument("--pg-cpus", type=float, help="docker update --cpus on postgres (proposal check)")
    a = ap.parse_args()
    from theseus.env import api as env
    from theseus.load import api as load
    from tests.load.seed import seed

    stack = a.stack or f"ld-s{a.stage}{'-' + a.mutant.replace('_', '')[:10] if a.mutant else ''}"
    out = Path(a.out or ROOT / "runs" / "_load" / f"{stack}-{time.strftime('%H%M%S')}")
    t = time.monotonic()
    if not a.reuse:
        image = image_for(a.stage, a.mutant)
        env.up(stack, image, role="production")
        n = a.seed if a.seed is not None else SEED[a.stage]
        got = seed(env.endpoints(stack)["lb"], n)
        print(f"[{time.monotonic() - t:.0f}s] up + seeded {got}/{n}", flush=True)
    if a.pg_cpus:
        from theseus.env import dockercli as d
        d.run(["update", "--cpus", str(a.pg_cpus), d.container_name(stack, "postgres")])
    try:
        r = load.run(stack, PACK / "stages" / STAGES[a.stage], out, chaos=not a.no_chaos)
        print(json.dumps({"load": r.as_results(), "thresholds_met": r.thresholds_met, "reruns": r.reruns,
                          "checks": r.extra["checks"],
                          "steady": {k: v for k, v in r.extra["windows"]["steady"].items()},
                          "chaos": r.extra["windows"]["chaos"],
                          "chaos_events": r.extra["chaos_events"],
                          "lost_writes": r.extra["lost_writes"],
                          "dropped": r.extra["dropped_iterations"]}, indent=1))
        print(f"[{time.monotonic() - t:.0f}s] out: {out}")
    finally:
        if not a.keep:
            env.down(stack)


if __name__ == "__main__":
    main()
