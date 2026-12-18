"""Window math, thresholds, re-run logic and lost-write detection. No Docker."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from theseus.load import windows as W
from theseus.load.runner import analyse, choose, run
from theseus.load.spec import ChaosAction, LoadSpec, LoadSpecError, find_spec, load_spec, parse_duration

ROOT = Path(__file__).resolve().parents[2]
STAGES = ROOT / "packs" / "twitter" / "stages"


def rec(t_ms, n="get", d=10.0, ok=1, s=200, **kw):
    return json.dumps({"t": t_ms, "n": n, "s": s, "d": d, "ok": ok, **kw})


def raw_from(recs, t0=1_000_000, pool=()):
    lines = [json.dumps({"t": t0 - 500, "n": "pool", "s": 201, "d": 3, "ok": 1, "id": p}) for p in pool]
    lines.append(json.dumps({"ev": "pool", "size": len(pool)}))
    lines.append(json.dumps({"ev": "start", "t": t0}))
    lines += recs
    return W.parse_lines(lines)


def test_parse_duration():
    assert parse_duration("120s") == 120
    assert parse_duration("2m") == 120
    assert parse_duration("500ms") == 0.5
    assert parse_duration(15) == 15
    with pytest.raises(LoadSpecError):
        parse_duration("soon")


def test_percentile_linear_interpolation():
    assert W.percentile([], 95) is None
    assert W.percentile([7], 95) == 7
    vals = list(range(1, 101))         # 1..100
    assert W.percentile(vals, 95) == pytest.approx(95.05)
    assert W.percentile(vals, 50) == pytest.approx(50.5)


def test_parse_lines_separates_pool_start_and_noise():
    raw = W.parse_lines(["WARN insufficient VUs", json.dumps({"t": 1, "n": "pool", "s": 201, "d": 1, "ok": 1, "id": 5}),
                         json.dumps({"ev": "start", "t": 100}), rec(150), "", "{broken"])
    assert raw.t0_ms == 100
    assert len(raw.pool) == 1 and len(raw.records) == 1
    assert raw.other == ["WARN insufficient VUs", "{broken"]


def test_split_excludes_warmup_and_tail_and_isolates_chaos():
    t0 = 1_000_000
    recs = [rec(t0 + s * 1000 + 1, d=float(s)) for s in range(0, 130)]   # one request per second
    raw = raw_from(recs, t0)
    steady, chaos, warm = W.split(raw, warmup_s=15, intervals=[(60.0, 82.0)], end_s=120)
    assert len(warm) == 15                       # 0..14
    assert len(chaos) == 22                      # 60..81
    assert len(steady) == 120 - 15 - 22          # 15..59 and 82..119; 120+ dropped
    assert all(not (60 <= r["d"] < 82) for r in steady)


def test_chaos_interval_from_events():
    ev = [{"kill_s": 60.01, "start_s": 80.0, "healthy_s": 83.5}, {"skipped": True}]
    assert W.chaos_intervals(ev, grace_s=2) == [(60.01, 85.5)]
    assert W.chaos_intervals([{"kill_s": 60, "start_s": 80}], grace_s=0) == [(60, 80)]


def test_window_stats_scoped_p95_and_errors():
    recs = [json.loads(rec(i, n="list", d=100.0)) for i in range(10)] + \
           [json.loads(rec(i, n="get", d=1.0, ok=0, s=502)) for i in range(10)]
    st = W.window_stats(recs, p95_of=["list"])
    assert st["requests"] == 20 and st["errors"] == 10 and st["error_rate"] == 0.5
    assert st["p95_ms"] == 100.0
    assert st["by_name"]["get"]["errors"] == 10


@pytest.mark.parametrize("value,limit,met,near", [
    (60, 100, True, False), (100, 100, False, True), (109.9, 100, False, True),
    (111, 100, False, False), (0, 0.001, True, False), (0.0011, 0.001, False, True),
    (0.002, 0.001, False, False), (None, 100, False, False),
])
def test_check_met_and_near_miss(value, limit, met, near):
    c = W.check("x", value, limit)
    assert (c.met, c.near) == (met, near)


def test_rerun_only_when_every_miss_is_near():
    ok = W.check("a", 50, 100)
    near = W.check("b", 105, 100)
    far = W.check("c", 0.01, 0.001)
    assert not W.needs_rerun([ok])
    assert W.needs_rerun([ok, near])
    assert not W.needs_rerun([near, far])


def test_badness_prefers_met_then_smaller_ratio():
    met = [W.check("p", 90, 100)]
    near = [W.check("p", 105, 100)]
    nearer = [W.check("p", 101, 100)]
    assert W.badness(met) < W.badness(nearer) < W.badness(near)


def test_lost_write_candidates_skip_deleted_and_failed():
    raw = raw_from([
        rec(1, n="post", s=201, id=10), rec(2, n="post", s=201, id=11), rec(3, n="post", s=502, ok=0),
        rec(4, n="delete", s=204, id=11), rec(5, n="post", s=201, id=12),
        rec(6, n="delete", s=502, ok=0, id=12),      # failed delete may still have deleted
        rec(7, n="post", s=201, id=13), rec(8, n="post", s=201, id=13),   # duplicate id reported once
    ], pool=[1, 2])
    assert W.lost_write_candidates(raw) == [1, 2, 10, 13]


def test_lost_write_check_counts_404_and_unverified():
    from theseus.load.lostwrites import check_ids
    status = {1: 200, 2: 404, 3: 500}
    res = check_ids([1, 2, 3], lambda i: status[i], workers=2, retries=2, backoff_s=0)
    assert (res["checked"], res["missing"], res["unverified"], res["lost"]) == (3, 1, 1, 1)
    assert res["sample_missing"] == [2]


def test_early_twitter_stage_load_specs():
    s1 = find_spec(STAGES / "01-crud")
    assert (s1.rate, s1.duration_s, s1.warmup_s) == (30, 120, 15)
    assert s1.mix == {"get": 70, "post": 20, "patch": 5, "delete": 5}
    assert (s1.p95_ms, s1.error_rate, s1.chaos_error_rate) == (100, 0.001, 0.01)
    assert [(c.at_s, c.target, c.restore_after_s) for c in s1.chaos] == [(60, "app-1", 20)]
    s2 = find_spec(STAGES / "02-list")
    assert (s2.rate, s2.p95_ms, s2.p95_of, s2.mix) == (60, 50, ["list"], {"list": 60, "get": 25, "post": 15})
    s3 = find_spec(STAGES / "03-offset-paging")
    assert (s3.rate, s3.p95_ms, s3.p95_of) == (100, 100, ["list"])
    assert "10001" in s3.script_path.read_text()       # offsets 0..10,000 inclusive


def test_build_spec_inline_chaos_form(tmp_path):
    (tmp_path / "x.js").write_text("")
    (tmp_path / "load.yaml").write_text(
        "script: x.js\nrate: 10\nduration: 30s\nchaos:\n  - at: 5s\n    action: kill_replica\n"
        "    target: app-2\n    restore_after: 3s\n  - thresholds_during_chaos:\n      error_rate: 0.05\n")
    s = load_spec(tmp_path / "load.yaml")
    assert s.chaos_error_rate == 0.05 and s.chaos[0].target == "app-2"


def test_no_load_yaml_returns_none(tmp_path):
    assert run("nostack", tmp_path, tmp_path / "out") is None


def _fake_attempt(results):
    calls = []

    def attempt(stack, spec, out, chaos_on):
        calls.append(out.name)
        p95 = results[len(calls) - 1]
        raw = raw_from([rec(1_000_000 + 15_000 + i * 5, d=p95) for i in range(200 * 105)])   # 200 rps after warmup
        a = analyse(raw, spec, [], chaos_on)
        a["lost_writes"] = {"checked": 100, "lost": len(calls) - 1, "unverified": 2}
        return a
    return attempt, calls


def test_run_reruns_once_on_near_miss_and_keeps_better(tmp_path):
    attempt, calls = _fake_attempt([105.0, 95.0])      # p95 threshold 100: near miss, then pass
    r = run("st", STAGES / "01-crud", tmp_path, chaos=False, attempt=attempt)
    assert calls == ["attempt-1", "attempt-2"]
    assert r.reruns == 1 and r.thresholds_met and r.p95_ms == 95.0
    assert r.lost_writes == 1          # lost writes from every attempt count
    assert r.chaos_error_rate is None
    saved = json.loads((tmp_path / "result.json").read_text())
    assert saved["load"] == {
        "p95_ms": 95.0, "error_rate": 0.0, "lost_writes": 1, "unverified_writes": 4,
        "thresholds_met": True, "verification_error": False,
    }
    assert saved["extra"]["chosen_attempt"] == 2


def test_run_keeps_first_when_rerun_is_worse(tmp_path):
    attempt, calls = _fake_attempt([105.0, 130.0])
    r = run("st", STAGES / "01-crud", tmp_path, chaos=False, attempt=attempt)
    assert r.reruns == 1 and not r.thresholds_met and r.p95_ms == 105.0


def test_run_preserves_verification_errors_from_earlier_attempts(tmp_path):
    attempt, calls = _fake_attempt([105.0, 95.0])

    def with_verification_error(*args):
        analysed = attempt(*args)
        if len(calls) == 1:
            analysed["lost_writes"].update(verification_error="stack health probe timed out")
        return analysed

    result = run("st", STAGES / "01-crud", tmp_path, chaos=False, attempt=with_verification_error)
    assert result.as_results()["verification_error"] is True
    assert result.extra["lost_writes"][0]["verification_error"] == "stack health probe timed out"


def test_run_no_rerun_on_far_miss_or_pass(tmp_path):
    for p95 in (150.0, 40.0):
        attempt, calls = _fake_attempt([p95])
        r = run("st", STAGES / "01-crud", tmp_path / str(p95), chaos=False, attempt=attempt)
        assert calls == ["attempt-1"] and r.reruns == 0


def test_analyse_with_chaos_window():
    spec = find_spec(STAGES / "01-crud")
    t0 = 1_000_000
    recs = []
    for ms in range(0, 120_000, 5):              # 200 rps, the spec's rate
        off = ms / 1000
        bad = 60 <= off < 61                      # one second of 502s right after the kill
        recs.append(rec(t0 + ms, d=8.0, ok=0 if bad else 1, s=502 if bad else 200))
    events = [{"action": "kill_replica", "target": "app-1", "at_s": 60, "restore_after_s": 20,
               "kill_s": 60.0, "kill_done_s": 60.0, "start_s": 80.0, "healthy_s": 82.0}]
    a = analyse(raw_from(recs, t0), spec, events, chaos_on=True)
    assert a["windows"]["steady"]["errors"] == 0
    assert a["windows"]["chaos"]["errors"] == 200 and a["windows"]["chaos"]["missing"] == 0
    assert a["windows"]["chaos"]["error_rate"] == pytest.approx(200 / 4800)
    names = {c["name"]: c for c in a["checks"]}
    assert names["p95_ms"]["met"] and names["error_rate"]["met"]
    assert not names["chaos_error_rate"]["met"]
    assert names["chaos_recovered[1:app-1]"]["met"]
    off = analyse(raw_from(recs, t0), spec, events, chaos_on=False)
    assert off["windows"]["chaos"] is None and off["windows"]["steady"]["errors"] == 200


def test_empty_window_fails_without_thresholds(tmp_path):
    spec = LoadSpec(tmp_path, "unused.js", rate=1, duration_s=1, warmup_s=0, mix={"get": 1})
    result = analyse(raw_from([]), spec, [], chaos_on=False)
    assert result["windows"]["steady"]["error_rate"] == 0.0
    assert not result["thresholds_met"]
    assert not result["near_miss"]
    assert result["checks"][0]["name"] == "steady_successful_requests"


def test_all_errors_in_chaos_window_fail_without_thresholds(tmp_path):
    spec = LoadSpec(tmp_path, "unused.js", rate=1, duration_s=3, warmup_s=0, mix={"get": 1})
    raw = raw_from([rec(1_000_000), rec(1_001_000, ok=0, s=503), rec(1_002_000, ok=0, s=503)])
    result = analyse(raw, spec, [{"kill_s": 1, "healthy_s": 2}], chaos_on=True)
    assert result["windows"]["steady"]["error_rate"] == 0.0
    assert result["windows"]["chaos"]["error_rate"] == 1.0
    assert not result["thresholds_met"]
    assert not result["near_miss"]
    assert result["checks"][0]["name"] == "chaos_successful_requests"


def test_service_recovery_requires_real_post_health_traffic(tmp_path):
    load = tmp_path / "load"
    load.mkdir()
    (load / "x.js").touch()
    (load / "load.yaml").write_text(
        "script: x.js\nrate: 1\nduration: 12s\nchaos:\n"
        "  actions: [{action: stop_service, target: rabbitmq, at: 2s, restore_after: 2s}]\n"
        "  thresholds_during_chaos: {recovery_s: 3s}\n")
    spec = load_spec(load / "load.yaml")
    ev = {"action": "stop_service", "target": "rabbitmq", "at_s": 2, "restore_after_s": 2,
          "kill_s": 2, "kill_done_s": 2.5, "start_s": 4.5, "healthy_s": 5.5}
    records = [rec(1_001_000), rec(1_003_000), rec(1_005_000, d=2000), rec(1_007_000, d=200)]
    a = analyse(raw_from(records), spec, [ev], chaos_on=True)
    assert a["thresholds_met"]
    recovery = a["chaos_recovery"][0]
    assert recovery["status"] == "recovered"
    assert recovery["health_recovery_s"] == 1
    assert recovery["outage_requests"] == 1 and recovery["outage_s"] == 2
    assert recovery["request_complete_s"] == 7.2 and recovery["recovery_s"] == 2.7
    assert not analyse(raw_from(records[:-1]), spec, [ev], chaos_on=True)["thresholds_met"]
    assert not analyse(raw_from(records[:-1] + [rec(1_007_000, s=404)]), spec, [ev], chaos_on=True)["thresholds_met"]
    spec.chaos_recovery_s = 2.5
    assert analyse(raw_from(records), spec, [ev], chaos_on=True)["near_miss"]


@pytest.mark.parametrize(("changes", "expected"), [
    (None, "missing_injection"),
    ({"skipped": True}, "missing_injection"),
    ({"target": "redis"}, "missing_injection"),
    ({"kill_error": "stop failed"}, "injection_failed"),
    ({"interrupted": True}, "interrupted_outage"),
    ({"kill_done_s": None}, "missing_injection"),
    ({"restore_error": "unhealthy"}, "restore_failed"),
    ({"healthy_s": None}, "unhealthy_after_restore"),
    ({"health_error": "unhealthy"}, "unhealthy_after_restore"),
    ({"start_s": 3.0}, "outage_without_load"),
    ({"healthy_s": 8.5}, "recovery_without_success"),
])
def test_bad_chaos_evidence_fails_with_healthy_steady_traffic(tmp_path, changes, expected):
    spec = LoadSpec(tmp_path, "unused.js", rate=1, duration_s=10, warmup_s=0, mix={"get": 1},
                    chaos=[ChaosAction(2, "stop_service", "rabbitmq", 1)])
    ev = {"action": "stop_service", "target": "rabbitmq", "at_s": 2, "restore_after_s": 1,
          "kill_s": 2, "kill_done_s": 2.1, "start_s": 3.1, "healthy_s": 4.5}
    raw = raw_from([rec(1_000_000), rec(1_003_000), rec(1_008_000)])
    result = analyse(raw, spec, [] if changes is None else [ev | changes], chaos_on=True)
    assert result["chaos_recovery"][0]["status"] == expected
    assert not result["thresholds_met"]
    assert not result["near_miss"]


def test_docker_kill_offsets_match_events_in_k6_clock():
    from theseus.load.runner import _docker_kill_offsets
    t0_ms = 1_796_000_000_000
    events = [{"target": "app-1", "at_s": 60.0, "kill_s": 60.002}, {"target": "app-2", "at_s": 90, "skipped": True}]
    kills = [("app-1", int((t0_ms + 60_120) * 1e6))]
    _docker_kill_offsets(events, kills, t0_ms)
    assert events[0]["docker_kill_offset_s"] == pytest.approx(60.12)
    assert events[0]["docker_kill_delta_s"] == pytest.approx(0.12)
    assert "docker_kill_offset_s" not in events[1]


def test_foreign_ids_flags_writes_to_ids_the_run_did_not_create():
    raw = raw_from([rec(1, n="post", s=201, id=10), rec(2, n="patch", id=1), rec(3, n="delete", s=204, id=10),
                    rec(4, n="patch", id=999), rec(5, n="get", id=7)], pool=[1])
    assert W.foreign_ids(raw) == [999, 7]


def test_scripts_only_touch_ids_they_created():
    """Static guard on the JS: PATCH/DELETE/GET ids come only from the setup pool or `mine`."""
    js = (ROOT / "theseus" / "load" / "k6" / "theseus.js").read_text()
    assert "mine.splice" in js and "data.pool" in js
    for stage in ("01-crud", "02-list", "03-offset-paging"):
        for f in (STAGES / stage / "load").glob("*.js"):
            src = f.read_text()
            assert "'PATCH'" not in src and "'DELETE'" not in src and "k6/http" not in src, f


def test_dropped_iterations_count_as_missing_errors():
    recs = [json.loads(rec(i)) for i in range(800)]
    st = W.window_stats(recs, expected=1000, tolerance=100)
    assert st["missing"] == 100 and st["errors"] == 100 and st["error_rate"] == pytest.approx(100 / 900)
    assert W.window_stats(recs, expected=850, tolerance=100)["missing"] == 0


def test_covered_s_unions_and_clips():
    assert W.covered_s(15, 120, [(60, 82)]) == 22
    assert W.covered_s(15, 120, [(10, 20), (18, 30), (110, 130)]) == pytest.approx(15 + 10)
    assert W.covered_s(15, 120, []) == 0


def test_p95_by_name_is_its_own_check():
    recs = [{"t": 0, "n": "list", "s": 200, "d": 10.0, "ok": 1} for _ in range(100)]
    recs += [{"t": 0, "n": "login", "s": 201, "d": 300.0, "ok": 1} for _ in range(10)]
    st = W.window_stats(recs, p95_of=["list"])
    cs = W.evaluate(st, None, p95_ms=100, error_rate=0.01, p95_by_name={"login": 500})
    assert [(c.name, c.met) for c in cs] == [("p95_ms", True), ("error_rate", True), ("p95_ms[login]", True)]
    cs = W.evaluate(st, None, p95_ms=100, p95_by_name={"login": 200})
    assert not cs[-1].met and cs[-1].value == 300.0
    cs = W.evaluate(W.window_stats(recs[:100]), None, p95_by_name={"login": 500})
    assert cs[-1].value is None and not cs[-1].met       # no logins at all can't pass


def test_community_readback_tracks_scope_and_deduplicates():
    raw = W.Raw(records=[
        {"n": "community_post", "id": "a", "community": "alpha", "s": 201},
        {"n": "community_reply", "id": "b", "community": "beta", "s": 201},
        {"n": "community_post", "id": "a", "community": "alpha", "s": 201},
        {"n": "community_post", "community": "beta", "s": 403},
        {"n": "post", "id": "c", "s": 201},
    ])
    assert W.lost_write_candidates(raw) == [("alpha", "a"), ("beta", "b"), "c"]


def test_session_outage_checks_denials_availability_and_authenticated_recovery():
    spec = LoadSpec(Path("."), "sessions.js", rate=1, duration_s=14, warmup_s=0,
                    mix={"get": 1}, error_rate=0.01, chaos_error_rate=0.01,
                    chaos=[ChaosAction(2, "stop_service", "redis", 5, redis_fail_closed=True)])
    ev = {"action": "stop_service", "target": "redis", "at_s": 2, "restore_after_s": 5,
          "kill_s": 2, "kill_done_s": 3, "start_s": 8, "service_healthy_s": 9, "healthy_s": 9.5}
    denied = {"s": 503, "ok": 0, "error_code": "session_unavailable", "authenticated": True}
    rows = [rec(1_000_000 + i * 1000, authenticated=i % 2 == 0) for i in range(14)]
    for i in (2, 4, 6, 8):
        rows[i] = rec(1_000_000 + i * 1000, **denied)

    def check(changes):
        data = [changes.get(i, row) for i, row in enumerate(rows)]
        return analyse(raw_from(data), spec, [ev], chaos_on=True)

    measured = check({})
    assert measured["thresholds_met"], measured["checks"]
    assert measured["chaos_recovery"][0]["redis_outage"]["session_unavailable"] == 2
    assert measured["windows"]["chaos"]["errors"] == 0
    assert not check({4: rec(1_004_000, authenticated=True)})["thresholds_met"]
    assert not check({5: rec(1_005_000, **dict(denied, authenticated=False))})["thresholds_met"]
    assert not check({6: rec(1_006_000, **dict(denied, error_code="other"))})["thresholds_met"]
    assert not check({12: rec(1_012_000, **denied)})["thresholds_met"]
    assert not check({i: rec(1_000_000 + i * 1000, authenticated=False)
                      for i in (10, 12)})["thresholds_met"]
