"""A fake model API for tests: answers Anthropic Messages (streamed or not, plus
count_tokens) and OpenAI Responses / Chat Completions with fixed usage numbers.

It records one JSON line per request in $FAKE_LOG: method, path, model, stream flag,
which credential header arrived and a short sha256 of its value (never the value), the
anthropic-beta header, and the request body (fake runs only: the body is what a
host-mode check inspects for leaked user instructions).

Run: python fakeupstream.py  (PORT, FAKE_LOG, FAKE_INPUT, FAKE_OUTPUT, FAKE_CACHE_READ,
FAKE_CACHE_WRITE, FAKE_TEXT)
"""
from __future__ import annotations

import hashlib
import json
import os
import time

from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response, StreamingResponse
from starlette.routing import Route


def _n(name: str, default: int) -> int:
    return int(os.environ.get(name, default))


def usage() -> dict:
    return {"input": _n("FAKE_INPUT", 21), "output": _n("FAKE_OUTPUT", 7),
            "cache_read": _n("FAKE_CACHE_READ", 100), "cache_write": _n("FAKE_CACHE_WRITE", 40)}


def _h(v: str | None) -> str | None:
    return hashlib.sha256(v.encode()).hexdigest()[:12] if v else None


def _record(request: Request, body: bytes, extra: dict) -> None:
    path = os.environ.get("FAKE_LOG")
    if not path:
        return
    auth = request.headers.get("authorization")
    rec = {
        "ts": time.time(), "method": request.method, "path": request.url.path, "query": request.url.query,
        "x_api_key_sha": _h(request.headers.get("x-api-key")),
        "bearer_sha": _h(auth[7:]) if auth and auth.lower().startswith("bearer ") else None,
        "anthropic_beta": request.headers.get("anthropic-beta"),
        "header_names": sorted(request.headers.keys()),
        "body": body.decode("utf-8", "replace"), **extra,
    }
    with open(path, "a") as f:
        f.write(json.dumps(rec) + "\n")


def _sse(events: list[tuple[str | None, dict]]):
    async def gen():
        for name, data in events:
            if name:
                yield f"event: {name}\n".encode()
            yield f"data: {json.dumps(data)}\n\n".encode()
    return gen()


async def messages(request: Request) -> Response:
    body = await request.body()
    try:
        j = json.loads(body or b"{}")
    except ValueError:
        j = {}
    model = j.get("model", "claude-haiku-5-5")
    stream = bool(j.get("stream"))
    _record(request, body, {"model": model, "stream": stream})
    u = usage()
    text = os.environ.get("FAKE_TEXT", "OK")
    au = {"input_tokens": u["input"], "cache_read_input_tokens": u["cache_read"],
          "cache_creation_input_tokens": u["cache_write"],
          "cache_creation": {"ephemeral_5m_input_tokens": u["cache_write"], "ephemeral_1h_input_tokens": 0}}
    msg_id = f"msg_fake_{int(time.time() * 1000)}"
    if not stream:
        return JSONResponse({"id": msg_id, "type": "message", "role": "assistant", "model": model,
                             "content": [{"type": "text", "text": text}], "stop_reason": "end_turn",
                             "stop_sequence": None, "usage": {**au, "output_tokens": u["output"]}})
    events = [
        ("message_start", {"type": "message_start", "message": {
            "id": msg_id, "type": "message", "role": "assistant", "model": model, "content": [],
            "stop_reason": None, "stop_sequence": None, "usage": {**au, "output_tokens": 1}}}),
        ("content_block_start", {"type": "content_block_start", "index": 0,
                                 "content_block": {"type": "text", "text": ""}}),
        ("content_block_delta", {"type": "content_block_delta", "index": 0,
                                 "delta": {"type": "text_delta", "text": text}}),
        ("content_block_stop", {"type": "content_block_stop", "index": 0}),
        ("message_delta", {"type": "message_delta", "delta": {"stop_reason": "end_turn", "stop_sequence": None},
                           "usage": {"output_tokens": u["output"]}}),
        ("message_stop", {"type": "message_stop"}),
    ]
    return StreamingResponse(_sse(events), media_type="text/event-stream")


async def count_tokens(request: Request) -> Response:
    body = await request.body()
    _record(request, body, {})
    return JSONResponse({"input_tokens": usage()["input"]})


async def responses(request: Request) -> Response:
    body = await request.body()
    try:
        j = json.loads(body or b"{}")
    except ValueError:
        j = {}
    model = j.get("model", "gpt-6-luna")
    _record(request, body, {"model": model, "stream": bool(j.get("stream"))})
    u = usage()
    ou = {"input_tokens": u["input"] + u["cache_read"], "input_tokens_details": {"cached_tokens": u["cache_read"]},
          "output_tokens": u["output"], "total_tokens": u["input"] + u["cache_read"] + u["output"]}
    resp = {"id": "resp_fake", "object": "response", "model": model, "status": "completed",
            "output": [{"type": "message", "id": "msg_fake", "role": "assistant", "status": "completed",
                        "content": [{"type": "output_text", "text": "OK", "annotations": []}]}],
            "usage": ou}
    if not j.get("stream"):
        return JSONResponse(resp)
    events = [("response.created", {"type": "response.created", "response": {**resp, "status": "in_progress",
                                                                              "output": [], "usage": None}}),
              ("response.output_text.delta", {"type": "response.output_text.delta", "delta": "OK"}),
              ("response.completed", {"type": "response.completed", "response": resp})]
    return StreamingResponse(_sse(events), media_type="text/event-stream")


async def chat(request: Request) -> Response:
    body = await request.body()
    j = json.loads(body or b"{}")
    _record(request, body, {"model": j.get("model")})
    u = usage()
    cu = {"prompt_tokens": u["input"] + u["cache_read"], "completion_tokens": u["output"],
          "prompt_tokens_details": {"cached_tokens": u["cache_read"]}}
    return JSONResponse({"id": "chatcmpl_fake", "object": "chat.completion", "model": j.get("model"),
                         "choices": [{"index": 0, "message": {"role": "assistant", "content": "OK"},
                                      "finish_reason": "stop"}], "usage": cu})


async def other(request: Request) -> Response:
    body = await request.body()
    _record(request, body, {})
    return JSONResponse({"type": "error", "error": {"type": "not_found_error", "message": "fake: no such path"}},
                        status_code=404)


app = Starlette(routes=[
    Route("/v1/messages", messages, methods=["POST"]),
    Route("/v1/messages/count_tokens", count_tokens, methods=["POST"]),
    Route("/v1/responses", responses, methods=["POST"]),
    Route("/v1/chat/completions", chat, methods=["POST"]),
    Route("/{p:path}", other, methods=["GET", "POST", "PUT", "DELETE", "PATCH", "HEAD"]),
])

if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="0.0.0.0", port=int(os.environ.get("PORT", "9000")), log_level="warning")
