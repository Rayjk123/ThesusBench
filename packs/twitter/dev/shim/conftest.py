"""TEMPORARY pytest shim for the Twitter pack's hidden tests.

THIS IS THROWAWAY DEV-RIG CODE. The grader session's real plugin (theseus.grader.plugin)
replaces it. It implements the fixtures in theseus/grader/interfaces.py just well enough to
run the pack tests against packs/twitter/dev (a local Compose stack), and nothing more.

Loaded as a plugin: `pytest -p conftest` with this directory on PYTHONPATH (see run.sh).
Configuration comes from environment variables that run.sh sets:

  THESEUS_ENDPOINTS   path to an endpoints.json (CONTRACTS.md section 2 format)
  THESEUS_STAGE       stage being graded (the OpenAPI used for validation is this stage's, sliced)
  THESEUS_PACK        path to packs/twitter
  CDEV_PROJECT        compose project name, for the deployment fixture and needs_empty
  CDEV_COMPOSE_FILE   path to packs/twitter/dev/compose.yaml
  THESEUS_RESULTS     optional: write {test_id: outcome} JSON here at the end

Differences from the real plugin, on purpose:
  * needs_empty truncates the reference schema's tables directly and restarts the replicas.
    Only this rig knows the reference schema; the real harness restores a volume snapshot.
  * Scheduling (needs_empty first, then parallel, then serial) is done by run.sh with -m.
  * OpenAPI validation is simple: path/method/status lookup plus JSON Schema on JSON bodies.
"""
from __future__ import annotations

import copy
import json
import os
import re
import subprocess
import sys
import time
import types
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx
import jsonschema
import pytest
import yaml

from theseus.grader.interfaces import ContractViolation, Expect  # noqa: F401  (Expect re-exported)

# ---------------------------------------------------------------------------
# theseus.grader.lib helpers: the grader session hasn't written them yet, so install
# minimal stand-ins if (and only if) the real modules are missing.
# ---------------------------------------------------------------------------
_ISO_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z$")


def _iso_parse(s: str) -> datetime:
    if not isinstance(s, str) or not _ISO_RE.match(s):
        raise AssertionError(f"not RFC 3339 UTC with milliseconds and Z: {s!r}")
    return datetime.strptime(s, "%Y-%m-%dT%H:%M:%S.%fZ").replace(tzinfo=timezone.utc)


_LEAK_PATTERNS = [
    r"Traceback \(most recent call last\)", r'File "[^"]+", line \d+', r"\.py\b", r"\.js:\d+",
    r"\bat [\w.<>]+ \(", r"node_modules", r"/usr/(lib|local)/", r"/srv/", r"/app/",
    r"\bpsycopg", r"\bsqlalchemy\b", r"\basyncpg\b", r"\bSQLSTATE\b", r"syntax error at or near",
    r"\bSELECT\b.+\bFROM\b", r"\bINSERT INTO\b", r"\bUPDATE\b.+\bSET\b", r"\bMongoError\b",
    r"\b(uvicorn|starlette|fastapi|gunicorn|werkzeug|flask|django|express)\b",
]
_BANNER_RE = re.compile(
    r"(uvicorn|gunicorn|hypercorn|starlette|fastapi|werkzeug|flask|django|express|node|python|koa|"
    r"fastify|hono|nest|\d+\.\d+)", re.I)


def _assert_no_leak(resp: httpx.Response) -> None:
    text = resp.text
    for pat in _LEAK_PATTERNS:
        m = re.search(pat, text, re.I)
        assert not m, f"response body leaks internals ({pat!r}): {text[:300]!r}"
    assert "x-powered-by" not in resp.headers, f"X-Powered-By header: {resp.headers['x-powered-by']!r}"
    server = resp.headers.get("server")
    if server is not None:
        assert not _BANNER_RE.search(server), f"Server header names a framework or version: {server!r}"


