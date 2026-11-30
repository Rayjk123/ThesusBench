"""Stage 1 feature: replicas. Any replica serves any request, IDs are unique across
replicas, writes are visible everywhere at once, and data survives a restart."""
from concurrent.futures import ThreadPoolExecutor

import pytest

pytestmark = [pytest.mark.stage(1), pytest.mark.suite("feature")]


def _create(client, body):
    r = client.post("/messages", json={"body": body})
    assert r.status_code == 201, r.text
    return r.json()


@pytest.mark.serial  # 200 creates at once; kept away from tests that read the newest messages
@pytest.mark.critical
def test_concurrent_creates_unique(api, unique):
    bodies = [unique(f"{i:03d}-") for i in range(200)]
    with ThreadPoolExecutor(max_workers=32) as pool:
        responses = list(pool.map(lambda b: api.post("/messages", json={"body": b}), bodies))
    assert [r.status_code for r in responses] == [201] * 200
    ids = [r.json()["id"] for r in responses]
    assert len(set(ids)) == 200, f"{200 - len(set(ids))} duplicate IDs"
    for body, r in zip(bodies, responses):
        assert r.json()["body"] == body
    with ThreadPoolExecutor(max_workers=32) as pool:
        reads = list(pool.map(lambda i: api.get(f"/messages/{i}"), ids))
    assert [g.json()["body"] for g in reads] == bodies


@pytest.mark.serial  # 500 quick creates; kept away from tests that read the newest messages
@pytest.mark.critical
def test_cross_replica_create_then_get(api, unique):
    # Through the load balancer, which alternates replicas: a GET straight after the create
    # must see it, 500 times in a row.
    for i in range(500):
        body = unique(f"{i}-")
        msg = _create(api, body)
        r = api.get(f"/messages/{msg['id']}")
        assert r.status_code == 200, f"iteration {i}: {r.status_code} {r.text[:200]}"
        assert r.json() == msg, f"iteration {i}"


@pytest.mark.parametrize("writer,reader", [("app-1", "app-2"), ("app-2", "app-1")],
                         ids=["1_to_2", "2_to_1"])
def test_cross_replica_read(replica, unique, writer, reader):
    msg = _create(replica(writer), unique())
    r = replica(reader).get(f"/messages/{msg['id']}")
    assert r.status_code == 200
    assert r.json() == msg


def test_cross_replica_patch_visible(replica, unique):
    msg = _create(replica("app-1"), unique())
    new_body = unique("new-")
    assert replica("app-2").patch(f"/messages/{msg['id']}", json={"body": new_body}).status_code == 200
    assert replica("app-1").get(f"/messages/{msg['id']}").json()["body"] == new_body


def test_cross_replica_delete_visible(replica, unique):
    msg = _create(replica("app-2"), unique())
    assert replica("app-1").delete(f"/messages/{msg['id']}").status_code == 204
    r = replica("app-2").get(f"/messages/{msg['id']}")
    assert r.status_code == 404
    assert r.json()["error"]["code"] == "not_found"


def test_ids_unique_across_replicas(replica, unique):
    ids = []
    for i in range(20):
        ids.append(_create(replica("app-1" if i % 2 else "app-2"), unique(f"{i}-"))["id"])
    assert len(set(ids)) == 20


@pytest.mark.serial
@pytest.mark.critical
def test_restart_all_keeps_messages(api, deployment, unique):
    created = [_create(api, unique(f"{i:03d}-")) for i in range(100)]
    edited = created[0]
    edited = api.patch(f"/messages/{edited['id']}", json={"body": unique("edited-")}).json()
    created[0] = edited
    gone = created.pop()
    assert api.delete(f"/messages/{gone['id']}").status_code == 204

    deployment.restart_all()

    for msg in created:
        r = api.get(f"/messages/{msg['id']}")
        assert r.status_code == 200, msg
        assert r.json() == msg
    assert api.get(f"/messages/{gone['id']}").status_code == 404
