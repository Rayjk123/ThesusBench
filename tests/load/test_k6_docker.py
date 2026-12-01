"""Docker tests for the k6 runner (build spec layer 5, task L1).

* k6 against a stub that always takes 50 ms: reported p95 is 50 ms +/- 5 ms and k6's CPU
  stays under 70%.
* background(): open-ended traffic stops cleanly and reports counts.

Run with: uv run pytest tests/load -m docker -q
"""
from __future__ import annotations

import functools
import shutil
import threading
import time
from pathlib import Path

import pytest

from theseus.env import dockercli as d
from theseus.load import runner
from theseus.load.chaos import EnvOps

pytestmark = pytest.mark.docker
HERE = Path(__file__).resolve().parent
STACK = "ld-stub"
NET = f"{STACK}_default"
STUB = f"{STACK}-lb-1"


def _docker_ok() -> bool:
    if not shutil.which("docker"):
        return False
    return d.run(["info"], check=False, timeout=30).returncode == 0


@pytest.fixture(scope="module")
def stub_stack():
    if not _docker_ok():
        pytest.skip("docker not available")
    d.run(["rm", "-f", STUB], check=False)
    d.run(["network", "rm", NET], check=False)
    d.run(["network", "create", "--internal", NET])
    d.run(["run", "-d", "--name", STUB, "--network", NET, "--network-alias", "lb", "--cpus", "1",
           "-v", f"{HERE / 'stub_server.py'}:/stub.py:ro", "-e", "DELAY_MS=50",
           "python:3.12-slim", "python", "/stub.py"])
    time.sleep(1.5)
    yield STACK
    d.run(["rm", "-f", STUB], check=False)
    for c in d.run(["ps", "-aq", "--filter", f"label=theseus.stack={STACK}"], check=False).stdout.split():
        d.run(["rm", "-f", c], check=False)
    d.run(["network", "rm", NET], check=False)


NOOP = EnvOps(kill=lambda *a: None, start=lambda *a: None, wait_healthy=lambda *a: None)


def _stage(tmp_path: Path, rate: int, duration: str) -> Path:
    load = tmp_path / "stage" / "load"
    load.mkdir(parents=True)
    (load / "s.js").write_text(
        "import { options as o, setup as s, iterate } from '/lib/theseus.js';\n"
        "export const options = o();\nexport const setup = s;\n"
        "export default function (data) { iterate(data); }\n")
    (load / "load.yaml").write_text(
        f"script: s.js\nrate: {rate}\nduration: {duration}\nwarmup: 3s\npool: 50\n"
        "mix: {get: 70, post: 20, patch: 5, delete: 5}\n"
        "thresholds: {p95_ms: 100, error_rate: 0.001}\nlost_writes: off\n")
    return load.parent


def _cpu_sampler(stop: threading.Event, samples: list):
    while not stop.wait(1.0):
        p = d.run(["stats", "--no-stream", "--format", "{{.Name}} {{.CPUPerc}}"], check=False, timeout=30)
        for line in p.stdout.splitlines():
            name, _, cpu = line.partition(" ")
            if name.startswith(f"{STACK}-k6-") and cpu.endswith("%"):
                samples.append(float(cpu[:-1]))


def test_stub_50ms_p95_and_k6_cpu(stub_stack, tmp_path):
    stage = _stage(tmp_path, rate=300, duration="30s")
    stop, cpu = threading.Event(), []
    t = threading.Thread(target=_cpu_sampler, args=(stop, cpu), daemon=True)
    t.start()
    try:
        r = runner.run(stub_stack, stage, tmp_path / "out", chaos=False,
                       attempt=functools.partial(runner.run_attempt, ops=NOOP))
    finally:
        stop.set()
        t.join(10)
    steady = r.extra["windows"]["steady"]
    print("steady", steady, "cpu", cpu)
    assert steady["requests"] >= 300 * 26
    assert steady["errors"] == 0
    assert 45 <= r.p95_ms <= 55, r.p95_ms
    assert cpu and max(cpu) < 70, cpu
    assert (tmp_path / "out" / "attempt-1" / "raw.jsonl").stat().st_size > 0
    assert (tmp_path / "out" / "attempt-1" / "summary.json").is_file()
    assert (tmp_path / "out" / "result.json").is_file()


def test_background_stops_cleanly(stub_stack, tmp_path):
    stage = _stage(tmp_path, rate=200, duration="120s")
    bg = runner.background(stub_stack, stage, rate_scale=0.1)
    time.sleep(5)
    t = time.monotonic()
    stats = bg.stop()
    assert time.monotonic() - t < 15
    assert 60 <= stats.requests <= 140, stats      # ~20 rps for ~5 s
    assert stats.errors == 0 and stats.error_rate == 0
    assert bg.stop() == stats                       # idempotent
    left = d.run(["ps", "-q", "--filter", f"label=theseus.stack={STACK}", "--filter", "label=theseus.load=1"]).stdout
    assert left.strip() == ""
