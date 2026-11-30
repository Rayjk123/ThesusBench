import pytest

pytestmark = pytest.mark.stage(4)


def test_offset_rejected(api):
    api.get("/messages", params={"offset": 2}, expect_status=400)