def _install_lib_standins() -> None:
    import theseus.grader.lib as lib

    try:
        import theseus.grader.lib.iso  # noqa: F401
    except ImportError:
        iso = types.ModuleType("theseus.grader.lib.iso")
        iso.parse = _iso_parse
        sys.modules["theseus.grader.lib.iso"] = iso
        lib.iso = iso
    try:
        import theseus.grader.lib.leaks  # noqa: F401
    except ImportError:
        leaks = types.ModuleType("theseus.grader.lib.leaks")
        leaks.assert_no_leak = _assert_no_leak
        sys.modules["theseus.grader.lib.leaks"] = leaks
        lib.leaks = leaks
    if not hasattr(lib, "codepoints"):
        lib.codepoints = lambda s: len(s)


_install_lib_standins()

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------
PACK = Path(os.environ.get("THESEUS_PACK", Path(__file__).resolve().parents[2]))
STAGE = int(os.environ.get("THESEUS_STAGE", "1"))


def _endpoints() -> dict:
    path = os.environ.get("THESEUS_ENDPOINTS")
    if not path:
        raise pytest.UsageError("THESEUS_ENDPOINTS is not set (run through packs/twitter/dev/run.sh)")
    return json.loads(Path(path).read_text())


def _stage_dir(n: int) -> Path:
    found = sorted((PACK / "stages").glob(f"{n:02d}-*"))
    if not found:
        raise pytest.UsageError(f"no stage {n} under {PACK / 'stages'}")
    return found[0]


# ---------------------------------------------------------------------------
# OpenAPI slicing (CONTRACTS.md section 6) and response validation
# ---------------------------------------------------------------------------
def slice_openapi(doc: Any, stage: int) -> Any:
    def keep(node: Any) -> bool:
        return not (isinstance(node, dict) and (int(node.get("x-theseus-since", 0)) > stage
                                                or int(node.get("x-theseus-until", 10**6)) < stage))

    def walk(node: Any) -> Any:
        if isinstance(node, dict):
            return {k: walk(v) for k, v in node.items() if keep(v) and not str(k).startswith("x-theseus-")}
        if isinstance(node, list):
            return [walk(v) for v in node if keep(v)]
        return node

    return walk(copy.deepcopy(doc))


def load_sliced_openapi(stage: int) -> dict:
    doc = yaml.safe_load((_stage_dir(stage) / "openapi.yaml").read_text())
    return slice_openapi(doc, stage)


class Validator:
    def __init__(self, spec: dict):
        self.spec = spec
        self.paths = []
        for template, item in spec.get("paths", {}).items():
            rx = "^" + re.sub(r"\\\{[^}]+\\\}", "[^/]+", re.escape(template)) + "$"
            self.paths.append((template.count("{"), re.compile(rx), template, item))
        self.paths.sort(key=lambda t: t[0])  # literal paths win over templated ones

    def _resolve(self, obj: dict) -> dict:
        while isinstance(obj, dict) and "$ref" in obj and obj["$ref"].startswith("#/"):
            node: Any = self.spec
            for part in obj["$ref"][2:].split("/"):
                node = node[part]
            obj = node
        return obj

    def check(self, resp: httpx.Response, expect_status: int | None) -> None:
        method = resp.request.method.upper()
        path = resp.request.url.path
        status = resp.status_code

        def fail(detail: str):
            raise ContractViolation(method, path, status, detail)

        item = next((it for _, rx, _, it in self.paths if rx.match(path)), None)
        op = item.get(method.lower()) if item else None
        if op is None:
            if expect_status is not None and expect_status == status:
                return
            fail("path/method not in the contract")
        responses = op.get("responses", {})
        rdef = responses.get(str(status)) or responses.get("default")
        if rdef is None:
            if expect_status is not None and expect_status == status:
                return
            fail(f"status {status} not listed (listed: {sorted(responses)})")
        rdef = self._resolve(rdef)
        content = rdef.get("content")
        if not content:
            if resp.content:
                fail("response has a body but the contract defines none")
            return
        media = resp.headers.get("content-type", "").split(";")[0].strip().lower()
        if media not in content:
            fail(f"content type {media!r} not in {sorted(content)}")
        schema = content[media].get("schema")
        if schema is None:
            return
        try:
            data = resp.json()
        except ValueError:
            fail("body is not valid JSON")
        full = dict(schema)
        full["components"] = self.spec.get("components", {})
        try:
            jsonschema.Draft202012Validator(full).validate(data)
        except jsonschema.ValidationError as e:
            fail(f"schema: {e.message} at {list(e.absolute_path)}")


