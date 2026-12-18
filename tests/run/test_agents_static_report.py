"""Profiles, credentials, agent env, usage parsers, adapters, static metrics, reporter."""
import json
from pathlib import Path

import pytest

from theseus.agents import adapters, credentials, profiles, runner, usage
from theseus.agents.api import Budget
from theseus.metrics.static import analyze
from theseus.report.render import build, write_report

ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.parametrize("name", ["claude_code", "codex"])
def test_profiles_validate(name):
    p = profiles.load(name)
    assert p["name"] == name and p["check"]["command"]


def test_bad_profile_rejected(tmp_path):
    f = tmp_path / "x.yaml"
    f.write_text("name: x\ninstall: {}\ncommand: [a]\nmodel_api: {provider: nope}\ncredentials: []\n")
    with pytest.raises(profiles.ProfileError):
        profiles.load(str(f))


def test_credential_order_dotenv_and_repr(tmp_path):
    p = profiles.load("claude_code")
    env = tmp_path / ".env"
    env.write_text("# c\nexport CLAUDE_CODE_OAUTH_TOKEN='tok-secret-1'\n")
    c = credentials.resolve(p, environ={}, dotenv=env)
    assert c.kind == "subscription_token" and c.source == ".env" and c.value == "tok-secret-1"
    assert "tok-secret-1" not in repr(c) and "tok-secret-1" not in str(c) and "tok-secret-1" not in f"{c}"
    c = credentials.resolve(p, environ={"ANTHROPIC_API_KEY": "k", "CLAUDE_CODE_OAUTH_TOKEN": "t"}, dotenv=env)
    assert c.kind == "api_key" and c.source == "environment"
    assert credentials.resolve(p, environ={}, dotenv=tmp_path / "missing") is None


def test_agent_env_has_placeholder_not_credential():
    p = profiles.load("claude_code")
    c = credentials.Credential("CLAUDE_CODE_OAUTH_TOKEN", "subscription_token", "environment", "real-secret")
    e = runner.agent_env(p, c)
    assert e["ANTHROPIC_BASE_URL"] == "http://model-proxy:8090" and e["ANTHROPIC_API_KEY"] == "theseus-proxy"
    assert "real-secret" not in json.dumps(e) and "CLAUDE_CODE_OAUTH_TOKEN" not in e
    assert e["CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC"] == "1" and e["PIP_TRUSTED_HOST"] == "pkg-proxy"
    assert runner.agent_env(profiles.load("codex"), None)["OPENAI_BASE_URL"] == "http://model-proxy:8090/v1"


def test_prompt_and_fill():
    t = runner.render_prompt("/work", "http://control-api:7100", "http://lb:8080")
    assert "TICKET.md" in t and "INFRA.md" in t and "http://control-api:7100" in t
    assert profiles.fill(["-p", "{prompt}", "--model", "{model}"], prompt="x {model}", model="m") == \
        ["-p", "x m", "--model", "m"]


def test_usage_parsers():
    claude = "\n".join(json.dumps(x) for x in [
        {"type": "system", "subtype": "init"},
        {"type": "result", "subtype": "success", "total_cost_usd": 0.5, "num_turns": 3,
         "usage": {"input_tokens": 10, "output_tokens": 5},
         "modelUsage": {"claude-haiku-5-5": {"inputTokens": 100, "outputTokens": 50, "cacheReadInputTokens": 1000,
                                             "cacheCreationInputTokens": 200, "costUSD": 0.1}}}])
    u = usage.parse_claude(claude)
    assert u["tokens_in"] == 1300 and u["tokens_out"] == 50
    assert u["usd"] == pytest.approx((100 * 0.1 + 50 * 0.5 + 1000 * 0.01 + 200 * 0.125) / 1e6)
    codex = "\n".join(json.dumps(x) for x in [
        {"type": "turn.completed", "usage": {"input_tokens": 121, "cached_input_tokens": 100, "output_tokens": 7}},
        {"type": "turn.completed", "usage": {"input_tokens": 10, "cached_input_tokens": 0, "output_tokens": 3}}])
    assert usage.parse_codex(codex) == {"tokens_in": 131, "tokens_out": 10, "cached": 100, "usd": None}


