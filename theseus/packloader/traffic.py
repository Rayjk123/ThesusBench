"""The "Traffic" section the harness appends to every ticket (CONTRACTS.md section 11).

It's generated from the stage's load/load.yaml and seed/spec.yaml, the same files the load
test and the seeder read, so a ticket can never promise different numbers than the grader
checks. A stage without a load.yaml gets no section.
"""
from __future__ import annotations

from pathlib import Path

import yaml

from theseus.load.spec import LoadSpec, find_spec as find_load
from theseus.data.seed import find_spec as find_seed

OP_WORDS = {"get": "read one message", "post": "create", "patch": "edit",
            "delete": "delete", "list": "list"}
GROWTH = 3.0   # at least this jump over the previous stage's rate or data is called out


def _data(stage_dir: Path) -> dict[str, int]:
    """{"messages": 10000, ...}: every top-level seed entry that has a target_total."""
    p = find_seed(stage_dir)
    if p is None:
        return {}
    doc = yaml.safe_load(p.read_text()) or {}
    return {k: int(v["target_total"]) for k, v in doc.items()
            if isinstance(v, dict) and "target_total" in v}


def _previous(stage_dir: Path) -> tuple[LoadSpec | None, dict[str, int]]:
    stages = sorted(p for p in stage_dir.parent.iterdir()
                    if p.is_dir() and p.name[:2].isdigit() and p.name < stage_dir.name)
    for p in reversed(stages):
        spec = find_load(p)
        if spec is not None:
            return spec, _data(p)
    return None, {}


def _n(x: float) -> str:
    return f"{int(x):,}" if float(x).is_integer() else f"{x:g}"


def _pct(x: float) -> str:
    return f"{x * 100:g}%"


def traffic_section(stage_dir: Path) -> str:
    stage_dir = Path(stage_dir)
    spec = find_load(stage_dir)
    if spec is None:
        return ""
    data = _data(stage_dir)
    prev, prev_data = _previous(stage_dir)

    total = sum(spec.mix.values()) or 1
    mix = ", ".join(f"{round(w * 100 / total)}% {OP_WORDS.get(op, op)}"
                    for op, w in sorted(spec.mix.items(), key=lambda kv: -kv[1]))
    lines = ["## Traffic", ""]

    growth = []
    if prev is not None and spec.rate >= prev.rate * GROWTH:
        growth.append(f"traffic is up {spec.rate / prev.rate:.0f}x")
    for k, v in data.items():
        if prev_data.get(k) and v >= prev_data[k] * GROWTH:
            growth.append(f"there are {v / prev_data[k]:.0f}x as many {k}")
    if growth:
        lines += [f"**We're growing fast:** since the last release, {' and '.join(growth)}. "
                  "Check that your design still holds at this size.", ""]

    if data:
        held = " and ".join(f"about {_n(v)} {k}" for k, v in data.items())
        lines.append(f"- Production holds {held}.")
    lines.append(f"- It serves {_n(spec.rate)} requests per second: {mix}.")
    if spec.p95_ms is not None:
        scope = ("requests" if not spec.p95_of else
                 " and ".join(OP_WORDS.get(o, o) for o in spec.p95_of) + " requests")
        lines.append(f"- Target: 95% of {scope} answered within {_n(spec.p95_ms)} ms.")
    if spec.error_rate is not None:
        lines.append(f"- Fewer than {_pct(spec.error_rate)} of requests may fail.")
    for a in spec.chaos:
        if a.action == "kill_replica":
            during = (f", and fewer than {_pct(spec.chaos_error_rate)} of requests may fail meanwhile"
                      if spec.chaos_error_rate is not None else "")
            lines.append(f"- One replica goes down for {_n(a.restore_after_s)} seconds partway "
                         f"through{during}.")
    if spec.lost_writes:
        lines.append("- Every write you acknowledge must still be there afterwards.")
    return "\n".join(lines) + "\n"
