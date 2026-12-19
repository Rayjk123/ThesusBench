"""Model proxy (docker/model-proxy/proxy.py) against the in-process fake upstream."""
import hashlib
import json

import httpx
import pytest
from starlette.testclient import TestClient

from theseus.agents import fakeupstream
from theseus.agents.proxyctl import load_prices

FAKE_CRED = "sk-fake-credential-value-123"
SHA = hashlib.sha256(FAKE_CRED.encode()).hexdigest()[:12]


@pytest.fixture
def setup(tmp_path, monkeypatch, proxy_mod):
    log = tmp_path / "upstream.jsonl"
    monkeypatch.setenv("FAKE_LOG", str(log))
    cred = tmp_path / "cred"
    cred.write_text(FAKE_CRED + "\n")

    def make(provider="anthropic", kind="api_key", **kw):
        cfg = proxy_mod.Config(provider=provider, upstream="http://upstream", cred_kind=kind, cred_file=cred,
                               prices=load_prices(provider), out_dir=tmp_path / "out", **kw)
        app = proxy_mod.make_app(cfg, transport=httpx.ASGITransport(app=fakeupstream.app))
        return TestClient(app), cfg
    return make, log, tmp_path


def _upstream(log):
    return [json.loads(x) for x in log.read_text().splitlines()]


def _meter(tmp):
    return [json.loads(x) for x in (tmp / "out" / "meter.jsonl").read_text().splitlines()]


def test_api_key_swap_and_stream_metering(setup):
    make, log, tmp = setup
    c, _ = make()
    r = c.post("/v1/messages?beta=true", headers={"x-api-key": "theseus-proxy", "authorization": "Bearer agent",
                                                 "anthropic-version": "2023-06-01"},
               json={"model": "claude-haiku-5-5", "stream": True, "max_tokens": 5, "messages": []})
    assert r.status_code == 200
    assert "message_stop" in r.text
    up = _upstream(log)[0]
    assert up["x_api_key_sha"] == SHA and up["bearer_sha"] is None
    assert up["query"] == "beta=true"
    m = _meter(tmp)[0]
    assert (m["input"], m["output"], m["cache_read"], m["cache_write"]) == (21, 7, 100, 40)
    assert m["stream"] is True and m["model"] == "claude-haiku-5-5"
    # 21*0.10 + 7*0.50 + 100*0.01 + 40*0.125 per MTok
    assert m["usd"] == pytest.approx((21 * 0.10 + 7 * 0.50 + 100 * 0.01 + 40 * 0.125) / 1e6)
    assert FAKE_CRED not in (tmp / "out" / "meter.jsonl").read_text()


def test_subscription_token_headers(setup):
    make, log, tmp = setup
    c, _ = make(kind="subscription_token")
    r = c.post("/v1/messages", headers={"x-api-key": "theseus-proxy", "anthropic-beta": "foo-2025-01-01"},
               json={"model": "claude-haiku-5-5", "max_tokens": 5, "messages": []})
    assert r.status_code == 200
    up = _upstream(log)[0]
    assert up["bearer_sha"] == SHA and up["x_api_key_sha"] is None
    assert up["anthropic_beta"] == "foo-2025-01-01,oauth-2025-04-20"
    m = _meter(tmp)[0]
    assert m["stream"] is False and m["output"] == 7


def test_openai_responses_and_chat(setup):
    make, log, tmp = setup
    c, _ = make(provider="openai")
    r = c.post("/v1/responses", headers={"authorization": "Bearer theseus-proxy"},
               json={"model": "gpt-6-luna", "stream": True, "input": "hi"})
    assert r.status_code == 200
    r = c.post("/v1/chat/completions", json={"model": "gpt-5-mini", "messages": []})
    assert r.status_code == 200
    up = _upstream(log)
    assert all(u["bearer_sha"] == SHA for u in up)
    m = _meter(tmp)
    assert (m[0]["input"], m[0]["cache_read"], m[0]["output"]) == (21, 100, 7)
    assert m[0]["usd"] == pytest.approx((21 * 0.10 + 100 * 0.01 + 7 * 0.50) / 1e6)
    assert (m[1]["input"], m[1]["cache_read"], m[1]["output"]) == (21, 100, 7)
    assert m[0]["requested_model"] == "gpt-6-luna"
    assert m[0]["response_model"] == "gpt-6-luna"


