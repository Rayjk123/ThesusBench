"""Run k6 in a container on a stack's app network and stream its per-request log."""
from __future__ import annotations

import json
import os
import subprocess
import threading
import time
import uuid
from pathlib import Path

from theseus.env import dockercli as d
from theseus.load.windows import parse_line

# Pinned by tag and digest (linux/arm64 + amd64 index). Override with THESEUS_K6_IMAGE.
K6_IMAGE = "grafana/k6:1.3.0@sha256:3ddc8b1a33a2c3d8edc6e99b6a762ae36cba08788463458f5e6a7703e14eb77d"
LIB_DIR = Path(__file__).resolve().parent / "k6"
TARGET = "http://lb:8080"


def k6_image() -> str:
    return os.environ.get("THESEUS_K6_IMAGE", K6_IMAGE)


def ensure_image(image: str | None = None) -> str:
    image = image or k6_image()
    if not d.image_exists(image):
        d.run(["pull", image], timeout=600)
    return image


def network(stack: str) -> str:
    return f"{stack}_default"


def rate_args(rate: float) -> tuple[int, str]:
    """constant-arrival-rate takes an integer rate per time unit."""
    if rate >= 10:
        return int(round(rate)), "1s"
    if rate >= 1:
        return int(round(rate * 10)), "10s"
    return max(1, int(round(rate * 60))), "60s"


class K6Process:
    """One k6 container. stderr (the raw request log) is read line by line by a thread,
    copied to `raw_path`, and counted; the start marker sets `started`."""

    def __init__(self, stack: str, script_dir: Path, script: str, out_dir: Path, env: dict,
                 name_hint: str = "k6", image: str | None = None, cpus: float = 1.0,
                 target: str = TARGET):
        self.stack = stack
        self.out_dir = Path(out_dir)
        self.out_dir.mkdir(parents=True, exist_ok=True)
        self.name = f"{stack}-{name_hint}-{uuid.uuid4().hex[:6]}"
        self.raw_path = self.out_dir / "raw.jsonl"
        self.log_path = self.out_dir / "k6.log"
        self.summary_path = self.out_dir / "summary.json"
        self.stdout_path = self.out_dir / "k6-stdout.txt"
        self.started = threading.Event()
        self.started_mono: float | None = None
        self.t0_ms: float | None = None
        self.requests = 0
        self.errors = 0
        self._lock = threading.Lock()
        image = ensure_image(image)
        uid = f"{os.getuid()}:{os.getgid()}" if hasattr(os, "getuid") else None
        self.cmd = [
            "docker", "run", "--rm", "--name", self.name,
            "--network", network(stack), "--cpus", str(cpus), "--memory", "1g",
            "--label", "theseus.load=1", "--label", f"theseus.stack={stack}",
            *(["--user", uid] if uid else []),
            "-v", f"{Path(script_dir).resolve()}:/scripts:ro",
            "-v", f"{LIB_DIR}:/lib:ro",
            "-v", f"{self.out_dir.resolve()}:/out",
            "-e", f"TARGET={target}",
            *[a for k, v in env.items() for a in ("-e", f"{k}={v}")],
            image, "run", "--quiet", "--no-color", "--log-format", "raw",
            "--summary-export", "/out/summary.json", f"/scripts/{script}",
        ]
        (self.out_dir / "k6-cmd.json").write_text(json.dumps(self.cmd, indent=1))
        self._stdout = open(self.stdout_path, "w")
        self.proc = subprocess.Popen(self.cmd, stdout=self._stdout, stderr=subprocess.PIPE, text=True,
                                     bufsize=1, env=d.docker_env())
        self._reader = threading.Thread(target=self._read, name=f"k6-reader-{self.name}", daemon=True)
        self._reader.start()

    def _read(self):
        with open(self.raw_path, "w") as raw, open(self.log_path, "w") as other:
            for line in self.proc.stderr:
                obj = parse_line(line)
                if obj is None:
                    other.write(line)
                    other.flush()
                    continue
                raw.write(line if line.endswith("\n") else line + "\n")
                if obj.get("ev") == "start":
                    self.t0_ms = float(obj["t"])
                    self.started_mono = time.monotonic()
                    raw.flush()
                    self.started.set()
                elif self.started.is_set() and "n" in obj and obj.get("n") != "pool":
                    with self._lock:
                        self.requests += 1
                        if not obj.get("ok"):
                            self.errors += 1

    def counts(self) -> tuple[int, int]:
        with self._lock:
            return self.requests, self.errors

    def wait(self, timeout: float | None = None) -> int:
        try:
            rc = self.proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            self.kill()
            rc = self.proc.wait(timeout=60)
        self._reader.join(timeout=30)
        self._stdout.close()
        return rc

    def stop(self, grace_s: float = 20) -> int:
        """Graceful stop: SIGINT makes k6 end the scenario and write its summary."""
        if self.proc.poll() is None:
            d.run(["kill", "-s", "INT", self.name], check=False, timeout=30)
        return self.wait(timeout=grace_s)

    def kill(self):
        d.run(["rm", "-f", self.name], check=False, timeout=60)

    def running(self) -> bool:
        return self.proc.poll() is None
