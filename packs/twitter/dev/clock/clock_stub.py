"""TEMPORARY dev-rig clock stub (CONTRACTS.md section 4). The env session's clock replaces it.

Public API on :7000 (GET /now). Admin API on :7001 (freeze, advance, resume, reset, state).
Standard library only.
"""
import json
import threading
import time
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
_lock = threading.Lock()
_state = {"offset_ms": 0, "frozen_ms": None}


def _real_ms() -> int:
    return time.time_ns() // 1_000_000


def _now_ms() -> int:
    with _lock:
        if _state["frozen_ms"] is not None:
            return _state["frozen_ms"]
        return _real_ms() + _state["offset_ms"]


def _iso(ms: int) -> str:
    dt = EPOCH + timedelta(milliseconds=ms)
    return dt.strftime("%Y-%m-%dT%H:%M:%S.") + f"{ms % 1000:03d}Z"


def _parse_iso(s: str) -> int:
    dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
    return int((dt - EPOCH) / timedelta(milliseconds=1))


class Handler(BaseHTTPRequestHandler):
    admin = False

    def log_message(self, *args):  # quiet
        pass

    def _send(self, status, payload):
        body = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _json(self):
        n = int(self.headers.get("Content-Length") or 0)
        return json.loads(self.rfile.read(n) or b"{}") if n else {}

    def do_GET(self):
        if self.path == "/now":
            ms = _now_ms()
            return self._send(200, {"now": _iso(ms), "epoch_ms": ms})
        if self.admin and self.path == "/admin/state":
            with _lock:
                frozen = _state["frozen_ms"] is not None
                off = _state["offset_ms"]
            return self._send(200, {"frozen": frozen, "now": _iso(_now_ms()), "offset_ms": off})
        self._send(404, {"error": "not found"})

    def do_POST(self):
        if not self.admin:
            return self._send(404, {"error": "not found"})
        try:
            data = self._json()
        except ValueError:
            return self._send(400, {"error": "bad json"})
        with _lock:
            real = _real_ms()
            cur = _state["frozen_ms"] if _state["frozen_ms"] is not None else real + _state["offset_ms"]
            if self.path == "/admin/freeze":
                at = data.get("at")
                _state["frozen_ms"] = cur if at is None else _parse_iso(at)
            elif self.path == "/admin/advance":
                ms = int(data.get("ms", 0))
                if ms < 0:
                    return self._send(400, {"error": "ms must be >= 0"})
                if _state["frozen_ms"] is not None:
                    _state["frozen_ms"] += ms
                else:
                    _state["offset_ms"] += ms
            elif self.path == "/admin/resume":
                if _state["frozen_ms"] is not None:
                    _state["offset_ms"] = _state["frozen_ms"] - real
                    _state["frozen_ms"] = None
            elif self.path == "/admin/reset":
                _state["offset_ms"], _state["frozen_ms"] = 0, None
            else:
                return self._send(404, {"error": "not found"})
        return self._send(200, {"ok": True})


class AdminHandler(Handler):
    admin = True


if __name__ == "__main__":
    pub = ThreadingHTTPServer(("0.0.0.0", 7000), Handler)
    adm = ThreadingHTTPServer(("0.0.0.0", 7001), AdminHandler)
    threading.Thread(target=adm.serve_forever, daemon=True).start()
    pub.serve_forever()
