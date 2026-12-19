"""TheseusBench model proxy (R6): the agent's only route to a model.

One container per stage, on the working stack's app network as `model-proxy:8090`
plus one egress network of its own. It

* forwards every request under ALLOWED_PREFIXES to one fixed upstream (the profile's
  model API host); nothing else is reachable through it (no CONNECT, no absolute URLs);
* drops whatever credential the agent sent and adds the real one, read once from
  CRED_FILE (a tmpfs the harness fills through `docker exec -i`, so the value is never
  in the container's env, `docker inspect`, argv or on disk);
* streams responses through unchanged and meters usage from every response, streamed
  (SSE) or not, into OUT_DIR/meter.jsonl, priced from the pinned table in PRICES_JSON;
* refuses every request once the token or dollar budget is spent and writes
  OUT_DIR/budget.json so the orchestrator can freeze the stage;
* logs metadata only (method, path, status, model, tokens, latency). Never headers or
  bodies.

Config (environment, none of it secret):
  PROVIDER        anthropic | openai
  UPSTREAM        e.g. https://api.anthropic.com (tests point it at a fake)
  CRED_KIND       api_key | subscription_token
  CRED_FILE       default /run/theseus-cred/credential
  PRICES_JSON     {"<model>": {"input":..,"output":..,"cache_read":..,...}, ...}
  BUDGET_TOKENS   optional int (input + cache_read + cache_write + output, cumulative)
  BUDGET_USD      optional float
  OUT_DIR         default /out
  LOCAL_MODEL     pin local requests to this model and POST /v1/responses
  LOCAL_CHAT      1 selects POST /v1/chat/completions instead for Keel
  ALLOWED_PREFIXES comma list, default "/v1/"
  OAUTH_BETA      anthropic-beta value added for subscription tokens (default oauth-2025-04-20)
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response, StreamingResponse
from starlette.routing import Route

HOP = {"connection", "keep-alive", "proxy-authenticate", "proxy-authorization", "te", "trailer", "trailers",
       "transfer-encoding", "upgrade", "host", "content-length"}
# Request headers never forwarded: every credential-bearing header the agent could send,
# plus encodings we want to parse (we ask upstream for identity bodies).
DROP_REQ = HOP | {"authorization", "x-api-key", "api-key", "cookie", "accept-encoding", "openai-organization",
                  "openai-project", "x-forwarded-for", "x-forwarded-host", "x-forwarded-proto", "forwarded",
                  "x-real-ip"}
DROP_RESP = HOP | {"content-encoding", "set-cookie", "anthropic-organization-id", "openai-organization",
                   "openai-project"}


@dataclass
class Config:
    provider: str = "anthropic"
    upstream: str = "https://api.anthropic.com"
    cred_kind: str = "api_key"
    cred_file: Path = Path("/run/theseus-cred/credential")
    prices: dict[str, dict[str, Any]] = field(default_factory=dict)
    budget_tokens: int | None = None
    budget_usd: float | None = None
    out_dir: Path = Path("/out")
    allowed_prefixes: tuple[str, ...] = ("/v1/",)
    oauth_beta: str = "oauth-2025-04-20"
    local_model: str | None = None
    local_chat: bool = False

    @classmethod
    def from_env(cls, env: dict[str, str] | None = None) -> "Config":
        e = dict(os.environ if env is None else env)
        bt = e.get("BUDGET_TOKENS") or None
        bu = e.get("BUDGET_USD") or None
        return cls(
            provider=e.get("PROVIDER", "anthropic"),
            upstream=e.get("UPSTREAM", "https://api.anthropic.com").rstrip("/"),
            cred_kind=e.get("CRED_KIND", "api_key"),
            cred_file=Path(e.get("CRED_FILE", "/run/theseus-cred/credential")),
            prices=json.loads(e.get("PRICES_JSON") or "{}"),
            budget_tokens=int(bt) if bt else None,
            budget_usd=float(bu) if bu else None,
            out_dir=Path(e.get("OUT_DIR", "/out")),
            allowed_prefixes=tuple(p for p in e.get("ALLOWED_PREFIXES", "/v1/").split(",") if p),
            oauth_beta=e.get("OAUTH_BETA", "oauth-2025-04-20").strip(),
            local_model=e.get("LOCAL_MODEL"),
            local_chat=e.get("LOCAL_CHAT") == "1",
        )


# ----------------------------------------------------------------------------- pricing
def price_for(prices: dict[str, dict[str, Any]], model: str | None) -> dict[str, Any] | None:
    if not model:
        return None
    if model in prices:
        return prices[model]
    best = None
    for k in prices:
        if model.startswith(k) and (best is None or len(k) > len(best)):
            best = k
    return prices[best] if best else None


def cost_usd(p: dict[str, Any] | None, u: dict[str, int]) -> float | None:
    if p is None:
        return None
    lp = p.get("long_prompt")
    prompt = u["input"] + u["cache_read"] + u["cache_write"]
    if lp and prompt > lp["over_tokens"]:
        p = {**p, **{k: v for k, v in lp.items() if k != "over_tokens"}}
    w5 = u.get("cache_write_5m", u["cache_write"] - u.get("cache_write_1h", 0))
    w1 = u.get("cache_write_1h", 0)
    usd = (u["input"] * p["input"] + u["output"] * p["output"]
           + u["cache_read"] * p.get("cache_read", p["input"])
           + w5 * p.get("cache_write_5m", p["input"]) + w1 * p.get("cache_write_1h", p["input"])) / 1e6
    return round(usd, 8)


# ----------------------------------------------------------------------------- usage parsing
def _zero() -> dict[str, int]:
    return {"input": 0, "output": 0, "cache_read": 0, "cache_write": 0, "cache_write_5m": 0, "cache_write_1h": 0}


def anthropic_usage(u: dict[str, Any], into: dict[str, int]) -> None:
    """Fold one Anthropic usage object into `into` (later values win: message_delta
    carries cumulative counts)."""
    if u.get("input_tokens") is not None:
        into["input"] = int(u["input_tokens"])
    if u.get("output_tokens") is not None:
        into["output"] = int(u["output_tokens"])
    if u.get("cache_read_input_tokens") is not None:
        into["cache_read"] = int(u["cache_read_input_tokens"])
    cc = u.get("cache_creation")
    if isinstance(cc, dict):
        into["cache_write_5m"] = int(cc.get("ephemeral_5m_input_tokens") or 0)
        into["cache_write_1h"] = int(cc.get("ephemeral_1h_input_tokens") or 0)
    if u.get("cache_creation_input_tokens") is not None:
        into["cache_write"] = int(u["cache_creation_input_tokens"])
        if not isinstance(cc, dict):
            into["cache_write_5m"], into["cache_write_1h"] = into["cache_write"], 0


def openai_usage(u: dict[str, Any], into: dict[str, int]) -> None:
    """Responses API (input_tokens/output_tokens) or Chat Completions
    (prompt_tokens/completion_tokens). Cached tokens are part of the input count there."""
    inp = u.get("input_tokens", u.get("prompt_tokens"))
    out = u.get("output_tokens", u.get("completion_tokens"))
    det = u.get("input_tokens_details") or u.get("prompt_tokens_details") or {}
    cached = int(det.get("cached_tokens") or 0)
    if inp is not None:
        into["input"] = max(int(inp) - cached, 0)
        into["cache_read"] = cached
    if out is not None:
        into["output"] = int(out)


class UsageTracker:
    """Incremental parser for one response body (SSE or JSON)."""

    def __init__(self, provider: str):
        self.provider = provider
        self.usage = _zero()
        self.model: str | None = None
        self.seen = False
        self._buf = b""
        self._json_body = bytearray()
        self.sse = False

    def feed(self, chunk: bytes) -> None:
        if self.sse:
            self._buf += chunk
            while b"\n" in self._buf:
                line, self._buf = self._buf.split(b"\n", 1)
                self._line(line.rstrip(b"\r"))
        elif len(self._json_body) < 64 * 1024 * 1024:
            self._json_body += chunk

    def _line(self, line: bytes) -> None:
        if not line.startswith(b"data:"):
            return
        data = line[5:].strip()
        if not data or data == b"[DONE]":
            return
        try:
            obj = json.loads(data)
        except ValueError:
            return
        self._event(obj)

    def _event(self, obj: Any) -> None:
        if not isinstance(obj, dict):
            return
        if self.provider == "anthropic":
            t = obj.get("type")
            if t == "message_start":
                msg = obj.get("message") or {}
                self.model = msg.get("model") or self.model
                if isinstance(msg.get("usage"), dict):
                    anthropic_usage(msg["usage"], self.usage)
                    self.seen = True
            elif t == "message_delta" and isinstance(obj.get("usage"), dict):
                anthropic_usage(obj["usage"], self.usage)
                self.seen = True
            elif t == "message" or ("usage" in obj and "content" in obj):  # non-streamed
                self.model = obj.get("model") or self.model
                if isinstance(obj.get("usage"), dict):
                    anthropic_usage(obj["usage"], self.usage)
                    self.seen = True
        else:
            src = obj.get("response") if isinstance(obj.get("response"), dict) else obj
            self.model = src.get("model") or self.model
            if isinstance(src.get("usage"), dict):
                openai_usage(src["usage"], self.usage)
                self.seen = True

    def finish(self) -> None:
        if self.sse:
            if self._buf:
                self._line(self._buf.rstrip(b"\r"))
                self._buf = b""
        elif self._json_body:
            try:
                self._event(json.loads(bytes(self._json_body)))
            except ValueError:
                pass


# ----------------------------------------------------------------------------- state
class Meter:
    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.tokens = 0
        self.usd = 0.0
        self.requests = 0
        self.refused = 0
        self.exhausted_reason: str | None = None
        cfg.out_dir.mkdir(parents=True, exist_ok=True)
        self.path = cfg.out_dir / "meter.jsonl"
        if self.path.exists():  # proxy restarted mid-stage: keep counting from where it was
            for line in self.path.read_text().splitlines():
                try:
                    r = json.loads(line)
                except ValueError:
                    continue
                self.tokens += sum(int(r.get(k) or 0) for k in ("input", "output", "cache_read", "cache_write"))
                self.usd += float(r.get("usd") or 0)
        self._check()

    def _check(self) -> None:
        if self.exhausted_reason:
            return
        c = self.cfg
        if c.budget_tokens is not None and self.tokens >= c.budget_tokens:
            self.exhausted_reason = f"token budget spent ({self.tokens} >= {c.budget_tokens})"
        elif c.budget_usd is not None and self.usd >= c.budget_usd:
            self.exhausted_reason = f"dollar budget spent ({self.usd:.4f} >= {c.budget_usd})"
        if self.exhausted_reason:
            (c.out_dir / "budget.json").write_text(json.dumps({
                "exhausted": True, "reason": self.exhausted_reason, "tokens": self.tokens,
                "usd": round(self.usd, 6), "ts": time.time()}) + "\n")

    def record(self, rec: dict[str, Any]) -> None:
        self.requests += 1
        self.tokens += rec["input"] + rec["output"] + rec["cache_read"] + rec["cache_write"]
        self.usd += rec["usd"] or 0.0
        with open(self.path, "a") as f:
            f.write(json.dumps(rec) + "\n")
        self._check()


def _keel_request_allowed(body: dict[str, Any]) -> bool:
    # Keel declares function tools for execution inside the agent sandbox.
    if body.keys() - {"model", "messages", "tools", "stream", "stream_options", "reasoning_effort"}:
        return False
    tools = body.get("tools", [])
    return isinstance(tools, list) and all(
        isinstance(tool, dict) and tool.keys() == {"type", "function"}
        and tool["type"] == "function" and isinstance(tool["function"], dict)
        for tool in tools
    )


def _local_tools_allowed(tools: Any) -> bool:
    if not isinstance(tools, list):
        return False
    for tool in tools:
        if not isinstance(tool, dict):
            return False
        kind = tool.get("type")
        if kind in ("function", "custom"):
            continue
        if kind != "namespace" or not isinstance(tool.get("tools"), list):
            return False
        if any(not isinstance(child, dict) or child.get("type") not in ("function", "custom")
               for child in tool["tools"]):
            return False
    return True


def log(**kw: Any) -> None:
    sys.stdout.write(json.dumps({"ts": round(time.time(), 3), **kw}) + "\n")
    sys.stdout.flush()


def _err(status: int, kind: str, msg: str, provider: str) -> JSONResponse:
    if provider == "anthropic":
        body: dict[str, Any] = {"type": "error", "error": {"type": kind, "message": msg}}
    else:
        body = {"error": {"type": kind, "message": msg, "code": kind}}
    return JSONResponse(body, status_code=status)


def _merge_beta(existing: str | None, add: str) -> str:
    vals = [v.strip() for v in (existing or "").split(",") if v.strip()]
    if add not in vals:
        vals.append(add)
    return ",".join(vals)


# ----------------------------------------------------------------------------- app
def make_app(cfg: Config | None = None, transport: httpx.AsyncBaseTransport | None = None) -> Starlette:
    cfg = cfg or Config.from_env()
    meter = Meter(cfg)
    state: dict[str, Any] = {"cred": None}
    lock = asyncio.Lock()
    client = httpx.AsyncClient(base_url=cfg.upstream, transport=transport, follow_redirects=False,
                               timeout=httpx.Timeout(connect=30, read=900, write=120, pool=30))

    def credential() -> str | None:
        if state["cred"] is None:
            try:
                v = cfg.cred_file.read_text().strip()
            except OSError:
                return None
            state["cred"] = v or None
        return state["cred"]

    async def health(request: Request) -> Response:
        return JSONResponse({"ok": True, "credential_loaded": credential() is not None,
                             "exhausted": meter.exhausted_reason is not None})

    async def proxy(request: Request) -> Response:
        t0 = time.monotonic()
        path = request.url.path
        local_path = "/v1/chat/completions" if cfg.local_chat else "/v1/responses"
        local_path_allowed = path == local_path and request.method == "POST" and not request.url.query
        if (cfg.local_model is not None and not local_path_allowed) or not any(
            path.startswith(p) for p in cfg.allowed_prefixes
        ):
            log(method=request.method, path=path, status=404, note="path not allowed")
            return _err(404, "not_found_error", "theseus model proxy: path not allowed", cfg.provider)
        if meter.exhausted_reason:
            meter.refused += 1
            log(method=request.method, path=path, status=403, note="budget exhausted")
            return _err(403, "permission_error", f"theseus model proxy: budget exhausted: {meter.exhausted_reason}",
                        cfg.provider)
        cred = credential()
        if cred is None:
            log(method=request.method, path=path, status=503, note="no credential loaded")
            return _err(503, "api_error", "theseus model proxy: credential not loaded", cfg.provider)
        body = await request.body()
        req_model = None
        j = None
        if body and request.headers.get("content-type", "").startswith("application/json"):
            try:
                j = json.loads(body)
                req_model = j.get("model") if isinstance(j, dict) else None
            except ValueError:
                pass
        if cfg.local_model is not None:
            allowed = isinstance(j, dict) and (
                _keel_request_allowed(j) if cfg.local_chat else _local_tools_allowed(j.get("tools", []))
            )
            if req_model != cfg.local_model or not allowed:
                return _err(403, "permission_error", "Only the selected local model and client-side tools are allowed.",
                            cfg.provider)
            if cfg.local_chat:
                # Send exactly the validated object, even for duplicate JSON keys.
                body = json.dumps(j).encode()
        if req_model and cfg.budget_usd is not None and price_for(cfg.prices, req_model) is None:
            log(method=request.method, path=path, status=400, model=req_model, note="unpriced model")
            return _err(400, "invalid_request_error",
                        f"theseus model proxy: model {req_model!r} is not in the price table, so a dollar "
                        "budget can't be enforced", cfg.provider)

        headers = {k: v for k, v in request.headers.items() if k.lower() not in DROP_REQ}
        if cfg.local_model is not None:
            headers = {"content-type": "application/json"}
        headers["accept-encoding"] = "identity"
        if cfg.provider == "anthropic":
            if cfg.cred_kind == "subscription_token":
                headers["authorization"] = f"Bearer {cred}"
                if cfg.oauth_beta:
                    headers["anthropic-beta"] = _merge_beta(headers.pop("anthropic-beta", None), cfg.oauth_beta)
            else:
                headers["x-api-key"] = cred
        else:
            headers["authorization"] = f"Bearer {cred}"

        url = path + (f"?{request.url.query}" if request.url.query else "")
        try:
            up = await client.send(client.build_request(request.method, url, headers=headers, content=body),
                                   stream=True)
        except httpx.HTTPError as e:
            log(method=request.method, path=path, status=502, note=f"upstream error {type(e).__name__}")
            return _err(502, "api_error", f"theseus model proxy: upstream unreachable ({type(e).__name__})",
                        cfg.provider)

        tracker = UsageTracker(cfg.provider)
        tracker.sse = up.headers.get("content-type", "").startswith("text/event-stream")
        resp_headers = {k: v for k, v in up.headers.items() if k.lower() not in DROP_RESP}
        metered = path.rstrip("/").endswith(("/messages", "/responses", "/chat/completions", "/completions"))

        async def body_iter():
            try:
                async for chunk in up.aiter_raw():
                    if metered:
                        tracker.feed(chunk)
                    yield chunk
            finally:
                await up.aclose()
                tracker.finish()
                u = tracker.usage
                model = tracker.model or req_model
                rec = {"ts": round(time.time(), 3), "path": path, "model": model, "status": up.status_code,
                       "requested_model": req_model, "response_model": tracker.model,
                       "stream": tracker.sse, "input": u["input"], "output": u["output"],
                       "cache_read": u["cache_read"], "cache_write": u["cache_write"],
                       "usd": cost_usd(price_for(cfg.prices, model), u) if tracker.seen else 0.0,
                       "latency_ms": round((time.monotonic() - t0) * 1000), "usage_seen": tracker.seen}
                if u.get("cache_write_1h"):
                    rec["cache_write_1h"] = u["cache_write_1h"]
                if metered:
                    async with lock:
                        meter.record(rec)
                log(method=request.method, path=path, status=up.status_code, model=model,
                    input=u["input"], output=u["output"], cache_read=u["cache_read"],
                    cache_write=u["cache_write"], usd=rec["usd"], ms=rec["latency_ms"])

        return StreamingResponse(body_iter(), status_code=up.status_code, headers=resp_headers)

    routes = [Route("/_theseus/healthz", health, methods=["GET"]),
              Route("/{path:path}", proxy, methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS", "HEAD"])]
    app = Starlette(routes=routes)
    app.state.meter = meter
    app.state.cfg = cfg
    return app


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(make_app(), host="0.0.0.0", port=int(os.environ.get("PORT", "8090")), log_level="warning",
                access_log=False, server_header=False)
