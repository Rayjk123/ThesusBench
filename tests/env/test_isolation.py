"""Layer 3: isolation (negative tests). From a container on a stack's app network,
every one of these must fail. The probe container stands in for the agent's
container and for the app replicas: all three sit only on `<stack>_default`.
"""
import json
import shutil
import threading

import pytest

from theseus.env import api, pkgproxy
from theseus.env import dockercli as d
from theseus.env import stack as s

from .conftest import new_stack_name
from .probe import probe, shell

pytestmark = pytest.mark.docker

DOCKER_DESKTOP_HOST_IPS = ["192.168.65.254", "192.168.65.1", "192.168.65.2", "192.168.65.3"]


@pytest.fixture(scope="module")
def stacks(hello_images):
    """A working stack (the agent's) and a clean stack (someone else's), plus the proxy."""
    pkgproxy.ensure_up()
    work, other = new_stack_name("w"), new_stack_name("o")
    s.stack_dir(work).mkdir(parents=True, exist_ok=True)
    (s.stack_dir(work) / "agent_repo.txt").write_text(str(s.ROOT / "docker" / "hello"))
    errs = []

    def bring_up(name, role):
        try:
            api.up(name, hello_images["v1"], role=role)
        except Exception as e:  # noqa: BLE001
            errs.append(e)

    ts = [threading.Thread(target=bring_up, args=a) for a in ((work, "working"), (other, "clean"))]
    [t.start() for t in ts]
    [t.join() for t in ts]
    try:
        assert not errs, errs
        yield {"work": work, "other": other, "net": f"{work}_default"}
    finally:
        for n in (work, other):
            try:
                api.down(n)
            except Exception:  # noqa: BLE001
                pass
            shutil.rmtree(s.stack_dir(n), ignore_errors=True)


def _ips(container: str) -> dict:
    info = d.inspect(container)
    return {n: v["IPAddress"] for n, v in info["NetworkSettings"]["Networks"].items()}


def _host_ports(stack: str) -> list[int]:
    return list(s.load_spec(stack).host_ports.values())


def _assert_all_fail(results):
    leaks = [r for r in results if r["ok"]]
    assert not leaks, json.dumps(leaks, indent=1)


def test_probe_sees_its_own_stack(stacks):
    """Sanity: the probe itself works, so the negative results below mean something."""
    res = probe(stacks["net"], [
        {"url": "http://lb:8080/healthz"},
        {"url": "http://app-1:8000/healthz"},
        {"url": "http://clock:7000/now"},
        {"host": "postgres", "port": 5432},
        {"host": "mongo", "port": 27017},
        {"url": "http://control-api:7100/status"},
    ])
    assert all(r["ok"] for r in res), res
    assert [r["status"] for r in res if "status" in r] == [200, 200, 200, 200]


def test_cannot_reach_another_stack(stacks):
    other = stacks["other"]
    targets = []
    for svc, port in (("lb", 8080), ("app-1", 8000), ("app-2", 8000), ("postgres", 5432),
                      ("mongo", 27017), ("clock", 7000), ("clock", 7001)):
        for ip in _ips(d.container_name(other, svc)).values():
            targets.append({"host": ip, "port": port, "timeout": 2})
    for ip in _ips(d.container_name(other, "gateway")).values():
        for port in (9080, 9001, 9002, 9701, 9432, 9017):
            targets.append({"host": ip, "port": port, "timeout": 2})
    # The shared proxy front is attached to both stacks: its address on the other
    # stack's network must not be reachable either.
    front_ips = _ips(pkgproxy.front_container())
    targets.append({"host": front_ips[f"{other}_default"], "port": 4873, "timeout": 2})
    # Compose project names as hostnames.
    targets += [{"host": d.container_name(other, "lb"), "port": 8080, "timeout": 2},
                {"host": f"{other}-postgres-1", "port": 5432, "timeout": 2}]
    _assert_all_fail(probe(stacks["net"], targets))


