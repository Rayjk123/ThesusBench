import json
import subprocess

import httpx
import pytest
from typer.testing import CliRunner

from theseus.agents import ollama, profiles, runner
from theseus.cli import compare

DUMMY_IMAGE = "sha256:" + "a" * 64


def test_comparison_plans_matched_seeds_and_retains_pending(tmp_path, monkeypatch):
    monkeypatch.setattr(compare, "runs_dir", lambda: tmp_path)
    monkeypatch.setattr(compare, "_checkout", lambda: "test-commit")
    monkeypatch.setattr(compare, "inputs", lambda _: {"pack_sha256": "test-pack"})
    cli = CliRunner()
    result = cli.invoke(compare.app, ["plan", "release-t", "--runner-class", "macOS",
                                     "--system", "sol=codex:gpt-6.2-sol",
                                     "--system", "astra=codex:gpt-6.2-astra",
                                     "--seed", "7", "--seed", "8", "--seed", "9"])
    assert result.exit_code == 0, result.output
    root = tmp_path / "comparisons" / "release-t"
    plan = json.loads((root / "plan.json").read_text())
    assert [(t["system"], t["seed"]) for t in plan["trials"]] == [
        ("sol", 7), ("astra", 7), ("astra", 8), ("sol", 8), ("sol", 9), ("astra", 9),
    ]
    preview = cli.invoke(compare.app, ["run", "release-t"])
    assert preview.exit_code == 0
    assert plan["retries"] == 2
    assert preview.output.count("--retries 2") == 6
    assert not (root / "attempts").exists()
    assert cli.invoke(compare.app, ["report", "release-t"]).exit_code == 1
    report = json.loads((root / "report.json").read_text())
    assert report["systems"]["sol"]["pending"] == 3
    assert report["systems"]["sol"]["median_horizon"] is None
    assert report["complete"] is False


def test_unsupported_model_access_stops_the_matrix_before_spend(tmp_path, monkeypatch):
    monkeypatch.setattr(compare, "runs_dir", lambda: tmp_path)
    monkeypatch.setattr(compare, "_checkout", lambda: "test-commit")
    monkeypatch.setattr(compare, "inputs", lambda _: {})
    monkeypatch.setattr(compare.credentials, "resolve", lambda _: None)
    monkeypatch.setattr(compare.dockercli, "run", lambda *args, **kwargs: pytest.fail("Docker preflight called"))
    cli = CliRunner()
    result = cli.invoke(compare.app, ["plan", "study", "--runner-class", "runner",
                                     "--system", "s=codex:gpt-6.2-sol",
                                     "--system", "a=codex:gpt-6.2-astra",
                                     "--seed", "1", "--seed", "2", "--seed", "3"])
    assert result.exit_code == 0, result.output
    failure = cli.invoke(compare.app, ["run", "study", "--execute"])
    assert failure.exit_code == 2 and "OPENAI_API_KEY" in failure.output


def test_candidate_failure_requires_the_provider_reported_snapshot(tmp_path):
    system = compare._system("sol=codex:gpt-6.2-sol:gpt-6.2-sol-2026-12-01")
    agent = tmp_path / "stages" / "01" / "agent"
    agent.mkdir(parents=True)
    (tmp_path / "results").mkdir()
    compare._write(agent / "agent.json", {
        "mode": "container", "official": True, "profile": "codex", "model": "gpt-6.2-sol",
        "credential_kind": "api_key", "stopped": "done", "meter": {"requests": 1},
        "agent_image_id": DUMMY_IMAGE, "proxy_image_id": DUMMY_IMAGE,
    })
    compare._write(agent.parent / "steps.json", {"steps": [], "verdict": "fail"})
    compare._write(tmp_path / "results" / "01.json", {
        "stage": 1, "verdict": "fail", "suites": {"feature": {
            "passed": 2, "failed": 1, "failures": [{"kind": "assertion"}],
        }},
    })
    meter = {"status": 200, "usage_seen": True, "requested_model": "gpt-6.2-sol", "usd": 0.001}
    path = agent / "meter.jsonl"
    path.write_text(json.dumps(meter) + "\n")
    _, issues = compare._stage(tmp_path, 1, "fail", system)
    assert issues == ["Stage 1 missing usage or a different provider-returned model"]
    meter["response_model"] = system["response_model"]
    path.write_text(json.dumps(meter) + "\n")
    _, issues = compare._stage(tmp_path, 1, "fail", system)
    assert not issues


