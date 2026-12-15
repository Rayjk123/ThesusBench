"""Reconstruct the Twitter Stages 1–5 release gate from CI evidence."""

from __future__ import annotations

import argparse
import json
import re
from pathlib import Path
from typing import Any

from theseus.data.seed import find_spec as find_seed_spec
from theseus.load.spec import find_spec as find_load_spec
from theseus.orchestrator.lifecycle import horizon
from theseus.orchestrator.provenance import inputs
from theseus.packloader import load_pack
from theseus.validate import judge

PACK = Path(__file__).resolve().parents[1] / "packs" / "twitter"
STAGES = list(range(1, 6))


def read(path: Path) -> dict[str, Any]:
    doc = json.loads(path.read_text())
    if not isinstance(doc, dict):
        raise TypeError("expected a JSON object")
    return doc


def verify_oracle(validation: dict[str, Any], pack: Any) -> list[str]:
    problems = []
    flake = validation["flake"]
    rows = flake["per_stage"]
    if (flake["repeat"] != 3 or flake["flaky"] or set(rows) != {f"{n:02d}" for n in STAGES}
            or any(r["runs"] != 3 or r["tests"] <= 0 or r["flaky"] or r["always_failed"] or r["errors"]
                   for r in rows.values())):
        problems.append("Clean-stack repeat gate failed.")

    required = {m.name: m for m in pack.mutants() if int(m.base) in STAGES}
    rows = validation["mutants"]
    if len(rows) != len(required) or {r["name"] for r in rows} != set(required):
        problems.append("Required mutant coverage is incomplete.")
    else:
        for row in rows:
            mut = required[row["name"]]
            if mut.caught_by:
                caught = row.get("caught_by_step") == mut.caught_by and row[mut.caught_by]["caught"] is True
            else:
                caught = bool(row.get("caught_by_tests"))
            if row["verdict"] != "pass" or row["base"] != mut.base or not caught:
                problems.append("Declared mutant catch gate failed.")
                break
    return problems


def verify_trial(root: Path, release_id: str, trial: int) -> tuple[int, dict[str, Any], list[str]]:
    suffix = f"-{trial}" if trial > 1 else ""
    rid = f"rn-{release_id}{suffix}" if trial > 1 else f"vp-{release_id}-ref"
    vid = f"vp-{release_id}{suffix}"
    run = root / rid
    problems = []
    pack = load_pack(PACK)
    metadata = read(run / "run.json")
    validation = read(root / vid / "validate" / "report.json")
    observed_inputs = metadata.get("inputs") or {}
    if (metadata.get("agent") != "reference" or metadata.get("run") != rid or metadata.get("pack") != pack.id
            or metadata.get("stages") != STAGES or metadata.get("from") is not None
            or metadata.get("official") is not True or metadata.get("seed") != 0
            or metadata.get("interrupted") or not metadata.get("finished")):
        problems.append("Reference trajectory metadata is incomplete.")
    if (validation.get("run_id") != vid or validation.get("pack") != pack.id or validation.get("stages") != STAGES
            or validation.get("reference_inputs") != observed_inputs or not validation.get("finished")
            or validation.get("headroom_required") != judge.HEADROOM or validation.get("errors")
            or validation.get("failures") or validation.get("ok") is not True):
        problems.append("Pack validation summary failed its checks.")

    refs = {r["stage"]: r for r in validation["reference"]}
    verdicts = {}
    for n in STAGES:
        key = f"{n:02d}"
        stage = pack.stage(n).dir
        doc = read(run / "results" / f"{key}.json")
        steps = read(run / "stages" / key / "steps.json")
        load = read(run / "stages" / key / "load" / "result.json")
        checkpoint = read(run / "checkpoints" / key / "checkpoint.json")
        spec = find_load_spec(stage)
        # CI exports rollout measurements in the validator summary and keeps raw traces private.
        ref = judge.reference_checks(
            doc, steps, spec is not None, load, refs[n].get("rollout"),
            has_seed=find_seed_spec(stage) is not None, load_spec=spec, expect_background=n > 1,
        )
        verdicts[n] = doc["verdict"]
        if not ref["ok"] or not refs[n]["ok"]:
            problems.append(f"Stage {n} reference gate failed.")
        if (doc.get("stage") != n or doc.get("pack") != pack.id or not doc.get("commit")
                or not steps.get("submission_image_id") or checkpoint.get("stage") != n
                or checkpoint.get("run") != rid or not checkpoint.get("image")
                or checkpoint.get("inputs") != observed_inputs or checkpoint.get("evidence_validated") is not True):
            problems.append(f"Stage {n} checkpoint or submission provenance is incomplete.")
    score = horizon(verdicts, STAGES[0])
    if (score != STAGES[-1] or metadata.get("horizon") != score
            or metadata.get("verdicts") != {f"{n:02d}": v for n, v in verdicts.items()}):
        problems.append("Reference horizon gate failed.")
    if trial == 1:
        problems.extend(verify_oracle(validation, pack))
    return score, observed_inputs, problems


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("evidence_root", type=Path, help="artifact directory containing the vp- and rn- folders")
    parser.add_argument("release_id", help="the ID originally passed to check-release.sh")
    args = parser.parse_args()
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,21}", args.release_id):
        parser.error("invalid release ID")

    expected = inputs(PACK)
    ok = True
    first_inputs = None
    for trial in range(1, 4):
        try:
            score, observed, problems = verify_trial(args.evidence_root, args.release_id, trial)
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            print(f"Trial {trial}: missing, invalid, or incomplete evidence.")
            ok = False
            continue
        if any(observed.get(k) != expected[k] for k in ("pack_sha256", "harness_sha256")):
            problems.append("Source input digests do not match the frozen checkout.")
        if first_inputs is None:
            first_inputs = observed
        if observed != first_inputs:
            problems.append("Reference trials used differing inputs or runtimes.")
        print(f"Trial {trial}: horizon {score}/{STAGES[-1]}.")
        for problem in problems:
            print(f"  {problem}")
        ok &= not problems
    print("Release validation passed." if ok else "Release validation did not pass.")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
