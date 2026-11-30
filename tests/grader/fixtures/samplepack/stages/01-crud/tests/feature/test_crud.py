import pytest

from theseus.grader.lib import codepoints, iso

pytestmark = pytest.mark.stage(1)


def create(api, body):
    r = api.post("/messages", json={"body": body})
    assert r.status_code == 201, r.text
    return r.json()


@pytest.mark.critical
def test_create_message(api, unique):
    body = unique()
    m = create(api, body)
    assert m["body"] == body
    assert isinstance(m["id"], int)
    iso.parse(m["created_at"])


def test_get_message(api, unique):
    m = create(api, unique())
    r = api.get(f"/messages/{m['id']}")
    assert r.status_code == 200
    assert r.json() == m


def test_get_missing(api):
    api.get("/messages/987654321", expect_status=404)


@pytest.mark.parametrize("body", ["", "x" * 281], ids=["empty", "too_long"])
def test_create_rejects(api, body):
    api.post("/messages", json={"body": body}, expect_status=400)


def test_location_header(api, unique):
    r = api.post("/messages", json={"body": unique()})
    assert r.headers.get("location") == f"/messages/{r.json()['id']}"


def test_body_280_emoji(api):
    body = "\U0001F600" * 280
    assert codepoints(body) == 280
    assert create(api, body)["body"] == body


def test_whitespace_preserved(api, unique):
    body = f"  {unique()}  \n"
    assert create(api, body)["body"] == body
