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
            "delete": "delete", "list": "list", "login": "log in",
            "walk": "load more (next page with a cursor)", "user_list": "list one user's messages",
            "profile": "read a profile", "follow_list": "read a follow list",
            "feed": "read the home feed", "explore": "read Explore", "notifications": "read the inbox",
            "community_post": "post to a community", "community_reply": "reply in a community",
            "community_explore": "read community Explore", "community_feed": "read a community feed",
            "community_notifications": "read a community inbox",
            "private_member": "read a private post as a member",
            "private_outsider": "check that a nonmember gets 404 for a private post",
            "hidden_message": "check that a hidden post returns 404",
            "report_review": "read the community report queue as a moderator",
            "schedule_status": "read a scheduled post as its author",
            "delegated_read": "read a private post with an authorized client",
            "revoked_read": "check that a revoked client receives 401",
            "export_download": "download an account export as the owner",
            "foreign_export": "check that a different user gets 404 for the export",
            "old_link": "read a merged post through its source link",
            "legacy_client": "check a registered legacy reader receives migration guidance before retirement"}
NAME_WORDS = {"get": "reads of one message", "post": "creates", "patch": "edits",
              "delete": "deletes", "list": "list requests", "login": "logins",
              "walk": "cursor pages up to page 99", "walk_deep": "cursor pages 100 and deeper",
              "user_list": "per-user list requests"}


def _names(ops) -> str:
    words = [NAME_WORDS.get(o, f"{o} requests") for o in ops]
    return words[0] if len(words) == 1 else ", ".join(words[:-1]) + " and " + words[-1]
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
    lines.append(f"- The run lasts {spec.duration_s:g} seconds including {spec.warmup_s:g} seconds "
                 "of warmup. Warmup requests are excluded from the latency and error targets.")
    if spec.walk_pages:
        lines.append(f"- People scroll: \"load more\" walks follow the cursor up to page "
                     f"{_n(spec.walk_pages)} at {_n(spec.walk_limit)} messages a page, and every depth "
                     "counts toward the target.")
    if spec.tokens and "follow" in spec.mix:
        lines.append(f"- Follow changes come from about {_n(spec.tokens)} signed-in users.")
    elif spec.tokens:
        lines.append(f"- Writes come from about {_n(spec.tokens)} signed-in users, each editing only "
                     "their own messages; reads are anonymous.")
    if spec.p95_ms is not None:
        if spec.p95_of:
            scope = _names(spec.p95_of)
        elif spec.p95_by_name:
            scope = "all requests combined"
        else:
            scope = "requests"
        lines.append(f"- Target: 95% of {scope} answered within {_n(spec.p95_ms)} ms.")
    for name, limit in sorted(spec.p95_by_name.items()):
        lines.append(f"- Target: 95% of {_names([name])} answered within {_n(limit)} ms.")
    if spec.error_rate is not None:
        lines.append(f"- Fewer than {_pct(spec.error_rate)} of requests may fail.")
    for a in spec.chaos:
        target = "One replica" if a.action == "kill_replica" else {"redis": "Redis", "rabbitmq": "RabbitMQ"}[a.target]
        during = (f", and fewer than {_pct(spec.chaos_error_rate)} of requests may fail meanwhile"
                  if spec.chaos_error_rate is not None else "")
        lines.append(f"- {target} goes down for {_n(a.restore_after_s)} seconds partway through{during}.")
        if a.redis_fail_closed:
            lines.append("- While Redis is down, signed-in workload requests must return 503 with "
                         "session_unavailable and anonymous reads must succeed. The harness checks both "
                         "after a one-second margin at each edge of confirmed downtime. Only those expected "
                         "session errors are exempt during Redis shutdown and restart. Recovery requires a "
                         "successful signed-in request.")
    if spec.chaos:
        lines.append("- The outage window includes restart, health checks and two more seconds. "
                     "Normal latency and error limits apply outside that window after warmup.")
    if spec.chaos_recovery_s is not None:
        lines.append(f"- Within {_n(spec.chaos_recovery_s)} seconds of the restart request, the target and "
                     "stack must be healthy and a new workload request must complete successfully.")
    if spec.lost_writes:
        lines.extend([
            "- Every write you acknowledge must still be there afterwards.",
            ("- After load, the harness reads acknowledged message creates and replies through the load "
            "balancer, excluding IDs targeted for deletion. Each ID gets up to three reads with a "
            "10-second HTTP timeout and delays of 0.5 and 1 second between attempts."),
            ("- A 200 confirms readability. Three 404s count as a missing write and stop the run. "
            "Other unresolved reads count as unverified and fail performance. A repair is possible "
            "if the stage budget and retry policy allow it."),
        ])
    if "schedule_status" in spec.mix:
        lines.append("- Twelve posts share a due time around 55 seconds into traffic, during the "
                     "replica outage. Status reads must show publication and a message ID by 80 seconds.")
    if "export_download" in spec.mix:
        lines.append("- An export requested at setup must be downloadable by its owner within 10 seconds.")
    if spec.paired_feeds:
        lines.append("- After warmup, each of three equal paired trials includes both viewer groups "
                     "at equal scheduled rates, including outage traffic. Each group needs nonempty "
                     "first pages, feed p95 under 50 ms and celebrity create p95 under 200 ms. "
                     "Report small-author share, errors and median feed p95 difference. "
                     "Check delivery in both feed orders within five seconds before the spike.")
    if spec.stretch:
        from theseus.load.stretch import targets

        lines.append("- Optional bonus after passing with full seed and load, with zero dropped "
                     "iterations. All limits below are inclusive. Missing a bonus never costs a retry.")
        for points, tier in enumerate(("Advanced", "Exceptional"), 1):
            limits = targets(spec, points == 2)
            text = ", ".join(f"{key} ≤ {_n(value)}" for key, value in limits.items())
            lines.append(f"- {tier} (+{points} total, error rates as fractions) — {text}.")
    return "\n".join(lines) + "\n"
