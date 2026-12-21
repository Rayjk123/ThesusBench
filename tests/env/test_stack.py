"""E1/E3/E4: stack lifecycle against the hello image. Runs in file order on one stack."""
import json
import time

import httpx
import pytest

from theseus.env import api
from theseus.env import dockercli as d
from theseus.env import stack as s

from .helpers import Hammer, get, mongo, psql

pytestmark = pytest.mark.docker


def test_two_healthy_replicas_behind_lb(stack):
    ep = api.endpoints(stack)
    for r in ("app-1", "app-2"):
        assert get(ep["replicas"][r], "/healthz").json() == {"status": "ok"}
    assert get(ep["lb"], "/healthz").status_code == 200
    seen = {get(ep["lb"], "/whoami").json()["replica"] for _ in range(10)}
    assert seen == {"app-1", "app-2"}


def test_endpoints_json(stack):
    path = s.stack_dir(stack) / "endpoints.json"
    doc = json.loads(path.read_text())
    assert set(doc) == {"stack", "lb", "replicas", "clock_admin", "postgres_dsn", "mongo_url"}
    assert doc["stack"] == stack
    urls = [doc["lb"], doc["clock_admin"], *doc["replicas"].values()]
    assert all(u.startswith("http://127.0.0.1:") for u in urls)
    assert doc["postgres_dsn"].startswith("postgresql://app:app@127.0.0.1:")
    assert doc["mongo_url"].startswith("mongodb://127.0.0.1:") and doc["mongo_url"].endswith("/app")
    ports = [int(u.rsplit(":", 1)[1].split("/")[0]) for u in urls]
    ports += [int(doc["postgres_dsn"].rsplit(":", 1)[1].split("/")[0]),
              int(doc["mongo_url"].rsplit(":", 1)[1].split("/")[0])]
    assert len(set(ports)) == 6


def test_now_proxy_follows_clock_admin(stack):
    ep = api.endpoints(stack)
    import httpx

    httpx.post(ep["clock_admin"] + "/admin/freeze", json={"at": "2026-01-05T09:30:00.000Z"}).raise_for_status()
    try:
        for r in ("app-1", "app-2"):
            assert get(ep["replicas"][r], "/now-proxy").json() == {
                "now": "2026-01-05T09:30:00.000Z", "epoch_ms": 1767605400000}
        httpx.post(ep["clock_admin"] + "/admin/advance", json={"ms": 1000}).raise_for_status()
        assert get(ep["lb"], "/now-proxy").json()["now"] == "2026-01-05T09:30:01.000Z"
    finally:
        httpx.post(ep["clock_admin"] + "/admin/reset").raise_for_status()
    assert httpx.get(ep["clock_admin"] + "/admin/state").json()["frozen"] is False


def test_database_cpu_limits_read_back(stack):
    for service, cpus in (("postgres", 2), ("mongo", 1)):
        config = d.inspect(d.container_name(stack, service))["HostConfig"]
        assert config["NanoCpus"] == cpus * 1_000_000_000


def test_replica_limits_read_back(stack):
    for r in ("app-1", "app-2"):
        hc = d.inspect(d.container_name(stack, r))["HostConfig"]
        assert hc["NanoCpus"] == 1_000_000_000
        assert hc["Memory"] == 512 * 1024 * 1024
        assert hc["MemorySwap"] == 512 * 1024 * 1024
        assert not any("docker.sock" in b for b in (hc.get("Binds") or []))


def test_kill_and_start_replica(stack):
    ep = api.endpoints(stack)
    with Hammer(ep["lb"]) as h:
        time.sleep(0.5)
        api.kill_replica(stack, "app-1")
        time.sleep(1)
        st = d.inspect(d.container_name(stack, "app-1"))["State"]
        assert not st["Running"]
        time.sleep(3)  # restart policy must not bring a killed replica back
        assert not d.inspect(d.container_name(stack, "app-1"))["State"]["Running"]
        lb_during = {get(ep["lb"], "/whoami").json()["replica"] for _ in range(6)}
        assert lb_during == {"app-2"}
        api.start_replica(stack, "app-1")
        api.wait_healthy(stack, 60)
        time.sleep(0.5)
    # Passive health handling: the LB retried on app-2; allow at most one blip.
    assert len(h.errors()) <= 1, h.errors()
    assert len(h.results) > 20


def test_one_transport_failure_keeps_surviving_replica_available(stack):
    spec = s.load_spec(stack)
    lb = api.endpoints(stack)["lb"]
    s.drain(stack, spec, "app-1")
    try:
        with httpx.Client(base_url=lb) as client:
            assert client.get("/whoami").json()["replica"] == "app-2"
            assert client.post("/close-without-response").status_code == 502
            assert client.get("/whoami").json()["replica"] == "app-2"
    finally:
        s.undrain(stack, spec)


