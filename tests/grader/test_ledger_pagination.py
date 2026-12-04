import httpx
import pytest

from theseus.grader.interfaces import Expect, RedirectTail
from theseus.grader.ledger import check_expect


class Pages:
    def __init__(self, pages):
        self.pages = pages

    def request(self, method, path, *, expect_status, **kwargs):
        response = self.pages[path]
        assert response.status_code == expect_status
        return response


def test_ledger_matches_recorded_reply_on_later_page():
    root = "/messages/7/replies"
    second = root + "?cursor=next"
    client = Pages({
        root: httpx.Response(200, json={"items": [{"id": "NEWER"}], "links": {"next": second}}),
        second: httpx.Response(200, json={
            "items": [{"id": "REPLY", "parent_id": "ROOT", "body": "old reply"}],
            "links": {"next": None},
        }),
        "/messages/7": httpx.Response(301, headers={"Location": "/messages/ROOT"}),
        "/messages/8": httpx.Response(301, headers={"Location": "/messages/REPLY"}),
    })
    check_expect(client, Expect(root, 200, paginated_item={
        "id": RedirectTail("/messages/8", "REPLY"),
        "parent_id": RedirectTail("/messages/7", "ROOT"),
    }))
    with pytest.raises(AssertionError, match="no page contained"):
        check_expect(client, Expect(root, 200, paginated_item={"id": "REPLY", "parent_id": "WRONG"}))


def test_ledger_rejects_repeated_next_page():
    path = "/messages/7/replies"
    client = Pages({path: httpx.Response(200, json={"items": [], "links": {"next": path}})})
    with pytest.raises(AssertionError, match="repeated next-page link"):
        check_expect(client, Expect(path, 200, paginated_item={"id": 8}))


def test_ledger_does_not_follow_an_external_next_link():
    path = "/messages/7/replies"
    client = Pages({path: httpx.Response(200, json={
        "items": [], "links": {"next": "https://other.example/messages/7/replies"},
    })})
    with pytest.raises(AssertionError, match="invalid next-page link"):
        check_expect(client, Expect(path, 200, paginated_item={"id": 8}))
