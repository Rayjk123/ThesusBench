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
