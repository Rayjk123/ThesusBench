"""Implementation effort across submissions, independent of grading and deployment time."""
from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any

from theseus.report.churn import change_stats

_BASE_METERS = ("tokens_in", "tokens_out", "tokens", "usd", "wall_seconds")
METERS = _BASE_METERS + ("tokens_cache_read", "tokens_in_non_cache_read", "tokens_non_cache_read")


def _read(path: Path) -> dict:
    try:
        doc = json.loads(path.read_text())
        return doc if isinstance(doc, dict) else {}
    except (ValueError, OSError):
        return {}


def _usage(record: dict, agent: dict | None = None) -> dict:
    values = dict.fromkeys(METERS)
    for key in _BASE_METERS:
        value = record.get(key)
        values[key] = value if type(value) in (int, float) and math.isfinite(value) and value >= 0 else None
    if values["tokens"] is None and None not in (values["tokens_in"], values["tokens_out"]):
        values["tokens"] = values["tokens_in"] + values["tokens_out"]

    # The ledger includes reads in input. Only the corresponding agent artifact
    # retains the proxy breakdown. Cache writes still count as processed input.
    meter = (agent or record).get("meter")
    if not isinstance(meter, dict) or meter.get("requests") == 0:
        return values
    reads = meter.get("cache_read")
    incoming, outgoing = values["tokens_in"], values["tokens_out"]
    if type(reads) is not int or type(incoming) is not int or not 0 <= reads <= incoming:
        return values
    if "input" in meter or "cache_write" in meter:
        fresh, writes = meter.get("input"), meter.get("cache_write", 0)
        if any(type(n) is not int or n < 0 for n in (fresh, writes)) or fresh + writes + reads != incoming:
            return values
    values["tokens_cache_read"] = reads
    values["tokens_in_non_cache_read"] = incoming - reads
    if type(outgoing) is int and meter.get("output", outgoing) == outgoing:
        values["tokens_non_cache_read"] = incoming - reads + outgoing
    return values


def _sum(rows: list[dict]) -> dict:
    result = {}
    for key in METERS:
        values = [row[key] for row in rows]
        result[key] = None if None in values else round(sum(values), 9)
    return result


def _summary(total: dict, repair: dict, successes: int, outcomes: list[bool]) -> dict:
    return {
        "total": total, "repair": repair, "successful_changes": successes,
        "per_success": {key: round(value / successes, 9) if value is not None and successes else None
                        for key, value in total.items()},
        "regressions": sum(outcomes), "regression_checks": len(outcomes),
        "regression_frequency": sum(outcomes) / len(outcomes) if outcomes else None,
    }


def build(run_dir: Path) -> dict[str, Any]:
    """Count each submission once. A repair is work on attempt two or later.

    Regression frequency is the share of submissions with failures among those
    with at least one executed regression test. Unobserved suites are excluded.
    """
    root = Path(run_dir)
    meta = _read(root / "run.json")
    attempts = meta.get("attempts") or {}
    interrupted = meta.get("interrupted_attempts") or {}
    active = meta.get("active_attempt") or {}
    names = {p.stem for p in (root / "results").glob("[0-9][0-9].json")}
    names.update(meta.get("verdicts") or {})
    names.update(p.parent.parent.name for p in (root / "stages").glob("[0-9][0-9]/agent/agent.json"))
    names.update(key for key, rows in attempts.items() if rows)
    names.update(key for key, rows in interrupted.items() if rows)
    if active:
        names.add(f"{active['stage']:02d}")

    stages = {}
    outcomes = []
    for name in sorted(names):
        if not name.isdecimal():
            continue
        final = _read(root / "results" / f"{name}.json")
        rows = attempts.get(name) or []
        work = []
        checked = []
        pending = active.get("stage") == int(name)
        agent_path = Path("stages") / name / "agent" / "agent.json"

        for i, row in enumerate(rows, 1):
            # Only the current submission lives at the run root.
            archived = i < len(rows) or pending or row.get("artifact_path", ".") != "."
            directory = root / "attempts" / name / f"{i:02d}" if archived else root
            doc = _read(directory / "results" / f"{name}.json") if archived else final
            agent = _read(directory / agent_path)
            work.append((i, _usage(row.get("usage") or doc.get("cost") or agent, agent)))
            checked.append(doc)
        if pending or not rows:
            agent = _read(root / agent_path)
            if pending:
                work.append((active["attempt"], _usage(agent or final.get("cost") or {})))
            elif final or agent or not interrupted.get(name):
                work.append((1, _usage(final.get("cost") or agent, agent)))
                checked.append(final)
        for i, row in enumerate(interrupted.get(name, []), 1):
            agent = _read(root / "attempts" / name / f"interrupted-{i:02d}" / agent_path)
            work.append((row["attempt"], _usage(row.get("usage") or agent, agent)))

        observed = []
        for doc in checked:
            suite = (doc.get("suites") or {}).get("regression") or {}
            passed, failed = suite.get("passed"), suite.get("failed")
            if type(passed) is int and type(failed) is int and passed + failed > 0:
                observed.append(failed > 0)
        outcomes.extend(observed)
        stages[name] = _summary(
            _sum([u for _, u in work]), _sum([u for n, u in work if n > 1]),
            int(not pending and final.get("verdict") == "pass"), observed,
        )
        commits = [row.get("commit") for row in rows] if rows else [doc.get("commit") for doc in checked]
        changes = [change_stats(root, int(name), commit) for commit in commits]
        change = None
        if not pending and commits and commits[0] and commits[-1] == final.get("commit"):
            change = (changes[0] if len(changes) == 1 else
                      change_stats(root, int(name), commits[-1], first_commit=commits[0]))
        stages[name].update(repair_attempted=any(n > 1 for n, _ in work), change=change, attempt_changes=changes)
    summary = _summary(
        _sum([s["total"] for s in stages.values()]) if stages else _usage({}),
        _sum([s["repair"] for s in stages.values()]),
        sum(s["successful_changes"] for s in stages.values()), outcomes,
    )
    repairs = sum(s["repair_attempted"] for s in stages.values())
    return {**summary, "stages": stages, "stages_with_retries": repairs,
            "repair_frequency": repairs / len(stages) if stages else None}
