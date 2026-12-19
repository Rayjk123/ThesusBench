import json

from theseus.report import efficiency, render


def write(path, doc):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(doc))


def test_retry_effort_and_regressions(tmp_path):
    def cost(n):
        return {"tokens_in": n, "tokens_out": n, "wall_seconds": n, "usd": n / 10}

    write(tmp_path / "run.json", {
        "attempts": {"01": [{"attempt": 1, "usage": cost(5)}, {"attempt": 2, "usage": cost(3)}]},
        "interrupted_attempts": {"01": [{"attempt": 2, "usage": cost(1)}]},
    })
    archive = tmp_path / "attempts/01/01/results/01.json"
    write(archive, {"verdict": "fail", "suites": {"regression": {"passed": 1, "failed": 1}}})
    write(tmp_path / "results/01.json", {
        "verdict": "pass", "suites": {"regression": {"passed": 2, "failed": 0}}, "cost": cost(3),
    })
    for n, verdict in [(2, "fail"), (3, "pass")]:
        write(tmp_path / f"results/{n:02d}.json", {
            "verdict": verdict, "cost": cost(n),
            "suites": {"regression": {"passed": 0, "failed": 0, "skipped": 1}},
        })
    report, page = render.write_report(tmp_path)
    e = json.loads(report.read_text())["efficiency"]
    assert e["total"] == {**cost(14), "tokens": 28}
    assert e["repair"] == {**cost(4), "tokens": 8}
    assert e["stages"]["01"]["total"] == {**cost(9), "tokens": 18}
    assert e["repair_frequency"] == 1 / 3
    assert e["successful_changes"] == 2
    assert e["per_success"] == {**cost(7), "tokens": 14}
    assert e["regression_frequency"] == 0.5
    assert e["stages"]["02"]["regression_frequency"] is None
    assert "Per successful change" in page.read_text()
    assert archive.exists()


def test_partial_measurements_and_no_success(tmp_path):
    write(tmp_path / "run.json", {
        "interrupted_attempts": {"01": [{"attempt": 1, "usage": {"wall_seconds": 2}}]},
    })
    write(tmp_path / "results/01.json", {
        "verdict": "fail", "cost": {"wall_seconds": 3, "tokens": 50, "usd": 0},
    })
    e = efficiency.build(tmp_path)
    assert e["total"]["wall_seconds"] == 5
    assert e["total"]["tokens"] is None and e["total"]["usd"] is None
    assert e["repair"]["wall_seconds"] == 0
    assert e["regression_frequency"] is None
    assert set(e["per_success"].values()) == {None}


def test_live_interrupted_repair(tmp_path):
    write(tmp_path / "run.json", {
        "attempts": {"01": [{"attempt": 1, "usage": {"wall_seconds": 3}}]},
        "active_attempt": {"stage": 1, "attempt": 2},
    })
    write(tmp_path / "stages/01/agent/agent.json", {"wall_seconds": 4, "usd": 0})
    e = efficiency.build(tmp_path)
    assert e["total"]["wall_seconds"] == 7
    assert e["repair"]["wall_seconds"] == 4
    assert e["repair"]["usd"] == 0


def test_source_changes_use_initial_ticket_for_stage(tmp_path, monkeypatch):
    def stats(root, stage, commit, *, first_commit=None):
        return {"files": 2 if first_commit == "first" and commit == "final" else 1}

    monkeypatch.setattr(efficiency, "change_stats", stats)
    write(tmp_path / "run.json", {"attempts": {"01": [
        {"attempt": 1, "commit": "first"}, {"attempt": 2, "commit": "final"},
    ]}})
    write(tmp_path / "results/01.json", {"verdict": "pass", "commit": "final"})
    row = efficiency.build(tmp_path)["stages"]["01"]
    assert row["attempt_changes"] == [{"files": 1}, {"files": 1}]
    assert row["change"] == {"files": 2}
    assert "Rewrite fraction" in render.write_report(tmp_path)[1].read_text()
