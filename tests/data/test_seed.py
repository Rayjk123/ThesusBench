import json
import random
from pathlib import Path

import pytest
import yaml

from tests.data.fakes import FakeStack
from theseus.clock.service import parse_iso
from theseus.data import seed as S

PACK = Path(__file__).resolve().parents[2] / "packs" / "twitter" / "stages"


def _spec(tmp_path, stage="02-x", **m):
    d = tmp_path / "stages" / stage
    (d / "seed").mkdir(parents=True)
    (d / "seed" / "spec.yaml").write_text(yaml.safe_dump({"messages": m}))
    return d


def _run(fs, spec, tmp_path, rng=None):
    return S.run_seed("http://app", "http://clock", spec, tmp_path / "state.json", tmp_path / "out",
                      rng or random.Random(1), app_transport=fs.app_transport(),
                      clock_transport=fs.clock_transport())


def test_pack_specs_and_inheritance():
    s1, s2, s3 = (S.load_spec(PACK / n) for n in ("01-crud", "02-list", "03-offset-paging"))
    assert s1.target_total == 10_000
    assert (s2.target_total, s2.span_ms, s2.batch, s2.concurrency) == (10_000, 365 * 86_400_000, 500, 32)   # launch size; stage 5 grows 10x
    assert s2.lengths == (5, 280) and 0 < s2.emoji_rate < 1
    assert s3.source == s2.source  # stage 3 inherits stage 2's spec


@pytest.mark.parametrize("v,ms", [("365d", 365 * 86_400_000), ("12h", 43_200_000), ("90m", 5_400_000),
                                  ("2w", 14 * 86_400_000), (30, 30_000)])
def test_parse_span(v, ms):
    assert S.parse_span(v) == ms


def test_bodies_are_valid_and_deterministic():
    a = [S.make_body(random.Random(7), (5, 280), 0.05) for _ in range(1)]
    rng = random.Random(3)
    bodies = [S.make_body(rng, (5, 280), 0.2) for _ in range(3000)]
    assert all(5 <= len(b) <= 280 and b.strip() and "\x00" not in b for b in bodies)
    assert any(any(e in b for e in S.EMOJI) for b in bodies)
    assert a == [S.make_body(random.Random(7), (5, 280), 0.05)]


def test_batch_times_spread_before_t0():
    t = S.batch_times(1_000_000, 1000, 4)
    assert t == [999_000, 999_250, 999_500, 999_750]
    assert S.batch_times(5, 10, 0) == []


def test_seed_spreads_over_span_and_restores_running_clock(tmp_path):
    fs = FakeStack(stage=2)
    before = fs.clock.now_ms()
    spec = S.load_spec(_spec(tmp_path, target_total=1000, span="10d", batch=100, concurrency=8))
    out = _run(fs, spec, tmp_path)
    assert out["created"] == 1000 and len(fs.msgs) == 1000 and out["batches"] == 10
    times = sorted(parse_iso(m["created_at"]) for m in fs.msgs.values())
    assert before - 10 * 86_400_000 <= times[0] < times[-1] < before
    assert len(set(times)) == 10  # one frozen time per batch
    st = fs.clock.state()
    assert not st["frozen"] and parse_iso(st["now"]) >= before
    assert json.loads((tmp_path / "state.json").read_text())["seeded"] == 1000
    assert json.loads((tmp_path / "out" / "seed.json").read_text())["created"] == 1000


def test_seed_restores_frozen_clock(tmp_path):
    fs = FakeStack(stage=2)
    fs.clock.freeze(parse_iso("2026-01-05T09:30:00.000Z"))
    spec = S.load_spec(_spec(tmp_path, target_total=50, span="1d", batch=10))
    _run(fs, spec, tmp_path)
    st = fs.clock.state()
    assert st["frozen"] and st["now"] == "2026-01-05T09:30:00.000Z"
    assert max(m["created_at"] for m in fs.msgs.values()) < "2026-01-05T09:30:00.000Z"


def test_top_up_uses_own_count_without_total(tmp_path):
    fs = FakeStack(stage=1)
    d = _spec(tmp_path, target_total=300, batch=100)
    _run(fs, S.load_spec(d), tmp_path)
    # someone else writes 50 messages; stage 1 can't see them, so the top-up is a no-op
    import httpx
    c = httpx.Client(base_url="http://app", transport=fs.app_transport())
    for i in range(50):
        c.post("/messages", json={"body": f"other {i}"})
    out = _run(fs, S.load_spec(d), tmp_path)
    assert out["to_create"] == 0 and len(fs.msgs) == 350
    (d / "seed" / "spec.yaml").write_text(yaml.safe_dump({"messages": {"target_total": 450, "batch": 100}}))
    out = _run(fs, S.load_spec(d), tmp_path)
    assert out["created"] == 150 and len(fs.msgs) == 500


def test_top_up_uses_api_total_when_larger(tmp_path):
    fs = FakeStack(stage=3)
    import httpx
    c = httpx.Client(base_url="http://app", transport=fs.app_transport())
    for i in range(120):
        c.post("/messages", json={"body": f"pre {i}"})
    out = _run(fs, S.load_spec(_spec(tmp_path, target_total=500, batch=100)), tmp_path)
    assert out["api_total"] == 120 and out["created"] == 380 and len(fs.msgs) == 500


def test_retries_transient_failures(tmp_path):
    fs = FakeStack(stage=2, fail_every=7)
    out = _run(fs, S.load_spec(_spec(tmp_path, target_total=200, batch=50)), tmp_path)
    assert out["created"] == 200 and out["failed"] == 0 and len(fs.msgs) == 200


def test_dead_app_raises_and_clock_is_restored(tmp_path):
    fs = FakeStack(stage=2)
    fs.down = True
    before = fs.clock.now_ms()
    with pytest.raises(S.SeedError):
        _run(fs, S.load_spec(_spec(tmp_path, target_total=20, batch=10)), tmp_path)
    st = fs.clock.state()
    assert not st["frozen"] and parse_iso(st["now"]) >= before
    assert json.loads((tmp_path / "out" / "seed.json").read_text())["failed"] == 10


def test_no_spec_anywhere(tmp_path):
    d = tmp_path / "stages" / "01-a"
    d.mkdir(parents=True)
    assert S.load_spec(d) is None
