"""Per-test records -> results/NN.json (schemas/results.schema.json)."""
from __future__ import annotations

import json
from collections.abc import Iterable
from pathlib import Path
from typing import Any

import jsonschema

from theseus.grader.selection import CLEAN_SUITES, RESULT_SUITES

REPO_ROOT = Path(__file__).resolve().parents[2]
RESULTS_SCHEMA = REPO_ROOT / "schemas" / "results.schema.json"
KINDS = ("assertion", "contract", "error", "timeout")

# Proposed pass rule from the spec ("Results and pass rules").
MIN_PASS_RATE = {"feature": 0.90, "regression": 0.95, "retirement": 1.0, "persistence": 1.0}


def is_security_test(test_id: str) -> bool:
    return test_id.partition(".")[2].startswith("security.")


def schema() -> dict[str, Any]:
    return json.loads(RESULTS_SCHEMA.read_text())


def validate(doc: dict[str, Any]) -> None:
    jsonschema.validate(doc, schema(), cls=jsonschema.Draft202012Validator)


def merge_records(records: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    """Fold per-phase or per-batch records into one per test id (worst outcome wins)."""
    rank = {"passed": 0, "skipped": 1, "failed": 2}
    out: dict[str, dict[str, Any]] = {}
    for r in records:
        cur = out.get(r["id"])
        if cur is None or rank[r["outcome"]] > rank[cur["outcome"]]:
            out[r["id"]] = dict(r)
    return sorted(out.values(), key=lambda r: r["id"])


def suite_summary(tests: list[dict[str, Any]]) -> dict[str, Any]:
    s: dict[str, Any] = {"passed": 0, "failed": 0, "skipped": 0, "critical_failed": 0, "failures": []}
    for t in tests:
        s[t["outcome"]] += 1
        if t["outcome"] == "skipped" and t["suite"] == "regression" and is_security_test(t["id"]):
            s["security_skipped"] = s.get("security_skipped", 0) + 1
        if t["outcome"] == "failed":
            if t.get("critical"):
                s["critical_failed"] += 1
            f = {"id": t["id"], "kind": t.get("kind") or "error"}
            if t.get("message"):
                f["message"] = t["message"]
            s["failures"].append(f)
    return s


def security_evidence_errors(selected: Iterable[dict[str, Any]], tests: Iterable[dict[str, Any]]) -> list[str]:
    outcomes = {t["id"]: t["outcome"] for t in tests if not t.get("missing")}
    errors = []
    for test in selected:
        test_id = test["id"]
        if is_security_test(test_id):
            outcome = outcomes.get(test_id, "missing")
            if outcome in ("skipped", "missing"):
                errors.append(f"security test {test_id}: {outcome} result")
    return errors


def evidence_problems(doc: dict[str, Any], steps: Iterable[dict[str, Any]], *,
                      require_seed: bool, require_load: bool) -> list[str]:
    """Minimum evidence for a complete lifecycle result, shared with pack validation."""
    required = {
        1: "present", 2: "agent", 3: "freeze", 4: "build", 5: "clean_stack",
        6: "clean_suites", 7: "rollout", 8: "persistence", 12: "checkpoint",
    }
    if require_seed:
        required[9] = "seed"
    if require_load:
        required[10] = "load"
    by_step = {entry["step"]: entry for entry in steps}
    problems = []
    for number, name in sorted(required.items()):
        entry = by_step.get(number, {})
        if entry.get("name") != name or entry.get("status") != "ok":
            problems.append(f"step {number} {name}: {entry.get('status', 'missing')}")
    suites = doc.get("suites", {})
    for name in (*CLEAN_SUITES, "persistence"):
        if name not in suites:
            problems.append(f"suite {name} not graded")
    feature = suites.get("feature", {})
    if feature.get("passed", 0) + feature.get("failed", 0) == 0:
        problems.append("no feature tests recorded")
    if require_load and not {"p95_ms", "error_rate", "lost_writes"} <= (doc.get("load") or {}).keys():
        problems.append("no complete load result")
    if require_seed and require_load and doc.get("pack") == "twitter" and doc.get("stage") == 18:
        delivery = doc.get("delivery") or {}
        if (delivery.get("sampled") != 5 or delivery.get("deadline_ms") != 5000
                or not isinstance(delivery.get("passed"), bool)
                or delivery["passed"] != (delivery.get("timely") == 5)):
            problems.append("incomplete celebrity delivery result")
    return problems


def _functional(doc: dict[str, Any], errors: list[str], require_production: bool) -> str:
    if errors:
        return "error"
    suites = doc["suites"]
    security = suites.get("security", {})
    regression = suites.get("regression", {})
    if (security.get("skipped") or regression.get("security_skipped")
            or security.get("security_missing") or regression.get("security_missing")):
        return "error"
    if doc["deploy"].get("clean") != "healthy":
        return "fail"
    if require_production and doc["deploy"].get("production") != "rolled_out":
        return "fail"
    if doc["deploy"].get("production") in ("rolled_back", "build_failed"):
        return "fail"
    if security.get("failed") or any(is_security_test(f["id"]) for f in regression.get("failures", [])):
        return "fail"
    for name, s in suites.items():
        if s.get("critical_failed", 0) > 0:
            return "fail"
        ran = s["passed"] + s["failed"]
        need = MIN_PASS_RATE.get(name)
        if need is not None and ran and s["passed"] / ran < need:
            return "fail"
    if (doc.get("delivery") or {}).get("passed") is False:
        return "fail"
    lw = (doc.get("load") or {}).get("lost_writes")
    if lw:
        return "fail"
    return "pass"


def _performance(load: dict[str, Any] | None) -> str:
    if load is None:
        return "not_run"
    if load.get("verification_error"):
        return "error"
    if load.get("unverified_writes") or load.get("error_rate", 0) >= 1:
        return "fail"
    if not isinstance(load.get("thresholds_met"), bool):
        return "error"
    return "pass" if load["thresholds_met"] else "fail"


def apply_verdict(doc: dict[str, Any], errors: list[str], *, require_production: bool = False) -> None:
    """Score new evidence. Reports read archived verdicts without recomputing them."""
    doc.pop("stretch", None)  # Regrading invalidates any prior bonus.
    functional = _functional(doc, errors, require_production)
    performance = _performance(doc.get("load"))
    doc["functional_verdict"] = functional
    doc["performance_verdict"] = performance
    if "error" in (functional, performance):
        doc["verdict"] = "error"
    elif "fail" in (functional, performance):
        doc["verdict"] = "fail"
    else:
        doc["verdict"] = "pass"


def verdict(doc: dict[str, Any], errors: list[str]) -> str:
    """Pure verdict helper for stage callers and standalone suite grading."""
    result = doc.copy()
    apply_verdict(result, errors)
    return result["verdict"]


def build(
    *,
    stage: int,
    tests: list[dict[str, Any]],
    suites_run: Iterable[str],
    pack: str | None = None,
    commit: str = "unknown",
    deploy: dict[str, Any] | None = None,
    errors: list[str] | None = None,
    existing: dict[str, Any] | None = None,
    selected: Iterable[dict[str, Any]] = (),
) -> dict[str, Any]:
    """Build a results document. ``existing`` (a previous results/NN.json) keeps its
    suites that weren't run this time, and its non-suite sections."""
    errors = list(errors or [])
    tests = merge_records(tests)
    doc: dict[str, Any] = dict(existing or {})
    doc["stage"] = stage
    if pack:
        doc["pack"] = pack
    if commit != "unknown" or "commit" not in doc:
        doc["commit"] = commit
    dep = dict(doc.get("deploy") or {})
    dep.update(deploy or {})
    dep.setdefault("clean", "healthy")
    doc["deploy"] = dep
    suites = dict(doc.get("suites") or {})
    reported = {t["id"] for t in tests if not t.get("missing")}
    missing_security = [t for t in selected if is_security_test(t["id"]) and t["id"] not in reported]
    for name in suites_run:
        suites[name] = suite_summary([t for t in tests if t["suite"] == name])
        missing = sum(t["result_suite"] == name for t in missing_security)
        if missing:
            suites[name]["security_missing"] = missing
    doc["suites"] = {k: suites[k] for k in RESULT_SUITES if k in suites}
    doc["contract_violations"] = sum(
        1 for s in doc["suites"].values() for f in s.get("failures", []) if f["kind"] == "contract"
    )
    apply_verdict(doc, errors)
    validate(doc)
    return doc


def write(doc: dict[str, Any], out_dir: Path, tests: list[dict[str, Any]] | None = None,
          errors: list[str] | None = None) -> Path:
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    p = out_dir / f"{doc['stage']:02d}.json"
    p.write_text(json.dumps(doc, indent=2, ensure_ascii=False) + "\n")
    if tests is not None:
        side = out_dir / f"{doc['stage']:02d}.tests.json"
        prev: list[dict[str, Any]] = []
        if side.exists():
            try:
                prev = json.loads(side.read_text()).get("tests", [])
            except ValueError:
                prev = []
        run_suites = {t["suite"] for t in tests}
        kept = [t for t in prev if t.get("suite") not in run_suites]
        side.write_text(json.dumps({"tests": sorted(kept + merge_records(tests), key=lambda t: t["id"]),
                                    "errors": errors or []}, indent=2, ensure_ascii=False) + "\n")
    return p


def load_existing(out_dir: Path, stage: int) -> dict[str, Any] | None:
    p = Path(out_dir) / f"{stage:02d}.json"
    if not p.exists():
        return None
    try:
        return json.loads(p.read_text())
    except ValueError:
        return None
