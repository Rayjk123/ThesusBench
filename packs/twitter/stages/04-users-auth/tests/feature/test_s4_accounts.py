"""Stage 4 feature: sign up, log in, /users/me, log out, username and password rules, legacy,
token lifetime and durability.

Every test has its own signed-in user (`api`, from pack.yaml auth_from); `api.as_new_user()`
gives another, `api.anonymous()` none. Passwords and names here are unique per test."""
import secrets
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

import pytest

from theseus.grader.lib import iso

pytestmark = [pytest.mark.stage(4), pytest.mark.suite("feature")]

THIRTY_DAYS_MS = 30 * 86_400_000


def _name(prefix="f"):
    return f"{prefix}_{secrets.token_hex(6)}"


def _pw():
    return "pw " + secrets.token_urlsafe(12)


def _bearer(token):
    return {"Authorization": f"Bearer {token}"}


def _sign_up(anon, username, password):
    r = anon.post("/users", json={"username": username, "password": password})
    assert r.status_code == 201, r.text
    return r.json()


def _log_in(anon, username, password):
    r = anon.post("/sessions", json={"username": username, "password": password})
    assert r.status_code == 201, r.text
    return r.json()


def _assert_error(r, status, code, field=None):
    assert r.status_code == status, f"expected {status}, got {r.status_code}: {r.text[:300]}"
    err = r.json()["error"]
    assert err["code"] == code, r.text[:300]
    if field is not None:
        assert err.get("details") and err["details"][0]["field"] == field, r.text[:300]


@pytest.mark.critical
def test_sign_up_returns_user(api):
    anon = api.anonymous()
    name = _name()
    r = anon.post("/users", json={"username": name, "password": _pw()})
    assert r.status_code == 201, r.text
    user = r.json()
    assert user["username"] == name and type(user["id"]) is int and user["id"] >= 1
    iso.parse(user["created_at"])


@pytest.mark.critical
def test_log_in_returns_session(api):
    anon = api.anonymous()
    name, pw = _name(), _pw()
    user = _sign_up(anon, name, pw)
    s = _log_in(anon, name, pw)
    assert s["user"] == user
    assert isinstance(s["token"], str) and s["token"]
    iso.parse(s["expires_at"])


def test_session_lasts_30_days(api, clock):
    anon = api.anonymous()
    name, pw = _name(), _pw()
    _sign_up(anon, name, pw)
    before = iso.parse(clock.now())
    s = _log_in(anon, name, pw)
    after = iso.parse(clock.now())
    exp = iso.parse(s["expires_at"])
    assert before + timedelta(days=30) - timedelta(seconds=1) <= exp <= after + timedelta(days=30) + timedelta(seconds=1), \
        (before, exp, after)


@pytest.mark.critical
def test_users_me(api):
    r = api.get("/users/me")
    assert r.status_code == 200, r.text
    assert r.json()["username"] == api.username and r.json()["id"] == api.user["id"]


def test_users_me_needs_token(api):
    _assert_error(api.anonymous().get("/users/me"), 401, "unauthenticated")


def test_get_user_by_name(api):
    r = api.anonymous().get(f"/users/{api.username}")
    assert r.status_code == 200, r.text
    assert {key: r.json()[key] for key in api.user} == api.user


@pytest.mark.parametrize("name", ["nobody_here_x1", "No_Such", "a", "x" * 21, "a.b", "%24ne"],
                         ids=["unknown", "uppercase", "too_short", "too_long", "dot", "operator"])
def test_get_unknown_user_404(api, name):
    _assert_error(api.anonymous().get(f"/users/{name}"), 404, "not_found")


@pytest.mark.critical
def test_log_out(api):
    anon = api.anonymous()
    name, pw = _name(), _pw()
    _sign_up(anon, name, pw)
    token = _log_in(anon, name, pw)["token"]
    assert anon.get("/users/me", headers=_bearer(token)).status_code == 200
    r = anon.delete("/sessions/current", headers=_bearer(token))
    assert r.status_code == 204, r.text
    _assert_error(anon.get("/users/me", headers=_bearer(token)), 401, "unauthenticated")


def test_log_out_is_immediate_on_every_replica(api, replica):
    anon = api.anonymous()
    name, pw = _name(), _pw()
    _sign_up(anon, name, pw)
    token = _log_in(anon, name, pw)["token"]
    reps = [replica("app-1", identity=None), replica("app-2", identity=None)]
    for rep in reps:   # warm any per-replica cache of the token
        assert rep.get("/users/me", headers=_bearer(token)).status_code == 200
    assert anon.delete("/sessions/current", headers=_bearer(token)).status_code == 204
    statuses = []
    for i in range(10):
        rep = reps[i % 2]
        if i % 3 == 2:
            r = rep.post("/messages", json={"body": "after logout"}, headers=_bearer(token))
        else:
            r = rep.get("/users/me", headers=_bearer(token))
        statuses.append(r.status_code)
    assert statuses == [401] * 10, statuses


def test_log_out_keeps_other_sessions(api):
    anon = api.anonymous()
    name, pw = _name(), _pw()
    _sign_up(anon, name, pw)
    a, b = _log_in(anon, name, pw)["token"], _log_in(anon, name, pw)["token"]
    assert a != b
    assert anon.delete("/sessions/current", headers=_bearer(a)).status_code == 204
    r = anon.get("/users/me", headers=_bearer(b))
    assert r.status_code == 200 and r.json()["username"] == name


