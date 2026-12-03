import pytest

pytestmark = [pytest.mark.stage(7), pytest.mark.suite("retirement")]


def test_global_list_gone(api):
    response = api.anonymous().get("/messages")
    assert response.status_code == 410
    error = response.json()["error"]
    assert error["code"] == "gone"
    assert "/explore" in error["message"]
