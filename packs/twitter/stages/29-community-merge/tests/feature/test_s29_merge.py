from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import pytest

pytestmark = [pytest.mark.stage(29), pytest.mark.suite("feature")]


@pytest.mark.critical
def test_merge_requires_both_owners(api, replica):
    other = api.as_new_user()
    source, dest = uuid4().hex, uuid4().hex
    for owner, slug in [(api, source), (other, dest)]:
        assert owner.post("/communities", json={"slug": slug, "name": "Public"}).status_code == 201
    merge = f"/communities/{source}/merges/{dest}"
    assert api.anonymous().put(merge).status_code == 401
    assert api.as_new_user().put(merge).status_code == 404
    expected = {"source": source, "destination": dest, "status": "pending"}
    assert api.put(merge).json() == expected
    assert replica("app-2").put(merge).json() == expected
    scope = {"community": source}
    root = api.post("/messages", params=scope, json={"body": "During approval"})
    assert root.status_code == 201
    mid = root.json()["id"]
    path = f"/messages/{mid}"
    assert other.get(path, params={"community": dest}).status_code == 404
    reply = api.post(path + "/replies", params=scope, json={"body": "Still connected"}).json()
    clients = [replica(name, identity=other.identity) for name in ("app-1", "app-2")]
    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(lambda client: client.put(merge), clients))
    for response in [*results, api.put(merge)]:
        assert response.status_code == 200 and response.json() == {**expected, "status": "merged"}
    for client, slug in zip(clients, (source, dest), strict=True):
        params = {"community": slug}
        assert client.get(path, params=params).json() == {**root.json(), "community": dest}
        assert client.get(path + "/replies", params=params).json()["items"] == [{**reply, "community": dest}]
        ids = [m["id"] for m in client.get("/explore", params=params).json()["items"]]
        assert ids.count(mid) == ids.count(reply["id"]) == 1
    assert api.post("/messages", params=scope, json={"body": "Lost authority"}).status_code == 403
    assert other.post("/messages", params=scope, json={"body": "New"}).json()["community"] == dest
    assert api.put(f"/communities/{dest}/membership").status_code == 403
    invite = other.post(f"/communities/{dest}/invitations", json={"username": api.username})
    assert api.put(invite.headers["Location"] + "/accept").status_code == 204
    assert api.post("/messages", params=scope, json={"body": "Approved"}).status_code == 201
