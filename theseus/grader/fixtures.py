"""Fixture implementations (theseus/grader/interfaces.py). Registered by the plugin
only when it is active, so they never shadow fixtures in ordinary test suites."""
from __future__ import annotations

import re
import secrets
import time
import warnings
from typing import Any, Callable

import httpx
import pytest

from theseus.grader import endpoints as ep
from theseus.grader.client import DEFAULT_TIMEOUT, ContractValidator, ValidatingClient, raw_client
from theseus.grader.envadapter import load_adapter
from theseus.grader.ledger import FileLedger
from theseus.grader.lib.payloads import Payloads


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


def eventually(fn: Callable[[], Any], within: float = 1.0, interval: float = 0.05) -> Any:
    deadline = time.monotonic() + within
    while True:
        try:
            return fn()
        except AssertionError:
            if time.monotonic() >= deadline:
                raise
        time.sleep(interval)


class DbReadonly:
    def __init__(self, endpoints: dict[str, Any]):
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
            self._mongo = pymongo.MongoClient(url, serverSelectionTimeoutMS=5000)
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


class TheseusFixtures:
    """Registered as a plugin object; ``state`` is the active TheseusState."""

    def __init__(self, state: Any):
        self.state = state

    # -- session-scoped plumbing ---------------------------------------------
    @pytest.fixture(scope="session")
    def theseus_endpoints(self) -> dict[str, Any]:
        try:
            return ep.load_endpoints(self.state.endpoints_path)
        except ep.EndpointsError as e:
            pytest.fail(str(e), pytrace=False)

    @pytest.fixture(scope="session")
    def theseus_validator(self) -> ContractValidator:
        spec = self.state.openapi()
        if spec is None:
            pytest.fail("no OpenAPI for this run: pass --theseus-pack/--theseus-stage", pytrace=False)
        return ContractValidator(spec)

    @pytest.fixture(scope="session")
    def theseus_http(self):
        c = httpx.Client(timeout=DEFAULT_TIMEOUT)
        yield c
        c.close()

    # -- public fixtures -----------------------------------------------------
    @pytest.fixture
    def api(self, theseus_endpoints, theseus_validator, theseus_http) -> ValidatingClient:
        return ValidatingClient(theseus_endpoints["lb"], theseus_validator, theseus_http)

    @pytest.fixture
    def raw_api(self, theseus_endpoints):
        c = raw_client(theseus_endpoints["lb"])
        yield c
        c.close()

    @pytest.fixture
    def replica(self, theseus_endpoints, theseus_validator, theseus_http):
        reps = theseus_endpoints["replicas"]

        def get(name: str) -> ValidatingClient:
            if name not in reps:
                raise KeyError(f"unknown replica {name!r}; stack has {sorted(reps)}")
            return ValidatingClient(reps[name], theseus_validator, theseus_http)

        return get

    @pytest.fixture
    def clock(self, request, theseus_endpoints):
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
    def deployment(self, request, theseus_endpoints):
        if request.node.get_closest_marker("serial") is None:
            pytest.fail("tests using the deployment fixture must be marked @pytest.mark.serial", pytrace=False)
        adapter = load_adapter(self.state.env_adapter)
        d = AdapterDeployment(adapter, theseus_endpoints["stack"], sorted(theseus_endpoints["replicas"]))
        yield d

    @pytest.fixture
    def eventually(self):
        return eventually

    @pytest.fixture
    def ledger(self) -> FileLedger:
        p = self.state.ledger_path()
        if p is None:
            pytest.fail("no ledger path: set THESEUS_LEDGER or THESEUS_ENDPOINTS", pytrace=False)
        return FileLedger(p)

    @pytest.fixture
    def payloads(self) -> Payloads:
        return Payloads()

    @pytest.fixture
    def unique(self, request) -> Callable[..., str]:
        info = self.state.info_for(request.node)
        name = info.name if info else request.node.name
        name = _NAME_SAFE.sub("_", name)[:40].strip("_") or "t"

        def make(prefix: str = "") -> str:
            parts = [name, _NAME_SAFE.sub("_", prefix) if prefix else "", secrets.token_hex(4)]
            return "-".join(p for p in parts if p)

        return make

    @pytest.fixture
    def db_readonly(self, theseus_endpoints):
        d = DbReadonly(theseus_endpoints)
        yield d
        d.close()