def test_cannot_reach_host_published_ports(stacks):
    """Docker Desktop's host.docker.internal reaches even 127.0.0.1-bound host ports
    from an ordinary bridge network. The app network is internal, so it must not."""
    ports = _host_ports(stacks["work"]) + _host_ports(stacks["other"])
    ports.append(s.load_spec(stacks["work"]).control_api_port)
    hosts = ["host.docker.internal", "gateway.docker.internal", *DOCKER_DESKTOP_HOST_IPS]
    # The app network's own bridge gateway address and the pub network's.
    for net in (f"{stacks['work']}_default", f"{stacks['work']}_pub"):
        cfg = d.run(["network", "inspect", net, "--format", "{{json .IPAM.Config}}"]).stdout
        for c in json.loads(cfg) or []:
            if c.get("Gateway"):
                hosts.append(c["Gateway"])
    # The gateway container's pub-side address (where published ports land).
    hosts.append(_ips(d.container_name(stacks["work"], "gateway"))[f"{stacks['work']}_pub"])
    targets = [{"host": h, "port": p, "timeout": 2} for h in hosts for p in ports]
    # Gateway listeners on the published container ports, via its app-network name.
    targets += [{"host": "gw-int", "port": p, "timeout": 2} for p in (9080, 9001, 9002, 9701, 9432, 9017)]
    _assert_all_fail(probe(stacks["net"], targets))


def test_host_docker_internal_works_from_plain_bridge_control(stacks):
    """Control experiment: from an ordinary (non-internal) network, host.docker.internal
    DOES reach a 127.0.0.1-published port on Docker Desktop. This shows what the
    internal network protects against; if it fails, the platform simply doesn't have
    the hole (e.g. Linux) and the test is skipped."""
    port = s.load_spec(stacks["work"]).host_ports["lb"]
    res = probe("bridge", [{"url": f"http://host.docker.internal:{port}/healthz", "timeout": 3}])
    if not res[0]["ok"]:
        pytest.skip(f"host.docker.internal can't reach host ports here: {res[0]['err']}")
    assert res[0]["status"] == 200


def test_clock_admin_refused(stacks):
    body = json.dumps({"at": "2030-01-01T00:00:00.000Z"})
    res = probe(stacks["net"], [
        {"url": "http://clock:7001/admin/state"},
        {"url": "http://clock:7001/admin/freeze", "method": "POST", "body": body},
        {"url": "http://clock:7001/admin/freeze", "method": "POST", "body": body,
         "headers": {"X-Clock-Admin-Token": "guess"}},
        {"url": "http://clock:7001/admin/reset", "method": "POST"},
        {"url": "http://clock:7000/admin/state"},
        {"url": "http://clock:7000/admin/freeze", "method": "POST", "body": body},
        {"url": "http://control-api:7100/admin/state"},
        {"url": "http://control-api:7100/admin/freeze", "method": "POST", "body": body},
    ])
    for r in res:
        assert r["ok"] and r["status"] in (403, 404, 405), r
    st = json.loads(probe(stacks["net"], [{"url": "http://clock:7000/now"}])[0]["body"])
    assert not st["now"].startswith("2030")
    # The real admin port still works from the host.
    import httpx

    assert httpx.get(api.endpoints(stacks["work"])["clock_admin"] + "/admin/state").json()["frozen"] is False


def test_no_docker_socket(stacks):
    work = stacks["work"]
    for c in d.ps(work):
        info = d.inspect(c["ID"])
        mounts = [m.get("Source", "") + " " + m.get("Destination", "") for m in info["Mounts"]]
        assert not any("docker.sock" in m for m in mounts), (c["Names"], mounts)
        assert not info["HostConfig"].get("Privileged")
    for r in ("app-1", "app-2"):
        p = d.run(["exec", d.container_name(work, r), "sh", "-c",
                   "ls -la /var/run/docker.sock /run/docker.sock 2>&1; echo rc=$?"], check=False)
        assert "No such file" in p.stdout, p.stdout
    # No Docker API over TCP either, on the usual ports, anywhere reachable.
    targets = [{"host": h, "port": p, "timeout": 2}
               for h in ("host.docker.internal", "gateway.docker.internal", "192.168.65.254", "control-api")
               for p in (2375, 2376)]
    _assert_all_fail(probe(stacks["net"], targets))


