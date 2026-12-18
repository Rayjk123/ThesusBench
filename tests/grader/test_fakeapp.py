"""Layer 2, G3/G4: the whole grader (theseus grade) against a fake app with
switchable bugs, a fake clock admin and a fake env adapter."""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import httpx
import pytest

from grader_paths import ROOT, SAMPLEPACK
from theseus.grader import results as res

pytestmark = pytest.mark.timeout(300)


def by_id(o):
    return {t["id"]: t for t in o.tests}


def failures(o):
    return {f["id"]: f["kind"] for s in o.doc["suites"].values() for f in s.get("failures", [])}


def test_clean_app_passes_every_stage(grade_fake, fake):
    for stage in (1, 2, 3, 4):
        o = grade_fake(stage)
        assert o.errors == []
        assert o.doc["verdict"] == "pass", failures(o)
        assert o.doc["contract_violations"] == 0
        assert o.doc["suites"]["feature"]["passed"] > 0
    # stage 4 regression excludes exactly the retired offset tests, and runs the retirement test
    ids = set(by_id(o))
    assert not [i for i in ids if i.startswith("03.feature.offset_")]
    assert "03.retirement.offset_rejected" not in ids and "04.retirement.offset_rejected" in ids
    assert by_id(o)["04.retirement.offset_rejected"]["suite"] == "retirement"


# bug -> {test id: expected kind}; every listed test must fail with that kind
BUGS = {
    "wrong_status": {"01.feature.create_message": "assertion", "01.feature.whitespace_preserved": "assertion"},
    "extra_field": {"01.feature.create_message": "contract", "01.feature.get_message": "contract"},
    "missing_field": {"01.feature.create_message": "contract", "01.security.sqli_body[or_true]": "contract"},
    "missing_header": {"01.feature.create_message": "contract", "01.feature.location_header": "contract"},
    "stack_trace_500": {"01.security.no_error_leaks": "assertion"},
    "slow": {"01.feature.get_message": "timeout", "01.feature.get_missing": "timeout"},
}


@pytest.mark.parametrize("bug", sorted(BUGS))
def test_each_bug_gives_the_right_failure_kind(grade_fake, bug):
    o = grade_fake(1, bugs=[bug], timeout_s=1 if bug == "slow" else 30)
    got = failures(o)
    for tid, kind in BUGS[bug].items():
        assert got.get(tid) == kind, (tid, got)
    # contract violations are reported apart from assertion failures
    n_contract = sum(1 for k in got.values() if k == "contract")
    assert o.doc["contract_violations"] == n_contract
    if bug in ("extra_field", "missing_field", "missing_header"):
        assert n_contract > 0
        assert "assertion" not in got.values()
    else:
        assert n_contract == 0
    assert o.doc["verdict"] == "fail"
    if bug in ("wrong_status", "stack_trace_500"):
        crit = o.doc["suites"]["feature" if bug == "wrong_status" else "security"]["critical_failed"]
        assert crit == 1


def test_contract_messages_explain_the_violation(grade_fake):
    o = grade_fake(1, bugs=["extra_field"], suites=["feature"])
    m = next(f["message"] for f in o.doc["suites"]["feature"]["failures"] if f["id"] == "01.feature.create_message")
    assert "internal_score" in m and "Additional properties" in m
    o = grade_fake(1, bugs=["missing_field"], suites=["feature"])
    m = next(f["message"] for f in o.doc["suites"]["feature"]["failures"] if f["id"] == "01.feature.create_message")
    assert "created_at" in m and "required" in m


def test_unreachable_app_is_error_kind(grade_fake, fake, tmp_path):
    ep = json.loads(fake.endpoints_path.read_text())
    ep["lb"] = "http://127.0.0.1:9"
    ep["replicas"] = {"app-1": "http://127.0.0.1:9", "app-2": "http://127.0.0.1:9"}
    bad = tmp_path / "bad-endpoints.json"
    bad.write_text(json.dumps(ep))
    from theseus.grader.runner import grade

    o = grade(SAMPLEPACK, 1, bad, tmp_path / "out", suites=["feature"],
              env_adapter="tests.grader.fakeapp.adapter:FakeEnvAdapter", work_dir=tmp_path / "w")
    kinds = set(failures(o).values())
    assert kinds == {"error"}
    res.validate(json.loads(o.results_path.read_text()))


def test_needs_empty_sees_empty_dataset_after_parallel_batch_wrote_1000(grade_fake, fake):
    # Run 1: the parallel batch (4 xdist workers) writes 1,000 messages.
    o = grade_fake(2, suites=["feature"])
    t = by_id(o)
    assert all(t[f"02.feature.bulk_write[chunk{i}]"]["outcome"] == "passed" for i in range(4))
    assert {t[f"02.feature.bulk_write[chunk{i}]"]["batch"] for i in range(4)} == {"parallel"}
    assert len(fake.state.messages) >= 1000
    # Run 2: the needs_empty batch runs first, restoring "empty" before its test.
    o = grade_fake(2, suites=["feature"])
    assert by_id(o)["02.feature.list_empty"]["outcome"] == "passed", failures(o)
    assert by_id(o)["02.feature.list_empty"]["batch"] == "needs_empty"
    restores = [e for e in fake.state.events if e["event"] == "restore"]
    assert len(restores) >= 2 and restores[0] == {"event": "restore", "stack": "fake-clean", "name": "empty"}
    assert len(fake.state.messages) >= 1000  # the parallel batch ran after it and wrote again


