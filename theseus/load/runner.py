"""k6 runner (task L1), chaos and lost writes (L2), background traffic.

Layout under out_dir:
  attempt-1/  raw.jsonl (one line per request), k6.log, summary.json (k6), k6-stdout.txt,
              k6-cmd.json, chaos.json, attempt.json (windows, checks, lost writes)
  attempt-2/  only if attempt 1 was a near miss
  result.json the LoadResult (as_results() plus extra)
"""
from __future__ import annotations

import json
import tempfile
import threading
import time
from dataclasses import asdict
from pathlib import Path
from typing import Callable

from theseus.load import windows as W
from theseus.load.api import BackgroundTraffic, LoadResult, TrafficStats
from theseus.load.chaos import ChaosScheduler, EnvOps
from theseus.load.k6proc import K6Process, rate_args
from theseus.load.lostwrites import verify_ids
from theseus.load.spec import LoadSpec, find_spec

SETUP_BUDGET_S = 300     # k6 setup() (pool creation) may take this long
BG_MAX_S = 6 * 3600      # background traffic ends by itself after this, in case nobody stops it


class LoadRunError(RuntimeError):
    """The harness could not run the load test (k6 didn't start). Not the app's fault."""


def k6_env(spec: LoadSpec, rate_scale: float = 1.0, duration_s: float | None = None,
           pool: int | None = None, tokens: int | None = None, mix: dict | None = None,
           anon_writes_401_ok: bool = False) -> dict:
    rate = spec.rate * rate_scale
    n, unit = rate_args(rate)
    per_s = rate
    env = {
        "RATE": n, "TIME_UNIT": unit,
        "DURATION": f"{int(duration_s if duration_s is not None else spec.duration_s)}s",
        "POOL": pool if pool is not None else spec.pool,
        "MIX": json.dumps(mix or spec.mix, separators=(",", ":")),
        "MAX_VUS": max(20, min(400, int(per_s * 1.5))),
        "REQ_TIMEOUT": "10s",
        "TOKENS": tokens if tokens is not None else spec.tokens,
    }
    if anon_writes_401_ok:
        env["ANON_WRITES_401_OK"] = 1
    if spec.walk_pages:
        env["WALK_PAGES"], env["WALK_LIMIT"] = spec.walk_pages, spec.walk_limit
    return env


# ---------------------------------------------------------------------------
# Analysis (pure)
# ---------------------------------------------------------------------------
def analyse(raw: W.Raw, spec: LoadSpec, chaos_events: list[dict], chaos_on: bool) -> dict:
    intervals = W.chaos_intervals(chaos_events) if chaos_on else []
    steady_r, chaos_r, warm_r = W.split(raw, spec.warmup_s, intervals, end_s=spec.duration_s)
    chaos_len = W.covered_s(spec.warmup_s, spec.duration_s, intervals)
    steady_len = spec.duration_s - spec.warmup_s - chaos_len
    tol = spec.rate * 1.0          # one second of requests: window-edge jitter
    steady = W.window_stats(steady_r, spec.p95_of, expected=spec.rate * steady_len, tolerance=tol)
    chaos = W.window_stats(chaos_r, spec.p95_of, expected=spec.rate * chaos_len, tolerance=tol) if intervals else None
    checks = W.evaluate(steady, chaos, spec.p95_ms, spec.error_rate,
                        spec.chaos_error_rate if chaos is not None else None, spec.p95_by_name)
    if not any(r.get("ok") for r in steady_r):
        checks.append(W.Check("steady_successful_requests", None, 1, False, False))
    if chaos_len > 0 and not any(r.get("ok") for r in chaos_r):
        checks.append(W.Check("chaos_successful_requests", None, 1, False, False))
    return {
        "windows": {
            "warmup": {"requests": len(warm_r), "until_s": spec.warmup_s},
            "steady": steady,
            "chaos": chaos,
            "chaos_intervals_s": [[round(a, 3), round(b, 3)] for a, b in intervals],
        },
        "checks": [c.as_dict() for c in checks],
        "thresholds_met": W.all_met(checks),
        "near_miss": W.needs_rerun(checks),
        "badness": list(W.badness(checks)),
        "_checks": checks,
    }


def choose(a: dict, b: dict) -> dict:
    """The better of two attempts (lower badness); ties go to the first."""
    return b if tuple(b["badness"]) < tuple(a["badness"]) else a


