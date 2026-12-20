import json
import runpy
import subprocess
from pathlib import Path

diag = runpy.run_path(str(Path(__file__).resolve().parents[2] / "scripts/reference-diagnostics.py"))


def test_cpu_sampler_handles_disappearing_service(tmp_path, monkeypatch):
    (tmp_path / "stat").write_text("cpu 1 2 3 4 5 6 7 8 9 10\n")
    group = tmp_path / "system.slice/docker-abc.scope"
    group.mkdir(parents=True)
    (group / "cpu.stat").write_text("usage_usec 15000\nnr_throttled 30\n")
    monkeypatch.setattr(subprocess, "check_output", lambda *a, **kw: "abc app\ndef stopped\n")
    data = diag["sample"]("05/attempt-1", tmp_path, tmp_path)
    assert data["cpu_ticks"] == list(range(1, 9))
    assert data["containers"] == {"app": {"id": "abc", "usage_usec": 15000, "nr_throttled": 30}}


def test_summary_preserves_per_operation_measurements_only(tmp_path):
    load = tmp_path / "rn-linux/stages/05/load"
    load.mkdir(parents=True)
    timings = {"steady": {"by_name": {"walk_deep": {"p95_ms": 3}}, "missing": 2}}
    (load / "result.json").write_text(json.dumps({"extra": {
        "windows": timings, "dropped_iterations": 6, "lost_writes": ["private"], "raw": "private"}}))
    diag["report"](tmp_path)
    summary = (tmp_path / "load-summary.json").read_text()
    assert "private" not in summary
    assert json.loads(summary)["05"]["windows"] == timings
    assert json.loads(summary)["05"]["dropped_iterations"] == 6


def test_throttling_separates_containers_and_attempts(tmp_path):
    path = tmp_path / "cpu.jsonl"

    def row(attempt, cid, periods, throttled):
        return json.dumps({"stage": f"07/attempt-{attempt}", "containers": {
            "rn-linux-production-postgres-1": {
                "id": cid, "nr_periods": periods, "nr_throttled": throttled}}})

    path.write_text("\n".join([row(1, "a", 20, 5), '{"sample_failed":true}',
                               row(1, "a", 120, 10), row(1, "b", 500, 30),
                               row(1, "b", 550, 33), row(2, "b", 750, 80),
                               row(2, "b", 800, 81), '{"partial":']))
    assert diag["postgres_throttling"](path) == {"07": {
        "attempt-1": {"periods": 150, "throttled": 8},
        "attempt-2": {"periods": 50, "throttled": 1}}}