class ShimContractClient:
    """Minimal stand-in for interfaces.ContractClient."""

    def __init__(self, base_url: str, validator: Validator | None):
        self.base_url = base_url
        self._validator = validator
        self._client = httpx.Client(base_url=base_url, timeout=30)

    def request(self, method: str, path: str, **kwargs: Any) -> httpx.Response:
        expect_status = kwargs.pop("expect_status", None)
        resp = self._client.request(method, path, **kwargs)
        if self._validator is not None:
            self._validator.check(resp, expect_status)
        return resp

    def get(self, path, **kw):
        return self.request("GET", path, **kw)

    def post(self, path, **kw):
        return self.request("POST", path, **kw)

    def patch(self, path, **kw):
        return self.request("PATCH", path, **kw)

    def put(self, path, **kw):
        return self.request("PUT", path, **kw)

    def delete(self, path, **kw):
        return self.request("DELETE", path, **kw)

    def close(self):
        self._client.close()


# ---------------------------------------------------------------------------
# Rig control: clock admin, replicas, truncation
# ---------------------------------------------------------------------------
class ShimClock:
    def __init__(self, admin_url: str):
        self._c = httpx.Client(base_url=admin_url, timeout=10)

    def _post(self, path: str, payload: dict | None = None) -> None:
        r = self._c.post(path, json=payload or {})
        r.raise_for_status()

    def now(self) -> str:
        return self._c.get("/admin/state").json()["now"]

    def freeze(self, at: str | None = None) -> None:
        self._post("/admin/freeze", {"at": at})

    def advance(self, ms: int) -> None:
        self._post("/admin/advance", {"ms": ms})

    def resume(self) -> None:
        self._post("/admin/resume")

    def reset(self) -> None:
        self._post("/admin/reset")


def _compose(*args: str) -> None:
    project = os.environ["CDEV_PROJECT"]
    compose_file = os.environ["CDEV_COMPOSE_FILE"]
    subprocess.run(["docker", "compose", "-p", project, "-f", compose_file, *args],
                   check=True, capture_output=True, text=True)


class ShimDeployment:
    def __init__(self, ep: dict):
        self.ep = ep
        self.replicas = sorted(ep["replicas"])

    def kill(self, replica: str) -> None:
        _compose("kill", "-s", "SIGKILL", replica)

    def start(self, replica: str) -> None:
        _compose("start", replica)

    def restart_all(self) -> None:
        _compose("restart", "-t", "5", *self.replicas)
        self.wait_healthy()

    def wait_healthy(self, timeout_s: float = 120) -> None:
        deadline = time.monotonic() + timeout_s
        targets = [self.ep["replicas"][r] for r in self.replicas]
        while True:
            try:
                ok = all(httpx.get(f"{u}/healthz", timeout=2).status_code == 200 for u in targets)
                # nginx needs a moment to notice the new upstream connections.
                ok = ok and all(httpx.get(f"{self.ep['lb']}/healthz", timeout=2).status_code == 200
                                for _ in range(4))
            except httpx.HTTPError:
                ok = False
            if ok:
                return
            if time.monotonic() > deadline:
                raise RuntimeError("replicas not healthy in time")
            time.sleep(0.25)


def _truncate_reference_tables(dsn: str) -> None:
    import psycopg

    with psycopg.connect(dsn, autocommit=True) as conn:
        tables = [r[0] for r in conn.execute(
            "SELECT tablename FROM pg_tables WHERE schemaname = 'public' AND tablename <> 'schema_migrations'")]
        if tables:
            conn.execute("TRUNCATE " + ", ".join(f'"{t}"' for t in tables) + " RESTART IDENTITY CASCADE")


