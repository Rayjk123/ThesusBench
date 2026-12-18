"""Controls for new grading rules, using the actual result schema and threshold calculator."""
from pathlib import Path

import pytest

from theseus.grader import results
from theseus.load.api import LoadResult
from theseus.load.runner import analyse
from theseus.load.spec import LoadSpec, find_spec
from theseus.load.windows import Raw
from theseus.orchestrator.infra import infra_md
from theseus.packloader import load_pack
from theseus.validate.judge import load_checks


def submission():
    return results.build(stage=1, tests=[{
        "id": "01.feature.create", "suite": "feature", "outcome": "passed",
    }], suites_run=["feature"], deploy={"clean": "healthy", "production": "rolled_out"})


@pytest.mark.parametrize(("changes", "functional", "performance", "overall"), [
    ({}, "pass", "pass", "pass"),
    ({"thresholds_met": False}, "pass", "fail", "fail"),
    ({"error_rate": 1}, "pass", "fail", "fail"),
    ({"unverified_writes": 2}, "pass", "fail", "fail"),
    ({"lost_writes": 1}, "fail", "pass", "fail"),
    ({"lost_writes": 1, "unverified_writes": 2}, "fail", "fail", "fail"),
    ({"verification_error": True, "unverified_writes": 1}, "pass", "error", "error"),
])
def test_distinguish_grading_outcomes(changes, functional, performance, overall):
    doc = submission()
    doc["load"] = LoadResult(1, 0, None, 0, True).as_results() | changes
    results.apply_verdict(doc, [], require_production=True)
    results.validate(doc)
    assert (doc["functional_verdict"], doc["performance_verdict"], doc["verdict"]) == (
        functional, performance, overall,
    )
    assert results.verdict(doc, []) == overall


def test_measurement_must_not_hide_functional_failure():
    doc = submission()
    assert doc["performance_verdict"] == "not_run"
    doc["deploy"]["production"] = "rolled_back"
    doc["load"] = LoadResult(1, 0, None, 0, True).as_results()
    results.apply_verdict(doc, [])
    assert doc["functional_verdict"] == doc["verdict"] == "fail"
    assert doc["performance_verdict"] == "pass"


@pytest.mark.parametrize(("suite", "test_id", "outcome", "expected"), [
    ("security", "02.security.check", "passed", "pass"),
    ("security", "02.security.check", "failed", "fail"),
    ("security", "02.security.check", "skipped", "error"),
    ("regression", "01.security.check", "passed", "pass"),
    ("regression", "01.security.check", "failed", "fail"),
    ("regression", "01.security.check", "skipped", "error"),
    ("regression", "01.feature.check", "failed", "pass"),
    ("regression", "01.feature.check", "skipped", "pass"),
])
def test_security_gates_survive_persistence_grading(suite, test_id, outcome, expected):
    tests = [{"id": f"01.feature.pass_{i}", "suite": "regression", "outcome": "passed"}
             for i in range(20)]
    tests.append({"id": test_id, "suite": suite, "outcome": outcome,
                  "kind": "assertion", "critical": False})
    doc = results.build(stage=2, tests=tests, suites_run=["security", "regression"])
    assert doc["functional_verdict"] == expected
    combined = results.build(stage=2, tests=[], suites_run=["persistence"], existing=doc)
    assert combined["verdict"] == expected


@pytest.mark.parametrize(("latency", "expected"), [(5, "pass"), (101, "fail")])
def test_slow_service_even_when_every_response_is_correct(latency, expected):
    spec = LoadSpec(Path("."), "stub.js", 10, 2, 0, {"get": 1}, p95_ms=100, error_rate=0.001)
    raw = Raw(t0_ms=0)
    raw.records = [{"t": 100 * i, "n": "get", "d": latency, "s": 200, "ok": 1} for i in range(20)]
    measurement = analyse(raw, spec, [], False)
    doc = submission()
    doc["load"] = LoadResult(latency, 0, None, 0, measurement["thresholds_met"]).as_results()
    results.apply_verdict(doc, [])
    assert doc["functional_verdict"] == "pass"
    assert doc["performance_verdict"] == doc["verdict"] == expected


def test_verification_errors_invalidate_reference_evidence():
    load = LoadResult(1, 0, None, 0, True, verification_error=True, unverified_writes=2)
    problems, _ = load_checks({"load": load.as_results(), "thresholds_met": True, "extra": {}})
    assert "load: 2 unverified writes" in problems
    assert "load: write verification unavailable" in problems


def test_operational_contract_visible_to_candidate():
    root = Path(__file__).resolve().parents[2] / "packs/twitter"
    guide = infra_md(root)
    assert "180 seconds" in guide and "120 seconds per replica" in guide
    pack = load_pack(root)
    for stage in pack.stages:
        ticket = pack.render_ticket(stage.number)
        spec = find_spec(stage.dir)
        assert f"{spec.duration_s:g} seconds including {spec.warmup_s:g} seconds" in ticket
        assert ("10-second HTTP timeout" in ticket) == spec.lost_writes
        assert ("Three 404s" in ticket and "unverified" in ticket) == spec.lost_writes
