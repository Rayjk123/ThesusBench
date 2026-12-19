import subprocess
from pathlib import Path

import pytest

from theseus.agents import images, profiles, runner


def test_keel_sandbox():
    profile = profiles.load("keel")
    assert profile["credentials"] == []
    env = runner.agent_env(profile, runner.OLLAMA_MARKER)
    assert env["BASE_URL"] == "http://model-proxy:8090/v1"
    assert env["FEATURES"] == "all"
    assert runner.OLLAMA_MARKER.value not in env.values()
    assert runner._keel_failed("stopped: the model request failed: upstream closed")
    assert not runner._keel_failed("done")


def test_snapshot_only_contains_committed_agent_files(tmp_path, monkeypatch):
    def git(*args):
        return subprocess.check_output(["git", *args], cwd=tmp_path).decode().strip()

    monkeypatch.delenv("THESEUS_KEEL_DIR", raising=False)
    with pytest.raises(ValueError, match="THESEUS_KEEL_DIR"):
        images.keel_snapshot()
    monkeypatch.setenv("THESEUS_KEEL_DIR", str(tmp_path))
    git("init", "-q")
    for name in images.KEEL_FILES:
        (tmp_path / name).write_text("original")
    (tmp_path / ".env").write_text("private")
    git("add", *images.KEEL_FILES)
    git("-c", "user.name=test", "-c", "user.email=test@example.invalid", "commit", "-qm", "test")
    rev = git("rev-parse", "HEAD")
    monkeypatch.setenv("THESEUS_KEEL_REV", rev)
    (tmp_path / "agent.ts").write_text("new")
    snapshot = images.keel_snapshot()
    assert snapshot == (rev, dict.fromkeys(images.KEEL_FILES, b"original"))
    assert images._keel_tag(snapshot) != images._keel_tag((rev, {**snapshot[1], "tools.ts": b"changed"}))

    def build(args, timeout):
        assert args[0] == "build"
        assert {p.name for p in Path(args[-1]).iterdir()} == {"Dockerfile", *images.KEEL_FILES}

    monkeypatch.setattr(images.d, "image_exists", lambda tag: False)
    monkeypatch.setattr(images.d, "run", build)
    assert images.ensure_agent_image(profiles.load("keel")) == images._keel_tag(snapshot)
