import json
from types import SimpleNamespace

from theseus.env import dockercli
from theseus.grader.envadapter import RealEnvAdapter


def test_proxy_symptoms_only_expose_categories(monkeypatch):
    def logs(args, timeout):
        assert args[:-1] == ["logs", "--since", "123", "--tail", "200"]
        assert timeout == 5
        if args[-1] == "sample-gateway-1":
            return SimpleNamespace(stdout="", stderr="lb could not be resolved, request /private?token=secret")
        assert args[-1] == "sample-lb-1"
        return SimpleNamespace(stdout="connect() failed", stderr="Connection reset by peer")

    monkeypatch.setattr(dockercli, "run", logs)
    assert RealEnvAdapter().proxy_symptoms("sample", 123) == {
        "gateway": ["dns"], "lb": ["connect_failed", "reset"],
    }


def test_proxy_logs_unavailable_do_not_disclose_errors(monkeypatch):
    def unavailable(*args, **kwargs):
        raise RuntimeError("private detail")

    monkeypatch.setattr(dockercli, "run", unavailable)
    assert RealEnvAdapter().proxy_symptoms("sample", 123) == {
        "gateway": ["unavailable"], "lb": ["unavailable"],
    }


def test_proxy_context_is_local_and_does_not_replace_failed_tests(tmp_path, monkeypatch):
    from grader_paths import SAMPLEPACK

    from theseus.grader import runner

    endpoints = tmp_path / "endpoints.json"
    endpoints.write_text(json.dumps({"stack": "sample", "lb": "unused", "replicas": {}, "clock_admin": "unused"}))
    selected = {"id": "01.feature.create_message", "stage": 1, "critical": True,
                "suite": "feature", "result_suite": "feature", "batch": "parallel"}

    def simulate_pytest(args, env, log):
        records = {"selected": [selected], "errors": [], "tests": []}
        if "--collect-only" not in args:
            records["tests"].append({**selected, "when": "call", "outcome": "failed",
                                     "kind": "error", "message": "502 Bad Gateway"})
        (tmp_path / args[args.index("--theseus-records") + 1]).write_text(json.dumps(records))
        return int(bool(records["tests"]))

    monkeypatch.setattr(runner, "_pytest", simulate_pytest)
    monkeypatch.setattr(dockercli, "run", lambda *a, **kw: SimpleNamespace(stdout="", stderr="no live upstreams"))
    outcome = runner.grade(SAMPLEPACK, 1, endpoints, tmp_path / "results", suites=["feature"], work_dir=tmp_path)
    assert outcome.doc["verdict"] == "fail"
    assert outcome.doc["suites"]["feature"]["failures"][0]["message"] == "502 Bad Gateway"
    assert "no_upstreams" in (tmp_path / "pytest.log").read_text()
    assert json.loads((tmp_path / "parallel-proxy.json").read_text()) == {
        "gateway": ["no_upstreams"], "lb": ["no_upstreams"],
    }
    assert "no_upstreams" not in json.dumps([outcome.doc, outcome.tests])
