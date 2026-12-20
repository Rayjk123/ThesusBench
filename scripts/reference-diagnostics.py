"""Collect Linux reference diagnostics outside the graded workload."""
import json
import subprocess
import sys
import time
from pathlib import Path


def sample(stage: str, cgroups: Path = Path("/sys/fs/cgroup"), proc: Path = Path("/proc")) -> dict:
    """Cumulative counters. Compare consecutive samples for the same container."""
    line = (proc / "stat").read_text().splitlines()[0]
    result = {"stage": stage, "time": time.time(), "cpu_ticks": list(map(int, line.split()[1:9])),
              "containers": {}}
    listing = subprocess.check_output(
        ["docker", "ps", "--no-trunc", "--filter", "name=rn-linux-production-",
         "--format", "{{.ID}} {{.Names}}"], text=True, timeout=4)
    for row in listing.splitlines():
        cid, name = row.split()
        paths = (cgroups / "system.slice" / f"docker-{cid}.scope", cgroups / "docker" / cid)
        for folder in paths:
            try:
                stats = (folder / "cpu.stat").read_text().splitlines()
                values = {key: int(value) for key, value in (s.split() for s in stats)}
                result["containers"][name] = {"id": cid[:12], **values}
                break
            except OSError:
                continue
    return result


def monitor(root: Path):
    with (root / "cpu.jsonl").open("w") as out:
        while True:
            try:
                for stage in sorted((root / "rn-linux/stages").glob("??/load/attempt-*")):
                    if (stage / "raw.jsonl").exists() and not (stage / "attempt.json").exists():
                        print(json.dumps(sample(f"{stage.parent.parent.name}/{stage.name}")), file=out, flush=True)
            except (OSError, ValueError, subprocess.SubprocessError):
                print(json.dumps({"time": time.time(), "sample_failed": True}), file=out, flush=True)
            time.sleep(10)


def postgres_throttling(path: Path) -> dict:
    """Count throttled CPU periods within each attempt, excluding container resets."""
    previous, totals = {}, {}
    if not path.exists():
        return totals
    for line in path.read_text().splitlines():
        try:
            sample = json.loads(line)
            stage, attempt = sample["stage"].split("/")
            current = sample["containers"]["rn-linux-production-postgres-1"]
            key = stage, attempt, current["id"]
            old = previous.get(key)
            previous[key] = current
            if old is None:
                continue
            periods = current["nr_periods"] - old["nr_periods"]
            throttled = current["nr_throttled"] - old["nr_throttled"]
        except (ValueError, KeyError):
            continue
        if periods > 0 and throttled >= 0:
            counts = totals.setdefault(stage, {}).setdefault(attempt, {"periods": 0, "throttled": 0})
            counts["periods"] += periods
            counts["throttled"] += throttled
    return totals


def report(root: Path):
    """Publish only aggregate measurements. Exclude logs, write IDs and response data."""
    stages = {}
    cpu = postgres_throttling(root / "cpu.jsonl")
    for path in sorted((root / "rn-linux/stages").glob("??/load/result.json")):
        extra = json.loads(path.read_text())["extra"]
        stages[path.parent.parent.name] = {
            key: extra.get(key) for key in ("chosen_attempt", "checks", "windows", "dropped_iterations", "attempts")
        }
    for stage, data in stages.items():
        data["postgres_cpu"] = cpu.get(stage, {})
    (root / "load-summary.json").write_text(json.dumps(stages, indent=2) + "\n")


if __name__ == "__main__":
    {"monitor": monitor, "report": report}[sys.argv[1]](Path("runs"))
