"""validate-pack's pure checks (no Docker)."""
from pathlib import Path

from theseus.load.spec import find_spec
from theseus.packloader import load_pack
from theseus.validate import judge
from theseus.validate.report import text
from theseus.validate.runner import _flake_report, _judge_mutant, summarize

PACK = Path(__file__).resolve().parents[2] / "packs" / "twitter"


def t(i, outcome="passed", suite="feature"):
    return {"id": i, "outcome": outcome, "suite": suite, "kind": "assertion"}


def test_caught_by_named_test():
    c = judge.classify_mutant(["01.security.sqli_body[*]"], [
        t("01.security.sqli_body[a]", "failed"), t("01.security.sqli_body[b]"), t("01.feature.x")])
    assert c["verdict"] == "pass"
    assert c["caught_by_tests"] == ["01.security.sqli_body[a]"]
    assert c["expected_but_passed"] == ["01.security.sqli_body[b]"]
    assert c["caught_elsewhere"] == [] and c["unmatched_globs"] == []


def test_brackets_are_literal():
    c = judge.classify_mutant(["01.x[a]"], [t("01.x[a]", "failed"), t("01.xa", "failed")])
    assert c["caught_by_tests"] == ["01.x[a]"] and c["caught_elsewhere"] == ["01.xa"]


def test_caught_elsewhere_only_is_a_warning():
    c = judge.classify_mutant(["01.feature.a"], [t("01.feature.a"), t("01.feature.b", "failed")])
    assert c["verdict"] == "warn" and c["caught_elsewhere"] == ["01.feature.b"]
    assert any("caught elsewhere" in w for w in c["warnings"])


def test_not_caught_and_unmatched_glob():
    c = judge.classify_mutant(["01.feature.gone"], [t("01.feature.a")])
    assert c["verdict"] == "fail" and c["unmatched_globs"] == ["01.feature.gone"]


def test_caught_by_step():
    assert judge.classify_mutant([], [t("02.feature.a")], "load", True)["verdict"] == "pass"
    assert judge.classify_mutant([], [t("02.feature.a")], "load", False)["verdict"] == "fail"
    assert judge.classify_mutant([], [t("02.feature.a", "failed")], "rollout", False)["verdict"] == "warn"


def _load(p95=2.0, err=0.0, chaos=None, met=True):
    checks = [{"name": "p95_ms", "value": p95, "limit": 50.0, "headroom": round((50 - p95) / 50, 4)},
              {"name": "error_rate", "value": err, "limit": 0.001, "headroom": round((0.001 - err) / 0.001, 4)}]
    return {"load": {"p95_ms": p95, "error_rate": err, "lost_writes": 0}, "thresholds_met": met,
            "extra": {"checks": checks, "foreign_ids": 0}}


def test_load_headroom():
    assert judge.load_checks(_load())[0] == []
    probs, s = judge.load_checks(_load(p95=40.0))
    assert probs and "headroom 20%" in probs[0] and s["min_headroom"] == 0.2
    assert judge.load_checks(None)[0] == ["no load result"]


def _doc(failed=0):
    s = {"passed": 10, "failed": failed, "critical_failed": 0,
         "failures": [{"id": "01.feature.a", "kind": "assertion"}] * failed}
    return {"deploy": {"clean": "healthy", "production": "rolled_out"}, "verdict": "pass" if not failed else "fail",
            "suites": {k: dict(s) for k in ("feature", "regression", "retirement", "security", "persistence")}}


def test_reference_checks():
    names = ("present", "agent", "freeze", "build", "clean_stack", "clean_suites", "rollout",
             "persistence", "seed", "load", "static", "checkpoint")
    steps = {"steps": [{"step": i, "name": name, "status": "ok"} for i, name in enumerate(names, 1)],
             "grader_errors": []}
    rollout = {"ok": True, "rolled_back": False, "errors": 0, "requests": 100, "traffic": "background"}
    r = judge.reference_checks(_doc(), steps, True, _load(), rollout, expect_background=True)
    assert r["ok"], r
    r = judge.reference_checks(_doc(), steps, True, _load(), None)
    assert not r["ok"] and "no rollout result" in r["problems"]
    r = judge.reference_checks(_doc(), steps, True, _load(), {**rollout, "requests": 0}, expect_background=True)
    assert not r["ok"] and "no background traffic observed during rollout" in r["problems"]
    r = judge.reference_checks(_doc(1), steps, True, _load(), None)
    assert not r["ok"] and any("feature: 1 failed" in p for p in r["problems"])
    steps["steps"][9]["status"] = "skipped"
    assert not judge.reference_checks(_doc(), steps, True, _load(), None)["ok"]


