"""hello: answers /healthz, /now-proxy (calls the clock), /whoami, /version."""
import json
import os
import socket
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PORT = int(os.environ.get("PORT", "8000"))
CLOCK_URL = os.environ.get("CLOCK_URL", "http://clock:7000")
BROKEN = os.environ.get("BROKEN", "0") == "1"
VERSION = os.environ.get("APP_VERSION", "v1")


class H(BaseHTTPRequestHandler):
    def _send(self, code, obj):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        path = self.path.split("?")[0]
        if path == "/healthz":
            if BROKEN:
                return self._send(503, {"status": "broken"})
            return self._send(200, {"status": "ok"})
        if path == "/now-proxy":
            try:
                with urllib.request.urlopen(CLOCK_URL + "/now", timeout=3) as r:
                    return self._send(200, json.loads(r.read()))
            except Exception as e:  # noqa: BLE001
                return self._send(502, {"error": str(e)})
        if path == "/whoami":
            return self._send(200, {"host": socket.gethostname(), "replica": os.environ.get("REPLICA", ""),
                                    "version": VERSION})
        if path == "/version":
            return self._send(200, {"version": VERSION})
        return self._send(404, {"error": "not found"})

    def do_POST(self):
        if self.path == "/close-without-response":
            self.close_connection = True
            return
        return self._send(404, {"error": "not found"})

    def log_message(self, fmt, *args):
        print("%s %s" % (self.address_string(), fmt % args), flush=True)


if __name__ == "__main__":
    print(f"hello {VERSION} listening on {PORT} broken={BROKEN}", flush=True)
    ThreadingHTTPServer(("0.0.0.0", PORT), H).serve_forever()
