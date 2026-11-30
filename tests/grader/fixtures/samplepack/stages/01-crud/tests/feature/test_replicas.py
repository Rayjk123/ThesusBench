import pytest

pytestmark = pytest.mark.stage(1)


def test_cross_replica_read(replica, unique, eventually):
    m = replica("app-1").post("/messages", json={"body": unique()}).json()

    def check():
        r = replica("app-2").get(f"/messages/{m['id']}")
        assert r.status_code == 200
        return r.json()

    assert eventually(check, within=2.0) == m
