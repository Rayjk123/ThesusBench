"""Start and stop the model proxy sidecar (R6).

Networks: the proxy joins the agent's network (`<run>-working_default`, alias
`model-proxy`) and one egress network of its own (`<name>-egress`, a plain bridge).
The agent is only on the first, which is `internal: true`, so its only route to a model
is through the proxy; the proxy itself forwards only to its configured upstream.

The credential never touches the container's config: the container gets a 64 KB tmpfs
at /run/theseus-cred, and the harness writes the value there through `docker exec -i`
(stdin). So it isn't in `docker inspect` (env, args, labels, mounts), in the host's
process list, or on any disk. A container that is restarted loses it (tmpfs), which is
what we want.
"""
from __future__ import annotations

import json
import os
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from theseus.agents import images
from theseus.agents.credentials import Credential
from theseus.env import dockercli as d

PRICES = Path(__file__).resolve().parent / "prices.yaml"
PROXY_UID = 10001


@dataclass
class ProxyHandle:
    container: str
    egress_network: str
    agent_network: str
    out_dir: Path
    upstream: str


def load_prices(provider: str) -> dict[str, Any]:
    import yaml

    return (yaml.safe_load(PRICES.read_text()) or {}).get(provider) or {}


def _ensure_network(name: str, internal: bool = False) -> None:
    if d.run(["network", "inspect", name], check=False, timeout=30).returncode != 0:
        args = ["network", "create", "--driver", "bridge", "--label", "theseus.role=model-egress"]
        if internal:
            args.append("--internal")
        d.run([*args, name], timeout=60)


def _rm_network(name: str) -> None:
    d.run(["network", "rm", name], check=False, timeout=60)


def start(name: str, agent_network: str, profile: dict[str, Any], cred: Credential, out_dir: Path,
          budget_tokens: int | None = None, budget_usd: float | None = None,
          upstream: str | None = None, extra_networks: tuple[str, ...] = (),
          local_model: str | None = None) -> ProxyHandle:
    """Start the proxy container `name` and load the credential. Returns once it's healthy."""
    api = profile["model_api"]
    upstream = upstream or f"https://{api['host']}"
    out_dir = Path(out_dir).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    egress = f"{name}-egress"
    _ensure_network(egress)
    d.run(["rm", "-f", name], check=False, timeout=60)
    env = {
        "PROVIDER": api["provider"],
        "UPSTREAM": upstream,
        "CRED_KIND": cred.kind,
        "PRICES_JSON": json.dumps(load_prices(api["provider"])),
        "OUT_DIR": "/out",
    }
    if local_model is not None:
        env["LOCAL_MODEL"] = local_model
        if profile["name"] == "keel":
            env["LOCAL_CHAT"] = "1"
    if "THESEUS_PROXY_OAUTH_BETA" in os.environ:   # experiments only: which beta value OAuth needs
        env["OAUTH_BETA"] = os.environ["THESEUS_PROXY_OAUTH_BETA"]
    if budget_tokens is not None:
        env["BUDGET_TOKENS"] = str(int(budget_tokens))
    if budget_usd is not None:
        env["BUDGET_USD"] = str(float(budget_usd))
    uid = PROXY_UID
    user_args = []
    if sys.platform == "linux" and os.geteuid() != 0:
        # Native bind mounts keep host ownership. Let the unprivileged proxy write the meter.
        uid = os.geteuid()
        user_args = ["--user", f"{uid}:{os.getegid()}"]
    args = ["create", "--name", name, "--network", egress, "--label", "theseus.role=model-proxy",
            *user_args, "--tmpfs", f"/run/theseus-cred:rw,size=64k,mode=0700,uid={uid}",
            "-v", f"{out_dir}:/out", "--cpus", "1", "--memory", "256m", "--pids-limit", "256",
            "--security-opt", "no-new-privileges", "--cap-drop", "ALL", "--read-only", "--tmpfs", "/tmp"]
    for k, v in env.items():
        args += ["-e", f"{k}={v}"]
    d.run([*args, images.ensure_proxy_image()], timeout=60)
    d.run(["network", "connect", "--alias", "model-proxy", agent_network, name], timeout=60)
    for n in extra_networks:
        d.run(["network", "connect", n, name], timeout=60)
    d.run(["start", name], timeout=60)
    # The value goes in on stdin only.
    d.run(["exec", "-i", name, "sh", "-c", "umask 077 && cat > /run/theseus-cred/credential"],
          input=cred.value, timeout=30)
    h = ProxyHandle(name, egress, agent_network, out_dir, upstream)
    wait_healthy(h)
    return h


def health(h: ProxyHandle) -> dict[str, Any] | None:
    p = d.run(["exec", h.container, "python", "-c",
               "import urllib.request,sys;sys.stdout.write(urllib.request.urlopen("
               "'http://127.0.0.1:8090/_theseus/healthz',timeout=2).read().decode())"],
              check=False, timeout=20)
    if p.returncode != 0:
        return None
    try:
        return json.loads(p.stdout)
    except ValueError:
        return None


def wait_healthy(h: ProxyHandle, timeout_s: float = 30) -> None:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        s = health(h)
        if s and s.get("credential_loaded"):
            return
        time.sleep(0.5)
    logs = d.run(["logs", "--tail", "30", h.container], check=False, timeout=30)
    raise RuntimeError(f"model proxy {h.container} not healthy: {(logs.stdout + logs.stderr)[-1500:]}")


def budget_status(out_dir: Path) -> dict[str, Any] | None:
    p = Path(out_dir) / "budget.json"
    if not p.exists():
        return None
    try:
        return json.loads(p.read_text())
    except ValueError:
        return {"exhausted": True, "reason": "budget.json unreadable"}


def stop(h: ProxyHandle) -> None:
    """Save the proxy's metadata log next to meter.jsonl, then remove it and its egress network."""
    p = d.run(["logs", h.container], check=False, timeout=60)
    if p.returncode == 0:
        (h.out_dir / "proxy.log").write_text(p.stdout + p.stderr)
    d.run(["rm", "-f", h.container], check=False, timeout=60)
    _rm_network(h.egress_network)


def meter_totals(out_dir: Path) -> dict[str, Any]:
    t = {"requests": 0, "input": 0, "output": 0, "cache_read": 0, "cache_write": 0, "usd": 0.0,
         "unpriced": 0, "errors": 0}
    p = Path(out_dir) / "meter.jsonl"
    if not p.exists():
        return t
    for line in p.read_text().splitlines():
        try:
            r = json.loads(line)
        except ValueError:
            continue
        t["requests"] += 1
        for k in ("input", "output", "cache_read", "cache_write"):
            t[k] += int(r.get(k) or 0)
        if r.get("usd") is None:
            t["unpriced"] += 1
        else:
            t["usd"] += float(r["usd"])
        if int(r.get("status") or 0) >= 400:
            t["errors"] += 1
    t["usd"] = round(t["usd"], 6)
    return t
