"""Fixture implementations (theseus/grader/interfaces.py). This module is registered
as a plugin only when the grader plugin is active, so its fixtures never shadow
fixtures in ordinary test suites."""
from __future__ import annotations

import re
import secrets
import time
import warnings
from collections.abc import Callable
from typing import Any

import httpx
import pytest

from theseus.grader import endpoints as ep
from theseus.grader._keys import STATE_KEY
from theseus.grader.client import (
    DEFAULT_TIMEOUT,
    ContractValidator,
    ValidatingClient,
    raw_client,
)
from theseus.grader.envadapter import load_adapter
from theseus.grader.ledger import FileLedger
from theseus.grader.lib.payloads import Payloads
from theseus.packloader.auth import Identity


class HttpClock:
    """Clock fixture over the clock service's admin API (CONTRACTS.md section 4)."""

    def __init__(self, admin_url: str):
        self._http = httpx.Client(base_url=admin_url.rstrip("/"), timeout=DEFAULT_TIMEOUT)
        self.touched = False

    def _post(self, path: str, json: Any = None) -> None:
        r = self._http.post(path, json=json)
        if r.status_code >= 400:
            raise RuntimeError(f"clock admin {path} -> {r.status_code}: {r.text[:200]}")

    def state(self) -> dict[str, Any]:
        r = self._http.get("/admin/state")
        r.raise_for_status()
        return r.json()

    def now(self) -> str:
        return self.state()["now"]

    def freeze(self, at: str | None = None) -> None:
        self.touched = True
        self._post("/admin/freeze", {"at": at})

    def advance(self, ms: int) -> None:
        self.touched = True
        self._post("/admin/advance", {"ms": int(ms)})

    def resume(self) -> None:
        self.touched = True
        self._post("/admin/resume")

    def reset(self) -> None:
        self._post("/admin/reset")

    def close(self) -> None:
        self._http.close()


class AdapterDeployment:
    def __init__(self, adapter: Any, stack: str, replicas: list[str]):
        self._a, self._stack, self.replicas = adapter, stack, replicas

    def kill(self, replica: str) -> None:
        self._check(replica)
        self._a.kill_replica(self._stack, replica)

    def start(self, replica: str) -> None:
        self._check(replica)
        self._a.start_replica(self._stack, replica)

    def restart_all(self) -> None:
        self._a.restart_all(self._stack)

    def wait_healthy(self, timeout_s: float = 120) -> None:
        self._a.wait_healthy(self._stack, timeout_s)

    def _check(self, replica: str) -> None:
        if replica not in self.replicas:
            raise ValueError(f"unknown replica {replica!r}; stack has {self.replicas}")


def poll_until(fn: Callable[[], Any], within: float = 1.0, interval: float = 0.05) -> Any:
    deadline = time.monotonic() + within
    while True:
        try:
            return fn()
        except AssertionError:
            if time.monotonic() >= deadline:
                raise
        time.sleep(interval)


class DbReadonly:
    def __init__(self, endpoints: dict[str, Any], *, wait_for_restart: bool = False):
        self._wait_for_restart = wait_for_restart
        self._ep = endpoints
        self._pg = None
        self._mongo = None

    @property
    def postgres(self):
        if self._pg is None:
            import psycopg

            dsn = self._ep.get("postgres_dsn")
            if not dsn:
                raise RuntimeError("endpoints.json has no postgres_dsn")
            if self._wait_for_restart:
                from theseus.grader.plaintext import connect_postgres

                self._pg = connect_postgres(dsn)
            else:
                self._pg = psycopg.connect(dsn, connect_timeout=5)
            self._pg.read_only = True
        return self._pg

    @property
    def mongo(self):
        if self._mongo is None:
            import pymongo

            url = self._ep.get("mongo_url")
            if not url:
                raise RuntimeError("endpoints.json has no mongo_url")
            client = pymongo.MongoClient(url, serverSelectionTimeoutMS=5000)
            if self._wait_for_restart:
                from theseus.grader.plaintext import wait_for_mongo

                try:
                    wait_for_mongo(client)
                except BaseException:
                    client.close()
                    raise
            self._mongo = client
        return self._mongo.get_default_database()

    def close(self) -> None:
        if self._pg is not None:
            try:
                self._pg.rollback()
            finally:
                self._pg.close()
        if self._mongo is not None:
            self._mongo.close()


_NAME_SAFE = re.compile(r"[^A-Za-z0-9_-]+")


def _state(request) -> Any:
    return request.config.stash[STATE_KEY]


# -- session-scoped plumbing ---------------------------------------------

@pytest.fixture(scope="session")
def theseus_endpoints(request) -> dict[str, Any]:
    try:
        return ep.load_endpoints(_state(request).endpoints_path)
    except ep.EndpointsError as e:
        pytest.fail(str(e), pytrace=False)


@pytest.fixture(scope="session")
def theseus_validator(request) -> ContractValidator:
    spec = _state(request).openapi()
    if spec is None:
        pytest.fail("no OpenAPI for this run: pass --theseus-pack/--theseus-stage", pytrace=False)
    return ContractValidator(spec)


@pytest.fixture(scope="session")
def theseus_http(request):
    c = httpx.Client(timeout=DEFAULT_TIMEOUT)
    yield c
    c.close()


