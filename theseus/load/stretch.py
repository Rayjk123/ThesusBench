"""Optional v1 bonus. Score only the selected workload attempt, after all gates."""
from .spec import LoadSpec


def targets(spec: LoadSpec, exceptional: bool) -> dict[str, float]:
    fraction = 0.1 if exceptional else 0.25
    limits = {"p95_ms": min(6 if exceptional else 12, spec.p95_ms * fraction),
              "error_rate": 0 if exceptional else 0.0005}
    for name, limit in sorted(spec.p95_by_name.items()):
        limits[f"p95_ms[{name}]"] = limit * fraction
    if spec.chaos:
        limits["chaos_error_rate"] = 0 if exceptional else 0.005
        limits["recovery_s"] = (spec.chaos_recovery_s or 15) * (0.25 if exceptional else 0.5)
    return limits


def score(spec: LoadSpec, extra: dict) -> dict | None:
    if not spec.stretch:
        return None
    workload = extra.get("spec", {})
    if any(workload.get(k) != getattr(spec, k) for k in ("rate", "duration_s", "warmup_s", "mix")):
        return None
    values = {c["name"]: c["value"] for c in extra.get("checks", []) if c.get("met")}
    if spec.chaos:
        samples = [e.get("recovery_s") for e in extra.get("chaos_recovery", [])]
        if len(samples) != len(spec.chaos) or any(not _valid(v) for v in samples):
            return None
        values["recovery_s"] = max(samples)
    advanced, exceptional = targets(spec, False), targets(spec, True)
    dropped = extra.get("dropped_iterations")
    if not _valid(dropped) or any(not _valid(values.get(k)) for k in advanced):
        return None

    def meets(limits):
        return dropped == 0 and all(values[k] <= limit for k, limit in limits.items())

    points = int(meets(advanced)) + int(meets(exceptional))
    return {"tier": ("required", "advanced", "exceptional")[points], "points": points,
            "advanced": points >= 1, "exceptional": points == 2}


def _valid(value):
    return type(value) in (int, float) and 0 <= value < float("inf")
