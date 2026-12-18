"""Paired feed trials. The workload assigns the cohort, independent of the app."""
from statistics import median

from . import windows as W


def paired(records, start_ms, spec):
    width = (spec.duration_s - spec.warmup_s) / 3
    trials, differences, checks = [], [], []
    for i in range(3):
        left = spec.warmup_s + i * width
        rows = [r for r in records if left <= W.offset_s(r, start_ms) < left + width]
        trial = {}
        for group in ("control", "experiment"):
            part = [r for r in rows if r.get("cohort") == group]
            reads = [r for r in part if r["n"] == "feed" and r.get("ok")]
            entries = sum(r["entries"] for r in reads)
            small = sum(r["small"] for r in reads)
            result = {"requests": len(part), "errors": sum(not r.get("ok") for r in part),
                      "entries": entries, "small_share": round(small / entries, 5) if entries else None}
            for op in ("feed", "celebrity_post"):
                durations = [r["d"] for r in part if r["n"] == op and r.get("ok")]
                p95 = W.percentile(durations, 95)
                result[op + "_p95_ms"] = round(p95, 2) if p95 is not None else None
                checks.append(W.check(f"pair_{i+1}_{group}_{op}_ms", p95, spec.p95_by_name[op]))
            checks.append(W.check(f"pair_{i+1}_{group}_empty", 0 if entries else 1, 0.5))
            trial[group] = result
        a, b = (trial[g]["feed_p95_ms"] for g in ("control", "experiment"))
        if a is not None and b is not None:
            differences.append(round(b - a, 2))
        trials.append(trial)
    return {"trials": trials, "median_difference_ms": median(differences) if len(differences) == 3 else None}, checks