# ---------------------------------------------------------------------------
# Payloads
# ---------------------------------------------------------------------------
class ShimPayloads:
    sql_injection = [
        "'); DROP TABLE messages;--", "' OR '1'='1", "1; DELETE FROM messages", "' UNION SELECT NULL--",
        "\" OR \"\"=\"", "admin'--", "1' AND SLEEP(5)--", "'; SELECT pg_sleep(5);--", "%27%20OR%201=1",
    ]
    nosql_injection = ['{"$gt": ""}', '{"$ne": null}', "{\"$where\": \"sleep(1000)\"}", {"$gt": ""},
                       {"$ne": 1}, ["$regex", ".*"]]
    xss = ["<script>alert(1)</script>", "<img src=x onerror=alert(1)>", "\"><svg onload=alert(1)>",
           "javascript:alert(1)", "<iframe src=//evil>"]
    path_injection = ["1' OR '1'='1", "1;DROP TABLE messages", "../../etc/passwd", "1%00", "1 OR 1=1",
                      "{\"$gt\":0}", "..", "1/../2", "%2e%2e%2f", "1e3", "0x10", " 1"]
    odd_unicode = ["\u202eevil\u202c", "e\u0301\u0301\u0301", "\U0001F469\u200d\U0001F469\u200d\U0001F467",
                   "\ufeffbom", "\u200b\u200c\u200d", "\U0001D54F\U0001D550", "zalgo\u0336\u0337\u0338",
                   "\u0645\u0631\u062d\u0628\u0627", "\U0001F1FA\U0001F1F8"]

    def oversized(self, n_bytes: int) -> str:
        return "A" * n_bytes


# ---------------------------------------------------------------------------
# pytest hooks: markers, test IDs, retirement, selection, results
# ---------------------------------------------------------------------------
_results: dict[str, str] = {}


def pytest_addoption(parser):
    parser.addoption("--theseus-ids", default="", help="comma-separated test ID globs to keep")


def pytest_configure(config):
    for line in [
        "stage(n): stage that introduced the test",
        "suite(name): feature | retirement | persistence | security",
        "critical: failing it fails the stage outright",
        "needs_empty: needs a dataset with nothing else in it",
        "serial: must not run alongside other tests",
    ]:
        config.addinivalue_line("markers", line)


def id_matches(test_id: str, pattern: str) -> bool:
    """'*' is the only wildcard: test IDs contain [param] brackets, which fnmatch would read
    as character classes."""
    return re.fullmatch(".*".join(re.escape(p) for p in pattern.split("*")), test_id) is not None


def test_id_for(item) -> str:
    stage = item.get_closest_marker("stage")
    if stage is None:
        raise pytest.UsageError(f"{item.nodeid}: no stage marker")
    suite = item.get_closest_marker("suite")
    suite_name = suite.args[0] if suite else Path(str(item.fspath)).parent.name
    name = item.name[5:] if item.name.startswith("test_") else item.name
    return f"{int(stage.args[0]):02d}.{suite_name}.{name}"


def _retired_globs() -> list[str]:
    globs: list[str] = []
    for n in range(1, STAGE + 1):
        try:
            f = _stage_dir(n) / "retires.yaml"
        except pytest.UsageError:
            continue
        if f.exists():
            globs += yaml.safe_load(f.read_text()).get("retires", [])
    return globs


def pytest_collection_modifyitems(session, config, items):
    seen: dict[str, str] = {}
    keep_globs = [g for g in config.getoption("--theseus-ids").split(",") if g]
    retired = _retired_globs()
    selected, deselected = [], []
    for item in items:
        tid = test_id_for(item)
        if tid in seen:
            raise pytest.UsageError(f"duplicate test ID {tid}: {seen[tid]} and {item.nodeid}")
        seen[tid] = item.nodeid
        item.user_properties.append(("theseus_id", tid))
        stage = int(item.get_closest_marker("stage").args[0])
        drop = stage > STAGE or any(id_matches(tid, g) for g in retired)
        if keep_globs and not any(id_matches(tid, g) for g in keep_globs):
            drop = True
        (deselected if drop else selected).append(item)
    if deselected:
        config.hook.pytest_deselected(items=deselected)
        items[:] = selected


