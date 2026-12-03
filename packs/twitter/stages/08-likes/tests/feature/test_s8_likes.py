from concurrent.futures import ThreadPoolExecutor

import pytest

pytestmark = [pytest.mark.stage(8), pytest.mark.suite("feature")]


def create(api, unique):
    response = api.post("/messages", json={"body": unique()})
    assert response.status_code == 201
    return f"/messages/{response.json()['id']}"


def test_like_counts(api, replica, unique):
    path = create(api, unique) + "/likes"
    second = api.as_new_user()
    assert api.anonymous().get(path).json() == {"like_count": 0}
    assert api.put(path).status_code == 204
    assert api.put(path).status_code == 204
    assert second.put(path).status_code == 204
    assert replica("app-2", identity=None).get(path).json() == {"like_count": 2}
    assert api.delete(path).status_code == 204
    assert api.delete(path).status_code == 204
    assert replica("app-1", identity=None).get(path).json() == {"like_count": 1}


def test_duplicate_likes_race(api, unique):
    path = create(api, unique) + "/likes"
    with ThreadPoolExecutor(max_workers=12) as pool:
        assert list(pool.map(lambda _: api.put(path).status_code, range(30))) == [204] * 30
    assert api.get(path).json() == {"like_count": 1}


def test_deleted_message_has_no_likes(api, unique):
    message = create(api, unique)
    assert api.put(message + "/likes").status_code == 204
    assert api.delete(message).status_code == 204
    for method in ("GET", "PUT", "DELETE"):
        assert api.request(method, message + "/likes").status_code == 404