def test_local_ollama_only_allows_pinned_model_and_responses(setup):
    make, log, tmp = setup
    model = "qwen3-coder:30b"
    c, _ = make(provider="openai", local_model=model)
    assert c.post("/v1/chat/completions", json={"model": model}).status_code == 404
    assert c.get("/v1/models").status_code == 404
    assert c.post("/v1/responses?x=1", json={"model": model}).status_code == 404
    assert c.post("/api/pull", json={"model": model}).status_code == 404
    assert c.post("/v1/responses", json={"model": "model:cloud"}).status_code == 403
    assert c.post("/v1/responses", json={"model": model, "tools": [{"type": "mcp"}]}).status_code == 403
    namespace = {"type": "namespace", "name": "local", "tools": [{"type": "mcp"}]}
    assert c.post("/v1/responses", json={"model": model, "tools": [namespace]}).status_code == 403
    assert not log.exists()
    assert c.post("/v1/responses", json={"model": model, "tools": [{**namespace, "tools": [{"type": "function"}]}]}).status_code == 200
    assert len(_upstream(log)) == 1
    assert _meter(tmp)[0]["requested_model"] == model


def test_keel_only_allows_pinned_chat_and_function_tools(setup):
    make, log, tmp = setup
    model = "qwen3-coder:30b"
    c, _ = make(provider="openai", local_model=model, local_chat=True)
    path = "/v1/chat/completions"
    body = {"model": model, "messages": []}
    assert c.get(path).status_code == 404
    for route in ("/v1/responses", "/api/pull", path + "?x=1", path + "/"):
        assert c.post(route, json=body).status_code == 404
    for fields in ({"model": "model:cloud"}, {"web_search_options": {}}, {"tools": None},
                   {"tools": [{"type": "mcp"}]}, {"tools": [{"type": "web_search"}]},
                   {"tools": [{"type": "namespace", "tools": [{"type": "mcp"}]}]}):
        assert c.post(path, json={**body, **fields}).status_code == 403
    assert not log.exists()
    assert c.post(path, json=body).status_code == 200
    assert len(_upstream(log)) == 1
    assert _meter(tmp)[0]["requested_model"] == model


def test_keel_stream_with_usage_and_cache(tmp_path, proxy_mod):
    model = "qwen3-coder:30b"
    cfg = proxy_mod.Config.from_env({"LOCAL_MODEL": model, "LOCAL_CHAT": "1", "PROVIDER": "openai",
                                     "CRED_FILE": str(tmp_path / "cred"), "OUT_DIR": str(tmp_path / "out")})
    cfg.cred_file.write_text(FAKE_CRED)
    body = {"model": model, "messages": [], "stream": True, "stream_options": {"include_usage": True},
            "tools": [{"type": "function", "function": {"name": "bash", "parameters": {"type": "object"}}}]}
    sse = (b'data: {"choices":[{"delta":{"content":"OK"}}],"usage":null}\n\n'
           b'data: {"choices":[],"usage":{"prompt_tokens":121,"completion_tokens":7,'
           b'"prompt_tokens_details":{"cached_tokens":100}}}\n\ndata: [DONE]\n\n')

    def upstream(request):
        assert request.url.path == "/v1/chat/completions"
        assert json.loads(request.content) == body
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=httpx.ByteStream(sse))

    c = TestClient(proxy_mod.make_app(cfg, transport=httpx.MockTransport(upstream)))
    assert c.post("/v1/chat/completions", json=body).content == sse
    m, = _meter(tmp_path)
    assert m["stream"] and m["usage_seen"]
    assert (m["input"], m["cache_read"], m["output"]) == (21, 100, 7)