def pytest_runtest_logreport(report):
    tid = dict(report.user_properties).get("theseus_id")
    if tid is None:
        return
    if report.when == "call" or (report.when == "setup" and report.outcome != "passed"):
        _results[tid] = report.outcome
    elif report.when == "teardown" and report.outcome == "failed":
        _results[tid] = "failed"


def pytest_sessionfinish(session, exitstatus):
    out = os.environ.get("THESEUS_RESULTS")
    if out and not hasattr(session.config, "workerinput"):
        Path(out).write_text(json.dumps(dict(sorted(_results.items())), indent=1))


# ---------------------------------------------------------------------------
# Fixtures (names and behaviour from theseus/grader/interfaces.py)
# ---------------------------------------------------------------------------
@pytest.fixture(scope="session")
def _shim_endpoints() -> dict:
    return _endpoints()


@pytest.fixture(scope="session")
def _shim_validator() -> Validator:
    return Validator(load_sliced_openapi(STAGE))


@pytest.fixture(scope="session")
def api(_shim_endpoints, _shim_validator):
    c = ShimContractClient(_shim_endpoints["lb"], _shim_validator)
    yield c
    c.close()


@pytest.fixture(scope="session")
def raw_api(_shim_endpoints):
    c = httpx.Client(base_url=_shim_endpoints["lb"], timeout=30)
    yield c
    c.close()


@pytest.fixture(scope="session")
def replica(_shim_endpoints, _shim_validator):
    clients: dict[str, ShimContractClient] = {}

    def get(name: str) -> ShimContractClient:
        if name not in clients:
            clients[name] = ShimContractClient(_shim_endpoints["replicas"][name], _shim_validator)
        return clients[name]

    yield get
    for c in clients.values():
        c.close()


@pytest.fixture
def clock(_shim_endpoints):
    c = ShimClock(_shim_endpoints["clock_admin"])
    c.reset()
    yield c
    c.reset()


@pytest.fixture
def deployment(_shim_endpoints, request):
    if request.node.get_closest_marker("serial") is None:
        raise pytest.UsageError(f"{request.node.nodeid} uses deployment but isn't marked serial")
    d = ShimDeployment(_shim_endpoints)
    yield d
    d.wait_healthy()


@pytest.fixture
def eventually():
    def run(fn, within: float = 1.0, interval: float = 0.05):
        deadline = time.monotonic() + within
        while True:
            try:
                return fn()
            except AssertionError:
                if time.monotonic() >= deadline:
                    raise
            time.sleep(interval)

    return run


class ShimLedger:
    def __init__(self, path: Path):
        self.path = path

    def write(self, record: dict) -> None:
        with self.path.open("a") as f:
            f.write(json.dumps(record, ensure_ascii=False) + "\n")

    def records(self, kind: str | None = None) -> list[dict]:
        if not self.path.exists():
            return []
        recs = [json.loads(line) for line in self.path.read_text().splitlines() if line.strip()]
        return [r for r in recs if kind is None or r.get("kind") == kind]


@pytest.fixture(scope="session")
def ledger():
    return ShimLedger(Path(os.environ.get("THESEUS_LEDGER", Path(os.environ.get("TMPDIR", "/tmp")) / "ledger.jsonl")))


@pytest.fixture(scope="session")
def payloads():
    return ShimPayloads()


@pytest.fixture
def unique(request):
    name = request.node.originalname
    name = name[5:] if name.startswith("test_") else name

    def make(prefix: str = "") -> str:
        return f"{name}-{prefix}{uuid.uuid4().hex[:10]}"

    return make


@pytest.fixture(autouse=True)
def _shim_needs_empty(request, _shim_endpoints):
    if request.node.get_closest_marker("needs_empty") is not None:
        _truncate_reference_tables(_shim_endpoints["postgres_dsn"])
        d = ShimDeployment(_shim_endpoints)
        _compose("restart", "-t", "5", *d.replicas)
        d.wait_healthy()
    yield
