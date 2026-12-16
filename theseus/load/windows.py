"""Pure analysis of the raw per-request log: windows, p95, error rates, thresholds, re-runs,
lost-write candidates. No Docker, no I/O beyond reading lines."""
from __future__ import annotations

import json
import math
from dataclasses import dataclass, field
from typing import Iterable

NEAR_MISS = 0.10        # a miss within 10% of the threshold triggers one re-run
CHAOS_GRACE_S = 2.0     # the chaos window runs this long past the replica being healthy again


@dataclass
class Raw:
    t0_ms: float | None = None                 # scenario start (k6 clock), from the start marker
    records: list[dict] = field(default_factory=list)   # requests after the start marker
    pool: list[dict] = field(default_factory=list)      # setup() pool creates
    other: list[str] = field(default_factory=list)      # non-JSON lines (k6 warnings)


def parse_line(line: str):
    line = line.strip()
    if not line.startswith("{"):
        return None
    try:
        return json.loads(line)
    except ValueError:
        return None


def parse_lines(lines: Iterable[str]) -> Raw:
    raw = Raw()
    for line in lines:
        obj = parse_line(line)
        if obj is None:
            if line.strip():
                raw.other.append(line.rstrip("\n"))
            continue
        if obj.get("ev") == "start":
            raw.t0_ms = float(obj["t"])
        elif obj.get("ev"):
            continue
        elif obj.get("n") == "pool":
            raw.pool.append(obj)
        elif "n" in obj:
            raw.records.append(obj)
    return raw


def offset_s(rec: dict, t0_ms: float) -> float:
    return (float(rec["t"]) - t0_ms) / 1000.0


def percentile(values: list[float], q: float) -> float | None:
    """Linear interpolation between closest ranks (what k6 and numpy use)."""
    if not values:
        return None
    v = sorted(values)
    if len(v) == 1:
        return float(v[0])
    pos = (len(v) - 1) * q / 100.0
    lo = math.floor(pos)
    hi = min(lo + 1, len(v) - 1)
    return float(v[lo] + (v[hi] - v[lo]) * (pos - lo))


def window_stats(records: list[dict], p95_of: list[str] | None = None, expected: float | None = None,
                 tolerance: float = 0.0) -> dict:
    """Stats for one window. `expected` is rate x window length: constant-arrival-rate starts
    exactly that many requests unless k6 ran out of VUs because the app is too slow (dropped
    iterations). The shortfall beyond `tolerance` counts as errors ("missing")."""
    n = len(records)
    missing = 0 if expected is None else max(0, int(round(expected - n - tolerance)))
    errors = sum(1 for r in records if not r.get("ok"))
    scoped = [r for r in records if p95_of is None or r["n"] in p95_of]
    by_name: dict[str, dict] = {}
    for name in sorted({r["n"] for r in records}):
        rs = [r for r in records if r["n"] == name]
        by_name[name] = {"requests": len(rs), "errors": sum(1 for r in rs if not r.get("ok")),
                         "p95_ms": _round(percentile([r["d"] for r in rs], 95))}
    total = n + missing
    return {
        "requests": n,
        "errors": errors + missing,
        "missing": missing,
        "error_rate": ((errors + missing) / total) if total else 0.0,
        "p95_ms": _round(percentile([r["d"] for r in scoped], 95)),
        "p95_all_ms": _round(percentile([r["d"] for r in records], 95)),
        "p50_ms": _round(percentile([r["d"] for r in scoped], 50)),
        "by_name": by_name,
    }


def _round(x):
    return None if x is None else round(x, 2)


def in_any(x: float, intervals: list[tuple[float, float]]) -> bool:
    return any(a <= x < b for a, b in intervals)


def chaos_intervals(events: list[dict], grace_s: float = CHAOS_GRACE_S) -> list[tuple[float, float]]:
    """From the chaos scheduler's events: [kill offset, healthy offset + grace) per action."""
    out = []
    for e in events:
        start = e.get("kill_s")
        if start is None:
            continue
        end = e.get("healthy_s") or e.get("start_s") or start
        out.append((float(start), float(end) + grace_s))
    return out


def split(raw: Raw, warmup_s: float, intervals: list[tuple[float, float]], end_s: float | None = None):
    """Return (steady, chaos, warmup) record lists. Requests are placed by their start time."""
    steady, chaos, warm = [], [], []
    if raw.t0_ms is None:
        return steady, chaos, warm
    for r in raw.records:
        off = offset_s(r, raw.t0_ms)
        if off < warmup_s:
            warm.append(r)
        elif end_s is not None and off >= end_s:
            continue
        elif in_any(off, intervals):
            chaos.append(r)
        else:
            steady.append(r)
    return steady, chaos, warm


