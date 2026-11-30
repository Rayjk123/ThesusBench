"""Fake messages app implementing tests/grader/fixtures/samplepack's contract.

Switchable bugs (``FakeState.bugs``):

wrong_status     valid creates get a documented 400 instead of 201   -> assertion
extra_field      messages carry an undocumented ``internal_score``   -> contract
missing_field    messages lack the required ``created_at``           -> contract
missing_header   201 responses lack the required ``Location`` header -> contract
stack_trace_500  malformed JSON gives a 500 with a Python traceback  -> assertion (leak detector)
slow             GET /messages/{id} takes 3 s                        -> timeout
"""
from __future__ import annotations

import asyncio
import json
import threading
import time
import traceback
from datetime import UTC, datetime

from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, PlainTextResponse
from starlette.routing import Route

BUGS = {"wrong_status", "extra_field", "missing_field", "missing_header", "stack_trace_500", "slow"}


def iso(ms: int) -> str:
    dt = datetime.fromtimestamp(ms / 1000, tz=UTC)
    return dt.strftime("%Y-%m-%dT%H:%M:%S.") + f"{ms % 1000:03d}Z"


def parse_iso(s: str) -> int:
    dt = datetime.strptime(s, "%Y-%m-%dT%H:%M:%S.%fZ").replace(tzinfo=UTC)
    return int(dt.timestamp() * 1000)


class FakeClock:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.reset()

    def reset(self) -> None:
        self.frozen_at: int | None = None
        self.offset_ms = 0

    def now_ms(self) -> int:
        with self.lock:
            if self.frozen_at is not None:
                return self.frozen_at
            return int(time.time() * 1000) + self.offset_ms

    def freeze(self, at: str | None) -> None:
        cur = self.now_ms()
        with self.lock:
            self.frozen_at = parse_iso(at) if at else cur

    def advance(self, ms: int) -> None:
        with self.lock:
            if self.frozen_at is not None:
                self.frozen_at += ms
            else:
                self.offset_ms += ms

    def resume(self) -> None:
        with self.lock:
            if self.frozen_at is not None:
                self.offset_ms = self.frozen_at - int(time.time() * 1000)
                self.frozen_at = None

    def state(self) -> dict:
        n = self.now_ms()
        return {"frozen": self.frozen_at is not None, "now": iso(n), "offset_ms": self.offset_ms}


class FakeState:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.clock = FakeClock()
        self.bugs: set[str] = set()
        self.stage = 3
        self.events: list[dict] = []
        self.clear()

    def clear(self) -> None:
        with self.lock:
            self.messages: dict[int, dict] = {}
            self.next_id = 1

    def reset_all(self) -> None:
        self.clear()
        self.clock.reset()
        self.bugs = set()
        self.stage = 3
        self.events = []


def make_app(state: FakeState) -> Starlette:
    def render(m: dict) -> dict:
        out = dict(m)
        if "extra_field" in state.bugs:
            out["internal_score"] = 0.5
        if "missing_field" in state.bugs:
            out.pop("created_at", None)
        return out

    def err(status: int, msg: str) -> JSONResponse:
        return JSONResponse({"error": msg}, status_code=status)

    async def healthz(request: Request):
        return JSONResponse({"status": "ok"})

    async def create(request: Request):
        raw = await request.body()
        try:
            data = json.loads(raw)
        except ValueError:
            if "stack_trace_500" in state.bugs:
                return PlainTextResponse(
                    "Internal Server Error\n" + "".join(traceback.format_stack(limit=4))
                    + 'Traceback (most recent call last):\n  File "/app/main.py", line 42, in create\n'
                    "json.decoder.JSONDecodeError: Expecting value", status_code=500)
            return err(400, "malformed JSON")
        if not isinstance(data, dict) or not isinstance(data.get("body"), str):
            return err(400, "body must be a string")
        body = data["body"]
        if not (1 <= len(body) <= 280):
            return err(400, "body must be 1 to 280 characters")
        if "wrong_status" in state.bugs:
            return err(400, "nope")
        with state.lock:
            mid = state.next_id
            state.next_id += 1
            m = {"id": mid, "body": body, "created_at": iso(state.clock.now_ms())}
            state.messages[mid] = m
        headers = {} if "missing_header" in state.bugs else {"Location": f"/messages/{mid}"}
        return JSONResponse(render(m), status_code=201, headers=headers)

    async def get_one(request: Request):
        if "slow" in state.bugs:
            await asyncio.sleep(3)
        try:
            mid = int(request.path_params["id"])
        except ValueError:
            return err(404, "not found")
        m = state.messages.get(mid)
        if m is None:
            return err(404, "not found")
        return JSONResponse(render(m))

    async def list_(request: Request):
        q = request.query_params
        try:
            limit = int(q.get("limit", "20"))
            offset = int(q.get("offset", "0"))
        except ValueError:
            return err(400, "bad integer")
        if not 1 <= limit <= 100:
            return err(400, "limit must be 1 to 100")
        if "offset" in q and state.stage >= 4:
            return err(400, "offset paging was removed; use cursor")
        if not 0 <= offset <= 10000:
            return err(400, "offset must be 0 to 10000")
        with state.lock:
            ms = sorted(state.messages.values(), key=lambda m: m["id"], reverse=True)
        if state.stage >= 4 and q.get("cursor"):
            try:
                c = int(q["cursor"])
            except ValueError:
                return err(400, "bad cursor")
            ms = [m for m in ms if m["id"] < c]
            offset = 0
        page = ms[offset: offset + limit]
        more = len(ms) > offset + limit
        out: dict = {"items": [render(m) for m in page]}
        if state.stage == 3:
            out["next"] = f"/messages?limit={limit}&offset={offset + limit}" if more else None
        elif state.stage >= 4:
            out["next"] = str(page[-1]["id"]) if more and page else None
        return JSONResponse(out)

    async def fake_restore(request: Request):
        state.clear()
        state.events.append({"event": "restore", **(await request.json())})
        return JSONResponse({"ok": True})

    async def fake_event(request: Request):
        state.events.append(await request.json())
        return JSONResponse({"ok": True})

    return Starlette(routes=[
        Route("/healthz", healthz),
        Route("/messages", create, methods=["POST"]),
        Route("/messages", list_, methods=["GET"]),
        Route("/messages/{id}", get_one, methods=["GET"]),
        Route("/__fake/restore", fake_restore, methods=["POST"]),
        Route("/__fake/event", fake_event, methods=["POST"]),
    ])


def make_clock_app(state: FakeState) -> Starlette:
    clock = state.clock

    async def freeze(request: Request):
        body = await request.json()
        clock.freeze(body.get("at"))
        return JSONResponse(clock.state())

    async def advance(request: Request):
        ms = int((await request.json())["ms"])
        if ms < 0:
            return JSONResponse({"error": "negative"}, status_code=400)
        clock.advance(ms)
        return JSONResponse(clock.state())

    async def resume(request: Request):
        clock.resume()
        return JSONResponse(clock.state())

    async def reset(request: Request):
        clock.reset()
        return JSONResponse(clock.state())

    async def st(request: Request):
        return JSONResponse(clock.state())

    return Starlette(routes=[
        Route("/admin/freeze", freeze, methods=["POST"]),
        Route("/admin/advance", advance, methods=["POST"]),
        Route("/admin/resume", resume, methods=["POST"]),
        Route("/admin/reset", reset, methods=["POST"]),
        Route("/admin/state", st, methods=["GET"]),
    ])
