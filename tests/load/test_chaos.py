"""Chaos scheduler timing with a fake env and a fast clock. No Docker."""
from __future__ import annotations

import json
import threading
import time

import pytest

from theseus.load import runner
from theseus.load.chaos import ChaosScheduler, EnvOps
from theseus.load.spec import ChaosAction, LoadSpec


class FakeEnv:
    def __init__(self):
        self.calls = []

    def ops(self, fail_kill=False):
        def kill(stack, r):
            self.calls.append(("kill", r, time.monotonic()))
            if fail_kill:
                raise RuntimeError("boom")

        def start(stack, r):
            self.calls.append(("start", r, time.monotonic()))

        def healthy(stack, timeout):
            self.calls.append(("healthy", None, time.monotonic()))
        return EnvOps(kill, start, healthy)


def test_fires_at_offsets_from_start_marker():
    env = FakeEnv()
    started = threading.Event()
    box = {}
    s = ChaosScheduler("st", [ChaosAction(0.3, "kill_replica", "app-1", 0.2)], started, lambda: box.get("t0"),
                       ops=env.ops())
    s.start()
    time.sleep(0.2)                       # k6 setup still running: nothing fires
    assert env.calls == []
    box["t0"] = time.monotonic()
    started.set()
    s.join(5)
    kinds = [c[0] for c in env.calls]
    assert kinds == ["kill", "start", "healthy"]
    assert abs(env.calls[0][2] - box["t0"] - 0.3) < 0.05
    assert abs(env.calls[1][2] - box["t0"] - 0.5) < 0.05
    ev = s.events[0]
    assert abs(ev["kill_s"] - 0.3) < 0.05 and ev["healthy_s"] >= ev["start_s"] >= 0.5


def test_cancel_skips_pending_but_restores_killed():
    env = FakeEnv()
    started = threading.Event()
    t0 = time.monotonic()
    started.set()
    s = ChaosScheduler("st", [ChaosAction(0.1, "kill_replica", "app-1", 5.0),
                              ChaosAction(3.0, "kill_replica", "app-2", 1.0)], started, lambda: t0, ops=env.ops())
    s.start()
    time.sleep(0.3)
    s.cancel()                            # k6 ended early
    s.join(5)
    assert not s.is_alive()
    assert [c[:2] for c in env.calls] == [("kill", "app-1"), ("start", "app-1"), ("healthy", None)]
    assert s.events[1]["skipped"]


def test_kill_error_is_recorded_and_replica_still_restored():
    env = FakeEnv()
    started = threading.Event()
    started.set()
    t0 = time.monotonic()
    s = ChaosScheduler("st", [ChaosAction(0.0, "kill_replica", "app-1", 0.0)], started, lambda: t0,
                       ops=env.ops(fail_kill=True))
    s.start()
    s.join(5)
    assert "boom" in s.events[0]["kill_error"]
    assert [c[0] for c in env.calls] == ["kill", "start", "healthy"]


def test_never_started_gives_up():
    s = ChaosScheduler("st", [ChaosAction(0, "kill_replica", "app-1", 0)], threading.Event(), lambda: None,
                       ops=FakeEnv().ops(), start_timeout_s=0.1)
    s.start()
    s.join(5)
    assert s.error == "k6 never started" and s.events == []


def test_service_fault_checks_service_and_stack_readiness():
    calls = []
    ops = EnvOps(
        stop_service=lambda *args: calls.append(("stop_service", *args)),
        start_service=lambda *args: calls.append(("start_service", *args)),
        wait_healthy=lambda *args: calls.append(("wait_healthy", *args)),
    )
    started = threading.Event()
    started.set()
    t0 = time.monotonic()
    sched = ChaosScheduler("st", [ChaosAction(0, "stop_service", "rabbitmq", 0.01)], started, lambda: t0,
                           ops=ops, healthy_timeout_s=30)
    sched.start()
    sched.join(5)
    assert calls == [("stop_service", "st", "rabbitmq"), ("start_service", "st", "rabbitmq", 30),
                     ("wait_healthy", "st", 30)]
    ev = sched.events[0]
    assert ev["kill_done_s"] + 0.009 <= ev["start_s"] <= ev["service_healthy_s"] <= ev["healthy_s"]


def test_cancel_during_setup_stops_scheduler_promptly():
    env = FakeEnv()
    sched = ChaosScheduler("st", [ChaosAction(0, "kill_replica", "app-1", 0)], threading.Event(), lambda: None,
                           ops=env.ops())
    sched.start()
    sched.cancel()
    sched.join(1)
    assert not sched.is_alive()
    assert env.calls == []


def test_attempt_preserves_failed_injection_evidence_and_raises(tmp_path, monkeypatch):
    restored = threading.Event()

    class Process:
        def __init__(self, stack, directory, script, out, env, name_hint):
            self.raw_path = out / "raw.jsonl"
            self.raw_path.write_text('{"ev":"start","t":0}\n{"t":1,"n":"get","ok":1,"s":200,"d":1}\n')
            self.started_mono = time.monotonic()
            self.started = threading.Event()
            self.started.set()

        def wait(self, timeout):
            assert restored.wait(2)
            return 0

    def failed_stop(stack, target):
        raise RuntimeError("service never stopped")

    monkeypatch.setattr(runner, "K6Process", Process)
    ops = EnvOps(stop_service=failed_stop, start_service=lambda *args: restored.set(),
                 wait_healthy=lambda *args: None)
    spec = LoadSpec(tmp_path, "unused.js", rate=1, duration_s=4, warmup_s=0, mix={"get": 1},
                    chaos=[ChaosAction(0, "stop_service", "rabbitmq", 1)])
    out = tmp_path / "attempt"

    with pytest.raises(runner.LoadRunError, match="injection_failed"):
        runner.run_attempt("st", spec, out, chaos_on=True, ops=ops)

    chaos = json.loads((out / "chaos.json").read_text())
    attempt = json.loads((out / "attempt.json").read_text())
    assert chaos["events"][0]["kill_error"] == "service never stopped"
    assert chaos["recovery"][0]["status"] == "injection_failed"
    assert attempt["thresholds_met"] is False
    assert "injection_failed" in attempt["evaluator_error"]
