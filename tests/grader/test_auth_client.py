"""Signed-in grading (pack.yaml auth_from): the per-test identity behind api/raw_api/replica."""
import threading
from concurrent.futures import ThreadPoolExecutor

import httpx
import pytest

from theseus.grader.client import RawClient, ValidatingClient
from theseus.grader.ledger import _match_subset
from theseus.grader.plaintext import _contains, search_logs
from theseus.packloader.auth import BearerAuth, Identity


class FakeAuthApp:
    def __init__(self):
        self.lock = threading.Lock()
        self.signups = []
        self.seen = []          # Authorization header of every non-auth request

    def __call__(self, req: httpx.Request) -> httpx.Response:
        import json
        with self.lock:
            if req.url.path == "/users":
                d = json.loads(req.content)
                self.signups.append(d["username"])
                return httpx.Response(201, json={"id": len(self.signups), "username": d["username"]})
            if req.url.path == "/sessions":
                d = json.loads(req.content)
                return httpx.Response(201, json={"token": "t-" + d["username"], "user": {}})
            self.seen.append(req.headers.get("authorization"))
            return httpx.Response(200, json={})


@pytest.fixture
def app():
    return FakeAuthApp()


def _client(app, identity):
    http = httpx.Client(transport=httpx.MockTransport(app))
    return ValidatingClient("http://lb", None, http, identity=identity, auth_lb="http://lb", auth_enabled=True)


def test_lazy_identity_and_default_header(app):
    ident = Identity("http://lb", transport=httpx.MockTransport(app))
    assert app.signups == []                      # nothing until the first request
    c = _client(app, ident)
    c.get("/x")
    c.get("/x", headers={"Authorization": "Bearer forged"})
    c.get("/x", auth=None)
    assert app.seen == [f"Bearer t-{ident.username}", "Bearer forged", None]
    assert app.signups == [ident.username] and c.username == ident.username
    assert "pw-" not in repr(ident) and "t-" not in repr(ident)


def test_one_signup_under_concurrency(app):
    ident = Identity("http://lb", transport=httpx.MockTransport(app))
    with ThreadPoolExecutor(16) as ex:   # api fans out from threads; each thread asks for the token
        tokens = set(ex.map(lambda _: ident.token, range(64)))
    assert len(app.signups) == 1 and tokens == {f"t-{ident.username}"}


def test_anonymous_and_new_users(app, monkeypatch):
    ident = Identity("http://lb", transport=httpx.MockTransport(app))
    c = _client(app, ident)
    c.anonymous().get("/x")
    assert app.seen == [None] and app.signups == []
    # as_new_user signs up a different user against auth_lb (patched transport for the test)
    orig = Identity.__init__
    monkeypatch.setattr(Identity, "__init__", lambda self, base, prefix="g": orig(
        self, base, prefix, transport=httpx.MockTransport(app)))
    other = c.as_new_user()
    other.get("/x")
    c.get("/x")
    assert len(set(app.signups)) == 2 and app.seen[1] != app.seen[2]


def test_no_accounts_before_auth_from(app):
    c = ValidatingClient("http://lb", None, httpx.Client(transport=httpx.MockTransport(app)))
    c.get("/x")
    assert app.seen == [None]
    with pytest.raises(RuntimeError, match="auth_from"):
        c.as_new_user()


def test_raw_client(app):
    ident = Identity("http://lb", transport=httpx.MockTransport(app))
    raw = RawClient("http://lb", ident)
    raw._transport = httpx.MockTransport(app)
    raw.get("/x")
    raw.get("/x", auth=None)
    assert app.seen == [f"Bearer t-{ident.username}", None]
    raw.close()


def test_bearer_auth_keeps_explicit_header(app):
    ident = Identity("http://lb", transport=httpx.MockTransport(app))
    req = httpx.Request("GET", "http://lb/x", headers={"Authorization": "Bearer null"})
    out = next(BearerAuth(ident).auth_flow(req))
    assert out.headers["authorization"] == "Bearer null" and app.signups == []


def test_nested_subset():
    _match_subset("x", {"author": {"id": 3, "username": "legacy"}, "id": 1}, {"author": {"username": "legacy"}})
    with pytest.raises(AssertionError, match="author.username"):
        _match_subset("x", {"author": {"id": 3, "username": "bob"}}, {"author": {"username": "legacy"}})
    with pytest.raises(AssertionError):
        _match_subset("x", {"author": None}, {"author": {"username": "legacy"}})


def test_list_subset_element_wise():
    page = {"items": [{"id": 5, "body": "b"}, {"id": 4, "body": "a"}], "next_cursor": None}
    _match_subset("x", page, {"items": [{"id": 5}, {"id": 4}], "next_cursor": None})
    with pytest.raises(AssertionError, match=r"items\[1\].id"):
        _match_subset("x", page, {"items": [{"id": 5}, {"id": 3}]})
    with pytest.raises(AssertionError, match="2 elements, expected 1"):
        _match_subset("x", page, {"items": [{"id": 5}]})
    with pytest.raises(AssertionError):
        _match_subset("x", {"items": None}, {"items": [{"id": 5}]})


def test_plaintext_matching():
    pw = "pw-secret-12345"
    assert _contains({"a": [{"b": pw}]}, pw, pw.encode().hex())
    assert _contains(pw.encode().hex().encode(), pw, pw.encode().hex())
    assert not _contains({"a": "scrypt$abc"}, pw, pw.encode().hex())

    class A:
        def logs(self, stack, service, tail):
            return f"login {pw}" if service == "app-2" else "ok"

    assert search_logs(A(), "s", ["app-1", "app-2"], pw) == ["logs:app-2"]
