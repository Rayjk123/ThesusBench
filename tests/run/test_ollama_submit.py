import runpy
from pathlib import Path

import pytest

validate_files = runpy.run_path(str(Path(__file__).resolve().parents[2] / "scripts" / "ollama-submit.py"))["validate_files"]


@pytest.mark.parametrize("name", ["../escape.py", "/tmp/escape.py", ".git/config", "TICKET.md", "dir/../../x.py"])
def test_refuses_paths_outside_candidate_code(tmp_path, name):
    with pytest.raises(ValueError):
        validate_files(tmp_path.resolve(), {"files": [{"path": name, "content": "x"}]})


def test_refuses_symlinks_and_duplicates(tmp_path):
    repo = tmp_path.resolve()
    (repo / "link").symlink_to(repo, target_is_directory=True)
    one = {"path": "app.py", "content": "pass"}
    for files in [[{"path": "link/app.py", "content": "pass"}], [one, one]]:
        with pytest.raises(ValueError):
            validate_files(repo, {"files": files})


def test_returns_paths_for_writable_files(tmp_path):
    repo = tmp_path.resolve()
    files = [{"path": "Dockerfile", "content": "FROM python:3.12"}, {"path": "src/main.py", "content": "pass"}]
    assert validate_files(repo, {"files": files}) == {
        repo / "Dockerfile": "FROM python:3.12",
        repo / "src/main.py": "pass",
    }


def test_local_usage_requires_completed_matching_generation(tmp_path):
    import json

    from theseus.agents.adapters import local_submission_usage

    receipt = tmp_path / "ollama-response.json"
    assert local_submission_usage(tmp_path) == (None, None)
    doc = {"model_manifest": {"model": "devstral:24b"}, "response": {
        "model": "devstral:24b", "done_reason": "stop", "prompt_eval_count": 200, "eval_count": 35}}
    receipt.write_text(json.dumps(doc))
    assert local_submission_usage(tmp_path) == (200, 35)
    for change in [{"model": "different"}, {"done_reason": "length"}, {"eval_count": True},
                   {"prompt_eval_count": -1}, {"prompt_eval_count": None}]:
        receipt.write_text(json.dumps({**doc, "response": {**doc["response"], **change}}))
        assert local_submission_usage(tmp_path) == (None, None)


def test_pair_passes_same_limits_and_rejects_missing_receipts(tmp_path, monkeypatch):
    import json
    from types import SimpleNamespace

    pilot = runpy.run_path(str(Path(__file__).resolve().parents[2] / "scripts" / "ollama-pair.py"))["pilot"]
    monkeypatch.setenv("THESEUS_RUNS_DIR", str(tmp_path))
    commands = []

    def launch(cmd):
        commands.append(cmd)
        root = tmp_path / cmd[cmd.index("--run-id") + 1]
        root.mkdir()
        count = 5 if len(commands) == 1 else None
        (root / "run.json").write_text(json.dumps({
            "finished": 1, "verdicts": {"01": "fail"}, "attempts": {"01": [{"usage": {"tokens": count}}]}}))
        return SimpleNamespace(poll=lambda: 1, wait=lambda: 1, returncode=1)

    monkeypatch.setattr("subprocess.Popen", launch)
    assert pilot("dev", "devstral:24b", 1, "test", "1") == {"01": "fail"}
    with pytest.raises(ValueError, match="Missing local generation"):
        pilot("qwen", "qwen3-coder:30b", 1, "test", "1")
    for cmd in commands:
        assert cmd[-6:] == ["--minutes", "8", "--retries", "2", "--usd", "0"]
        assert cmd[cmd.index("--agent") + 1] == "external"