# ---------------------------------------------------------------------------
# One attempt on Docker
# ---------------------------------------------------------------------------
class KillWatcher:
    """Streams `docker events` for kills of the chaos targets while the attempt runs.

    Docker keeps only the last 256 events in memory, and healthcheck execs from every stack
    on the host fill that in about a minute, so querying `--since` after the run misses them."""

    def __init__(self, stack: str, targets: list[str]):
        import subprocess
        from theseus.env import dockercli as d
        self.names = {d.container_name(stack, t): t for t in targets}
        args = ["docker", "events", "--filter", "event=kill", "--format", "{{json .}}"]
        for n in self.names:
            args += ["--filter", f"container={n}"]
        self.proc = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
                                     env=d.docker_env())
        self.kills: list[tuple[str, int]] = []      # (target, timeNano)
        self._t = threading.Thread(target=self._read, daemon=True)
        self._t.start()

    def _read(self):
        for line in self.proc.stdout:
            try:
                e = json.loads(line)
            except ValueError:
                continue
            attrs = (e.get("Actor") or {}).get("Attributes") or {}
            if attrs.get("signal") in ("9", "KILL") and attrs.get("name") in self.names:
                self.kills.append((self.names[attrs["name"]], int(e["timeNano"])))

    def close(self):
        time.sleep(0.5)
        self.proc.terminate()
        try:
            self.proc.wait(10)
        except Exception:  # noqa: BLE001
            self.proc.kill()
        self._t.join(5)


def _docker_kill_offsets(events: list[dict], kills: list[tuple[str, int]], t0_ms: float | None) -> None:
    """Add docker_kill_offset_s (Docker's event time, in k6's clock domain) to each fired kill."""
    if t0_ms is None:
        return
    used = set()
    for ev in events:
        if "kill_s" not in ev:
            continue
        for i, (target, ns) in enumerate(kills):
            if i in used or target != ev["target"]:
                continue
            off = ns / 1e9 - t0_ms / 1000
            if abs(off - ev["kill_s"]) < 30:
                used.add(i)
                ev["docker_kill_offset_s"] = round(off, 3)
                ev["docker_kill_delta_s"] = round(off - ev["at_s"], 3)
                break


def run_attempt(stack: str, spec: LoadSpec, out: Path, chaos_on: bool, ops: EnvOps | None = None) -> dict:
    from theseus.env import api as env
    ops = ops or EnvOps()
    out.mkdir(parents=True, exist_ok=True)
    ops.wait_healthy(stack, 180)
    proc = K6Process(stack, spec.dir, spec.script, out, k6_env(spec), name_hint="k6")
    sched = watcher = None
    if chaos_on and spec.chaos:
        try:
            watcher = KillWatcher(stack, sorted({c.target for c in spec.chaos}))
        except Exception:  # noqa: BLE001 - timing evidence only
            watcher = None
        sched = ChaosScheduler(stack, spec.chaos, proc.started, lambda: proc.started_mono, ops=ops)
        sched.start()
    try:
        rc = proc.wait(timeout=SETUP_BUDGET_S + spec.duration_s + 120)
    finally:
        if sched is not None:
            sched.cancel()
            sched.join(timeout=300)
        if watcher is not None:
            watcher.close()
    events = sched.events if sched else []
    raw = W.parse_lines(proc.raw_path.read_text().splitlines())
    if raw.t0_ms is None:
        tail = proc.log_path.read_text()[-2000:] if proc.log_path.exists() else ""
        raise LoadRunError(f"k6 did not start (rc={rc}) for {stack}:\n{tail}")
    if watcher is not None:
        _docker_kill_offsets(events, watcher.kills, raw.t0_ms)
    (out / "chaos.json").write_text(json.dumps({"events": events, "error": sched.error if sched else None}, indent=1))

    a = analyse(raw, spec, events, chaos_on)
    a["k6_rc"] = rc
    a["chaos_events"] = events
    a["pool"] = {"created": sum(1 for r in raw.pool if r.get("ok")), "wanted": spec.pool}
    a["k6_warnings"] = raw.other[:20]
    foreign = W.foreign_ids(raw)
    a["foreign_ids"] = {"count": len(foreign), "sample": foreign[:10]}
    a["dropped_iterations"] = _dropped(out / "summary.json")
    a["lost_writes"] = verify_ids(
        W.lost_write_candidates(raw) if spec.lost_writes else [],
        lambda: ops.wait_healthy(stack, 180),
        lambda: env.endpoints(stack)["lb"],
    )
    (out / "attempt.json").write_text(json.dumps({k: v for k, v in a.items() if not k.startswith("_")}, indent=1))
    return a


def _dropped(summary: Path) -> int | None:
    try:
        m = json.loads(summary.read_text())["metrics"]
        return int(m.get("dropped_iterations", {}).get("count", 0))
    except Exception:  # noqa: BLE001
        return None