def test_performance_failure_is_scored_only_with_consistent_evidence(tmp_path):
    system = compare._system("sol=codex:gpt-6.2-sol")
    stage = tmp_path / "stages" / "01"
    agent = stage / "agent"
    agent.mkdir(parents=True)
    (stage / "load").mkdir()
    (tmp_path / "results").mkdir()
    checkpoints = tmp_path / "checkpoints" / "01"
    checkpoints.mkdir(parents=True)
    compare._write(checkpoints / "checkpoint.json", {})
    compare._write(agent / "agent.json", {
        "mode": "container", "official": True, "profile": "codex", "model": system["model"],
        "credential_kind": "api_key", "stopped": "done", "meter": {"requests": 1},
        "agent_image_id": DUMMY_IMAGE, "proxy_image_id": DUMMY_IMAGE,
    })
    meter = {
        "status": 200, "usage_seen": True, "response_model": system["response_model"], "usd": 0.001,
    }
    (agent / "meter.jsonl").write_text(json.dumps(meter) + "\n")
    verdicts = {"verdict": "fail", "functional_verdict": "pass", "performance_verdict": "fail"}
    steps = ["present", "agent", "freeze", "build", "clean_stack", "clean_suites", "rollout",
             "persistence", "seed", "load", "static", "checkpoint"]
    steps_path = stage / "steps.json"
    step_result = {**verdicts, "steps": [{"step": i, "name": name, "status": "ok"}
                                        for i, name in enumerate(steps, 1)],
                   "submission_image_id": DUMMY_IMAGE}
    compare._write(steps_path, step_result)
    compare._write(stage / "rollout.json", {})
    load = {"thresholds_met": False, "p95_ms": 500, "error_rate": 0, "lost_writes": 0,
            "unverified_writes": 2, "verification_error": False}
    result = {"stage": 1, **verdicts, "load": load,
              "deploy": {"clean": "healthy", "production": "rolled_out"},
              "suites": {name: {"passed": 1, "failed": 0} for name in
                         ("feature", "regression", "retirement", "security", "persistence")}}
    compare._write(tmp_path / "results" / "01.json", result)
    load_path = stage / "load" / "result.json"
    checks = [{"name": "p95_ms", "value": 500, "limit": 100, "met": False}]
    load_sidecar = {"thresholds_met": False, "load": load, "reruns": 0,
                    "extra": {"lost_writes": [{"lost": 0, "unverified": 2}], "chosen_attempt": 1,
                              "checks": checks, "attempts": [{"checks": checks, "thresholds_met": False}]}}
    compare._write(load_path, load_sidecar)

    summary, issues = compare._stage(tmp_path, 1, "fail", system)
    assert issues == []
    assert summary["functional_verdict"] == "pass" and summary["performance_verdict"] == "fail"
    assert summary["load_thresholds_met"] is False
    assert summary["confirmed_lost_writes"] == 0 and summary["unverified_writes"] == 2

    compare._write(load_path, {**load_sidecar, "thresholds_met": True})
    assert compare._stage(tmp_path, 1, "fail", system)[1] == [
        "Stage 1 load result disagrees with its sidecar",
        "Stage 1 load threshold outcome disagrees with measurement evidence",
    ]
    compare._write(load_path, load_sidecar)
    compare._write(steps_path, {**step_result, "performance_verdict": "pass"})
    assert "performance or overall verdict disagrees" in compare._stage(tmp_path, 1, "fail", system)[1][0]


def test_ollama_preflight_checks_local_digest(monkeypatch):
    original = httpx.Client
    models = [{"name": "qwen3-coder:30b", "digest": "b" * 64},
              {"name": "remote:latest", "digest": "c" * 64, "remote_host": "https://ollama.com"}]

    def service(request):
        assert request.url.host == "127.0.0.1"
        return httpx.Response(200, json={"models": models} if request.url.path == "/api/tags" else {"version": "1"})
    monkeypatch.setattr(ollama.httpx, "Client", lambda **kw: original(transport=httpx.MockTransport(service), **kw))
    assert ollama.inspect_model("qwen3-coder:30b") == {
        "model": "qwen3-coder:30b", "digest": "b" * 64, "ollama_version": "1",
    }
    with pytest.raises(ValueError, match="local digest"):
        ollama.inspect_model("remote:latest")