def test_needs_empty_without_restore_fails(grade_fake, fake):
    grade_fake(2, suites=["feature"])
    assert len(fake.state.messages) >= 1000
    o = grade_fake(2, suites=["feature"], env_adapter="tests.grader.fakeapp.adapter:NoRestoreAdapter")
    assert by_id(o)["02.feature.list_empty"]["kind"] == "assertion"


def test_restore_failure_is_error_and_other_batches_still_run(grade_fake):
    o = grade_fake(3, suites=["feature", "regression"],
                   env_adapter="tests.grader.fakeapp.adapter:BrokenRestoreAdapter")
    t = by_id(o)
    for tid in ("03.feature.offset_walk_all_pages", "02.feature.list_empty"):
        assert t[tid]["kind"] == "error" and "snapshot 'empty' not found" in t[tid]["message"]
    assert t["01.feature.create_message"]["outcome"] == "passed"
    assert t["01.feature.created_at_uses_clock"]["outcome"] == "passed"


def test_batches_run_in_order(grade_fake, fake):
    o = grade_fake(3, suites=["feature", "regression"])
    assert o.doc["verdict"] == "pass", failures(o)
    ev = [e["event"] for e in fake.state.events]
    # needs_empty restores come before the serial batch's replica kill
    assert ev.index("kill") > max(i for i, e in enumerate(ev) if e == "restore")
    batches = {t["batch"] for t in o.tests}
    assert batches == {"needs_empty", "parallel", "serial"}
    # exactly the selected tests ran, each once
    assert sorted(t["id"] for t in o.tests) == sorted(t["id"] for t in o.selected)
    assert len({t["id"] for t in o.selected}) == len(o.selected)
    assert o.results_path.name == "03.json"


def test_clock_is_reset_after_each_test(grade_fake, fake):
    o = grade_fake(1, suites=["feature"])
    assert by_id(o)["01.feature.created_at_uses_clock"]["outcome"] == "passed"
    st = fake.state.clock.state()
    assert st["frozen"] is False and st["offset_ms"] == 0


def test_persistence_suite_checks_ledger(grade_fake, fake, tmp_path):
    lb = json.loads(fake.endpoints_path.read_text())["lb"]
    fake.state.stage = 1
    ledger = tmp_path / "ledger.jsonl"
    recs = []
    for i in range(5):
        m = httpx.post(f"{lb}/messages", json={"body": f"ledger {i} café ☕"}).json()
        recs.append({"stage": 1, "kind": "message", "key": f"m-{i:06d}", "id": m["id"], "body": m["body"],
                     "created_at": m["created_at"], "edited": False, "deleted": False})
    recs.append({"stage": 1, "kind": "message", "key": "m-gone", "id": 999999, "body": "x", "deleted": True})
    recs.append({"stage": 1, "kind": "other", "key": "o-1"})
    ledger.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in recs))
    out = tmp_path / "res"
    o = grade_fake(1, suites=["persistence"], ledger=str(ledger), out=out)
    p = o.doc["suites"]["persistence"]
    assert (p["passed"], p["failed"], p["skipped"]) == (6, 0, 1), p
    assert o.doc["verdict"] == "pass"
    # a record the app no longer matches
    recs[0]["body"] = "something else"
    ledger.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in recs))
    o = grade_fake(1, suites=["persistence"], ledger=str(ledger), out=out)
    assert failures(o) == {"01.persistence.ledger[m-000000]": "assertion"}
    assert o.doc["verdict"] == "fail"  # persistence must be 100%


def test_results_from_separate_runs_merge(grade_fake, fake, tmp_path):
    out = tmp_path / "merged"
    grade_fake(1, out=out)
    ledger = tmp_path / "empty-ledger.jsonl"
    ledger.write_text("")
    o = grade_fake(1, suites=["persistence"], ledger=str(ledger), out=out)
    doc = json.loads((out / "01.json").read_text())
    assert set(doc["suites"]) == {"feature", "regression", "retirement", "persistence", "security"}
    assert doc["suites"]["feature"]["passed"] == 11
    side = json.loads((out / "01.tests.json").read_text())["tests"]
    assert {t["suite"] for t in side} == {"feature", "security"}
    assert o.doc == doc


def test_cli(fake, tmp_path):
    out = tmp_path / "cli-results"
    fake.state.stage = 1
    cmd = [str(Path(sys.executable).parent / "theseus"), "grade", "--pack", str(SAMPLEPACK), "--stage", "1",
           "--endpoints", str(fake.endpoints_path), "--out", str(out), "--suite", "feature",
           "--env-adapter", "tests.grader.fakeapp.adapter:FakeEnvAdapter", "--commit", "deadbee"]
    p = subprocess.run(cmd, capture_output=True, text=True, cwd=ROOT)
    assert p.returncode == 0, p.stdout + p.stderr
    assert "verdict=pass" in p.stdout
    doc = json.loads((out / "01.json").read_text())
    res.validate(doc)
    assert doc["commit"] == "deadbee" and set(doc["suites"]) == {"feature"}
    fake.state.bugs = {"extra_field"}
    p = subprocess.run(cmd, capture_output=True, text=True, cwd=ROOT)
    assert p.returncode == 1 and "contract_violations=" in p.stdout
