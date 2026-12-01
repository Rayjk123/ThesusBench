"""Pure checks for validate-pack: no Docker, only results files and dicts.

Test records are the grader's per-test records (`results/NN.tests.json`):
``{"id", "suite", "outcome": passed|failed|skipped, "kind"?, "message"?, ...}``.
"""
from __future__ import annotations

from collections.abc import Iterable, Sequence
from typing import Any

from theseus.packloader import glob_match

HEADROOM = 0.30          # load thresholds must be met with at least 30% to spare
CLEAN = ("feature", "regression", "retirement", "security")
ALL_SUITES = (*CLEAN, "persistence")


# ----------------------------------------------------------------------------- mutants
def classify_mutant(expect_failing: Sequence[str], tests: Iterable[dict[str, Any]],
                    caught_by: str | None = None, extra_caught: bool | None = None) -> dict[str, Any]:
    """Which tests caught the mutant, against what mutants.yaml expects.

    verdict:
      * ``pass``  caught by at least one test its globs name (or, for ``caught_by:
        load|rollout``, by that step);
      * ``warn``  caught, but only by tests it doesn't name ("caught elsewhere");
      * ``fail``  not caught at all.
    """
    tests = list(tests)
    ids = [t["id"] for t in tests]
    failed = {t["id"] for t in tests if t["outcome"] == "failed"}
    expected = {i for i in ids if any(glob_match(g, i) for g in expect_failing)}
    named = sorted(failed & expected)
    elsewhere = sorted(failed - expected)
    out: dict[str, Any] = {
        "caught_by_tests": named,
        "expected_but_passed": sorted(expected - failed),
        "caught_elsewhere": elsewhere,
        "unmatched_globs": [g for g in expect_failing if not any(glob_match(g, i) for i in ids)],
        "failure_kinds": {t["id"]: t.get("kind") for t in tests if t["outcome"] == "failed"},
    }
    warnings: list[str] = []
    if caught_by:
        ok = bool(extra_caught)
        out["caught_by_step"] = caught_by if ok else None
        verdict = "pass" if ok else ("warn" if failed else "fail")
        if not ok and failed:
            warnings.append(f"not caught by {caught_by}, but caught elsewhere by {len(failed)} test(s)")
    elif named:
        verdict = "pass"
    elif elsewhere:
        verdict = "warn"
        warnings.append(f"caught elsewhere only: {', '.join(elsewhere[:5])}"
                        + (f" (+{len(elsewhere) - 5})" if len(elsewhere) > 5 else ""))
    else:
        verdict = "fail"
    if out["unmatched_globs"]:
        warnings.append(f"expect_failing globs that match no selected test: {out['unmatched_globs']}")
    out["verdict"] = verdict
    out["warnings"] = warnings
    return out


# ----------------------------------------------------------------------------- references
def load_checks(result: dict[str, Any] | None, headroom: float = HEADROOM) -> tuple[list[str], dict[str, Any]]:
    """Problems with a load `result.json` for a reference, and a summary."""
    if result is None:
        return ["no load result"], {}
    extra = result.get("extra") or {}
    checks = extra.get("checks") or []
    summary = {"load": result.get("load"), "thresholds_met": result.get("thresholds_met"),
               "reruns": result.get("reruns"), "checks": checks,
               "foreign_ids": extra.get("foreign_ids")}
    problems = []
    if not result.get("thresholds_met"):
        problems.append("load thresholds not met")
    for c in checks:
        h = c.get("headroom")
        if h is None:
            problems.append(f"load {c['name']}: no value (no requests in the window?)")
        elif h < headroom:
            problems.append(f"load {c['name']}: {c['value']} vs limit {c['limit']}: headroom "
                            f"{h:.0%} < {headroom:.0%}")
    lw = (result.get("load") or {}).get("lost_writes")
    if lw:
        problems.append(f"load: {lw} lost writes")
    if extra.get("foreign_ids"):
        problems.append(f"load touched {extra['foreign_ids']} ids it did not create")
    hs = [c["headroom"] for c in checks if c.get("headroom") is not None]
    summary["min_headroom"] = min(hs) if hs else None
    return problems, summary


def reference_checks(doc: dict[str, Any] | None, steps: dict[str, Any] | None, has_load: bool,
                     load_result: dict[str, Any] | None, rollout: dict[str, Any] | None,
                     headroom: float = HEADROOM) -> dict[str, Any]:
    """A reference stage must pass every suite 100%, deploy cleanly and meet load with headroom."""
    problems: list[str] = []
    warnings: list[str] = []
    out: dict[str, Any] = {}
    if doc is None:
        return {"ok": False, "problems": ["no results file"], "warnings": []}
    dep = doc.get("deploy") or {}
    if dep.get("clean") != "healthy":
        problems.append(f"clean deploy: {dep.get('clean')}")
    if dep.get("production") != "rolled_out":
        problems.append(f"production deploy: {dep.get('production')}")
    suites = {}
    for name, s in (doc.get("suites") or {}).items():
        suites[name] = {"passed": s["passed"], "failed": s["failed"], "skipped": s.get("skipped", 0)}
        if s["failed"]:
            ids = [f"{f['id']} ({f['kind']})" for f in s.get("failures", [])]
            problems.append(f"{name}: {s['failed']} failed: {', '.join(ids[:8])}")
    for name in CLEAN:
        if name not in suites:
            warnings.append(f"suite {name} not run")
    if "persistence" not in suites:
        problems.append("persistence not graded")
    out["suites"] = suites
    if doc.get("verdict") != "pass":
        problems.append(f"stage verdict {doc.get('verdict')}")
    st = (steps or {}).get("steps") or []
    bad = [f"step {e['step']} {e['name']}: {e['status']}" + (f" ({e.get('message', '')[:200]})" if e.get("message")
                                                             else "")
           for e in st if e["status"] != "ok"]
    problems += bad
    if (steps or {}).get("grader_errors"):
        problems.append(f"grader errors: {steps['grader_errors'][:3]}")
    if has_load:
        lp, ls = load_checks(load_result, headroom)
        problems += lp
        out["load"] = ls
    if rollout is not None:
        out["rollout"] = {k: rollout.get(k) for k in ("ok", "rolled_back", "requests", "errors", "error_rate",
                                                      "traffic", "first_deploy")}
        if rollout.get("errors"):
            warnings.append(f"reference rollout had {rollout['errors']} error(s) of {rollout.get('requests')}")
        if not rollout.get("first_deploy") and rollout.get("traffic") != "background":
            warnings.append(f"rollout traffic: {rollout.get('traffic')}")
    out.update(ok=not problems, problems=problems, warnings=warnings)
    return out


# ----------------------------------------------------------------------------- flakes
def flakes(runs: Sequence[dict[str, str]]) -> list[dict[str, Any]]:
    """Tests whose outcome differs between runs. Each run maps test id -> outcome;
    a test missing from a run counts as outcome ``missing``."""
    ids = sorted(set().union(*runs)) if runs else []
    out = []
    for i in ids:
        outcomes = [r.get(i, "missing") for r in runs]
        if len(set(outcomes)) > 1:
            out.append({"id": i, "outcomes": outcomes})
    return out


def outcomes(tests: Iterable[dict[str, Any]], suites: Sequence[str] = CLEAN) -> dict[str, str]:
    return {t["id"]: t["outcome"] for t in tests if t.get("suite") in suites}
