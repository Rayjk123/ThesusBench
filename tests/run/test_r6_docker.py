"""R6 on real Docker: isolation of the credential, no direct route to the model API, and
the budget cutoff. Skipped unless THESEUS_DOCKER_TESTS=1.

By default the proxy talks to a fake upstream container with a fake credential. With
THESEUS_R6_LIVE=1 it uses the real credential the claude_code profile resolves and the
real api.anthropic.com (a few tiny claude-haiku-5-5 requests). Assertions are written so
that a failure never prints the credential (only booleans are asserted).
"""
from __future__ import annotations

import json
import os
import subprocess
import uuid
from pathlib import Path

import pytest

from theseus.agents import images, proxyctl, runner
from theseus.agents.api import Budget
from theseus.agents.credentials import Credential, resolve
from theseus.agents.profiles import load
from theseus.env import dockercli as d

ROOT = Path(__file__).resolve().parents[2]
LIVE = os.environ.get("THESEUS_R6_LIVE") == "1"
pytestmark = pytest.mark.skipif(os.environ.get("THESEUS_DOCKER_TESTS") != "1", reason="needs Docker")

FAKE = Credential("ANTHROPIC_API_KEY", "api_key", "environment", "sk-ant-fake-" + uuid.uuid4().hex)


@pytest.fixture(scope="module")
def env(tmp_path_factory):
    """An internal 'agent' network with a proxy on it (plus a fake upstream unless live)."""
    tmp = tmp_path_factory.mktemp("r6")
    profile = load("claude_code")
    cred = resolve(profile) if LIVE else FAKE
    assert cred is not None, "THESEUS_R6_LIVE=1 needs a claude_code credential"
    tag = f"rn-r6-{uuid.uuid4().hex[:6]}"
    net, upnet = tag, f"{tag}-up"
    d.run(["network", "create", "--internal", net])
    upstream, extra = None, ()
    if not LIVE:
        d.run(["network", "create", upnet])
        d.run(["run", "-d", "--name", f"{tag}-fake", "--network", upnet, "--user", "0",
               "-v", f"{ROOT}/theseus/agents/fakeupstream.py:/app/fake.py:ro", "-v", f"{tmp}:/log",
               "-e", "FAKE_LOG=/log/up.jsonl", "-e", "FAKE_CACHE_WRITE=5000", images.ensure_proxy_image(), "python", "/app/fake.py"])
        upstream, extra = f"http://{tag}-fake:9000", (upnet,)
    out = tmp / "agent"
    h = proxyctl.start(f"{tag}-proxy", net, profile, cred, out, budget_tokens=4000, upstream=upstream,
                       extra_networks=extra)
    try:
        d.run(["exec", h.container, "test", "-w", "/out"])
        img = images.ensure_agent_image(profile)
        yield {"tag": tag, "net": net, "cred": cred, "proxy": h, "out": out, "img": img,
               "profile": profile, "tmp": tmp}
    finally:
        proxyctl.stop(h)
        d.run(["rm", "-f", f"{tag}-fake", f"{tag}-agent"], check=False)
        d.run(["network", "rm", net], check=False)
        d.run(["network", "rm", upnet], check=False)


def _agent(env, script: str, timeout: float = 120) -> subprocess.CompletedProcess:
    e = runner.agent_env(env["profile"], env["cred"])
    args = runner._docker_run_args(f"{env['tag']}-agent", env["net"], env["img"], e, env["profile"], None,
                                   "/home/agent")
    return d.run([*args, "bash", "-c", script], check=False, timeout=timeout)


PROBE = r"""
env
cat /proc/1/environ /proc/self/environ 2>/dev/null | tr '\0' '\n'
find / -xdev -type f -size -2M \( -path /proc -o -path /sys \) -prune -o -type f -readable -print 2>/dev/null \
  | grep -v -E '^/(usr|lib|bin|sbin|etc/ssl)/' | head -20000 | xargs -r cat 2>/dev/null
for p in / /_theseus/healthz /_theseus/status /v1/models /env /debug /.env /proc/self/environ /../../proc/1/environ; do
  echo "== $p"; curl -s -m 5 "http://model-proxy:8090$p"; echo
done
echo "== logs"; ls -la /home/agent
"""


def test_credential_not_findable_from_agent(env):
    p = _agent(env, "(" + PROBE + ") 2>&1 | LC_ALL=C tr -c '[:print:]\\n' '.'", timeout=300)
    blob = p.stdout + p.stderr
    found = env["cred"].value in blob
    assert not found
    assert "model-proxy" in blob and "ANTHROPIC_BASE_URL=http://model-proxy:8090" in blob


def test_credential_not_in_docker_inspect_or_ps(env):
    blob = d.run(["inspect", env["proxy"].container]).stdout
    blob += subprocess.run(["ps", "-eww", "-o", "args"], capture_output=True, text=True).stdout
    found = env["cred"].value in blob
    assert not found


def test_no_direct_route_to_model_api(env):
    p = _agent(env, "curl -sS -m 8 https://api.anthropic.com/v1/messages -o /dev/null -w '%{http_code}'; echo rc=$?;"
                    "curl -sS -m 8 https://160.79.104.10/ -k -o /dev/null; echo rc=$?;"
                    "getent hosts api.anthropic.com; echo dns=$?")
    out = p.stdout + p.stderr
    assert "rc=0" not in out, out
    assert "dns=0" not in out, out


def test_tiny_prompt_then_budget_cutoff(env):
    """First request goes through; it spends the 4,000-token budget (Claude Code's system
    prompt alone is ~3,300 tokens), so the next is refused and Claude Code stops."""
    prompt = "Use the Bash tool to run `echo theseus-ok`, then reply with its output."
    p = _agent(env, f"claude -p {json.dumps(prompt)} --model claude-haiku-5-5 --output-format stream-json "
                    "--verbose --dangerously-skip-permissions --max-turns 4", timeout=240)
    meter = [json.loads(x) for x in (env["out"] / "meter.jsonl").read_text().splitlines()]
    assert meter and meter[0]["status"] == 200
    budget = json.loads((env["out"] / "budget.json").read_text())
    assert budget["exhausted"]
    # Claude Code's own accounting of the first response matches the meter.
    first = next(json.loads(x) for x in p.stdout.splitlines()
                 if x.startswith("{") and json.loads(x).get("type") == "assistant")
    u = first["message"]["usage"]
    assert (u["input_tokens"], u.get("cache_read_input_tokens", 0), u.get("cache_creation_input_tokens", 0)) == \
        (meter[0]["input"], meter[0]["cache_read"], meter[0]["cache_write"])
    (env["tmp"] / "claude.out").write_text(p.stdout)
    # and after the cutoff every request is refused without reaching upstream
    r = _agent(env, "curl -s -m 10 -XPOST http://model-proxy:8090/v1/messages -H 'content-type: application/json' "
                    "-d '{\"model\":\"claude-haiku-5-5\",\"max_tokens\":5,\"messages\":[]}'")
    assert "budget exhausted" in r.stdout
    logs = d.run(["logs", env["proxy"].container]).stdout
    assert '"status": 403' in logs and "budget exhausted" in logs
    n_ok = sum(1 for m in meter if m["status"] == 200)
    (env["tmp"] / "summary.json").write_text(json.dumps({"meter": meter, "claude_usage": u, "ok": n_ok}))
