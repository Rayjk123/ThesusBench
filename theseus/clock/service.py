"""Clock service (CONTRACTS.md section 4).

Public API on 7000 (`GET /now`), admin API on 7001. Both run in one process and share
one `Clock`. This module depends only on Starlette and uvicorn so the Docker image can
copy it alone.

Admin access control: when `CLOCK_ADMIN_TOKEN` is set, every admin call must carry
`X-Clock-Admin-Token: <token>` or gets 403. Inside a stack the token is known only to
the clock and the stack's gateway, which injects it on the host-published admin port.
So a container on the stack network that reaches `clock:7001` is refused.
"""
from __future__ import annotations

import asyncio
import hmac
import os
import threading
import time
from datetime import datetime, timezone

from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route


def format_ms(ms: int) -> str:
    dt = datetime.fromtimestamp(ms / 1000, tz=timezone.utc)
    return dt.strftime("%Y-%m-%dT%H:%M:%S.") + f"{ms % 1000:03d}Z"


def parse_iso(s: str) -> int:
    """RFC 3339 -> epoch ms. A missing offset is read as UTC."""
    if not isinstance(s, str):
        raise ValueError("timestamp must be a string")
    t = s.strip()
    if t.endswith(("Z", "z")):
        t = t[:-1] + "+00:00"
    dt = datetime.fromisoformat(t)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return round(dt.timestamp() * 1000)


class Clock:
    """Virtual clock.

    Running time is `real + offset`, where `real` comes from a monotonic source
    anchored to wall time at start (and at `reset`), so wall-clock steps on the host
    can't move it backwards. Every value handed out is also clamped to be >= the last
    one, so time never goes backwards except through `reset` or an explicit
    `freeze(at=...)`, which is a deliberate set.
    """

    def __init__(self, wall_ms=None, mono_ms=None):
        self._wall = wall_ms or (lambda: time.time_ns() // 1_000_000)
        self._mono = mono_ms or (lambda: time.monotonic_ns() // 1_000_000)
        self._lock = threading.Lock()
        self._reset_locked()

    def _reset_locked(self) -> None:
        self._anchor_wall = self._wall()
        self._anchor_mono = self._mono()
        self._offset = 0
        self._frozen_at: int | None = None
        self._last = 0

    def _real(self) -> int:
        return self._anchor_wall + (self._mono() - self._anchor_mono)

    def _now_locked(self) -> int:
        v = self._frozen_at if self._frozen_at is not None else self._real() + self._offset
        if v < self._last:
            v = self._last
        self._last = v
        return v

    # public
    def now_ms(self) -> int:
        with self._lock:
            return self._now_locked()

    # admin
    def freeze(self, at_ms: int | None = None) -> None:
        with self._lock:
            if at_ms is None:
                self._frozen_at = self._now_locked()
            else:
                self._frozen_at = at_ms
                self._last = at_ms  # explicit set: the new floor
            self._offset = self._frozen_at - self._real()

    def advance(self, ms: int) -> None:
        if ms < 0:
            raise ValueError("ms must be >= 0")
        with self._lock:
            cur = self._now_locked()
            if self._frozen_at is not None:
                self._frozen_at = cur + ms
            else:
                self._offset = cur + ms - self._real()
            self._last = cur + ms

    def resume(self) -> None:
        with self._lock:
            if self._frozen_at is None:
                return
            cur = self._now_locked()
            self._frozen_at = None
            self._offset = cur - self._real()

    def reset(self) -> None:
        with self._lock:
            self._reset_locked()

    def state(self) -> dict:
        with self._lock:
            now = self._now_locked()
            return {
                "frozen": self._frozen_at is not None,
                "now": format_ms(now),
                "offset_ms": now - self._real(),
            }


def _now_body(clock: Clock) -> dict:
    ms = clock.now_ms()
    return {"now": format_ms(ms), "epoch_ms": ms}


def make_public_app(clock: Clock) -> Starlette:
    async def now(request: Request):
        return JSONResponse(_now_body(clock), headers={"Cache-Control": "no-store"})

    async def healthz(request: Request):
        return JSONResponse({"status": "ok"})

    return Starlette(routes=[Route("/now", now), Route("/healthz", healthz)])


def make_admin_app(clock: Clock, token: str | None = None) -> Starlette:
    def denied(request: Request):
        if not token:
            return None
        got = request.headers.get("x-clock-admin-token", "")
        if not hmac.compare_digest(got.encode(), token.encode()):
            return JSONResponse({"error": "forbidden"}, status_code=403)
        return None

    async def body(request: Request) -> dict:
        raw = await request.body()
        if not raw.strip():
            return {}
        import json

        data = json.loads(raw)
        if not isinstance(data, dict):
            raise ValueError("body must be a JSON object")
        return data

    def bad(msg: str):
        return JSONResponse({"error": msg}, status_code=400)

    async def freeze(request: Request):
        if (r := denied(request)) is not None:
            return r
        try:
            data = await body(request)
            at = data.get("at")
            clock.freeze(None if at is None else parse_iso(at))
        except (ValueError, TypeError) as e:
            return bad(str(e))
        return JSONResponse(clock.state())

    async def advance(request: Request):
        if (r := denied(request)) is not None:
            return r
        try:
            data = await body(request)
            ms = data.get("ms")
            if isinstance(ms, bool) or not isinstance(ms, int):
                if isinstance(ms, float) and ms.is_integer():
                    ms = int(ms)
                else:
                    return bad("ms must be an integer")
            clock.advance(ms)
        except (ValueError, TypeError) as e:
            return bad(str(e))
        return JSONResponse(clock.state())

    async def resume(request: Request):
        if (r := denied(request)) is not None:
            return r
        clock.resume()
        return JSONResponse(clock.state())

    async def reset(request: Request):
        if (r := denied(request)) is not None:
            return r
        clock.reset()
        return JSONResponse(clock.state())

    async def state(request: Request):
        if (r := denied(request)) is not None:
            return r
        return JSONResponse(clock.state())

    async def healthz(request: Request):
        return JSONResponse({"status": "ok"})

    return Starlette(
        routes=[
            Route("/admin/freeze", freeze, methods=["POST"]),
            Route("/admin/advance", advance, methods=["POST"]),
            Route("/admin/resume", resume, methods=["POST"]),
            Route("/admin/reset", reset, methods=["POST"]),
            Route("/admin/state", state, methods=["GET"]),
            Route("/healthz", healthz),
        ]
    )


async def serve(public_port: int = 7000, admin_port: int = 7001) -> None:
    import uvicorn

    clock = Clock()
    token = os.environ.get("CLOCK_ADMIN_TOKEN") or None
    servers = [
        uvicorn.Server(uvicorn.Config(make_public_app(clock), host="0.0.0.0", port=public_port,
                                      log_level="warning", access_log=False)),
        uvicorn.Server(uvicorn.Config(make_admin_app(clock, token), host="0.0.0.0", port=admin_port,
                                      log_level="info")),
    ]
    await asyncio.gather(*(s.serve() for s in servers))


def main() -> None:
    asyncio.run(serve(int(os.environ.get("CLOCK_PORT", 7000)),
                      int(os.environ.get("CLOCK_ADMIN_PORT", 7001))))


if __name__ == "__main__":
    main()