@pytest.mark.parametrize("local_name", ["ollama", "keel"])
def test_agent_check_prefers_local_route_even_with_test_overrides(monkeypatch, tmp_path, local_name):
    monkeypatch.setenv(runner.UPSTREAM_ENV, "http://fake-upstream")
    monkeypatch.setenv(runner.UPSTREAM_NET_ENV, "fake-net")
    monkeypatch.setenv("THESEUS_CHECK_MODEL", "devstral:24b")
    monkeypatch.setenv("THESEUS_RUNS_DIR", str(tmp_path))
    monkeypatch.setattr(ollama, "inspect_model", lambda model: {"model": model})
    monkeypatch.setattr(runner.images, "ensure_agent_image", lambda _: "local-img")

    def start(_name, _network, _profile, cred, _out, **kwargs):
        assert kwargs == {"budget_tokens": 200_000, "budget_usd": None,
                          "upstream": ollama.UPSTREAM, "extra_networks": (), "local_model": "devstral:24b"}
        assert cred.kind == "local_endpoint"
        return object()
    monkeypatch.setattr(runner.proxyctl, "start", start)
    monkeypatch.setattr(runner.proxyctl, "stop", lambda _: None)
    monkeypatch.setattr(runner.proxyctl, "meter_totals", lambda _: {
        "requests": 1, "errors": 0, "input": 20, "output": 2, "cache_read": 0, "cache_write": 0, "usd": 0,
    })
    monkeypatch.setattr(runner.d, "run", lambda *args, **kwargs: subprocess.CompletedProcess([], 0, "", ""))
    assert profiles.load(local_name)["credentials"] == []
    ok, summary = runner.check(local_name)
    assert ok and "devstral:24b" in summary


def test_repair_audit_checks_every_submission(tmp_path, monkeypatch):
    archive = tmp_path / "attempts/01/01"
    archive.mkdir(parents=True)
    records = [{"attempt": 1, "commit": "bad", "verdict": "fail"},
               {"attempt": 2, "commit": "fixed", "verdict": "pass"}]
    meta = {"attempts": {"01": records}}
    seen = []

    def audit(folder, n, verdict, system):
        seen.append((folder, verdict))
        return {"commit": "fixed" if folder == tmp_path else "bad", "verdict": verdict}, []

    monkeypatch.setattr(compare, "_stage", audit)
    results = compare._submissions(tmp_path, 1, "pass", {}, meta, 2)
    assert seen == [(archive, "fail"), (tmp_path, "pass")]
    assert all(not issues for _, issues in results)
    with pytest.raises(ValueError):
        compare._submissions(tmp_path, 1, "pass", {}, meta, 0)
    records[0]["performance_verdict"] = "fail"
    assert compare._submissions(tmp_path, 1, "pass", {}, meta, 2)[0][1]
    del records[0]["performance_verdict"]
    records[0]["commit"] = "different"
    assert compare._submissions(tmp_path, 1, "pass", {}, meta, 2)[0][1]
    archive.rmdir()
    with pytest.raises(ValueError):
        compare._submissions(tmp_path, 1, "pass", {}, meta, 2)


def test_legacy_studies_explicitly_use_single_submission():
    trial = {"seed": 7, "id": "pilot"}
    system = {"profile": "codex", "model": "example"}
    budget = {"wall_seconds": 60, "usd": 1, "tokens": 200}
    assert compare._argv(trial, system, budget)[-2:] == ["--retries", "0"]
    assert compare._argv(trial, system, budget, 2)[-2:] == ["--retries", "2"]


@pytest.mark.parametrize("suite", ["security", "regression"])
def test_security_failure_counts_even_when_ordinary_regression_rate_passes(suite):
    issue = {"kind": "assertion", "id": "06.security.authorization"}
    result = {"suites": {suite: {"passed": 99, "failed": 1, "failures": [issue]}}}
    assert compare._observed_candidate_failure(result)
    issue["kind"] = "error"
    assert not compare._observed_candidate_failure(result)


def test_effort_medians_use_whole_scored_trials_and_report_coverage():
    def row(value, status="scored"):
        totals = dict.fromkeys(compare.efficiency.METERS, value)
        return {"status": status, "efficiency": {"total": totals, "repair": totals, "per_success": totals}}

    observed = compare.effort_medians([row(0), row(4), row(None), row(20, "invalid")])
    assert observed["total"]["tokens"] == {"median": 2, "n": 2}
    assert observed["repair"]["usd"] == {"median": 2, "n": 2}
    assert compare.effort_medians([])["per_success"]["wall_seconds"] == {"median": None, "n": 0}
