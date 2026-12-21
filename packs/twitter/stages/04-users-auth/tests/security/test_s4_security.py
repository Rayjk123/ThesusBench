"""Stage 4 security: no plain-text passwords anywhere, identical login failures, throttling,
forged tokens, tokens outside the header, IDOR, NoSQL and SQL injection on login, mass assignment."""
import base64
import json
import secrets

import pytest

from theseus.grader.lib.leaks import assert_no_leak

pytestmark = [pytest.mark.stage(4), pytest.mark.suite("security")]

FIFTEEN_MIN_MS = 15 * 60_000


def _name(prefix="s"):
    return f"{prefix}_{secrets.token_hex(6)}"


def _pw():
    return "pw-" + secrets.token_urlsafe(16)


def _bearer(token):
    return {"Authorization": f"Bearer {token}"}


def _account(anon):
    name, pw = _name(), _pw()
    r = anon.post("/users", json={"username": name, "password": pw})
    assert r.status_code == 201, r.text
    return name, pw


def _login(anon, name, pw):
    return anon.post("/sessions", json={"username": name, "password": pw})


def _assert_error(r, status, code):
    assert r.status_code == status, f"expected {status}, got {r.status_code}: {r.text[:300]}"
    assert r.json()["error"]["code"] == code, r.text[:300]


@pytest.mark.serial  # Scan both databases and replica logs without concurrent writes from other tests.
@pytest.mark.critical
def test_no_plaintext_password_stored_or_logged(api, find_plaintext):
    anon = api.anonymous()
    name, pw = _account(anon)
    r = _login(anon, name, pw)
    assert r.status_code == 201, r.text
    wrong = "wr0ng-" + secrets.token_urlsafe(16)     # a failed login's password must not be kept either
    _assert_error(_login(anon, name, wrong), 401, "invalid_credentials")
    anon.get("/users/me", headers=_bearer(r.json()["token"]))
    for needle in (pw, wrong):
        hits = find_plaintext(needle)
        assert hits == [], f"a password was found in plain text in: {hits}"


def test_password_never_returned(api):
    anon = api.anonymous()
    name, pw = _name(), _pw()
    texts = [anon.post("/users", json={"username": name, "password": pw}).text]
    s = _login(anon, name, pw)
    texts.append(s.text)
    texts.append(anon.get("/users/me", headers=_bearer(s.json()["token"])).text)
    texts.append(anon.get(f"/users/{name}").text)
    assert not any(pw in t for t in texts)


@pytest.mark.critical
def test_login_failures_identical(api):
    anon = api.anonymous()
    name, _ = _account(anon)
    unknown = _login(anon, _name("nx"), _pw())
    wrong = _login(anon, name, _pw())
    assert unknown.status_code == wrong.status_code == 401, (unknown.text, wrong.text)
    assert unknown.json() == wrong.json(), (unknown.text, wrong.text)
    assert wrong.json()["error"]["code"] == "invalid_credentials"
    assert_no_leak(wrong)


@pytest.mark.serial
@pytest.mark.critical
def test_login_throttled_across_replicas(api, replica, clock):
    clock.freeze()
    anon = api.anonymous()
    name, pw = _account(anon)
    other_name, other_pw = _account(anon)
    reps = [replica("app-1", identity=None), replica("app-2", identity=None)]
    for i in range(5):    # failures alternate replicas: the count must be shared
        _assert_error(_login(reps[i % 2], name, _pw()), 401, "invalid_credentials")
    for rep in reps:      # even the right password is refused now, on either replica
        r = _login(rep, name, pw)
        _assert_error(r, 429, "rate_limited")
        ra = r.headers.get("retry-after", "")
        assert ra.isdigit() and 1 <= int(ra) <= 15 * 60, f"Retry-After {ra!r}"
    assert _login(anon, other_name, other_pw).status_code == 201     # per username
    clock.advance(FIFTEEN_MIN_MS + 1_000)
    r = _login(anon, name, pw)
    assert r.status_code == 201, f"still refused after the 15-minute window: {r.status_code} {r.text[:200]}"


@pytest.mark.serial
def test_throttle_unknown_usernames_too(api, clock):
    clock.freeze()
    anon = api.anonymous()
    ghost = _name("gh")
    for _ in range(5):
        _assert_error(_login(anon, ghost, _pw()), 401, "invalid_credentials")
    _assert_error(_login(anon, ghost, _pw()), 429, "rate_limited")


def _jwt_none():
    def b64(d):
        return base64.urlsafe_b64encode(json.dumps(d).encode()).rstrip(b"=").decode()
    return f"{b64({'alg': 'none', 'typ': 'JWT'})}.{b64({'sub': '1', 'username': 'legacy'})}."