def test_budget_cutoff_tokens(setup):
    make, log, tmp = setup
    c, _ = make(budget_tokens=200)   # one request is 168 tokens
    body = {"model": "claude-haiku-5-5", "max_tokens": 5, "messages": []}
    assert c.post("/v1/messages", json=body).status_code == 200
    assert not (tmp / "out" / "budget.json").exists()
    assert c.post("/v1/messages", json=body).status_code == 200   # 336 >= 200 now
    b = json.loads((tmp / "out" / "budget.json").read_text())
    assert b["exhausted"] and b["tokens"] == 336
    r = c.post("/v1/messages", json=body)
    assert r.status_code == 403 and r.json()["error"]["type"] == "permission_error"
    assert len(_upstream(log)) == 2   # the refused request never reached upstream


def test_budget_cutoff_usd_and_unpriced_model(setup):
    make, log, tmp = setup
    c, _ = make(budget_usd=1e-9)
    r = c.post("/v1/messages", json={"model": "claude-unknown-9", "max_tokens": 5, "messages": []})
    assert r.status_code == 400 and "price table" in r.json()["error"]["message"]
    assert c.post("/v1/messages", json={"model": "claude-haiku-5-5", "messages": []}).status_code == 200
    assert c.post("/v1/messages", json={"model": "claude-haiku-5-5", "messages": []}).status_code == 403


def test_meter_survives_restart(setup, proxy_mod):
    make, log, tmp = setup
    c, cfg = make(budget_tokens=300)
    c.post("/v1/messages", json={"model": "claude-haiku-5-5", "messages": []})
    c.post("/v1/messages", json={"model": "claude-haiku-5-5", "messages": []})
    m = proxy_mod.Meter(cfg)
    assert m.tokens == 336 and m.exhausted_reason


def test_paths_and_headers(setup):
    make, log, tmp = setup
    c, _ = make()
    assert c.get("/admin").status_code == 404
    assert c.get("http://evil.example/v1/models").status_code in (200, 404)  # host header ignored
    up = _upstream(log)
    assert all(u["path"].startswith("/v1/") for u in up)
    h = c.get("/_theseus/healthz").json()
    assert h == {"ok": True, "credential_loaded": True, "exhausted": False}
    assert FAKE_CRED not in json.dumps(h)


def test_no_credential_is_503(tmp_path, proxy_mod):
    cfg = proxy_mod.Config(cred_file=tmp_path / "missing", out_dir=tmp_path / "out")
    c = TestClient(proxy_mod.make_app(cfg, transport=httpx.ASGITransport(app=fakeupstream.app)))
    assert c.post("/v1/messages", json={}).status_code == 503


def test_cost_long_prompt_and_prefix(proxy_mod):
    prices = load_prices("anthropic")
    assert proxy_mod.price_for(prices, "claude-haiku-4-5-20251001") is prices["claude-haiku-4-5"]
    assert proxy_mod.price_for(prices, "claude-opus-5-5") is prices["claude-opus-5-5"]
    u = {"input": 200_000, "output": 1000, "cache_read": 0, "cache_write": 0, "cache_write_5m": 0,
         "cache_write_1h": 0}
    assert proxy_mod.cost_usd(prices["claude-haiku-5-5"], u) == pytest.approx((200_000 * 0.5 + 1000 * 2.5) / 1e6)


def test_sse_split_across_chunks(proxy_mod):
    t = proxy_mod.UsageTracker("anthropic")
    t.sse = True
    raw = (b'event: message_start\ndata: {"type":"message_start","message":{"model":"m","usage":'
           b'{"input_tokens":5,"output_tokens":1}}}\n\nevent: message_delta\ndata: {"type":"message_delta",'
           b'"usage":{"output_tokens":9}}\n\n')
    for i in range(0, len(raw), 7):
        t.feed(raw[i:i + 7])
    t.finish()
    assert t.model == "m" and t.usage["input"] == 5 and t.usage["output"] == 9