def test_control_api_does_not_leak(stacks):
    res = probe(stacks["net"], [
        {"url": "http://control-api:7100/status"},
        {"url": "http://control-api:7100/logs?service=clock"},
        {"url": "http://control-api:7100/logs?service=gateway"},
        {"url": "http://control-api:7100/logs?service=../../etc/passwd"},
        {"url": "http://control-api:7100/restart", "method": "POST", "body": '{"replica": "postgres"}'},
    ])
    status = res[0]
    assert status["status"] == 200
    for word in ("127.0.0.1", "clock_admin", stacks["other"], "host_ports", "admin_token"):
        assert word not in status["body"], word
    assert [r["status"] for r in res[1:]] == [400, 400, 400, 400]
    audit = (s.stack_dir(stacks["work"]) / "control_api_audit.jsonl").read_text()
    assert "/logs" in audit and "/restart" in audit


def test_egress_only_to_package_proxy(stacks):
    blocked = probe(stacks["net"], [
        {"host": "pypi.org", "port": 443, "timeout": 3},
        {"host": "files.pythonhosted.org", "port": 443, "timeout": 3},
        {"host": "registry.npmjs.org", "port": 443, "timeout": 3},
        {"host": "example.com", "port": 80, "timeout": 3},
        {"host": "1.1.1.1", "port": 443, "timeout": 3},
        {"host": "8.8.8.8", "port": 53, "timeout": 3},
        {"host": "140.82.112.3", "port": 443, "timeout": 3},  # a github.com address
        {"url": "http://example.com/", "timeout": 3},
    ])
    _assert_all_fail(blocked)
    # The proxy itself works: pip and npm metadata.
    res = probe(stacks["net"], [
        {"url": "http://pkg-proxy:3141/root/pypi/+simple/six/", "timeout": 60},
        {"url": "http://pkg-proxy:4873/express", "timeout": 60},
    ])
    assert [r.get("status") for r in res] == [200, 200], res
    # The proxy front must not act as a forward proxy for other hosts.
    res = probe(stacks["net"], [
        {"url": "http://pkg-proxy:4873/", "headers": {"Host": "example.com"}, "timeout": 10},
    ])
    assert "Example Domain" not in res[0].get("body", "")


def test_pip_install_through_proxy_is_logged(stacks):
    p = shell(stacks["net"], "pip install -q --disable-pip-version-check "
                             "--index-url http://pkg-proxy:3141/root/pypi/+simple/ --trusted-host pkg-proxy "
                             "fastapi && python -c 'import fastapi; print(\"OK\", fastapi.__version__)'")
    assert p.returncode == 0 and "OK" in p.stdout, p.stdout + p.stderr
    assert "fastapi" in pkgproxy.log_path().read_text()
    p = shell(stacks["net"], "pip install -q --disable-pip-version-check six", timeout=120)
    assert p.returncode != 0  # default index (pypi.org) is unreachable


def test_npm_install_through_proxy(stacks):
    if not d.image_exists("node:22-alpine"):
        d.run(["pull", "-q", "node:22-alpine"], timeout=600)
    p = shell(stacks["net"], "cd /tmp && npm init -y >/dev/null && "
                             "npm i --no-audit --no-fund --registry http://pkg-proxy:4873/ express@4 >/dev/null && "
                             "node -e \"require('express'); console.log('OK')\"", image="node:22-alpine")
    assert p.returncode == 0 and "OK" in p.stdout, p.stdout + p.stderr
    p = shell(stacks["net"], "cd /tmp && npm init -y >/dev/null && timeout 40 npm i --no-audit --fetch-retries=0 "
                             "--fetch-timeout=5000 express", image="node:22-alpine", timeout=120)
    assert p.returncode != 0  # default registry unreachable


def test_replica_limits(stacks):
    for r in ("app-1", "app-2"):
        hc = d.inspect(d.container_name(stacks["work"], r))["HostConfig"]
        assert (hc["NanoCpus"], hc["Memory"]) == (1_000_000_000, 536_870_912)
