"""Chaos scheduler: a thread that fires actions at offsets from k6's scenario start."""
from __future__ import annotations

import threading
import time
from typing import Callable

from theseus.load.spec import ChaosAction


class EnvOps:
    """The env calls the scheduler uses. Defaults to theseus.env.api; tests pass fakes."""

    def __init__(self, kill=None, start=None, wait_healthy=None):
        if kill is None or start is None or wait_healthy is None:
            from theseus.env import api as env
            kill = kill or env.kill_replica
            start = start or env.start_replica
            wait_healthy = wait_healthy or env.wait_healthy
        self.kill, self.start, self.wait_healthy = kill, start, wait_healthy


class ChaosScheduler(threading.Thread):
    """Waits for `started`, then for each action: kill at `at`, start after `restore_after`,
    wait until healthy. Offsets in `events` are seconds since `started_mono()`.

    `cancel()` skips actions not yet fired; a replica already killed is always restarted."""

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
        while True:
            left = base + offset - self.clock()
            if left <= 0:
                return True
            if self._cancel.wait(min(left, 0.05)):
                return False

    def run(self):
        if not self.started.wait(self.start_timeout_s):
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
            ev["kill_s"] = round(self.clock() - base, 3)
            ev["kill_wall"] = self.wall()
            try:
                self.ops.kill(self.stack, a.target)
            except Exception as e:  # noqa: BLE001 - record and still try to restore
                ev["kill_error"] = str(e)[:500]
            ev["kill_done_s"] = round(self.clock() - base, 3)
            self._sleep_until(base, a.at_s + a.restore_after_s)   # restore even if cancelled
            ev["start_s"] = round(self.clock() - base, 3)
            try:
                self.ops.start(self.stack, a.target)
                self.ops.wait_healthy(self.stack, self.healthy_timeout_s)
                ev["healthy_s"] = round(self.clock() - base, 3)
            except Exception as e:  # noqa: BLE001
                ev["restore_error"] = str(e)[:500]
                self.error = f"restore of {a.target} failed: {e}"[:500]
            self.events.append(ev)