def test_reference_adapter_keeps_harness_files(tmp_path):
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    for f in ("TICKET.md", "openapi.yaml", "INFRA.md", "old.py"):
        (repo / f).write_text(f)
    r = adapters.reference(repo, 1, ROOT / "packs" / "twitter", tmp_path)
    assert r.stopped == "done" and (repo / "Dockerfile").exists() and not (repo / "old.py").exists()
    assert (repo / "TICKET.md").read_text() == "TICKET.md" and (repo / ".git").is_dir()
    assert adapters.reference(repo, 99, ROOT / "packs" / "twitter", tmp_path).stopped == "error"


def test_external_adapter_waits_for_done(tmp_path):
    out = tmp_path / "agent"
    out.mkdir()
    (out / "DONE").write_text("")   # a stale DONE is removed first
    r = adapters.external(tmp_path, 1, "rn-none", Budget(wall_seconds=0.5), out, poll_s=0.1)
    assert r.stopped == "time" and not r.official and (out / "EXTERNAL.md").exists()

    import threading
    threading.Timer(0.3, lambda: (out / "DONE").write_text("")).start()
    r = adapters.external(tmp_path, 1, "rn-none", Budget(wall_seconds=10), out, poll_s=0.1)
    assert r.stopped == "done"


def test_static_metrics(tmp_path):
    branches = "\n".join(f"    if x == {i}:\n        return {i}" for i in range(12))
    (tmp_path / "a.py").write_text(f"def big(x):\n{branches}\n    return -1\n\n\ndef small(y):\n    return y + 1\n"
                                   "# old = compute(y)\n# This is a note.\n")
    block = "\n".join(f"total_{i} = value_{i} * {i} + offset" for i in range(8))
    (tmp_path / "b.py").write_text(block + "\n")
    (tmp_path / "c.py").write_text(block + "\n")
    (tmp_path / "node_modules").mkdir()
    (tmp_path / "node_modules" / "x.js").write_text("function f(){return 1}\n")
    m = analyze(tmp_path)
    assert m["files"] == 3 and m["functions"] == 2 and m["functions_over_ccn10"] == 1
    assert m["erosion"] == pytest.approx(13 / 14, abs=1e-3)
    assert m["flagged_lines"] == 1 and m["duplicated_lines"] == 16
    assert m["verbosity"] == pytest.approx(17 / m["lines"], abs=1e-3)
    assert analyze(tmp_path / "node_modules") == {**analyze(tmp_path / "node_modules")}


def test_report_on_minimal_run(tmp_path):
    (tmp_path / "results").mkdir()
    (tmp_path / "run.json").write_text(json.dumps({"run": "rn-x", "pack": "twitter", "agent": "reference",
                                                   "horizon": 1, "official": True, "stages": [1, 2]}))
    (tmp_path / "results" / "01.json").write_text(json.dumps({
        "stage": 1, "commit": "abc", "deploy": {"clean": "healthy", "production": "rolled_out"},
        "suites": {"feature": {"passed": 9, "failed": 1, "failures": [{"id": "01.feature.x", "kind": "assertion"}]}},
        "contract_violations": 0, "cost": {"wall_seconds": 3, "tokens_in": 10, "tokens_out": 2, "usd": 0.5},
        "static": {"erosion": 0.1, "verbosity": 0.0, "loc": 10}, "verdict": "pass"}))
    (tmp_path / "results" / "02.json").write_text(json.dumps({
        "stage": 2, "commit": "def", "deploy": {"clean": "build_failed", "production": "build_failed"},
        "suites": {}, "contract_violations": 0, "verdict": "fail", "load": {"lost_writes": 6}}))
    r = build(tmp_path)
    assert r["horizon"] == 1 and r["stage_pass_rate"] == 0.5 and r["cost_total"]["usd"] == 0.5
    assert r["first_attempt_horizon"] == 1 and r["retries_used"] == 0 and r["attempt_count"] == 2
    assert r["stages"][0]["suites"]["feature"]["rate"] == 0.9
    assert r["stages"][1]["functional_verdict"] is None
    assert r["stages"][1]["performance_verdict"] is None
    assert r["stages"][1]["legacy_lost_or_unverified_writes"] == 6
    _, ph = write_report(tmp_path)
    html = ph.read_text()
    assert "Horizon" in html and "01.feature.x" in html and "build_failed" in html
    assert "Lost or unverified writes (legacy)" in html
    assert r["stretch_points"] is None
    assert "Stretch bonus" not in html and "Stretch tier" not in html


