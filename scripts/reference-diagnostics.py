"""Collect Linux reference diagnostics outside the graded workload."""

import json
import signal
import subprocess
import sys
import time
from pathlib import Path

STEPS = (
    "present", "agent", "freeze", "build", "clean_stack", "clean_suites",
    "rollout", "persistence", "seed", "load", "static", "checkpoint",
)
HEARTBEAT_SECONDS = 60


class ReferenceProgress:
    """Read the reference run's evolving step records and log only fixed fields."""

    def __init__(self, stages: Path, now: float):
        self.stages = stages
        self.last_update = now
        self.latest = "waiting for stage 01"
        self.seen: dict[int, set[int]] = {}
        self.finished: set[int] = set()

    def emit(self, message: str, now: float):
        self.latest = message
        self.last_update = now
        print(f"Reference progress | {message}", flush=True)

    def poll(self, now: float):
        for stage in range(1, 31):
            if stage in self.finished:
                continue
            folder = self.stages / f"{stage:02d}"
            if not folder.is_dir():
                continue
            label = f"stage {stage:02d}"
            if stage not in self.seen:
                self.seen[stage] = set()
                self.emit(f"{label} started", now)

            try:
                doc = json.loads((folder / "steps.json").read_text())
            except (OSError, ValueError):
                # StepLog rewrites the file in place. The next poll can read it.
                continue
            if not isinstance(doc, dict) or not isinstance(doc.get("steps"), list):
                continue
            for entry in doc["steps"]:
                if not isinstance(entry, dict):
                    continue
                number, status = entry.get("step"), entry.get("status")
                if (type(number) is not int or not 1 <= number <= len(STEPS)
                        or number in self.seen[stage]
                        or status not in ("ok", "failed", "unavailable", "skipped")):
                    continue
                name = STEPS[number - 1]
                if entry.get("name") != name:
                    continue
                self.seen[stage].add(number)
                seconds = entry.get("seconds")
                duration = f" ({seconds:.1f}s)" if type(seconds) in (int, float) and 0 <= seconds <= 21600 else ""
                self.emit(f"{label} step {number:02d} {name} {status}{duration}", now)

            verdict = doc.get("verdict")
            if verdict in ("pass", "fail", "error"):
                self.finished.add(stage)
                self.emit(f"{label} verdict {verdict}", now)

        if now - self.last_update >= HEARTBEAT_SECONDS:
            print(f"Reference progress | heartbeat | last update: {self.latest}", flush=True)
            self.last_update = now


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
    stopping = False

    def stop(_signum, _frame):
        nonlocal stopping
        stopping = True

    signal.signal(signal.SIGTERM, stop)
    stages = root / "rn-linux/stages"
    next_sample = time.monotonic()
    progress = ReferenceProgress(stages, next_sample)
    with (root / "cpu.jsonl").open("w") as out:
        while not stopping:
            now = time.monotonic()
            progress.poll(now)
            if now >= next_sample:
                next_sample = now + 10
                try:
                    for stage in sorted(stages.glob("??/load/attempt-*")):
                        if (stage / "raw.jsonl").exists() and not (stage / "attempt.json").exists():
                            print(json.dumps(sample(f"{stage.parent.parent.name}/{stage.name}")), file=out, flush=True)
                except (OSError, ValueError, subprocess.SubprocessError):
                    print(json.dumps({"time": time.time(), "sample_failed": True}), file=out, flush=True)
            if not stopping:
                time.sleep(2)
        progress.poll(time.monotonic())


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
