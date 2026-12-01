"""validate-pack report: `report.json` (everything) and `report.txt` (short summary)."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any


def _short(ids: list[str] | None, n: int = 3) -> str:
    ids = ids or []
    s = ", ".join(ids[:n])
    return s + (f" (+{len(ids) - n})" if len(ids) > n else "") if ids else "-"


def text(report: dict[str, Any]) -> str:
    L: list[str] = []
    ok = report.get("ok")
    L.append(f"validate-pack {report['pack']} stages {report['stages']} run {report['run_id']}: "
             f"{'OK' if ok else 'FAILED' if ok is not None else 'in progress'}")
    if report.get("reference_run"):
        L.append(f"reference run: {report['reference_run']}")
    L.append("")
    L.append("Reference")
    for r in report.get("reference") or []:
        suites = " ".join(f"{k} {v['passed']}/{v['passed'] + v['failed']}" for k, v in (r.get("suites") or {}).items())
        ld = r.get("load") or {}
        lt = ""
        if ld:
            l = ld.get("load") or {}
            lt = (f" | load p95 {l.get('p95_ms', 0):.1f} ms err {l.get('error_rate')} "
                  f"chaos {l.get('chaos_error_rate', '-')} lost {l.get('lost_writes')} "
                  f"min headroom {ld['min_headroom']:.0%}" if ld.get("min_headroom") is not None else " | load ?")
        ro = r.get("rollout") or {}
        rt = f" | rollout {ro.get('errors')}/{ro.get('requests')} err ({ro.get('traffic')})" if ro and \
            not ro.get("first_deploy") else ""
        L.append(f"  {r['stage']:02d} {'ok  ' if r['ok'] else 'FAIL'} {suites}{lt}{rt}")
        for p in r.get("problems", []):
            L.append(f"       ! {p}")
    fl = report.get("flake")
    if fl:
        L.append("")
        L.append(f"Flake check ({fl['repeat']} runs per stage)")
        for n, s in fl["per_stage"].items():
            L.append(f"  {n}: {s['runs']} runs, {s['tests']} tests, {len(s['flaky'])} flaky, "
                     f"{len(s['always_failed'])} always failed")
            for f in s["flaky"]:
                L.append(f"       ! {f['id']}: {f['outcomes']}")
    if report.get("mutants"):
        L.append("")
        L.append("Mutants")
        L.append(f"  {'mutant':22} {'base':4} {'expected':9} {'verdict':7} caught by")
        for m in report["mutants"]:
            if m.get("caught_by_step"):
                by = m["caught_by_step"]
                ex = m.get(m["caught_by_step"]) or {}
                if m["caught_by_step"] == "load":
                    by += f" (p95 {((ex.get('load') or {}).get('p95_ms') or 0):.0f} ms, thresholds_met={ex.get('thresholds_met')})"
                else:
                    by += f" ({ex.get('errors')}/{ex.get('requests')} errors, rolled_back={ex.get('rolled_back')})"
            else:
                by = _short(m.get("caught_by_tests"))
            L.append(f"  {m['name']:22} {m['base']:4} {m['expected_catcher']:9} {m['verdict']:7} {by}")
            if m.get("expected_but_passed"):
                L.append(f"       expected but passed: {_short(m['expected_but_passed'], 6)}")
            if m.get("caught_elsewhere"):
                L.append(f"       also failed (not named): {_short(m['caught_elsewhere'], 6)}")
            pe = (m.get("persistence") or {}).get("write_error")
            if pe:
                L.append(f"       persistence: ledger write failed on the mutant: {pe[:200]}")
            if m.get("error"):
                L.append(f"       error: {m['error'][:300]}")
    for title, key in (("Failures", "failures"), ("Warnings", "warnings")):
        if report.get(key):
            L.append("")
            L.append(title)
            L += [f"  - {x}" for x in report[key]]
    return "\n".join(L) + "\n"


def write_reports(report: dict[str, Any], out: Path) -> None:
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    tmp = out / "report.json.tmp"
    tmp.write_text(json.dumps(report, indent=2, default=str) + "\n")
    tmp.replace(out / "report.json")
    (out / "report.txt").write_text(text(report))
