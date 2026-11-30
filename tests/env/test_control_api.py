"""E5: control API. Unit tests with a fake stack, then one end-to-end run in Docker."""
import json
import shutil
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from theseus.control_api.app import ControlAPI, make_app


class FakeSpec:
    image = "img:1"
    images: dict = {}
    host_ports = {"app-1": 1, "app-2": 2, "lb": 3}

    def replica_names(self):
        return ["app-1", "app-2"]


class FakeOps:
    def __init__(self, tmp: Path, build_fails=False, deploy_ok=True):
        self.tmp, self.build_fails, self.deploy_ok = tmp, build_fails, deploy_ok
        self.calls = []

    def stack_dir(self, stack):
        return self.tmp / stack

    def load_spec(self, stack):
        return FakeSpec()

    def _healthy(self, url):
        return True

    def build_image(self, repo, tag, timeout, log_path=None):
        self.calls.append(("build", tag))
        log_path.parent.mkdir(parents=True, exist_ok=True)
        log_path.write_text("Step 1/2 : FROM python\nERROR: boom\n" if self.build_fails else "Step 1/1\nok\n")
        if self.build_fails:
            raise RuntimeError("build failed: boom")
        return "sha256:x"

    def rolling_deploy(self, stack, image, timeout):
        self.calls.append(("deploy", image))
        return self.deploy_ok

    def logs(self, stack, service, tail):
        return "2026-01-01T00:00:01Z b\n2026-01-01T00:00:00Z a\n"

    def restart_replicas(self, stack, reps):
        self.calls.append(("restart", reps))

    def reset_data(self, stack):
        self.calls.append(("reset",))


@pytest.fixture
def repo(tmp_path):
    r = tmp_path / "repo"
    r.mkdir()
    (r / "Dockerfile").write_text("FROM scratch\n")
    return r


def client(tmp_path, repo, **kw):
    ops = FakeOps(tmp_path, **kw)
    return TestClient(make_app(ControlAPI("st", repo, ops=ops))), ops


def test_deploy_ok_and_status(tmp_path, repo):
    c, ops = client(tmp_path, repo)
    r = c.post("/deploy")
    assert r.status_code == 200 and r.json()["ok"] is True
    assert [k for k, *_ in ops.calls] == ["build", "deploy"]
    st = c.get("/status").json()
    assert st["deploys"] == 1 and st["last_deploy"]["ok"] is True
    assert st["replicas"] == {"app-1": {"healthy": True}, "app-2": {"healthy": True}}
    assert "host_ports" not in json.dumps(st)


def test_deploy_build_failure_returns_log(tmp_path, repo):
    c, ops = client(tmp_path, repo, build_fails=True)
    r = c.post("/deploy")
    assert r.status_code == 422
    body = r.json()
    assert body["stage"] == "build" and "boom" in body["build_log"]
    assert [k for k, *_ in ops.calls] == ["build"]
    assert "ERROR: boom" in c.get("/logs?service=build").text


def test_deploy_unhealthy_rolls_back(tmp_path, repo):
    c, _ = client(tmp_path, repo, deploy_ok=False)
    r = c.post("/deploy")
    assert r.status_code == 422 and "rolled back" in r.json()["error"]


def test_deploy_without_repo(tmp_path):
    c = TestClient(make_app(ControlAPI("st", None, ops=FakeOps(tmp_path))))
    assert c.post("/deploy").status_code == 409


def test_logs_allowlist_and_order(tmp_path, repo):
    c, _ = client(tmp_path, repo)
    assert c.get("/logs?service=app-1").text.splitlines()[0].endswith(" a")
    for bad in ("clock", "gateway", "x", "../../etc/passwd", "envdev-other-app-1-1"):
        assert c.get(f"/logs?service={bad}").status_code == 400
    assert c.get("/logs?service=build").status_code == 404


def test_restart_and_reset(tmp_path, repo):
    c, ops = client(tmp_path, repo)
    assert c.post("/restart").json()["restarted"] == ["app-1", "app-2"]
    assert c.post("/restart", json={"replica": "app-2"}).json()["restarted"] == ["app-2"]
    assert c.post("/restart", json={"replica": "postgres"}).status_code == 400
    assert c.post("/reset-data").json() == {"ok": True}
    assert ("reset",) in ops.calls


def test_audit_log_records_every_call(tmp_path, repo):
    c, _ = client(tmp_path, repo)
    c.get("/status")
    c.post("/restart", json={"replica": "nope"})
    c.get("/admin/state")
    c.post("/deploy", content=b"not json")
    lines = [json.loads(x) for x in (tmp_path / "st" / "control_api_audit.jsonl").read_text().splitlines()]
    assert [(x["method"], x["path"], x["status"]) for x in lines] == [
        ("GET", "/status", 200), ("POST", "/restart", 400), ("GET", "/admin/state", 404), ("POST", "/deploy", 200)]


def test_no_stack_or_docker_parameters(tmp_path, repo):
    """Nothing the caller sends can pick another stack, an image or a Docker arg."""
    c, ops = client(tmp_path, repo)
    c.post("/deploy", json={"stack": "other", "image": "evil:latest", "args": ["--privileged"]})
    assert ops.calls[0][0] == "build" and ops.calls[0][1].startswith("theseus-work-st:")
    assert ops.calls[1][1].startswith("theseus-work-st:")


# ---------------------------------------------------------------- end to end
@pytest.mark.docker
def test_end_to_end_deploy_and_reset(hello_images, tmp_path):
    from theseus.env import api, pkgproxy
    from theseus.env import stack as s

    from .conftest import new_stack_name
    from .helpers import psql
    from .probe import probe

    pkgproxy.ensure_up()
    repo = tmp_path / "agent-repo"
    shutil.copytree(s.ROOT / "docker" / "hello", repo)
    (repo / "Dockerfile").write_text((repo / "Dockerfile").read_text().replace("ARG VERSION=v1", "ARG VERSION=agent"))
    name = new_stack_name("c")
    s.stack_dir(name).mkdir(parents=True, exist_ok=True)
    (s.stack_dir(name) / "agent_repo.txt").write_text(str(repo))
    api.up(name, hello_images["v1"], role="working")
    net = f"{name}_default"
    try:
        r = probe(net, [{"url": "http://control-api:7100/deploy", "method": "POST", "timeout": 600}])[0]
        assert r["status"] == 200, r
        r = probe(net, [{"url": "http://lb:8080/version"}])[0]
        assert json.loads(r["body"]) == {"version": "agent"}
        # A broken Dockerfile fails at build and leaves the deployment alone.
        (repo / "Dockerfile").write_text("FROM python:3.12-slim\nRUN exit 3\n")
        r = probe(net, [{"url": "http://control-api:7100/deploy", "method": "POST", "timeout": 600}])[0]
        assert r["status"] == 422 and '"stage": "build"' in r["body"].replace('":"', '": "'), r
        assert json.loads(probe(net, [{"url": "http://lb:8080/version"}])[0]["body"]) == {"version": "agent"}
        # reset-data wipes Postgres.
        psql(name, "CREATE TABLE junk (x int)")
        r = probe(net, [{"url": "http://control-api:7100/reset-data", "method": "POST", "timeout": 300}])[0]
        assert r["status"] == 200, r
        assert psql(name, "SELECT to_regclass('junk') IS NULL") == "t"
        r = probe(net, [{"url": "http://control-api:7100/logs?service=app-1&tail=500"}])[0]
        assert r["status"] == 200 and "hello agent listening" in r["body"], r
    finally:
        api.down(name)
        shutil.rmtree(s.stack_dir(name), ignore_errors=True)