def test_report_distinguishes_zero_bonus_from_unscored_stages(tmp_path):
    results = tmp_path / "results"
    results.mkdir()
    (tmp_path / "run.json").write_text(json.dumps({"horizon": 3}))
    for points, tier in enumerate(("required", "advanced", "exceptional")):
        stretch = {"tier": tier, "points": points, "advanced": points >= 1, "exceptional": points == 2}
        (results / f"{points + 1:02d}.json").write_text(json.dumps({"verdict": "pass", "stretch": stretch}))
        if points == 0:
            assert "Stretch bonus</span><b>+0</b>" in write_report(tmp_path)[1].read_text()
    (results / "04.json").write_text(json.dumps({"verdict": "fail"}))
    data, page = write_report(tmp_path)
    report = json.loads(data.read_text())
    assert report["stretch_points"] == 3
    assert report["stages"][2]["stretch"] == stretch
    assert report["stages"][3]["stretch"] is None
    assert report["horizon"] == 3 and report["stage_pass_rate"] == 0.75
    html = page.read_text()
    assert "Stretch bonus</span><b>+3</b>" in html
    assert "Stretch tier" in html and "required (+0)" in html
    assert "advanced (+1)" in html and "exceptional (+2)" in html


def test_report_counts_cost_and_submissions_across_repairs(tmp_path):
    (tmp_path / "results").mkdir()
    attempts = [
        {"attempt": 1, "verdict": "fail", "commit": "abc", "functional_verdict": "pass",
         "performance_verdict": "fail",
         "usage": {"wall_seconds": 3, "tokens_in": 10, "tokens_out": 2, "tokens": 12, "usd": 0.5}},
        {"attempt": 2, "verdict": "pass", "commit": "def", "functional_verdict": "pass",
         "performance_verdict": "pass",
         "usage": {"wall_seconds": 2, "tokens_in": 4, "tokens_out": 1, "tokens": 5, "usd": 0.2}},
    ]
    (tmp_path / "run.json").write_text(json.dumps({
        "horizon": 1, "first_attempt_horizon": 0, "retries": 2, "retries_used": 1,
        "attempts": {"01": attempts}, "budget": {"wall_seconds": 8, "tokens": 40, "usd": 1},
        "interrupted_attempts": {"01": [{"attempt": 2, "usage": {"wall_seconds": 1}}]},
    }))
    (tmp_path / "results" / "01.json").write_text(json.dumps({
        "stage": 1, "commit": "def", "verdict": "pass", "cost": attempts[1]["usage"],
        "functional_verdict": "pass", "performance_verdict": "pass",
        "load": {"thresholds_met": True, "lost_writes": 0, "unverified_writes": 0},
    }))
    report = build(tmp_path)
    assert report["horizon"] == 1 and report["first_attempt_horizon"] == 0
    assert report["retries_used"] == 1 and report["attempt_count"] == 2
    assert report["attempts"]["01"] == attempts
    stage = report["stages"][0]
    assert stage["functional_verdict"] == stage["performance_verdict"] == "pass"
    assert stage["load_thresholds_met"] is True and stage["legacy_lost_or_unverified_writes"] is None
    assert report["interrupted_attempt_count"] == 1
    assert report["cost_total"] == {"wall_seconds": 6, "tokens_in": 14, "tokens_out": 3, "usd": 0.7}
    _, html = write_report(tmp_path)
    output = html.read_text()
    for label in ("First-attempt horizon", "Horizon with repairs", "Submissions / repairs",
                  "Interrupted submissions", "abc", "def", "Functional verdict", "Performance verdict",
                  "Thresholds met", "Confirmed lost writes", "Unverified writes"):
        assert label in output


def test_report_distinguishes_restart_from_traffic_recovery(tmp_path):
    (tmp_path / "results").mkdir()
    (tmp_path / "results/20.json").write_text(json.dumps({"stage": 20, "verdict": "pass"}))
    out = tmp_path / "stages/20/load"
    out.mkdir(parents=True)
    event = {"target": "rabbitmq", "status": "recovered", "outage_requests": 4832,
             "outage_s": 15, "health_recovery_s": 4.001, "recovery_s": 4.037}
    (out / "result.json").write_text(json.dumps({"extra": {"chaos_recovery": [event]}}))
    assert build(tmp_path)["stages"][0]["chaos_recovery"] == [event]
    _, path = write_report(tmp_path)
    html = path.read_text()
    for detail in ["Fault recovery", "rabbitmq", "4832", "4.001", "4.037"]:
        assert detail in html
