"""Chaos scheduler timing with a fake env and a fast clock. No Docker."""
from __future__ import annotations

import threading
import time

from theseus.load.chaos import ChaosScheduler, EnvOps
from theseus.load.spec import ChaosAction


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
