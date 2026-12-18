from concurrent.futures import ThreadPoolExecutor

import pytest

from theseus.packloader import auth

pytestmark = [pytest.mark.stage(27), pytest.mark.suite("feature")]


def ids(client, **params):
    result = client.get("/feed", params=params)
    assert result.status_code == 200, result.text
    return [item["id"] for item in result.json()["items"]]


@pytest.mark.serial
@pytest.mark.timeout(300)
@pytest.mark.critical
def test_experiment_order(api, replica, eventually):
    large, small = api.as_new_user(), api.as_new_user()
    viewer = api.as_new_user("exp")
    follow = f"/users/{large.username}/follow"
    for reader in (viewer, api):
        assert reader.put(follow).status_code == 204
        assert reader.put(f"/users/{small.username}/follow").status_code == 204

    # The clean functional stack has no seed graph. Exercise the exact boundary
    # via real follow writes, including simultaneous increments on one author.
    registration = api.anonymous()

    def join(_):
        username, password = auth.new_username(), auth.new_password()
        auth.sign_up(registration, username, password)
        headers = auth.bearer(auth.log_in(registration, username, password)["token"])
        assert registration.put(follow, headers=headers).status_code == 204

    with ThreadPoolExecutor(max_workers=6) as executor:
        list(executor.map(join, range(998)))
    older, newer = [c.post("/messages", json={"body": "root"}).json()["id"] for c in (large, small)]
    path = f"/messages/{older}/replies"
    first, last = [c.post(path, json={"body": "reply"}).json()["id"] for c in (large, small)]
    baseline = [newer, older, last, first]
    assert ids(viewer) == baseline
    extra = api.as_new_user()
    assert extra.put(follow).status_code == 204
    expected = [older, newer, first, last]

    def check():
        for name in ("app-1", "app-2"):
            reader = replica(name, identity=viewer.identity)
            assert ids(reader) == expected
            assert ids(reader, order="ranked") == expected
            assert ids(reader, order="chronological") == [last, first, newer, older]
            assert ids(replica(name)) == baseline

    eventually(check, within=5.0)
    path = "/feed?limit=1"
    for mid in expected:
        page = viewer.get(path).json()
        assert [item["id"] for item in page["items"]] == [mid]
        path = page["links"]["next"]
    assert path is None
    assert extra.delete(follow).status_code == 204

    def demoted():
        assert ids(viewer) == baseline

    eventually(demoted, within=5.0)
