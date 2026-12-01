"""E3: image builds reach only the package proxy."""
import json
from pathlib import Path

import pytest

from theseus.env import dockercli as d
from theseus.env import pkgproxy
from theseus.env import stack as s

FIX = Path(__file__).parent / "fixtures"
docker = pytest.mark.docker


@pytest.fixture(scope="module")
def proxy():
    pkgproxy.ensure_up()


def _last_build():
    return json.loads((s.runs_dir() / "_builds.jsonl").read_text().splitlines()[-1])


@docker
@pytest.mark.parametrize("app", ["pip_app", "npm_app"])
def test_build_installs_through_proxy(app, tmp_path, proxy):
    tag = f"envdev-b-{app.replace('_', '-')}:test"
    try:
        image_id = s.build_image(FIX / app, tag, 900, log_path=tmp_path / "build.log")
        assert image_id.startswith("sha256:")
        assert _last_build()["mode"] == "restricted"
        log = (tmp_path / "build.log").read_text()
        assert ("fastapi" in log) if app == "pip_app" else ("express ok" in log)
    finally:
        d.run(["rmi", "-f", tag], check=False)


@docker
def test_build_that_fetches_from_internet_fails(tmp_path, proxy):
    with pytest.raises(d.DockerError):
        s.build_image(FIX / "internet_app", "envdev-b-internet:test", 600, log_path=tmp_path / "b.log")
    rec = _last_build()
    assert rec["mode"] == "restricted" and rec["rc"] != 0
    assert not d.image_exists("envdev-b-internet:test")


@docker
def test_build_api_signature_returns_image_id(tmp_path, proxy):
    from theseus.env import api

    image_id = api.build_image(s.ROOT / "docker" / "hello", "envdev-b-hello:test")
    try:
        assert image_id == d.image_id("envdev-b-hello:test")
    finally:
        d.run(["rmi", "-f", "envdev-b-hello:test"], check=False)


# ------------------------------------------------- proxy fallback (no Docker needed)
@pytest.fixture
def no_docker(monkeypatch, tmp_path):
    """Isolated runs dir; record every docker invocation instead of running it."""
    monkeypatch.setenv("THESEUS_RUNS_DIR", str(tmp_path / "runs"))
    monkeypatch.delenv("THESEUS_BUILD_MODE", raising=False)
    calls = []

    class P:
        returncode, stdout, stderr = 0, "", ""

    def fake_run(args, **kw):
        calls.append((args, kw))
        return P()

    monkeypatch.setattr(d, "run", fake_run)
    monkeypatch.setattr(d, "image_id", lambda tag: "sha256:fake")
    monkeypatch.setattr(pkgproxy, "is_running", lambda: False)
    return calls


def test_proxy_unavailable_raises_instead_of_plain_build(no_docker, monkeypatch):
    def boom():
        raise RuntimeError("verdaccio would not start")

    monkeypatch.setattr(pkgproxy, "ensure_up", boom)
    with pytest.raises(s.BuildProxyUnavailable, match="verdaccio would not start"):
        s.build_image(FIX / "pip_app", "envdev-b-noproxy:test")
    assert no_docker == []  # no build of any kind was attempted
    rec = _last_build()
    assert rec["mode"] == "restricted" and rec["rc"] is None and "verdaccio" in rec["error"]


def test_plain_mode_is_explicit_and_recorded(no_docker, monkeypatch):
    monkeypatch.setenv("THESEUS_BUILD_MODE", "plain")
    monkeypatch.setattr(pkgproxy, "ensure_up", lambda: pytest.fail("plain mode must not need the proxy"))
    assert s.build_image(FIX / "pip_app", "envdev-b-plain:test") == "sha256:fake"
    (args, kw), = no_docker
    assert "--network" not in args
    rec = _last_build()
    assert rec["mode"] == "plain" and rec["reason"] == "THESEUS_BUILD_MODE=plain" and rec["rc"] == 0


def test_restricted_build_uses_build_network(no_docker, monkeypatch):
    monkeypatch.setattr(pkgproxy, "ensure_up", lambda: None)
    s.build_image(FIX / "pip_app", "envdev-b-r:test")
    (args, kw), = no_docker
    assert args[:3] == ["build", "--network", pkgproxy.build_network()]
    assert kw["env"] == {"DOCKER_BUILDKIT": "0"}
    assert _last_build()["mode"] == "restricted"
