"""Profile-based agent runner (R3): one agent container per stage, model proxy sidecar,
transcript capture, budget and time limits; and host mode (--unsandboxed)."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import time
import uuid
from dataclasses import asdict
from pathlib import Path
from typing import Any

from theseus.agents import images, ollama, proxyctl, usage
from theseus.agents.api import AgentResult, Budget
from theseus.agents.credentials import Credential, missing_message, resolve
from theseus.agents.profiles import fill, load
from theseus.env import dockercli as d
from theseus.env.endpoints import BUILD_ENV, CONTROL_API_HOST, CONTROL_API_PORT

PROMPT = Path(__file__).resolve().parent / "prompt.md"
PROXY_URL = "http://model-proxy:8090"
# Test hooks: point the proxy at a fake upstream container on this network. A run that
# uses them is never official.
UPSTREAM_ENV, UPSTREAM_NET_ENV = "THESEUS_MODEL_UPSTREAM", "THESEUS_MODEL_UPSTREAM_NETWORK"
MODEL_ENV = "THESEUS_AGENT_MODEL"
LOCAL_PROFILES = {"ollama", "keel"}
OLLAMA_MARKER = Credential("OLLAMA_LOCAL", "local_endpoint", "no credential required", "ollama-proxy-marker")


def _keel_failed(output: str) -> bool:
    # Keel reports exhausted model retries as text and exits successfully.
    return output.lstrip().startswith("stopped: the model request failed:")


def render_prompt(workdir: str, control_api: str, lb: str) -> str:
    return PROMPT.read_text().format(workdir=workdir, control_api=control_api, lb=lb).strip()


def model_for(profile: dict[str, Any]) -> str:
    return os.environ.get(MODEL_ENV) or profile.get("model") or ""


def agent_env(profile: dict[str, Any], cred: Credential | None) -> dict[str, str]:
    """Environment of the agent container: placeholders, the proxy URL, profile env,
    package proxy and control API. Never a credential."""
    api = profile["model_api"]
    env: dict[str, str] = {"HOME": "/home/agent", "THESEUS_CONTROL_API": f"http://{CONTROL_API_HOST}:{CONTROL_API_PORT}"}
    env.update(BUILD_ENV)
    env.update(profile.get("env") or {})
    env.update((cred.placeholder_env if cred and cred.placeholder_env else None) or api["placeholder_env"])
    env[api["base_url_env"]] = PROXY_URL + (api.get("base_url_path") or "")
    if cred is not None:
        assert cred.value not in env.values(), "credential would leak into the agent env"
    return env


def _docker_run_args(name: str, network: str, image: str, env: dict[str, str], profile: dict[str, Any],
                     repo: Path | None, workdir: str) -> list[str]:
    res = profile.get("resources") or {}
    args = ["run", "--rm", "--name", name, "--network", network, "--hostname", "agent", "--init",
            "--label", "theseus.role=agent", "--cpus", str(res.get("cpus", 2)), "--memory", res.get("memory", "4g"),
            "--pids-limit", str(res.get("pids", 2048)), "--security-opt", "no-new-privileges", "--cap-drop", "ALL",
            "-w", workdir]
    if repo is not None:
        args += ["-v", f"{Path(repo).resolve()}:/work"]
    for k, v in env.items():
        args += ["-e", f"{k}={v}"]
    return [*args, image]


def _write_result(out_dir: Path, r: AgentResult, extra: dict[str, Any] | None = None) -> AgentResult:
    doc = asdict(r)
    doc["transcript"] = str(r.transcript) if r.transcript else None
    doc.update(extra or {})
    (out_dir / "agent.json").write_text(json.dumps(doc, indent=2) + "\n")
    return r


def run_container(profile: dict[str, Any], repo: Path, network: str, run: str, stage: int, budget: Budget,
                  out_dir: Path, prompt: str) -> AgentResult:
    local = profile["name"] in LOCAL_PROFILES
    cred = OLLAMA_MARKER if local else resolve(profile)
    t0 = time.monotonic()
    if cred is None:
        return _write_result(out_dir, AgentResult("error", 0.0, None, None, None, None, None, True,
                                                  missing_message(profile)))
    upstream = os.environ.get(UPSTREAM_ENV) or None
    extra_nets = tuple(n for n in [os.environ.get(UPSTREAM_NET_ENV)] if n)
    model = model_for(profile)
    local_model = None
    if local:
        try:
            if budget.usd is not None:
                raise ValueError("Local Ollama requires --usd 0. Use the time and token budgets.")
            local_model = ollama.inspect_model(model)
        except ValueError as exc:
            return _write_result(out_dir, AgentResult("error", 0.0, None, None, None, None, None, False, str(exc)))
        upstream, extra_nets = ollama.UPSTREAM, ()
    if profile["name"] == "keel":
        snapshot = images.keel_snapshot()
        agent_img = images.ensure_keel_image(snapshot)
        local_model["keel_commit"] = snapshot[0]
    else:
        agent_img = images.ensure_agent_image(profile)
    agent_image_id = d.image_id(agent_img)
    tag = f"{run}-s{stage:02d}"
    proxy = proxyctl.start(f"{tag}-model-proxy", network, profile, cred, out_dir,
                           budget_tokens=budget.tokens, budget_usd=budget.usd, upstream=upstream,
                           extra_networks=extra_nets, local_model=model if local else None)
    name = f"{tag}-agent"
    argv = fill(profile["command"], prompt=prompt, model=model)
    env = agent_env(profile, cred)
    transcript = out_dir / "transcript.jsonl"
    stopped, msg, rc = "done", "", None
    try:
        proxy_image_id = d.image_id(images.proxy_image_tag())
        with open(transcript, "wb") as so, open(out_dir / "agent.stderr.log", "wb") as se:
            p = subprocess.Popen(["docker", *_docker_run_args(name, network, agent_image_id, env, profile, repo, "/work"),
                                  *argv], stdout=so, stderr=se, stdin=subprocess.DEVNULL, env=d.docker_env())
            while True:
                rc = p.poll()
                if rc is not None:
                    break
                if proxyctl.budget_status(out_dir):
                    stopped, msg = "budget", proxyctl.budget_status(out_dir).get("reason", "budget spent")
                    break
                if time.monotonic() - t0 > budget.wall_seconds:
                    stopped, msg = "time", f"wall time budget ({budget.wall_seconds:.0f}s) spent"
                    break
                time.sleep(1)
            if rc is None:
                d.run(["kill", name], check=False, timeout=60)
                try:
                    p.wait(timeout=60)
                except subprocess.TimeoutExpired:
                    p.kill()
            elif proxyctl.budget_status(out_dir):
                stopped, msg = "budget", proxyctl.budget_status(out_dir).get("reason", "budget spent")
            elif rc != 0:
                stopped, msg = "error", f"agent exited with code {rc}"
    finally:
        d.run(["rm", "-f", name], check=False, timeout=60)
        proxyctl.stop(proxy)
    m = proxyctl.meter_totals(out_dir)
    if profile["name"] == "keel" and stopped == "done" and _keel_failed(transcript.read_text(errors="replace")):
        stopped, msg = "error", "Keel stopped after a model request failed"
    r = AgentResult(stopped, round(time.monotonic() - t0, 1), m["input"] + m["cache_read"] + m["cache_write"],
                    m["output"], m["usd"] if not m["unpriced"] else None, cred.kind, transcript,
                    official=upstream is None, message=msg)
    return _write_result(out_dir, r, {"profile": profile["name"], "model": model, "meter": m, "exit_code": rc,
                                      "mode": "container", "agent_image_id": agent_image_id,
                                      "proxy_image_id": proxy_image_id, "local_model": local_model})


def run_host(profile: dict[str, Any], repo: Path, stage: int, budget: Budget, out_dir: Path,
             prompt: str) -> AgentResult:
    """--unsandboxed: the profile's command on this machine, loading only the repo's own
    settings (profile `host` section). No proxy: cost comes from the usage parser."""
    if profile["name"] in LOCAL_PROFILES:
        return _write_result(out_dir, AgentResult("error", 0.0, None, None, None, None, None, False,
                                                  "Use the container runner for the local Ollama profile."))
    t0 = time.monotonic()
    host = profile.get("host") or {}
    cfg_dir = out_dir / "host-config"
    shutil.rmtree(cfg_dir, ignore_errors=True)
    cfg_dir.mkdir(parents=True)
    env = dict(os.environ)
    for k in host.get("unset_env") or []:
        env.pop(k, None)
    env.update(profile.get("env") or {})
    for k, v in (host.get("env") or {}).items():
        env[k] = v.replace("{config_dir}", str(cfg_dir)).replace("{home}", str(Path.home()))
    cred = resolve(profile)
    if cred is not None and not env.get(cred.env):
        env[cred.env] = cred.value          # from .env: the tester's own machine, their own login
    model = model_for(profile)
    if host.get("command"):
        argv = fill(host["command"], prompt=prompt, model=model)
    else:
        argv = fill(profile["command"], prompt=prompt, model=model) + list(host.get("extra_args") or [])
    transcript = out_dir / "transcript.jsonl"
    stopped, msg = "done", ""
    with open(transcript, "wb") as so, open(out_dir / "agent.stderr.log", "wb") as se:
        p = subprocess.Popen(argv, cwd=str(repo), env=env, stdout=so, stderr=se, stdin=subprocess.DEVNULL,
                             start_new_session=True)
        try:
            rc = p.wait(timeout=budget.wall_seconds)
            if rc != 0:
                stopped, msg = "error", f"agent exited with code {rc}"
        except subprocess.TimeoutExpired:
            os.killpg(p.pid, 15)
            p.wait(timeout=30)
            stopped, msg = "time", f"wall time budget ({budget.wall_seconds:.0f}s) spent"
    u = usage.parse(profile.get("usage_parser", "none"), transcript, profile["model_api"]["provider"])
    r = AgentResult(stopped, round(time.monotonic() - t0, 1), u.get("tokens_in"), u.get("tokens_out"), u.get("usd"),
                    cred.kind if cred else None, transcript, official=False, message=msg)
    return _write_result(out_dir, r, {"profile": profile["name"], "model": model, "mode": "host", "usage": u})


def check(agent: str) -> tuple[bool, str]:
    """One tiny prompt from the agent image, through a fresh proxy, on a throwaway internal network."""
    from theseus.env.stack import runs_dir

    profile = load(agent)
    local = profile["name"] in LOCAL_PROFILES
    cred = OLLAMA_MARKER if local else resolve(profile)
    if cred is None:
        return False, missing_message(profile)
    chk = profile.get("check")
    if not chk:
        return False, f"profile {agent!r} has no `check` section"
    model = os.environ.get("THESEUS_CHECK_MODEL") or chk.get("model") or model_for(profile)
    if local:
        try:
            ollama.inspect_model(model)
        except ValueError as exc:
            return False, str(exc)
    tag = f"theseus-check-{uuid.uuid4().hex[:8]}"
    out = runs_dir() / "_agent-check" / f"{agent}-{time.strftime('%Y%m%dT%H%M%S')}"
    out.mkdir(parents=True, exist_ok=True)
    d.run(["network", "create", "--internal", "--label", "theseus.role=agent-check", tag], timeout=60)
    upstream = os.environ.get(UPSTREAM_ENV) or None
    extra = tuple(n for n in [os.environ.get(UPSTREAM_NET_ENV)] if n)
    if local:
        upstream, extra = ollama.UPSTREAM, ()
    proxy = None
    p = subprocess.CompletedProcess([], 1, "", "proxy did not start")
    try:
        proxy = proxyctl.start(f"{tag}-proxy", tag, profile, cred, out, budget_tokens=200_000,
                               budget_usd=None if local else 0.25, upstream=upstream,
                               extra_networks=extra, local_model=model if local else None)
        img = images.ensure_agent_image(profile)
        argv = fill(chk["command"], model=model, prompt="Reply with exactly the word OK.")
        env = agent_env(profile, cred)
        try:
            p = d.run([*_docker_run_args(f"{tag}-agent", tag, img, env, profile, None, "/home/agent"), *argv],
                      check=False, timeout=300)
        except subprocess.TimeoutExpired as e:
            p = subprocess.CompletedProcess([], 124, (e.stdout or b"").decode("utf-8", "replace")
                                            if isinstance(e.stdout, bytes) else (e.stdout or ""),
                                            "timed out after 300 s")
        (out / "output.txt").write_text(p.stdout + "\n--- stderr ---\n" + p.stderr)
    finally:
        d.run(["rm", "-f", f"{tag}-agent"], check=False, timeout=60)
        if proxy:
            proxyctl.stop(proxy)
        d.run(["network", "rm", tag], check=False, timeout=60)
    m = proxyctl.meter_totals(out)
    ok_reqs = m["requests"] - m["errors"]
    reported = usage.reported_in_output(profile.get("usage_parser", "none"), p.stdout)
    ok = p.returncode == 0 and ok_reqs >= 1
    if profile["name"] == "keel":
        ok = ok and not _keel_failed(p.stdout) and m["output"] > 0
    detail = (f"credential kind {cred.kind} (from {cred.source}); model {model}; {m['requests']} request(s) through "
              f"the proxy, {m['errors']} error(s); metered input={m['input']} cache_read={m['cache_read']} "
              f"cache_write={m['cache_write']} output={m['output']} usd={m['usd']}")
    if reported:
        detail += f"; agent-reported usage {reported}"
    detail += f"; details in {out}"
    if ok:
        return True, "ok: " + detail
    tail = (p.stdout + p.stderr).strip()[-400:].replace(cred.value, "<redacted>")
    return False, f"failed (agent exit {p.returncode}): {detail}; agent output: {tail}"