def test_log_out_needs_token(api):
    _assert_error(api.anonymous().delete("/sessions/current"), 401, "unauthenticated")


def test_wrong_password_401(api):
    _assert_error(api.anonymous().post("/sessions", json={"username": api.username, "password": "wrong" + _pw()}),
                  401, "invalid_credentials")


def test_unknown_user_401(api):
    _assert_error(api.anonymous().post("/sessions", json={"username": _name("nx"), "password": _pw()}),
                  401, "invalid_credentials")


@pytest.mark.parametrize("username", ["ab", "a" * 21, "Alice_" + "x", "al ice", "al-ice", "ålice", "",
                                      "alice\n", 42, None, ["alice"]],
                         ids=["too_short", "too_long", "uppercase", "space", "dash", "non_ascii", "empty",
                              "newline", "number", "null", "list"])
def test_username_rules(api, username):
    r = api.anonymous().post("/users", json={"username": username, "password": _pw()})
    _assert_error(r, 400, "validation_failed", field="username")


def test_username_missing(api):
    _assert_error(api.anonymous().post("/users", json={"password": _pw()}), 400, "validation_failed",
                  field="username")


def test_username_edges_accepted(api):
    anon = api.anonymous()
    for name in ("a" * 6 + secrets.token_hex(7), "x_" + secrets.token_hex(3) + "_9"):   # 20 chars; digits, _
        r = anon.post("/users", json={"username": name, "password": _pw()})
        assert r.status_code == 201, (name, r.text)
    three = "".join(secrets.choice("abcdefghijklmnopqrstuvwxyz0123456789_") for _ in range(3))
    r = anon.post("/users", json={"username": three, "password": _pw()})
    assert r.status_code == 201 or (r.status_code == 409 and r.json()["error"]["code"] == "username_taken"), r.text


@pytest.mark.parametrize("password,status", [
    ("1234567", 400), ("x" * 129, 400), ("12345678", 201), ("x" * 128, 201), ("🔑" * 128, 201), ("🔑" * 7, 400),
], ids=["7_chars", "129_chars", "8_chars", "128_chars", "128_emoji", "7_emoji"])
def test_password_length(api, password, status):
    r = api.anonymous().post("/users", json={"username": _name(), "password": password})
    if status == 400:
        _assert_error(r, 400, "validation_failed", field="password")
    else:
        assert r.status_code == 201, r.text


@pytest.mark.parametrize("password", [None, 12345678, ["password1"]], ids=["null", "number", "list"])
def test_password_type(api, password):
    _assert_error(api.anonymous().post("/users", json={"username": _name(), "password": password}),
                  400, "validation_failed", field="password")


def test_password_round_trip_unicode(api):
    anon = api.anonymous()
    name, pw = _name(), "pässwörd 🔑 " + secrets.token_hex(4)
    _sign_up(anon, name, pw)
    _log_in(anon, name, pw)
    _assert_error(anon.post("/sessions", json={"username": name, "password": pw.upper()}), 401, "invalid_credentials")


def test_username_taken(api):
    anon = api.anonymous()
    name = _name()
    _sign_up(anon, name, _pw())
    _assert_error(anon.post("/users", json={"username": name, "password": _pw()}), 409, "username_taken")


def test_twenty_concurrent_sign_ups(api):
    anon = api.anonymous()
    name = _name()

    def one(_):
        return anon.post("/users", json={"username": name, "password": _pw()}).status_code

    with ThreadPoolExecutor(20) as ex:
        statuses = list(ex.map(one, range(20)))
    assert sorted(statuses) == [201] + [409] * 19, statuses


def test_legacy_is_reserved(api):
    _assert_error(api.anonymous().post("/users", json={"username": "legacy", "password": _pw()}),
                  409, "username_taken")


def test_legacy_cannot_log_in(api):
    for pw in ("legacy", "password", "12345678"):    # three tries: below the throttle
        _assert_error(api.anonymous().post("/sessions", json={"username": "legacy", "password": pw}),
                      401, "invalid_credentials")


def test_legacy_user_is_public(api):
    r = api.anonymous().get("/users/legacy")
    assert r.status_code == 200 and r.json()["username"] == "legacy"


@pytest.mark.serial
def test_token_survives_restart(api, deployment, replica):
    token = api.token
    deployment.restart_all()
    for name in ("app-1", "app-2"):
        r = replica(name, identity=None).get("/users/me", headers=_bearer(token))
        assert r.status_code == 200 and r.json()["username"] == api.username, r.text


@pytest.mark.serial
def test_token_expires_after_30_days(api, clock):
    clock.freeze()
    anon = api.anonymous()
    name, pw = _name(), _pw()
    _sign_up(anon, name, pw)
    token = _log_in(anon, name, pw)["token"]
    clock.advance(THIRTY_DAYS_MS - 60_000)
    assert anon.get("/users/me", headers=_bearer(token)).status_code == 200
    clock.advance(60_000 + 1_000)          # 30 days plus 1 second after the login
    _assert_error(anon.get("/users/me", headers=_bearer(token)), 401, "unauthenticated")
    _assert_error(anon.post("/messages", json={"body": "expired"}, headers=_bearer(token)), 401, "unauthenticated")
