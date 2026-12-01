"""A simple host-side traffic generator with the BackgroundTraffic interface.

Stand-in for `theseus.load.api.background()` (owned by the `load` session) in tests and
integration runs, and usable on its own: a fixed-rate GET/POST mix against the LB.
POST /messages must answer 201 and GET /messages/{id} (ids this generator created) 200;
anything else, a timeout or a connection failure is an error.
"""
from __future__ import annotations

import random
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import httpx

from theseus.load.api import BackgroundTraffic, TrafficStats


class HostTraffic(BackgroundTraffic):
    def __init__(self, lb: str, rps: float = 20, get_ratio: float = 0.7, seed: int = 0,
                 timeout: float = 5.0, transport: httpx.BaseTransport | None = None, workers: int = 16):
        self.rps, self.get_ratio = rps, get_ratio
        self.rng = random.Random(seed)
        self.client = httpx.Client(base_url=lb, timeout=timeout, transport=transport,
                                   limits=httpx.Limits(max_connections=workers))
        self.pool = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="traffic")
        self.ids: list[int] = []
        self.lock = threading.Lock()
        self.requests = self.errors = 0
        self.samples: list[dict] = []
        self.t0 = time.monotonic()
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._loop, daemon=True, name="traffic-sched")
        self._thread.start()

    def _record(self, method: str, path: str, status: int | None, err: str | None, ok: bool) -> None:
        with self.lock:
            self.requests += 1
            if not ok:
                self.errors += 1
                if len(self.samples) < 50:
                    self.samples.append({"t": round(time.monotonic() - self.t0, 3), "method": method,
                                         "path": path, "status": status, "error": err})

    def _one(self, do_get: bool, mid: int | None, n: int) -> None:
        if do_get and mid is not None:
            method, path, want = "GET", f"/messages/{mid}", 200
        else:
            method, path, want = "POST", "/messages", 201
        try:
            if method == "GET":
                r = self.client.get(path)
            else:
                r = self.client.post(path, json={"body": f"background traffic #{n} ☕"})
        except httpx.HTTPError as e:
            self._record(method, path, None, f"{type(e).__name__}: {e}"[:200], False)
            return
        ok = r.status_code == want
        self._record(method, path, r.status_code, None if ok else r.text[:200], ok)
        if ok and method == "POST":
            try:
                with self.lock:
                    self.ids.append(int(r.json()["id"]))
            except (ValueError, KeyError, TypeError):
                pass

    def _loop(self) -> None:
        interval = 1.0 / self.rps
        nxt = time.monotonic()
        n = 0
        while not self._stop.is_set():
            with self.lock:
                mid = self.rng.choice(self.ids) if self.ids else None
            self.pool.submit(self._one, self.rng.random() < self.get_ratio, mid, n)
            n += 1
            nxt += interval
            self._stop.wait(max(0.0, nxt - time.monotonic()))

    def stop(self) -> TrafficStats:
        self._stop.set()
        self._thread.join(timeout=5)
        self.pool.shutdown(wait=True)
        self.client.close()
        with self.lock:
            rate = self.errors / self.requests if self.requests else 0.0
            return TrafficStats(requests=self.requests, errors=self.errors, error_rate=rate)


def host_background(rps: float = 20):
    """A drop-in for theseus.load.api.background that uses HostTraffic (tests, integration)."""
    from theseus.env import api as env_api

    def background(stack: str, stage_dir, rate_scale: float = 0.1):
        return HostTraffic(env_api.endpoints(stack)["lb"], rps=rps)

    return background