def auth_on(request) -> bool:
    """The pack's ``auth_from`` is at or below the stage being graded."""
    st = _state(request)
    return bool(st.pack is not None and st.stage is not None and st.pack.auth_on(st.stage))


@pytest.fixture
def theseus_identity(request, theseus_endpoints) -> Identity | None:
    """The test's own user (from ``auth_from``): signed up and logged in on first use, with a
    name unique across xdist workers. Shared by ``api``, ``raw_api`` and ``replica``."""
    if not auth_on(request):
        return None
    return Identity(theseus_endpoints["lb"], prefix="g")


# -- public fixtures -----------------------------------------------------

@pytest.fixture
def api(request, theseus_endpoints, theseus_validator, theseus_http, theseus_identity):
    c = ValidatingClient(theseus_endpoints["lb"], theseus_validator, theseus_http,
                         identity=theseus_identity, auth_lb=theseus_endpoints["lb"],
                         auth_enabled=auth_on(request))
    yield c
    c.close_thread_clients()  # the shared session client stays open


@pytest.fixture
def raw_api(request, theseus_endpoints, theseus_identity):
    c = raw_client(theseus_endpoints["lb"], theseus_identity)
    yield c
    c.close()


@pytest.fixture
def replica(request, theseus_endpoints, theseus_validator, theseus_http, theseus_identity):
    reps = theseus_endpoints["replicas"]
    made: list[ValidatingClient] = []
    default = object()

    def get(name: str, identity: Any = default) -> ValidatingClient:
        """replica(name) uses the test's user; replica(name, identity=other.identity) another
        user's; replica(name, identity=None) is anonymous."""
        if name not in reps:
            raise KeyError(f"unknown replica {name!r}; stack has {sorted(reps)}")
        c = ValidatingClient(reps[name], theseus_validator, theseus_http,
                             identity=theseus_identity if identity is default else identity,
                             auth_lb=theseus_endpoints["lb"], auth_enabled=auth_on(request))
        made.append(c)
        return c

    yield get
    for c in made:
        c.close_thread_clients()


@pytest.fixture
def clock(request, theseus_endpoints):
    c = HttpClock(theseus_endpoints["clock_admin"])
    orig_freeze, orig_advance = c.freeze, c.advance
    serial = request.node.get_closest_marker("serial") is not None

    def guard(fn):
        def inner(*a, **kw):
            if not serial:
                warnings.warn(
                    f"{request.node.nodeid}: changing the clock outside a @pytest.mark.serial test "
                    "affects every test running in parallel",
                    stacklevel=2,
                )
            return fn(*a, **kw)

        return inner

    c.freeze, c.advance = guard(orig_freeze), guard(orig_advance)
    try:
        yield c
    finally:
        try:
            c.reset()
        finally:
            c.close()


@pytest.fixture
def deployment(request, theseus_endpoints):
    if request.node.get_closest_marker("serial") is None:
        pytest.fail("tests using the deployment fixture must be marked @pytest.mark.serial", pytrace=False)
    adapter = load_adapter(_state(request).env_adapter)
    d = AdapterDeployment(adapter, theseus_endpoints["stack"], sorted(theseus_endpoints["replicas"]))
    yield d


@pytest.fixture
def eventually(request):
    return poll_until


@pytest.fixture
def ledger(request) -> FileLedger:
    p = _state(request).ledger_path()
    if p is None:
        pytest.fail("no ledger path: set THESEUS_LEDGER or THESEUS_ENDPOINTS", pytrace=False)
    return FileLedger(p)


@pytest.fixture
def payloads(request) -> Payloads:
    return Payloads()


@pytest.fixture
def unique(request) -> Callable[..., str]:
    info = _state(request).info_for(request.node)
    name = info.name if info else request.node.name
    name = _NAME_SAFE.sub("_", name)[:40].strip("_") or "t"

    def make(prefix: str = "") -> str:
        parts = [name, _NAME_SAFE.sub("_", prefix) if prefix else "", secrets.token_hex(4)]
        return "-".join(p for p in parts if p)

    return make


@pytest.fixture
def db_readonly(request, theseus_endpoints):
    d = DbReadonly(theseus_endpoints)
    yield d
    d.close()


@pytest.fixture
def find_plaintext(request, theseus_endpoints):
    """find_plaintext(needle) -> list of places the exact string was found: every row of every
    Postgres table (``postgres:<schema>.<table>``), every document of every Mongo collection
    (``mongo:<collection>``) and the full logs of every replica (``logs:<replica>``). Read-only.
    Use a needle unique to the test (a fresh password)."""
    from theseus.grader.plaintext import search_everywhere

    db = DbReadonly(theseus_endpoints, wait_for_restart=True)
    adapter = load_adapter(_state(request).env_adapter)

    def find(needle: str) -> list[str]:
        return search_everywhere(needle, db, adapter, theseus_endpoints)

    yield find
    db.close()


@pytest.fixture
def services(request, theseus_endpoints):
    """Service fault tests must run alone and recover before subsequent suites."""
    from theseus.grader.services import Services

    if request.node.get_closest_marker("serial") is None:
        pytest.fail("tests using services must be marked @pytest.mark.serial", pytrace=False)
    control = Services(theseus_endpoints["stack"])
    try:
        yield control
    finally:
        for name in sorted(control.stopped):
            control.start(name)
