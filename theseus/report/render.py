"""Run reporter (R5): `theseus report <run dir>` writes report.json and report.html from
run.json, results/NN.json and the per-stage records."""
from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

import jinja2

from theseus.report import efficiency

SUITES = ("feature", "regression", "retirement", "persistence", "security")


def _read(p: Path) -> Any:
    try:
        return json.loads(p.read_text())
    except (OSError, ValueError):
        return None


def build(run_dir: Path) -> dict[str, Any]:
    run_dir = Path(run_dir)
    meta = _read(run_dir / "run.json") or {}
    stages = []
    attempts = meta.get("attempts") or {}
    interrupted_attempts = meta.get("interrupted_attempts") or {}
    totals = {"wall_seconds": 0.0, "tokens_in": 0, "tokens_out": 0, "usd": 0.0}
    has_usd = False
    for rp in sorted((run_dir / "results").glob("[0-9][0-9].json")):
        r = _read(rp) or {}
        n = int(rp.stem)
        sdir = run_dir / "stages" / rp.stem
        steps = _read(sdir / "steps.json") or {}
        agent = _read(sdir / "agent" / "agent.json") or {}
        rollout = _read(sdir / "rollout.json") or {}
        suites = {}
        for s in SUITES:
            v = (r.get("suites") or {}).get(s)
            if v is None:
                continue
            ran = v["passed"] + v["failed"]
            suites[s] = {"passed": v["passed"], "failed": v["failed"], "skipped": v.get("skipped", 0),
                         "critical_failed": v.get("critical_failed", 0),
                         "rate": round(v["passed"] / ran, 4) if ran else None,
                         "failures": [f["id"] for f in v.get("failures", [])][:50]}
        cost = r.get("cost") or {}
        load = r.get("load") or {}
        measurement = _read(sdir / "load" / "result.json") or {}
        thresholds_met = load.get("thresholds_met")
        if load and "thresholds_met" not in load:
            thresholds_met = measurement.get("thresholds_met")
        if not attempts.get(rp.stem):
            for k in ("wall_seconds", "tokens_in", "tokens_out"):
                totals[k] += cost.get(k) or 0
            if cost.get("usd") is not None:
                totals["usd"] += cost["usd"]
                has_usd = True
        stages.append({
            "delivery": r.get("delivery"), "stretch": r.get("stretch"),
            "cohorts": (measurement.get("extra") or {}).get("cohorts"),
            "chaos_recovery": (measurement.get("extra") or {}).get("chaos_recovery") or [],
            "stage": n, "verdict": r.get("verdict"), "commit": r.get("commit"), "deploy": r.get("deploy") or {},
            "functional_verdict": r.get("functional_verdict"), "performance_verdict": r.get("performance_verdict"),
            "rollout_traffic": rollout.get("traffic"), "rollout_requests": rollout.get("requests"),
            "suites": suites, "contract_violations": r.get("contract_violations", 0),
            "load": r.get("load"), "static": r.get("static"), "cost": cost,
            "load_thresholds_met": thresholds_met if type(thresholds_met) is bool else None,
            "legacy_lost_or_unverified_writes": load.get("lost_writes") if "unverified_writes" not in load else None,
            "agent": {k: agent.get(k) for k in ("stopped", "message", "credential_kind", "official", "model",
                                                "mode") if k in agent},
            "steps": [{k: e.get(k) for k in ("step", "name", "status", "seconds", "message")}
                      for e in steps.get("steps", [])],
            "fallbacks": steps.get("fallbacks", []),
        })
    for rows in [*attempts.values(), *interrupted_attempts.values()]:
        for attempt in rows:
            usage = attempt.get("usage") or {}
            for k in ("wall_seconds", "tokens_in", "tokens_out"):
                totals[k] += usage.get(k) or 0
            if usage.get("usd") is not None:
                totals["usd"] += usage["usd"]
                has_usd = True
    totals["wall_seconds"] = round(totals["wall_seconds"], 1)
    totals["usd"] = round(totals["usd"], 6) if has_usd else None
    stretch_points = [s["stretch"]["points"] for s in stages if s["stretch"]]
    passed = sum(1 for s in stages if s["verdict"] == "pass")
    return {
        "run": meta.get("run"), "pack": meta.get("pack"), "agent": meta.get("agent"), "model": meta.get("model"),
        "from": meta.get("from"), "stages_planned": meta.get("stages"),
        "horizon": meta.get("horizon"), "stage_pass_rate": round(passed / len(stages), 4) if stages else None,
        "stretch_points": sum(stretch_points) if stretch_points else None,
        "first_attempt_horizon": meta.get("first_attempt_horizon", meta.get("horizon")),
        "retries": meta.get("retries", 0), "retries_used": meta.get("retries_used", 0),
        "attempt_count": sum(len(rows) for rows in attempts.values()) + sum(
            1 for stage in stages if not attempts.get(f"{stage['stage']:02d}")
        ),
        "attempts": attempts, "interrupted_attempts": interrupted_attempts,
        "interrupted_attempt_count": sum(len(rows) for rows in interrupted_attempts.values()),
        "budget": meta.get("budget") or {},
        "official": meta.get("official"), "credential_kind": meta.get("credential_kind"),
        "flags": {k: meta.get(k) for k in ("no_seed", "no_load", "keep_going", "unsandboxed")},
        "fork_base": meta.get("fork_base"), "stopped_early": meta.get("stopped_early"),
        "started": meta.get("started"), "finished": meta.get("finished"),
        "efficiency": efficiency.build(run_dir), "cost_total": totals, "stages": stages, "generated": time.time(),
    }