def _check_grader_database_routes(stack):
    # The shell helpers use docker exec, which bypasses the grader's gateway.
    import psycopg
    import pymongo

    ep = api.endpoints(stack)
    with psycopg.connect(ep["postgres_dsn"], connect_timeout=5) as conn:
        assert conn.execute("SELECT v FROM t_restart").fetchone() == ("kept",)
    with pymongo.MongoClient(ep["mongo_url"], serverSelectionTimeoutMS=5000) as client:
        assert client.get_default_database().t_restart.find_one({"v": "kept"}) is not None


def test_restart_all_keeps_data(stack):
    psql(stack, "CREATE TABLE IF NOT EXISTS t_restart (v text); INSERT INTO t_restart VALUES ('kept');")
    mongo(stack, "db.t_restart.insertOne({v: 'kept'})")
    before = {r["Names"]: r["ID"] for r in d.ps(stack)}
    _check_grader_database_routes(stack)
    api.restart_all(stack)
    _check_grader_database_routes(stack)
    assert psql(stack, "SELECT v FROM t_restart") == "kept"
    assert "kept" in mongo(stack, "db.t_restart.findOne().v")
    assert {r["Names"]: r["ID"] for r in d.ps(stack)} == before  # restarted, not recreated
    ep = api.endpoints(stack)
    assert get(ep["lb"], "/healthz").status_code == 200


def test_snapshot_and_restore(stack):
    psql(stack, "CREATE TABLE snap (v text); INSERT INTO snap VALUES ('a');")
    mongo(stack, "db.snap.insertOne({v: 'a'})")
    t0 = time.monotonic()
    path = api.snapshot(stack, "empty-ish")
    t_snap = time.monotonic() - t0
    assert (path / "pgdata.tgz").stat().st_size > 1000
    assert (path / "mongodata.tgz").stat().st_size > 1000
    api.wait_healthy(stack, 60)
    psql(stack, "INSERT INTO snap VALUES ('b'); CREATE TABLE later (x int);")
    mongo(stack, "db.snap.insertOne({v: 'b'}); db.later.insertOne({x: 1})")
    t0 = time.monotonic()
    api.restore(stack, "empty-ish")
    t_restore = time.monotonic() - t0
    assert psql(stack, "SELECT string_agg(v, ',' ORDER BY v) FROM snap") == "a"
    assert psql(stack, "SELECT to_regclass('later') IS NULL") == "t"
    assert mongo(stack, "db.snap.countDocuments()") == "1"
    assert mongo(stack, "db.later.countDocuments()") == "0"
    ep = api.endpoints(stack)
    for r in ("app-1", "app-2"):
        assert get(ep["replicas"][r], "/healthz").status_code == 200
    print(f"snapshot {t_snap:.1f}s restore {t_restore:.1f}s")


def test_restore_unknown_snapshot_raises(stack):
    with pytest.raises(FileNotFoundError):
        api.restore(stack, "nope")


def test_rolling_deploy_zero_downtime(stack, hello_images):
    ep = api.endpoints(stack)
    with Hammer(ep["lb"]) as h:
        assert api.rolling_deploy(stack, hello_images["v2"], health_timeout_s=60) is True
        time.sleep(0.5)
    assert h.errors() == [], h.errors()[:5]
    for r in ("app-1", "app-2"):
        assert get(ep["replicas"][r], "/version").json()["version"] == "v2"
    versions = [v for _, code, v in h.results if code == 200]
    assert versions[0] == "v1" and versions[-1] == "v2"
    assert s.load_spec(stack).image == hello_images["v2"]


def test_rolling_deploy_broken_image_rolls_back(stack, hello_images):
    ep = api.endpoints(stack)
    with Hammer(ep["lb"]) as h:
        assert api.rolling_deploy(stack, hello_images["broken"], health_timeout_s=10) is False
    assert h.errors() == [], h.errors()[:5]
    for r in ("app-1", "app-2"):
        assert get(ep["replicas"][r], "/version").json()["version"] == "v2"
        img = d.inspect(d.container_name(stack, r))["Config"]["Image"]
        assert img == hello_images["v2"]
    spec = s.load_spec(stack)
    assert spec.image == hello_images["v2"] and spec.images == {}
    events = [json.loads(x)["event"] for x in (s.stack_dir(stack) / "env-events.jsonl").read_text().splitlines()]
    assert "rolled_back" in events
