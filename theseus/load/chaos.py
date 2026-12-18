"""Chaos scheduler: a thread that fires actions at offsets from k6's scenario start."""
from __future__ import annotations

import threading
import time
from typing import Callable

from theseus.load.spec import CHAOS_SERVICES, ChaosAction


class EnvOps:
    """The env calls the scheduler uses. Defaults to theseus.env.api; tests pass fakes."""

    def __init__(self, kill=None, start=None, wait_healthy=None, *, stop_service=None, start_service=None):
        from theseus.env import api as env

        self.kill = kill or env.kill_replica
        self.start = start or env.start_replica
        self.wait_healthy = wait_healthy or env.wait_healthy
        self.stop_service = stop_service or env.stop_service
        self.start_service = start_service or env.start_service


class ChaosScheduler(threading.Thread):
    """Waits for `started`, then for each action: kill at `at`, start after `restore_after`,
    wait until healthy. Offsets in `events` are seconds since `started_mono()`.

    `cancel()` skips pending actions and restores any target whose injection already began."""

    def __init__(self, stack: str, actions: list[ChaosAction], started: threading.Event,
                 started_mono: Callable[[], float | None], ops: EnvOps | None = None,
                 clock: Callable[[], float] = time.monotonic, wall: Callable[[], float] = time.time,
                 start_timeout_s: float = 600, healthy_timeout_s: float = 120):
        super().__init__(name=f"chaos-{stack}", daemon=True)
        self.stack, self.actions, self.started = stack, actions, started
        self._started_mono = started_mono
        self.ops = ops or EnvOps()
        self.clock, self.wall = clock, wall
        self.start_timeout_s, self.healthy_timeout_s = start_timeout_s, healthy_timeout_s
        self._cancel = threading.Event()
        self.events: list[dict] = []
        self.error: str | None = None

    def cancel(self):
        self._cancel.set()

    def _sleep_until(self, base: float, offset: float) -> bool:
        """Sleep until base+offset. False if cancelled first."""
        while not self._cancel.is_set():
            left = base + offset - self.clock()
            if left <= 0:
                return True
            if self._cancel.wait(min(left, 0.05)):
                return False
        return False

    def run(self):
        deadline = self.clock() + self.start_timeout_s
        while not self.started.wait(0.05):
            if self._cancel.is_set() or self.clock() >= deadline:
                self.error = "k6 never started"
                return
        base = self._started_mono()
        if base is None:
            base = self.clock()
        for a in self.actions:
            ev = {"action": a.action, "target": a.target, "at_s": a.at_s, "restore_after_s": a.restore_after_s}
            if not self._sleep_until(base, a.at_s):
                ev["skipped"] = True
                self.events.append(ev)
                continue
            service_fault = a.action == "stop_service" and a.target in CHAOS_SERVICES
            if a.action != "kill_replica" and not service_fault:
                ev["kill_error"] = f"unsupported chaos action {a.action!r} for {a.target!r}"
                self.events.append(ev)
                continue
            ev["kill_s"] = round(self.clock() - base, 3)
            ev["kill_wall"] = self.wall()
            try:
                inject = self.ops.stop_service if service_fault else self.ops.kill
                inject(self.stack, a.target)
            except Exception as e:  # noqa: BLE001 - record and still try to restore
                ev["kill_error"] = str(e)[:500]
            stopped = self.clock()
            ev["kill_done_s"] = round(stopped - base, 3)
            if "kill_error" not in ev:
                ev["interrupted"] = not self._sleep_until(stopped, a.restore_after_s)
            ev["start_s"] = round(self.clock() - base, 3)
            try:
                if service_fault:
                    self.ops.start_service(self.stack, a.target, self.healthy_timeout_s)
                    ev["service_healthy_s"] = round(self.clock() - base, 3)
                else:
                    self.ops.start(self.stack, a.target)
            except Exception as e:  # noqa: BLE001
                ev["restore_error"] = str(e)[:500]
                self.error = f"restore of {a.target} failed: {e}"[:500]
            else:
                try:
                    self.ops.wait_healthy(self.stack, self.healthy_timeout_s)
                    ev["healthy_s"] = round(self.clock() - base, 3)
                except Exception as e:  # noqa: BLE001
                    ev["health_error"] = str(e)[:500]
                    self.error = f"stack health after restoring {a.target} failed: {e}"[:500]
            self.events.append(ev)
            if self.error is not None:
                return