@dataclass
class Check:
    name: str
    value: float | None
    limit: float
    met: bool
    near: bool

    @property
    def headroom(self) -> float | None:
        if self.value is None or not self.limit:
            return None
        return round((self.limit - self.value) / self.limit, 4)

    def as_dict(self) -> dict:
        return {"name": self.name, "value": self.value, "limit": self.limit, "met": self.met,
                "near_miss": self.near, "headroom": self.headroom}


def check(name: str, value: float | None, limit: float | None) -> Check | None:
    if limit is None:
        return None
    if value is None:     # no requests in the window: can't be met
        return Check(name, None, float(limit), False, False)
    met = value < limit or (limit == 0 and value == 0)
    near = (not met) and value <= limit * (1 + NEAR_MISS)
    return Check(name, value, float(limit), met, near)


def evaluate(steady: dict, chaos: dict | None, p95_ms=None, error_rate=None, chaos_error_rate=None,
             p95_by_name: dict[str, float] | None = None) -> list[Check]:
    cs = [check("p95_ms", steady["p95_ms"], p95_ms), check("error_rate", steady["error_rate"], error_rate)]
    for name, limit in sorted((p95_by_name or {}).items()):   # e.g. logins, which pay for a slow hash
        cs.append(check(f"p95_ms[{name}]", (steady["by_name"].get(name) or {}).get("p95_ms"), limit))
    if chaos is not None:
        cs.append(check("chaos_error_rate", chaos["error_rate"], chaos_error_rate))
    return [c for c in cs if c is not None]


def all_met(checks: list[Check]) -> bool:
    return all(c.met for c in checks)


def needs_rerun(checks: list[Check]) -> bool:
    """One re-run if something missed and every miss is a near miss (within 10%)."""
    missed = [c for c in checks if not c.met]
    return bool(missed) and all(c.near for c in missed)


def badness(checks: list[Check]) -> tuple:
    """Sort key: lower is better. Met beats missed, then the worst value/limit ratio."""
    worst = 0.0
    for c in checks:
        if c.value is None:
            worst = math.inf
        elif c.limit:
            worst = max(worst, c.value / c.limit)
        elif c.value > 0:
            worst = math.inf
    return (0 if all_met(checks) else 1, worst)


def lost_write_candidates(raw: Raw) -> list:
    """IDs acknowledged with 201 (pool and run creates) that the run never tried to delete.

    A DELETE that failed may still have deleted, so any attempted delete excludes the ID."""
    created, deleted = [], set()
    for r in raw.pool + raw.records:
        if r.get("n") in ("pool", "post", "reply", "celebrity_post") and r.get("s") == 201 and r.get("id") is not None:
            created.append(r["id"])
        elif r.get("n") in ("community_post", "community_reply") and r.get("s") == 201:
            if not r.get("community") or not r.get("id"):
                raise ValueError("Acknowledged community write lacks its scope or ID")
            created.append((r["community"], r["id"]))
        elif r.get("n") == "delete" and r.get("id") is not None:
            deleted.add(_key(r["id"]))
    seen, out = set(), []
    for i in created:
        k = _key(i)
        if k in deleted or k in seen:
            continue
        seen.add(k)
        out.append(i)
    return out


def _key(i) -> str:
    return str(i)


def foreign_ids(raw: Raw) -> list:
    """IDs the run read, patched or deleted without having created them (must be empty)."""
    created = {_key(r["id"]) for r in raw.pool + raw.records
               if r.get("n") in ("pool", "post", "reply", "celebrity_post") and r.get("s") == 201 and r.get("id") is not None}
    out = []
    for r in raw.records:
        if r.get("n") in ("get", "patch", "delete") and r.get("id") is not None and _key(r["id"]) not in created:
            out.append(r["id"])
    return out


def covered_s(start: float, end: float, intervals: list[tuple[float, float]]) -> float:
    """Length of [start, end) covered by the union of intervals."""
    pts = sorted((max(a, start), min(b, end)) for a, b in intervals if b > start and a < end)
    total, cur_a, cur_b = 0.0, None, None
    for a, b in pts:
        if cur_b is None or a > cur_b:
            if cur_b is not None:
                total += cur_b - cur_a
            cur_a, cur_b = a, b
        else:
            cur_b = max(cur_b, b)
    if cur_b is not None:
        total += cur_b - cur_a
    return total
