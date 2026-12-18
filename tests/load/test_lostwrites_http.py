"""Fault controls over a local HTTP socket, without Docker or external services."""
from __future__ import annotations

import socket
import threading
from collections import Counter
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from theseus.load import lostwrites
from theseus.load.runner import analyse
from theseus.load.spec import LoadSpec
from theseus.load.windows import Raw


@pytest.fixture
def fault_endpoint():
    def path(name):
        return f"/messages/{name}"

    plans = {
        path("healthy"): [200],
        path("missing"): [404, 404, 404],
        path("slow-recovered"): ["timeout", 200],
        path("stale"): [404, 404, 200],
        path("timeout"): ["timeout", "timeout", "timeout"],
        path("unavailable"): [503, 503, 503],
        path("disconnect"): ["disconnect", "disconnect", "disconnect"],
        path("ambiguous"): [404, 503, 404],
        path("rejected"): [401],
    }
    hits = Counter()
    lock = threading.Lock()
    release_timeouts = threading.Event()

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            with lock:
                plan = plans[self.path]
                index = hits[self.path]
                assert index < len(plan), f"unexpected extra probe for {self.path}"
                response = plan[index]
                hits[self.path] += 1
            if response == "timeout":
                release_timeouts.wait()
                return
            if response == "disconnect":
                self.connection.shutdown(socket.SHUT_RDWR)
                return
            self.send_response(response)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, *args):
            pass

    class FaultServer(ThreadingHTTPServer):
        # Accept a full wave of concurrent probes even before the server thread
        # gets scheduled. Only the handler should introduce transport faults.
        request_queue_size = 32

    try:
        server = FaultServer(("127.0.0.1", 0), Handler)
    except PermissionError:
        pytest.skip("loopback bind is unavailable")
    with server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}", plans, hits
        finally:
            release_timeouts.set()
            server.shutdown()
            thread.join()


def test_verifier_retries_real_http_faults(fault_endpoint):
    base_url, plans, hits = fault_endpoint
    probes = [path.rsplit("/", 1)[1] for path in plans if path != "/messages/rejected"]
    get, close = lostwrites.http_getter(base_url, timeout_s=0.5)
    try:
        report = lostwrites.check_ids(probes, get, retries=3, backoff_s=0)
    finally:
        close()
    assert report == {
        "checked": 8, "lost": 1, "missing": 1, "unverified": 4,
        "sample_missing": ["missing"],
        "sample_unverified": [
            ("timeout", "error: ReadTimeout"),
            ("unavailable", "status 503"),
            ("disconnect", "error: RemoteProtocolError"),
            ("ambiguous", "status 404, status 503"),
        ],
    }
    assert hits == Counter({path: len(plans[path]) for path in plans if path != "/messages/rejected"})


def test_all_rejected_load_traffic_fails_without_thresholds(fault_endpoint):
    base_url, _, _ = fault_endpoint
    get, close = lostwrites.http_getter(base_url)
    try:
        status = get("rejected")
    finally:
        close()
    assert status == 401
    raw = Raw(t0_ms=0, records=[{"n": "get", "t": 100, "s": status, "d": 1, "ok": status == 200}])
    spec = LoadSpec(Path("."), "unused.js", rate=1, duration_s=1, warmup_s=0, mix={"get": 1})
    result = analyse(raw, spec, [], chaos_on=False)
    assert not result["thresholds_met"]
    assert not result["near_miss"]
    assert result["checks"][0]["name"] == "steady_successful_requests"


def test_verifier_setup_failure_is_reported():
    def unavailable():
        raise TimeoutError("stack health probe timed out")

    def endpoint():
        pytest.fail("reads should wait for a healthy stack")

    report = lostwrites.verify_ids([1, 2], unavailable, endpoint)
    assert (report["checked"], report["lost"], report["unverified"]) == (0, 0, 2)
    assert report["verification_error"] == "TimeoutError: stack health probe timed out"
