"""Frozen interfaces between the grader plugin and pack tests.

Pack tests may use only the fixtures described here (plus pytest builtins) and the
helpers in ``theseus.grader.lib`` listed at the bottom. The grader session implements
them, and the content session writes tests against them. See CONTRACTS.md section 7.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, Protocol

import httpx

# ---------------------------------------------------------------------------
# Fixture: api / raw_api / replica
# ---------------------------------------------------------------------------
# api       -> ContractClient pointed at the stack's LB. Every response is validated
#              against the stage's sliced OpenAPI. A mismatch raises ContractViolation,
#              which the plugin reports apart from assertion failures.
# raw_api   -> plain httpx.Client at the LB, no validation (malformed input, probes).
# replica   -> callable: replica("app-1") -> ContractClient for one replica, bypassing the LB.
#
# Accounts (revision 5). From the pack's `auth_from` stage on, every test has its own user,
# signed up and logged in on first use (name `g_<16 hex>`, unique across xdist workers), and
# api, raw_api and replica send `Authorization: Bearer <its token>` on every request, unless
# the request sets its own Authorization header (forged tokens) or passes `auth=None`.
#   api.anonymous()          -> the same client without a token
#   api.as_new_user()        -> a client signed in as another fresh user
#   api.user / .username / .password / .token / .identity   (the test's user)
#   replica("app-1")                     -> the test's user on one replica
#   replica("app-1", identity=None)      -> anonymous on one replica
#   replica("app-1", identity=other.identity) -> another user on one replica
#   raw_api.anonymous()      -> plain httpx.Client without a token; raw_api.identity
# Before `auth_from` nothing is sent and as_new_user()/user raise RuntimeError.


class ContractViolation(AssertionError):
    """A response didn't match the stage's OpenAPI contract."""

    def __init__(self, method: str, path: str, status: int, detail: str):
        super().__init__(f"contract violation: {method} {path} -> {status}: {detail}")
        self.method, self.path, self.status, self.detail = method, path, status, detail


class ContractClient(Protocol):
    base_url: str

    def request(self, method: str, path: str, **kwargs: Any) -> httpx.Response: ...
    def get(self, path: str, **kwargs: Any) -> httpx.Response: ...
    def post(self, path: str, **kwargs: Any) -> httpx.Response: ...
    def patch(self, path: str, **kwargs: Any) -> httpx.Response: ...
    def put(self, path: str, **kwargs: Any) -> httpx.Response: ...
    def delete(self, path: str, **kwargs: Any) -> httpx.Response: ...

    # Responses whose status the contract doesn't list (e.g. a 405 or 413 from a
    # well-behaved app) are NOT violations when expect_status is passed and matches:
    # client.post("/messages", json=..., expect_status=413)


# ---------------------------------------------------------------------------
# Fixture: clock  (reset to real time after every test)
# ---------------------------------------------------------------------------
class Clock(Protocol):
    def now(self) -> str: ...                     # ISO string as the app would see it
    def freeze(self, at: str | None = None) -> None: ...
    def advance(self, ms: int) -> None: ...
    def resume(self) -> None: ...
    def reset(self) -> None: ...


# ---------------------------------------------------------------------------
# Fixture: deployment  (tests using it must be marked serial)
# ---------------------------------------------------------------------------
class Deployment(Protocol):
    replicas: list[str]                            # ["app-1", "app-2"]

    def kill(self, replica: str) -> None: ...      # SIGKILL, no restart
    def start(self, replica: str) -> None: ...
    def restart_all(self) -> None: ...             # restart every replica, wait healthy
    def wait_healthy(self, timeout_s: float = 120) -> None: ...


# ---------------------------------------------------------------------------
# Fixture: eventually
# ---------------------------------------------------------------------------
# eventually(fn, within=1.0, interval=0.05) calls fn until it stops raising
# AssertionError or `within` seconds pass. It then re-raises the last error, or
# returns fn's value.
Eventually = Callable[..., Any]


# ---------------------------------------------------------------------------
# Fixture: ledger  (persistence records, JSON lines in the run dir)
# ---------------------------------------------------------------------------
class Ledger(Protocol):
    def write(self, record: dict[str, Any]) -> None: ...
    def records(self, kind: str | None = None) -> list[dict[str, Any]]: ...


@dataclass(frozen=True)
class RedirectTail:
    """Expected value from the final path segment of a permanent redirect."""
    path: str
    pattern: str


@dataclass
class Expect:
    """What a ledger record should look like at the current stage (persistence/expect.py)."""

    path: str
    status: int
    method: str = "GET"
    body_subset: dict[str, Any] | None = None     # every key must match; a dict value matches
                                                  # as a subset itself (revision 5)
    headers_subset: dict[str, str] = field(default_factory=dict)   # response headers
    request_headers: dict[str, str] = field(default_factory=dict)  # sent with the request, e.g.
                                                  # {"Authorization": "Bearer <token>"} (revision 5)
    redirect_status: int | None = None
    paginated_item: dict[str, Any] | None = None  # match one item across cursor pages


# ---------------------------------------------------------------------------
# Fixture: payloads  (shared attack strings, BaxBench-style)
# ---------------------------------------------------------------------------
class Payloads(Protocol):
    sql_injection: list[str]
    nosql_injection: list[Any]                     # strings and JSON-ish objects
    xss: list[str]
    path_injection: list[str]                      # for path segments, e.g. "1' OR '1'='1"
    odd_unicode: list[str]                         # RTL marks, combining chars, emoji ZWJ...
    # Every odd_unicode entry is valid text an app must store and return unchanged:
    # no U+0000, no lone surrogates. Inputs an app must reject belong in tests, not here.

    def oversized(self, n_bytes: int) -> str: ...


# ---------------------------------------------------------------------------
# Fixture: db_readonly  (off by default; a test must request it explicitly)
# ---------------------------------------------------------------------------
# db_readonly.postgres -> psycopg connection (read-only transaction)
# db_readonly.mongo    -> pymongo Database


# ---------------------------------------------------------------------------
# Fixture: find_plaintext  (revision 5)
# ---------------------------------------------------------------------------
# find_plaintext(needle: str) -> list[str]: places where the exact string occurs, searched
# read-only: every Postgres table ("postgres:public.users"), every Mongo collection
# ("mongo:sessions") and every replica's full log ("logs:app-1"). An empty list means
# nowhere. bytea columns and binary values are matched on the string's hex form too.
FindPlaintext = Callable[[str], list[str]]


# ---------------------------------------------------------------------------
# Fixture: unique
# ---------------------------------------------------------------------------
# unique(prefix="") -> str: a short string unique to this test run, starting with the
# test ID's name part, for bodies that can be told apart from other tests' data.
Unique = Callable[..., str]


# ---------------------------------------------------------------------------
# Helpers in theseus.grader.lib (importable by pack tests)
# ---------------------------------------------------------------------------
# theseus.grader.lib.leaks.assert_no_leak(resp)   -> fails if the body or headers show
#     a stack trace, SQL text, file paths, or framework/version banners.
# theseus.grader.lib.codepoints(s) -> int        a function (not a module): the number of
#                                                Unicode code points in s, i.e. len(s) on a str
# theseus.grader.lib.iso.parse(s) -> datetime  (strict RFC 3339 with ms and Z)


class Services(Protocol):
    """Fixture services, only for serial tests on a clean stack."""

    def stop(self, name: str) -> None: ...
    def start(self, name: str) -> None: ...
    def redis(self, *args: str) -> str: ...
    def queue_depth(self, queue: str) -> int: ...
    def publish(self, queue: str, payload: dict) -> None: ...
    def take(self, queue: str, *, count: int = 1) -> list[dict]: ...
