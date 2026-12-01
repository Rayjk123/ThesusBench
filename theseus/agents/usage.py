"""Usage parsers for host mode (no proxy there) and for cross-checking the proxy's meter
against what the agent itself reports."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from theseus.agents.proxyctl import load_prices


def _price(prices: dict[str, Any], model: str) -> dict[str, Any] | None:
    if model in prices:
        return prices[model]
    best = max((k for k in prices if model.startswith(k)), key=len, default=None)
    return prices[best] if best else None


def _usd(p: dict[str, Any] | None, inp: int, out: int, cr: int, cw: int) -> float | None:
    if p is None:
        return None
    return (inp * p["input"] + out * p["output"] + cr * p.get("cache_read", p["input"])
            + cw * p.get("cache_write_5m", p["input"])) / 1e6


def _lines(text: str):
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("{"):
            try:
                yield json.loads(line)
            except ValueError:
                continue


def claude_result(text: str) -> dict[str, Any] | None:
    """The `result` event of Claude Code's stream-json (or its single --output-format json object)."""
    res = None
    for ev in _lines(text):
        if isinstance(ev, dict) and ev.get("type") == "result":
            res = ev
    return res


def parse_claude(text: str) -> dict[str, Any]:
    res = claude_result(text)
    if not res:
        return {}
    prices = load_prices("anthropic")
    tin = tout = 0
    usd: float | None = 0.0
    mu = res.get("modelUsage") or {}
    if mu:
        for model, u in mu.items():
            i, o = int(u.get("inputTokens") or 0), int(u.get("outputTokens") or 0)
            cr, cw = int(u.get("cacheReadInputTokens") or 0), int(u.get("cacheCreationInputTokens") or 0)
            tin += i + cr + cw
            tout += o
            c = _usd(_price(prices, model), i, o, cr, cw)
            usd = None if c is None or usd is None else usd + c
    else:
        u = res.get("usage") or {}
        tin = sum(int(u.get(k) or 0) for k in ("input_tokens", "cache_read_input_tokens",
                                                "cache_creation_input_tokens"))
        tout = int(u.get("output_tokens") or 0)
        usd = None
    return {"tokens_in": tin, "tokens_out": tout, "usd": round(usd, 6) if usd is not None else None,
            "agent_cost_usd": res.get("total_cost_usd"), "turns": res.get("num_turns")}


def parse_codex(text: str) -> dict[str, Any]:
    tin = tout = cached = 0
    seen = False
    for ev in _lines(text):
        if ev.get("type") == "turn.completed" and isinstance(ev.get("usage"), dict):
            u = ev["usage"]
            tin += int(u.get("input_tokens") or 0)
            cached += int(u.get("cached_input_tokens") or 0)
            tout += int(u.get("output_tokens") or 0)
            seen = True
    if not seen:
        return {}
    return {"tokens_in": tin, "tokens_out": tout, "cached": cached, "usd": None}


def parse(parser: str, transcript: Path, provider: str = "anthropic") -> dict[str, Any]:
    try:
        text = Path(transcript).read_text(errors="replace")
    except OSError:
        return {}
    if parser == "claude_stream_json":
        return parse_claude(text)
    if parser == "codex_json":
        return parse_codex(text)
    return {}


def reported_in_output(parser: str, text: str) -> dict[str, Any] | None:
    """What the agent says it used, in the meter's terms, for `theseus agent check`."""
    if parser == "claude_stream_json":
        res = claude_result(text)
        if not res:
            return None
        u = res.get("usage") or {}
        return {"input": u.get("input_tokens"), "cache_read": u.get("cache_read_input_tokens"),
                "cache_write": u.get("cache_creation_input_tokens"), "output": u.get("output_tokens")}
    if parser == "codex_json":
        u = parse_codex(text)
        return u or None
    return None
