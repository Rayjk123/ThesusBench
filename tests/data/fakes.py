"""In-process fakes for data tests: a Twitter app (stages 1-3) and a clock admin, over
httpx.MockTransport, sharing one theseus.clock.service.Clock."""
from __future__ import annotations

import json
import threading

import httpx

from theseus.clock.service import Clock, format_ms, parse_iso


class FakeStack:
    def __init__(self, stage: int = 1, fail_every: int = 0):
        self.stage = stage
        self.clock = Clock()
        self.msgs: dict[int, dict] = {}
        self.next_id = 1
        self.lock = threading.Lock()
        self.posts = 0
        self.fail_every = fail_every  # every Nth POST gets a 503 (exercises retries)
        self.down = False             # every app request gets 503
        self.auth = stage >= 4        # accounts: writes need a Bearer token (Twitter auth_from)
        self.users: dict[str, dict] = {}
        self.tokens: dict[str, str] = {}
        self.signups = 0

    # ---------------------------------------------------------------- app
    def _app(self, req: httpx.Request) -> httpx.Response:
        if self.down:
            return httpx.Response(503, json={"error": {"code": "internal"}})
        path, m = req.url.path, req.method
        with self.lock:
            if self.auth and path == "/users" and m == "POST":
                d = json.loads(req.content)
                if d["username"] in self.users:
                    return httpx.Response(409, json={"error": {"code": "username_taken"}})
                self.signups += 1
                u = {"id": len(self.users) + 1, "username": d["username"], "pw": d["password"]}
                self.users[d["username"]] = u
                return httpx.Response(201, json={"id": u["id"], "username": u["username"]})
            if self.auth and path == "/sessions" and m == "POST":
                d = json.loads(req.content)
                u = self.users.get(d["username"])
                if not u or u["pw"] != d["password"]:
                    return httpx.Response(401, json={"error": {"code": "invalid_credentials"}})
                tok = f"tok-{len(self.tokens)}-{u['username']}"
                self.tokens[tok] = u["username"]
                return httpx.Response(201, json={"token": tok, "expires_at": "x",
                                                 "user": {"id": u["id"], "username": u["username"]}})
            who = None
            if self.auth and m != "GET":
                h = req.headers.get("authorization", "")
                who = self.tokens.get(h[7:]) if h.startswith("Bearer ") else None
                if who is None:
                    return httpx.Response(401, json={"error": {"code": "unauthenticated"}})
            if path == "/messages" and m == "POST":
                self.posts += 1
                if self.fail_every and self.posts % self.fail_every == 0:
                    return httpx.Response(503, json={"error": {"code": "internal"}})
                body = json.loads(req.content)["body"]
                now = format_ms(self.clock.now_ms())
                msg = {"id": self.next_id, "body": body, "created_at": now, "updated_at": now}
                if who:
                    msg["author"] = {"id": self.users[who]["id"], "username": who}
                self.msgs[self.next_id] = msg
                self.next_id += 1
                return httpx.Response(201, json=msg, headers={"Location": f"/messages/{msg['id']}"})
            if path == "/messages" and m == "GET":
                if self.stage < 2:
                    return httpx.Response(405, json={"error": {"code": "method_not_allowed"}})
                limit = int(req.url.params.get("limit", 50))
                items = sorted(self.msgs.values(), key=lambda x: (x["created_at"], x["id"]), reverse=True)
                out = {"items": items[:limit]}
                if self.stage >= 3:
                    out["page"] = {"limit": limit, "offset": 0, "total": len(self.msgs)}
                return httpx.Response(200, json=out)
            if path.startswith("/messages/"):
                try:
                    mid = int(path.rsplit("/", 1)[1])
                except ValueError:
                    return httpx.Response(404, json={"error": {"code": "not_found"}})
                msg = self.msgs.get(mid)
                if msg is None:
                    return httpx.Response(404, json={"error": {"code": "not_found"}})
                if m == "GET":
                    return httpx.Response(200, json=msg)
                if m == "PATCH":
                    msg["body"] = json.loads(req.content)["body"]
                    msg["updated_at"] = format_ms(self.clock.now_ms())
                    return httpx.Response(200, json=msg)
                if m == "DELETE":
                    del self.msgs[mid]
                    return httpx.Response(204)
        return httpx.Response(404, json={"error": {"code": "not_found"}})

    def app_transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self._app)

    # ---------------------------------------------------------------- clock admin
    def _clock(self, req: httpx.Request) -> httpx.Response:
        c, path = self.clock, req.url.path
        data = json.loads(req.content) if req.content else {}
        if path == "/admin/freeze":
            at = data.get("at")
            c.freeze(None if at is None else parse_iso(at))
        elif path == "/admin/advance":
            c.advance(int(data["ms"]))
        elif path == "/admin/resume":
            c.resume()
        elif path != "/admin/state":
            return httpx.Response(404)
        return httpx.Response(200, json=c.state())

    def clock_transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self._clock)
