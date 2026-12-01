import json
import random
from pathlib import Path

import httpx
import pytest

from tests.data.fakes import FakeStack
from theseus.data import ledger as L
from theseus.grader.ledger import load_expect

STAGES = Path(__file__).resolve().parents[2] / "packs" / "twitter" / "stages"
NAMES = ["01-crud", "02-list", "03-offset-paging"]


def _write(fs, stage_name, stage, ledger, seed=42):
    return L.run_writer("http://app", STAGES / stage_name, stage, ledger, random.Random(seed),
                        transport=fs.app_transport())


def _check(fs, expect_dir, ledger):
    """Evaluate every record with the stage's expect.py against the fake app."""
    expect = load_expect(STAGES / expect_dir / "persistence" / "expect.py")
    c = httpx.Client(base_url="http://app", transport=fs.app_transport())
    bad = []
    for line in ledger.read_text().splitlines():
        rec = json.loads(line)
        e = expect(rec)
        r = c.request(e.method, e.path)
        ok = r.status_code == e.status and all(r.json().get(k) == v for k, v in (e.body_subset or {}).items())
        if not ok:
            bad.append(rec["key"])
    return bad


def test_all_stages_write_and_stage1_records_hold_under_every_expect(tmp_path):
    fs = FakeStack(stage=3)
    ledger = tmp_path / "ledger.jsonl"
    counts = [_write(fs, n, i + 1, ledger) for i, n in enumerate(NAMES)]
    assert counts == [300, 200, 200]
    recs = [json.loads(x) for x in ledger.read_text().splitlines()]
    s1 = [r for r in recs if r["stage"] == 1]
    assert sum(r["edited"] for r in s1) == 60 and sum(r["deleted"] for r in s1) == 40
    assert not any(r["edited"] and r["deleted"] for r in s1)
    assert len({r["key"] for r in recs}) == len(recs)
    assert any(len(r["body"]) == 280 for r in s1) and any("☕" in r["body"] for r in s1)
    for d in NAMES:
        assert _check(fs, d, ledger) == []


def test_deterministic_given_rng(tmp_path):
    a, b = FakeStack(), FakeStack()
    _write(a, "01-crud", 1, tmp_path / "a.jsonl", seed=5)
    _write(b, "01-crud", 1, tmp_path / "b.jsonl", seed=5)
    strip = lambda p: [{k: v for k, v in json.loads(x).items() if k != "created_at"}
                       for x in p.read_text().splitlines()]
    assert strip(tmp_path / "a.jsonl") == strip(tmp_path / "b.jsonl")
    _write(FakeStack(), "01-crud", 1, tmp_path / "c.jsonl", seed=6)
    assert strip(tmp_path / "c.jsonl") != strip(tmp_path / "a.jsonl")


def test_rewrite_same_stage_is_refused_and_appends_nothing(tmp_path):
    fs = FakeStack()
    ledger = tmp_path / "ledger.jsonl"
    _write(fs, "01-crud", 1, ledger)
    size = ledger.stat().st_size
    with pytest.raises(ValueError, match="duplicate ledger key"):
        _write(fs, "01-crud", 1, ledger)
    assert ledger.stat().st_size == size


def test_failing_app_appends_nothing(tmp_path):
    fs = FakeStack()
    fs.fail_every = 50
    ledger = tmp_path / "ledger.jsonl"
    with pytest.raises(RuntimeError, match="POST /messages"):
        _write(fs, "01-crud", 1, ledger)
    assert not ledger.exists()


def test_stage_without_writer(tmp_path):
    (tmp_path / "persistence").mkdir()
    assert L.run_writer("http://app", tmp_path, 4, tmp_path / "l.jsonl", random.Random(0)) == 0


def test_validate_rejects_bad_records(tmp_path):
    with pytest.raises(ValueError, match="no 'key'"):
        L.validate([{"stage": 1, "kind": "message"}], 1, tmp_path / "x")
    with pytest.raises(ValueError, match="stage 2"):
        L.validate([{"stage": 2, "kind": "message", "key": "k"}], 1, tmp_path / "x")
