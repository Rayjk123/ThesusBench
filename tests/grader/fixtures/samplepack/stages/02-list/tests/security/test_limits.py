import pytest

pytestmark = pytest.mark.stage(2)


def test_limit_too_big(api):
    api.get("/messages", params={"limit": 1000}, expect_status=400)