TEMPLATE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>ThesusBench run {{ r.run }}</title>
<style>
:root{--bg:#fbfbf9;--fg:#1d1d1b;--muted:#6b6b66;--line:#e3e2dc;--card:#fff;--pass:#1f7a3f;--fail:#b3261e;--warn:#9a6700}
@media (prefers-color-scheme: dark){:root{--bg:#161614;--fg:#ecebe6;--muted:#a3a29b;--line:#34332f;--card:#1f1f1c;--pass:#5cc285;--fail:#f08a80;--warn:#e0b350}}
body{background:var(--bg);color:var(--fg);font:14px/1.45 -apple-system,system-ui,Segoe UI,sans-serif;margin:0;padding:24px 16px}
main{max-width:1100px;margin:0 auto}h1{font-size:22px;margin:0 0 4px}h2{font-size:16px;margin:28px 0 8px}
.muted{color:var(--muted)}.kpis{display:flex;flex-wrap:wrap;gap:12px;margin:16px 0}
.kpi{background:var(--card);border:1px solid var(--line);border-radius:8px;padding:10px 14px;min-width:120px}
.kpi b{display:block;font-size:22px}table{border-collapse:collapse;width:100%;background:var(--card);font-variant-numeric:tabular-nums}
th,td{border-bottom:1px solid var(--line);padding:6px 8px;text-align:left;vertical-align:top}th{color:var(--muted);font-weight:600}
.wrap{overflow-x:auto}.pass{color:var(--pass);font-weight:600}.fail,.error{color:var(--fail);font-weight:600}.warn{color:var(--warn)}
code{font-size:12px}details{margin:6px 0}
</style></head><body><main>
<h1>Run {{ r.run }}</h1>
<div class="muted">pack {{ r.pack }} · agent {{ r.agent }}{% if r.model %} ({{ r.model }}){% endif %}
{% if r.from %} · forked start from stage {{ r.from }}{% endif %} · {{ "official" if r.official else "unofficial" }}
{% if r.credential_kind %} · credential {{ r.credential_kind }}{% endif %}
{% for k, v in r.flags.items() if v %} · {{ k }}{% endfor %}</div>
<div class="kpis">
<div class="kpi"><span class="muted">{{ "Horizon with repairs" if r.retries else "Horizon" }}</span><b>{{ r.horizon }}</b></div>
{% if r.retries %}
<div class="kpi"><span class="muted">First-attempt horizon</span><b>{{ r.first_attempt_horizon }}</b></div>
<div class="kpi"><span class="muted">Submissions / repairs</span><b>{{ r.attempt_count }} / {{ r.retries_used }}</b></div>
{% endif %}
<div class="kpi"><span class="muted">Stages passed</span><b>{{ r.stages|selectattr("verdict","equalto","pass")|list|length }} / {{ r.stages|length }}</b></div>
{% if r.stretch_points is not none %}
<div class="kpi"><span class="muted">Stretch bonus</span><b>+{{ r.stretch_points }}</b></div>
{% endif %}
{% set eff = r.efficiency %}
{% macro meter(value) %}{{ value if value is not none else "unknown" }}{% endmacro %}
<div class="kpi"><span class="muted">Implementation time (s)</span><b>{{ meter(eff.total.wall_seconds) }}</b></div>
<div class="kpi"><span class="muted">Tokens in / out</span><b>{{ meter(eff.total.tokens_in) }} / {{ meter(eff.total.tokens_out) }}</b></div>
<div class="kpi"><span class="muted">Cost (USD)</span><b>{{ meter(eff.total.usd) }}</b></div>
</div>
{% if r.budget %}<p class="muted">Shared agent budget per stage
{% for label, key in (("seconds", "wall_seconds"), ("USD", "usd"), ("tokens", "tokens")) if r.budget.get(key) is not none %}
 · {{ r.budget[key] }} {{ label }}{% endfor %}</p>{% endif %}
{% if r.stopped_early %}<p class="warn">{{ r.stopped_early }}</p>{% endif %}
{% if r.fork_base %}<p class="muted">Forked from the stage {{ r.fork_base.stage }} reference checkpoint <code>{{ r.fork_base.checkpoint }}</code>.</p>{% endif %}

<h2>Implementation efficiency</h2>
<p class="muted">Includes failed and interrupted work. Repair overhead counts work after the first submission.
{{ eff.stages_with_retries }} of {{ eff.stages|length }} stages used retries. Per successful change divides all effort by {{ eff.successful_changes }} passed stages.
Regressions count submissions with failures among those that ran regression tests.</p>
<div class="wrap"><table>
<tr><th>Stage</th><th>Tokens</th><th>USD</th><th>Seconds</th><th>Repair tokens</th><th>Repair USD</th><th>Repair seconds</th><th>Regressions</th></tr>
{% for name, row in eff.stages.items()|list + [("Total", eff)] %}
<tr><td>{{ name }}</td>
{% for used in (row.total, row.repair) %}{% for key in ("tokens", "usd", "wall_seconds") %}
<td>{{ meter(used[key]) }}</td>{% endfor %}{% endfor %}
<td>{% if row.regression_checks %}{{ row.regressions }} / {{ row.regression_checks }}{% else %}unknown{% endif %}</td></tr>
{% endfor %}
<tr><td>Per successful change</td>{% for key in ("tokens", "usd", "wall_seconds") %}
<td>{{ meter(eff.per_success[key]) }}</td>{% endfor %}<td colspan="4"></td></tr>
</table></div>
<h3>Token breakdown</h3>
<p class="muted">Budget tokens include cache reads. Input excluding reads includes cache writes.
The total excluding reads adds output to that input. Missing cache data is unknown.</p>
<div class="wrap"><table>
<tr><th>Stage</th><th>Work</th><th>Cache reads</th><th>Input excluding reads</th><th>Output</th><th>Total excluding reads</th></tr>
{% for name, row in eff.stages.items()|list + [("Total", eff)] %}
{% set breakdown = [("All", row.total)] %}
{% if name == "Total" or row.repair_attempted %}{% set breakdown = breakdown + [("Repair", row.repair)] %}{% endif %}
{% if name == "Total" %}{% set breakdown = breakdown + [("Per successful change", row.per_success)] %}{% endif %}
{% for label, used in breakdown %}
<tr><td>{{ name }}</td><td>{{ label }}</td>
{% for key in ("tokens_cache_read", "tokens_in_non_cache_read", "tokens_out", "tokens_non_cache_read") %}
<td>{{ meter(used[key]) }}</td>{% endfor %}</tr>
{% endfor %}
{% endfor %}
</table></div>
<h2>Source changes</h2>
<p class="muted">Each submission is compared with its ticket. Stage totals compare the final submission
with the first ticket. Rewrite fraction is deleted lines divided by starting lines.</p>
<div class="wrap"><table>
<tr><th>Stage</th><th>Submission</th><th>Files</th><th>Added lines</th><th>Deleted lines</th><th>Starting lines</th><th>Rewrite fraction</th></tr>
{% for name, row in eff.stages.items() %}
{% for change in row.attempt_changes + [row.change] %}
{% if loop.last or row.attempt_changes|length > 1 %}
<tr><td>{{ name }}</td><td>{{ "Stage total" if loop.last else loop.index }}</td>
{% for key in ("files", "added", "deleted", "baseline_lines", "rewrite_fraction") %}
<td>{{ meter((change or {}).get(key)) }}</td>{% endfor %}</tr>
{% endif %}{% endfor %}{% endfor %}
</table></div>
<h2>Stages</h2><div class="wrap"><table>
<tr><th>Stage</th><th>Overall verdict</th><th>Functional verdict</th><th>Performance verdict</th>
{% if r.stretch_points is not none %}<th>Stretch tier</th>{% endif %}
<th>Commit</th>{% for s in suites %}<th>{{ s }}</th>{% endfor %}<th>Contract</th><th>Clean deploy</th><th>Production</th><th>Rollout errors</th></tr>
{% for st in r.stages %}<tr><td>{{ "%02d"|format(st.stage) }}</td><td class="{{ st.verdict }}">{{ st.verdict }}</td>
<td class="{{ st.functional_verdict or '' }}">{{ st.functional_verdict or "–" }}</td>
<td class="{{ st.performance_verdict or '' }}">{{ st.performance_verdict or "–" }}</td>
{% if r.stretch_points is not none %}
<td>{% if st.stretch %}{{ st.stretch.tier }} (+{{ st.stretch.points }}){% else %}–{% endif %}</td>
{% endif %}
<td><code>{{ st.commit }}</code></td>
{% for s in suites %}<td>{% set v = st.suites.get(s) %}{% if v %}{{ v.passed }}/{{ v.passed + v.failed }}{% if v.critical_failed %} <span class="fail">({{ v.critical_failed }} critical)</span>{% endif %}{% else %}<span class="muted">–</span>{% endif %}</td>{% endfor %}
<td>{{ st.contract_violations }}</td><td>{{ st.deploy.clean }}</td><td>{{ st.deploy.production }}</td>
<td>{% if st.deploy.rollout_error_rate is defined %}{{ "%.4f"|format(st.deploy.rollout_error_rate) }}{% endif %} <span class="muted">traffic: {{ st.rollout_traffic or "–" }}{% if st.rollout_requests %}, {{ st.rollout_requests }} req{% endif %}</span></td></tr>{% endfor %}
</table></div>

{% for st in r.stages if st.chaos_recovery %}
<h2>Stage {{ st.stage }} · Fault recovery</h2>
<div class="wrap"><table>
<tr><th>Target</th><th>Outcome</th><th>Offline (s)</th><th>Requests while offline</th>
<th>Restart to healthy (s)</th><th>Restart to successful response (s)</th></tr>
{% for event in st.chaos_recovery %}<tr>
<td>{{ event.target }}</td><td>{{ event.status }}</td><td>{{ event.get('outage_s', '–') }}</td>
<td>{{ event.get('outage_requests', '–') }}</td><td>{{ event.get('health_recovery_s', '–') }}</td>
<td>{{ event.get('recovery_s', '–') }}</td></tr>{% endfor %}
</table></div>
{% endfor %}
{% for st in r.stages if st.cohorts %}
<h2>Stage {{ st.stage }} · Paired ranking trials</h2>
<p>Median feed p95 difference (experiment minus control) {{ st.cohorts.median_difference_ms }} ms.</p>
<table><tr><th>Trial</th><th>Cohort</th><th>Feed p95 (ms)</th><th>Celebrity write p95 (ms)</th>
<th>Small author share</th><th>Errors / requests</th></tr>
{% for pair in st.cohorts.trials %}{% set trial = loop.index %}
{% for group, stats in pair.items() %}
<tr><td>{{ trial }}</td><td>{{ group }}</td><td>{{ stats.feed_p95_ms }}</td><td>{{ stats.celebrity_post_p95_ms }}</td>
<td>{{ "%.2f%%"|format(100 * stats.small_share) if stats.small_share is not none else "–" }}</td>
<td>{{ stats.errors }} / {{ stats.requests }}</td></tr>
{% endfor %}{% endfor %}</table>
{% endfor %}
{% for st in r.stages if st.delivery %}
<h2>Stage {{ st.stage }} · Celebrity delivery</h2>
<p class="{{ 'pass' if st.delivery.passed else 'fail' }}">{{ st.delivery.timely }} of {{ st.delivery.sampled }}
sampled followers received the post in both feed orders within {{ st.delivery.deadline_ms }} ms.</p>
{% endfor %}
{% if r.attempts %}<h2>Submissions</h2><p class="muted">Usage shown for each submission with remaining budget at its start when available.</p><div class="wrap"><table>
<tr><th>Stage</th><th>Attempt</th><th>Overall verdict</th><th>Functional verdict</th><th>Performance verdict</th><th>Commit</th><th>Reason</th><th>Seconds</th><th>Tokens</th><th>USD</th></tr>
{% for stage, attempts in r.attempts|dictsort %}{% for attempt in attempts %}
{% set used = attempt.usage or {} %}{% set allocated = attempt.budget or {} %}
<tr><td>{{ stage }}</td><td>{{ attempt.attempt }}</td><td class="{{ attempt.verdict }}">{{ attempt.verdict }}</td>
<td class="{{ attempt.functional_verdict or '' }}">{{ attempt.functional_verdict or "–" }}</td>
<td class="{{ attempt.performance_verdict or '' }}">{{ attempt.performance_verdict or "–" }}</td>
<td><code>{{ attempt.commit or "–" }}</code></td><td>{{ attempt.reason or "–" }}</td>
{% for key in ("wall_seconds", "tokens", "usd") %}<td>{{ used[key] if used.get(key) is not none else "–" }}{% if allocated.get(key) is not none %}<span class="muted"> / {{ allocated[key] }}</span>{% endif %}</td>{% endfor %}</tr>
{% endfor %}{% endfor %}</table></div>{% endif %}
{% if r.interrupted_attempts %}<p class="warn">
Interrupted submissions retained in the JSON report · {{ r.interrupted_attempt_count }}
</p>{% endif %}

<h2>Load, code quality and cost of final submission</h2><div class="wrap"><table>
<tr><th>Stage</th><th>p95 ms</th><th>Error rate</th><th>Chaos error rate</th><th>Thresholds met</th><th>Confirmed lost writes</th><th>Unverified writes</th><th>Lost or unverified writes (legacy)</th><th>Erosion</th><th>Verbosity</th><th>LOC</th><th>Wall s</th><th>Tokens in</th><th>Tokens out</th><th>USD</th><th>Agent</th></tr>
{% for st in r.stages %}{% set l = st.load or {} %}{% set q = st.static or {} %}{% set c = st.cost or {} %}<tr><td>{{ "%02d"|format(st.stage) }}</td>
<td>{{ l.p95_ms if l.p95_ms is defined else "–" }}</td><td>{{ l.error_rate if l.error_rate is defined else "–" }}</td><td>{{ l.chaos_error_rate if l.chaos_error_rate is defined else "–" }}</td>
<td>{{ ("yes" if st.load_thresholds_met else "no") if st.load_thresholds_met is not none else "–" }}</td>
<td>{{ l.get('lost_writes', '–') if l.unverified_writes is defined else "–" }}</td>
<td>{{ l.unverified_writes if l.unverified_writes is defined else "–" }}</td>
<td>{{ st.legacy_lost_or_unverified_writes if st.legacy_lost_or_unverified_writes is not none else "–" }}</td>
<td>{{ q.erosion if q.erosion is defined else "–" }}</td><td>{{ q.verbosity if q.verbosity is defined else "–" }}</td><td>{{ q.loc if q.loc is defined else "–" }}</td>
<td>{{ c.wall_seconds if c.wall_seconds is defined else "–" }}</td><td>{{ c.tokens_in if c.tokens_in is defined else "–" }}</td><td>{{ c.tokens_out if c.tokens_out is defined else "–" }}</td><td>{{ c.usd if c.usd is defined else "–" }}</td>
<td>{{ st.agent.stopped or "–" }}</td></tr>{% endfor %}
</table></div>

<h2>Details</h2>
{% for st in r.stages %}<details><summary>Stage {{ "%02d"|format(st.stage) }}: <span class="{{ st.verdict }}">{{ st.verdict }}</span></summary>
<table><tr><th>#</th><th>Step</th><th>Status</th><th>Seconds</th><th>Message</th></tr>
{% for e in st.steps %}<tr><td>{{ e.step }}</td><td>{{ e.name }}</td><td class="{{ 'fail' if e.status == 'failed' else ('warn' if e.status in ('unavailable','skipped') else '') }}">{{ e.status }}</td><td>{{ e.seconds if e.seconds is not none else "" }}</td><td>{{ (e.message or "")[:300] }}</td></tr>{% endfor %}
</table>
{% if st.fallbacks %}<p class="warn">Stand-ins used: {{ st.fallbacks|join("; ") }}</p>{% endif %}
{% for s, v in st.suites.items() if v.failures %}<p><b>{{ s }} failures:</b> {% for f in v.failures %}<code>{{ f }}</code> {% endfor %}</p>{% endfor %}
{% if st.agent.message %}<p class="muted">Agent: {{ st.agent.message }}</p>{% endif %}
</details>{% endfor %}
<p class="muted">Generated by <code>theseus report</code>.</p>
</main></body></html>
"""


def write_report(run_dir: Path) -> tuple[Path, Path]:
    run_dir = Path(run_dir)
    r = build(run_dir)
    pj = run_dir / "report.json"
    pj.write_text(json.dumps(r, indent=2) + "\n")
    env = jinja2.Environment(autoescape=True, undefined=jinja2.ChainableUndefined)
    html = env.from_string(TEMPLATE).render(r=r, suites=SUITES)
    ph = run_dir / "report.html"
    ph.write_text(html)
    return pj, ph
