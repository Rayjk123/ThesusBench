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


def test_progress_logs_starts_steps_and_verdict_once(tmp_path, capsys):
    progress = diag["ReferenceProgress"](tmp_path, now=0)
    stage = tmp_path / "01"
    stage.mkdir()
    steps = stage / "steps.json"
    steps.write_text('{"partial":')
    progress.poll(now=2)
    assert capsys.readouterr().out.splitlines() == ["Reference progress | stage 01 started"]

    present = {"step": 1, "name": "present", "status": "ok", "seconds": 1.2}
    steps.write_text(json.dumps({"steps": [present]}))
    progress.poll(now=4)
    assert capsys.readouterr().out.splitlines() == [
        "Reference progress | stage 01 step 01 present ok (1.2s)",
    ]

    steps.write_text(json.dumps({"steps": [present, {
        "step": 2, "name": "agent", "status": "failed", "message": "::error::private",
        "traceback": "private traceback",
    }], "verdict": "error", "grader_errors": ["private grader error"]}))
    progress.poll(now=6)
    progress.poll(now=8)
    assert capsys.readouterr().out.splitlines() == [
        "Reference progress | stage 01 step 02 agent failed",
        "Reference progress | stage 01 verdict error",
    ]


def test_progress_bounds_fields_and_reports_heartbeat(tmp_path, capsys):
    progress = diag["ReferenceProgress"](tmp_path, now=0)
    progress.poll(now=59)
    assert not capsys.readouterr().out
    progress.poll(now=60)
    assert capsys.readouterr().out.splitlines() == [
        "Reference progress | heartbeat | last update: waiting for stage 01",
    ]

    stage = tmp_path / "30"
    stage.mkdir()
    (stage / "steps.json").write_text(json.dumps({"steps": [
        {"step": 1, "name": "present\n::error::private", "status": "ok"},
        {"step": 1, "name": "present", "status": ["private"]},
        {"step": 0, "name": "present", "status": "ok"},
        {"step": 10, "name": "load", "status": "unavailable", "seconds": 123456789},
    ], "verdict": "pass\n::error::private"}))
    progress.poll(now=120)
    progress.poll(now=179)
    progress.poll(now=180)
    progress.poll(now=181)
    assert capsys.readouterr().out.splitlines() == [
        "Reference progress | stage 30 started",
        "Reference progress | stage 30 step 10 load unavailable",
        "Reference progress | heartbeat | last update: stage 30 step 10 load unavailable",
    ]
