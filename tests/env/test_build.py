"""E3: image builds reach only the package proxy."""
import json
from pathlib import Path

import pytest

from theseus.env import dockercli as d
from theseus.env import pkgproxy
from theseus.env import stack as s

pytestmark = pytest.mark.docker
FIX = Path(__file__).parent / "fixtures"


@pytest.fixture(scope="module", autouse=True)
def proxy():
    pkgproxy.ensure_up()


def _last_build():
    return json.loads((s.runs_dir() / "_builds.jsonl").read_text().splitlines()[-1])


@pytest.mark.parametrize("app", ["pip_app", "npm_app"])
def test_build_installs_through_proxy(app, tmp_path):
    tag = f"envdev-b-{app.replace('_', '-')}:test"
    try:
        image_id = s.build_image(FIX / app, tag, 900, log_path=tmp_path / "build.log")
        assert image_id.startswith("sha256:")
        assert _last_build()["mode"] == "restricted"
        log = (tmp_path / "build.log").read_text()
        assert ("fastapi" in log) if app == "pip_app" else ("express ok" in log)
    finally:
        d.run(["rmi", "-f", tag], check=False)


def test_build_that_fetches_from_internet_fails(tmp_path):
    with pytest.raises(d.DockerError):
        s.build_image(FIX / "internet_app", "envdev-b-internet:test", 600, log_path=tmp_path / "b.log")
    rec = _last_build()
    assert rec["mode"] == "restricted" and rec["rc"] != 0
    assert not d.image_exists("envdev-b-internet:test")


def test_build_api_signature_returns_image_id(tmp_path):
    from theseus.env import api

    image_id = api.build_image(s.ROOT / "docker" / "hello", "envdev-b-hello:test")
    try:
        assert image_id == d.image_id("envdev-b-hello:test")
    finally:
        d.run(["rmi", "-f", "envdev-b-hello:test"], check=False)