# ---------------------------------------------------------------------------
# run() and background()
# ---------------------------------------------------------------------------
def run(stack: str, stage_dir: Path, out_dir: Path, chaos: bool = True,
        attempt: Callable[..., dict] = run_attempt) -> LoadResult | None:
    spec = find_spec(Path(stage_dir))
    if spec is None:
        return None
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    attempts = [attempt(stack, spec, out_dir / "attempt-1", chaos)]
    if attempts[0]["near_miss"]:
        attempts.append(attempt(stack, spec, out_dir / "attempt-2", chaos))
    best = attempts[0] if len(attempts) == 1 else choose(*attempts)
    steady = best["windows"]["steady"]
    chaos_w = best["windows"]["chaos"]
    verification = [a["lost_writes"] for a in attempts]
    lost = sum(v["lost"] for v in verification)   # any lost write in any attempt counts
    result = LoadResult(
        p95_ms=float(steady["p95_ms"] or 0.0),
        error_rate=round(float(steady["error_rate"]), 6),
        chaos_error_rate=None if chaos_w is None else round(float(chaos_w["error_rate"]), 6),
        lost_writes=int(lost),
        thresholds_met=bool(best["thresholds_met"]),
        reruns=len(attempts) - 1,
        unverified_writes=sum(v.get("unverified", 0) for v in verification),
        verification_error=any(v.get("verification_error") for v in verification),
        extra={
            "chosen_attempt": attempts.index(best) + 1,
            "checks": best["checks"],
            "windows": best["windows"],
            "lost_writes": verification,
            "chaos_events": best.get("chaos_events", []),
            "dropped_iterations": best.get("dropped_iterations"),
            "foreign_ids": sum(a.get("foreign_ids", {}).get("count", 0) for a in attempts),
            "attempts": [{"thresholds_met": a["thresholds_met"], "checks": a["checks"]} for a in attempts],
            "spec": {"rate": spec.rate, "duration_s": spec.duration_s, "warmup_s": spec.warmup_s,
                     "mix": spec.mix, "p95_of": spec.p95_of, "p95_by_name": spec.p95_by_name,
                     "tokens": spec.tokens, "chaos": [asdict(c) for c in spec.chaos] if chaos else []},
        },
    )
    (out_dir / "result.json").write_text(json.dumps(
        {"load": result.as_results(), "thresholds_met": result.thresholds_met, "reruns": result.reruns,
         "extra": result.extra}, indent=1, default=str))
    return result


class _Background(BackgroundTraffic):
    def __init__(self, proc: K6Process):
        self.proc = proc
        self._stats: TrafficStats | None = None
        self._lock = threading.Lock()

    def created_ids(self) -> list:
        """IDs this traffic created (201) and never tried to delete: setup pool and run posts."""
        if not self.proc.raw_path.exists():
            return []
        return W.lost_write_candidates(W.parse_lines(self.proc.raw_path.read_text().splitlines()))

    def stop(self) -> TrafficStats:
        with self._lock:
            if self._stats is None:
                try:
                    self.proc.stop()
                finally:
                    if self.proc.running():
                        self.proc.kill()
                req, err = self.proc.counts()
                self._stats = TrafficStats(requests=req, errors=err, error_rate=(err / req) if req else 0.0)
            return self._stats


def _bg_dir(stack: str) -> Path:
    try:
        from theseus.env.stack import stack_dir
        base = stack_dir(stack)
        if base.is_dir():
            p = base / "load-bg" / time.strftime("%Y%m%dT%H%M%S")
            p.mkdir(parents=True, exist_ok=True)
            return p
    except Exception:  # noqa: BLE001
        pass
    return Path(tempfile.mkdtemp(prefix=f"theseus-bg-{stack}-"))


def background(stack: str, stage_dir: Path, rate_scale: float = 0.1,
               start_timeout_s: float = 120, *, mix: dict | None = None,
               anon_writes_401_ok: bool = False) -> BackgroundTraffic | None:
    """``mix`` overrides the stage's mix; ``anon_writes_401_ok`` counts a 401 on an anonymous
    write as expected (the rollout into a pack's ``auth_from`` stage, whose new replicas refuse
    the old stage's anonymous posts while old replicas still accept them)."""
    spec = find_spec(Path(stage_dir))
    if spec is None:
        return None
    pool = max(20, int(spec.pool * rate_scale))
    tokens = max(10, int(spec.tokens * rate_scale)) if spec.tokens else 0
    env = k6_env(spec, rate_scale=rate_scale, duration_s=BG_MAX_S, pool=pool, tokens=tokens,
                 mix=mix, anon_writes_401_ok=anon_writes_401_ok)
    env["BACKGROUND_TRAFFIC"] = 1
    proc = K6Process(stack, spec.dir, spec.script, _bg_dir(stack), env, name_hint="k6bg")
    if not proc.started.wait(start_timeout_s) and not proc.running():
        tail = proc.log_path.read_text()[-1500:] if proc.log_path.exists() else ""
        raise LoadRunError(f"background k6 exited before starting on {stack}:\n{tail}")
    return _Background(proc)