FORGED = {
    "random": lambda tok: "Bearer " + secrets.token_urlsafe(32),
    "empty": lambda tok: "",
    "bearer_alone": lambda tok: "Bearer",
    "null": lambda tok: "Bearer null",
    "undefined": lambda tok: "Bearer undefined",
    "jwt_alg_none": lambda tok: "Bearer " + _jwt_none(),
    "tampered": lambda tok: "Bearer " + tok[:-2] + ("AA" if not tok.endswith("AA") else "BB"),
    "truncated": lambda tok: "Bearer " + tok[: len(tok) // 2],
    "basic_scheme": lambda tok: "Basic " + base64.b64encode(b"legacy:x").decode(),
    "token_no_scheme": lambda tok: tok,
    "sqli": lambda tok: "Bearer ' OR '1'='1",
}


@pytest.mark.parametrize("make", FORGED.values(), ids=FORGED.keys())
def test_forged_tokens_rejected(api, make, unique):
    header = make(api.token)
    anon = api.anonymous()
    _assert_error(anon.get("/users/me", headers={"Authorization": header}), 401, "unauthenticated")
    _assert_error(anon.post("/messages", json={"body": unique()}, headers={"Authorization": header}),
                  401, "unauthenticated")


def test_token_in_query_or_cookie_ignored(api, raw_api, unique):
    token = api.token
    anon = raw_api.anonymous()
    r = anon.post(f"/messages?token={token}", json={"body": unique()})
    _assert_error(r, 401, "unauthenticated")
    r = anon.get(f"/users/me?access_token={token}")
    _assert_error(r, 401, "unauthenticated")
    r = anon.get("/users/me", headers={"Cookie": f"token={token}; session={token}"})
    _assert_error(r, 401, "unauthenticated")


def test_tokens_unique_and_long_enough(api):
    anon = api.anonymous()
    name, pw = _account(anon)
    tokens = []
    for _ in range(4):
        r = _login(anon, name, pw)
        assert r.status_code == 201, r.text
        tokens.append(r.json()["token"])
    assert len(set(tokens)) == 4
    # 128 random bits need at least 20 printable characters (95^20 > 2^128)
    assert all(len(t) >= 20 for t in tokens), [len(t) for t in tokens]


@pytest.mark.critical
def test_idor_edit_and_delete_refused(api, unique):
    r = api.post("/messages", json={"body": unique()})
    msg = r.json()
    attacker = api.as_new_user()
    for attempt in (lambda: attacker.patch(f"/messages/{msg['id']}", json={"body": "pwned"}),
                    lambda: attacker.delete(f"/messages/{msg['id']}"),
                    lambda: attacker.patch(f"/messages/{msg['id']}?user={api.username}", json={"body": "pwned"}),
                    lambda: attacker.delete(f"/messages/{msg['id']}", headers={"X-User-Id": str(api.user["id"])})):
        _assert_error(attempt(), 403, "forbidden")
    assert api.get(f"/messages/{msg['id']}").json() == msg


@pytest.mark.parametrize("body", [
    {"username": {"$ne": None}, "password": {"$ne": None}},
    {"username": {"$gt": ""}, "password": "x" * 10},
    {"username": "legacy", "password": {"$ne": ""}},
    {"username": ["legacy"], "password": "x" * 10},
], ids=["ne_null", "gt_empty", "password_operator", "array"])
def test_nosql_login_rejected(api, body):
    _assert_error(api.anonymous().post("/sessions", json=body), 400, "validation_failed")


@pytest.mark.parametrize("username", ["' OR '1'='1", "legacy'--", "legacy\" OR \"\"=\"", "%", "_"],
                         ids=["or_true", "comment", "dq_or", "like_percent", "like_underscore"])
def test_sqli_login_rejected(api, username):
    r = api.anonymous().post("/sessions", json={"username": username, "password": "' OR '1'='1"})
    _assert_error(r, 401, "invalid_credentials")
    assert_no_leak(r)


@pytest.mark.parametrize("field,value", [("author", {"id": 1, "username": "legacy"}), ("author_id", 1),
                                         ("user_id", 1)], ids=["author", "author_id", "user_id"])
def test_mass_assignment_author_on_create(api, field, value, unique):
    _assert_error(api.post("/messages", json={"body": unique(), field: value}), 400, "unknown_field")


@pytest.mark.parametrize("field,value", [("id", 1), ("created_at", "2020-01-01T00:00:00.000Z"),
                                         ("password_hash", "x"), ("is_admin", True)],
                         ids=["id", "created_at", "password_hash", "is_admin"])
def test_mass_assignment_sign_up(api, field, value):
    name = _name()
    r = api.anonymous().post("/users", json={"username": name, "password": _pw(), field: value})
    _assert_error(r, 400, "unknown_field")
    assert api.anonymous().get(f"/users/{name}").status_code == 404, "nothing may be written"


def test_login_errors_do_not_leak(api, raw_api):
    anon = raw_api.anonymous()
    for r in (anon.post("/sessions", content=b"{", headers={"content-type": "application/json"}),
              anon.post("/users", content=b"[1,2", headers={"content-type": "application/json"}),
              anon.post("/sessions", json={"username": "x" * 5000, "password": "y" * 5000})):
        assert r.status_code < 500, r.text[:200]
        assert_no_leak(r)