def test_configured_chaos_needs_threshold_measurement_and_successful_recovery():
    spec = find_spec(load_pack(PACK).stage(1).dir)
    assert spec is not None
    result = _load()
    result["extra"]["checks"][0]["limit"] = spec.p95_ms
    problems = judge.load_evidence_problems(result, spec)
    assert len(problems) == 2 and "chaos_error_rate" in problems[0]
    result["extra"]["checks"].append({"name": "chaos_error_rate", "limit": spec.chaos_error_rate, "value": 0.0})
    event = {"action": "kill_replica", "target": "app-1", "at_s": 60,
             "kill_s": 60, "kill_done_s": 60, "start_s": 80, "healthy_s": 81}
    result["extra"]["chaos_events"] = [event]
    assert judge.load_evidence_problems(result, spec)
    recovery = {"action": "kill_replica", "target": "app-1", "at_s": 60, "status": "recovered",
                "request_start_s": 81.1, "request_complete_s": 81.2, "recovery_s": 1.2}
    result["extra"]["chaos_recovery"] = [recovery]
    assert judge.load_evidence_problems(result, spec) == []
    recovery["request_start_s"] = 80.5
    assert judge.load_evidence_problems(result, spec)
    recovery["request_start_s"] = 81.1
    assert judge.load_evidence_problems(result, spec) == []
    event["kill_error"] = "Docker kill failed"
    assert any("kill and recovery" in problem for problem in judge.load_evidence_problems(result, spec))


def test_flakes():
    runs = [{"a": "passed", "b": "passed"}, {"a": "failed", "b": "passed"}, {"b": "passed"}]
    assert judge.flakes(runs) == [{"id": "a", "outcomes": ["passed", "failed", "missing"]}]
    rep = _flake_report({1: [{"run": i + 1, "outcomes": r} for i, r in enumerate(runs)]}, 3)
    assert rep["flaky"][0]["stage"] == 1 and rep["per_stage"]["01"]["runs"] == 3


def test_report_roundtrip():
    m = next(m for m in load_pack(PACK).mutants() if m.name == "trims_body")
    res = {"name": m.name, "base": m.base, "expect_failing": list(m.expect_failing), "expected_catcher": "tests",
           "tests": [t("01.feature.whitespace_preserved", "failed")]}
    rep = {"pack": "twitter", "stages": [1], "run_id": "vp-x", "reference": [], "errors": [],
           "mutants": [_judge_mutant(m, res, None)], "flake": None}
    summarize(rep)
    assert rep["ok"] and "trims_body" in text(rep)
    rep["mutants"].append(_judge_mutant(m, None, None))
    summarize(rep)
    assert not rep["ok"]

def test_mutant_infrastructure_error_does_not_count_as_a_catch():
    record = {**t("01.feature.a", "failed"), "kind": "error"}
    result = judge.classify_mutant(["01.feature.a"], [record])
    assert result["verdict"] == "fail" and not result["caught_by_tests"]


def test_validation_rejects_elsewhere_only_mutant_and_empty_repeats():
    report = {"mutants": [{"name": "elsewhere", "verdict": "warn"}],
              "flake": _flake_report({1: [
                  {"run": 1, "outcomes": {}}, {"run": 2, "outcomes": {}},
              ]}, 2)}
    summarize(report)
    assert not report["ok"] and len(report["failures"]) == 2


def test_redis_recovery_requires_both_types_of_evidence():
    spec = find_spec(load_pack(PACK).stage(19).dir)
    event = {"action": "stop_service", "target": "redis", "at_s": 50, "kill_s": 50,
             "kill_done_s": 51, "start_s": 66, "healthy_s": 67}
    recovery = dict(event, status="recovered", request_start_s=67.1, request_complete_s=67.2, recovery_s=1.2)
    result = {"extra": {"chaos_events": [event], "chaos_recovery": [recovery]}}
    assert len([p for p in judge.load_evidence_problems(result, spec) if "Redis outage" in p]) == 2
    recovery["redis_outage"] = {"authenticated_requests": 10, "session_unavailable": 10,
                                "anonymous_requests": 3, "anonymous_successes": 3}
    assert not any("Redis outage" in p for p in judge.load_evidence_problems(result, spec))
