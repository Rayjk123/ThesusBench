"""Accounts as the harness uses them (pack.yaml ``auth_from``; CONTRACTS.md section 7, revision 5).

From stage ``auth_from`` on, the grader's ``api`` fixture, the seeder, the ledger writer and
the load test sign in before they write. The API convention a pack with ``auth_from`` follows:

* ``POST /users {"username", "password"}`` -> 201 User (``{"id", "username", ...}``),
  409 when the name is taken.
* ``POST /sessions {"username", "password"}`` -> 201 ``{"token", "expires_at", "user"}``.
* Authenticated requests send ``Authorization: Bearer <token>``.

Usernames are ``^[a-z0-9_]{3,20}$``. The helpers here make names that are unique across
xdist workers and processes (64 random bits), never reuse a password, and never log one.
"""
from __future__ import annotations

import hashlib
import re
import secrets
import threading
from pathlib import Path
from typing import Any

import httpx

USERNAME_RE = re.compile(r"^[a-z0-9_]{3,20}$")
SIGNUP_PATH = "/users"
LOGIN_PATH = "/sessions"


class AuthError(RuntimeError):
    """Signing up or logging in through the app's API failed (the app's fault, not the test's)."""


def stage_number(stage_dir: Path) -> int:
    m = re.match(r"(\d+)", Path(stage_dir).name)
    if not m:
        raise ValueError(f"{stage_dir}: not a stage directory (NN-slug)")
    return int(m.group(1))


def pack_auth_from(stage_dir: Path) -> int | None:
    """``auth_from`` of the pack that holds ``stages/NN-slug`` (None if absent or unreadable)."""
    import yaml

    p = Path(stage_dir).resolve().parent.parent / "pack.yaml"
    try:
        v = (yaml.safe_load(p.read_text()) or {}).get("auth_from")
    except (OSError, ValueError):
        return None
    return int(v) if v is not None else None


def stage_auth_on(stage_dir: Path) -> bool:
    """True when the stage at ``stage_dir`` needs a signed-in user for writes."""
    af = pack_auth_from(stage_dir)
    return af is not None and stage_number(stage_dir) >= af


def new_username(prefix: str = "u") -> str:
    """``<prefix>_<16 hex>``: 64 random bits, at most 20 characters, matches USERNAME_RE."""
    prefix = re.sub(r"[^a-z0-9]", "", prefix.lower())[:3] or "u"
    name = f"{prefix}_{secrets.token_hex(8)}"
    assert USERNAME_RE.match(name), name
    return name


def new_password() -> str:
    return "pw-" + secrets.token_urlsafe(18)


def derived_password(username: str, salt: str = "theseus-seed") -> str:
    """A password recomputable from the username (seeded users: nothing to store)."""
    return "pw-" + hashlib.sha256(f"{salt}:{username}".encode()).hexdigest()[:24]


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def sign_up(client: httpx.Client, username: str, password: str, *, allow_existing: bool = False) -> dict | None:
    """POST /users. Returns the User, or None for a 409 when ``allow_existing``."""
    r = client.post(SIGNUP_PATH, json={"username": username, "password": password})
    if r.status_code == 201:
        return r.json()
    if r.status_code == 409 and allow_existing:
        return None
    raise AuthError(f"POST {SIGNUP_PATH} for a new user: {r.status_code} {r.text[:200]}")


def log_in(client: httpx.Client, username: str, password: str) -> dict:
    """POST /sessions. Returns the Session ({token, expires_at, user})."""
    r = client.post(LOGIN_PATH, json={"username": username, "password": password})
    if r.status_code != 201:
        raise AuthError(f"POST {LOGIN_PATH} for {username}: {r.status_code} {r.text[:200]}")
    s = r.json()
    if not isinstance(s, dict) or not isinstance(s.get("token"), str) or not s["token"]:
        raise AuthError(f"POST {LOGIN_PATH} for {username}: no token in the response")
    return s


class Identity:
    """One user of the app, signed up and logged in lazily on first use (thread-safe).

    ``base_url`` is where it signs up (the LB). Attributes after ``ensure()``: ``username``,
    ``password``, ``token``, ``user`` (the User from sign-up), ``session``.
    """

    def __init__(self, base_url: str, prefix: str = "g", timeout: float = 30.0,
                 transport: httpx.BaseTransport | None = None):
        self.base_url = base_url.rstrip("/")
        self._transport = transport
        self.prefix = prefix
        self.username = new_username(prefix)
        self.password = new_password()
        self.timeout = timeout
        self._lock = threading.Lock()
        self._token: str | None = None
        self.user: dict[str, Any] | None = None
        self.session: dict[str, Any] | None = None

    def __repr__(self) -> str:  # never show the password or token
        return f"Identity({self.username!r}, signed_in={self._token is not None})"

    def ensure(self) -> "Identity":
        if self._token is not None:
            return self
        with self._lock:
            if self._token is None:
                with httpx.Client(base_url=self.base_url, timeout=self.timeout, transport=self._transport) as c:
                    self.user = sign_up(c, self.username, self.password)
                    self.session = log_in(c, self.username, self.password)
                self._token = self.session["token"]
        return self

    @property
    def token(self) -> str:
        return self.ensure()._token  # type: ignore[return-value]

    def headers(self) -> dict[str, str]:
        return bearer(self.token)


class BearerAuth(httpx.Auth):
    """Adds ``Authorization: Bearer`` for ``identity`` unless the request already has an
    Authorization header (tests send forged tokens that way)."""

    def __init__(self, identity: Identity):
        self.identity = identity

    def auth_flow(self, request: httpx.Request):
        if "authorization" not in request.headers:
            request.headers["Authorization"] = f"Bearer {self.identity.token}"
        yield request
