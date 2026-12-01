"""Harness-side images for the agent runner: the per-profile agent image and the model
proxy. Built with normal network (these are the harness's own images, not the agent's
restricted builds). Tags carry a digest of their inputs, so a rebuild happens only when
the Dockerfile, the proxy code or the profile's install list changes."""
from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any

from theseus.agents.profiles import as_list
from theseus.env import dockercli as d

ROOT = Path(__file__).resolve().parents[2]
AGENT_DIR = ROOT / "docker" / "agent"
PROXY_DIR = ROOT / "docker" / "model-proxy"


def _digest(*parts: bytes) -> str:
    h = hashlib.sha256()
    for p in parts:
        h.update(p)
        h.update(b"\0")
    return h.hexdigest()[:12]


def agent_image_tag(profile: dict[str, Any]) -> str:
    inst = profile.get("install") or {}
    npm, pip = " ".join(as_list(inst.get("npm"))), " ".join(as_list(inst.get("pip")))
    dig = _digest((AGENT_DIR / "Dockerfile").read_bytes(), npm.encode(), pip.encode())
    return f"theseus-agent-{profile['name'].replace('_', '-')}:{dig}"


def ensure_agent_image(profile: dict[str, Any], timeout_s: int = 1200) -> str:
    tag = agent_image_tag(profile)
    if d.image_exists(tag):
        return tag
    inst = profile.get("install") or {}
    d.run(["build", "-t", tag,
           "--build-arg", f"NPM_PACKAGES={' '.join(as_list(inst.get('npm')))}",
           "--build-arg", f"PIP_PACKAGES={' '.join(as_list(inst.get('pip')))}",
           str(AGENT_DIR)], timeout=timeout_s)
    return tag


def proxy_image_tag() -> str:
    dig = _digest(*((PROXY_DIR / f).read_bytes() for f in ("Dockerfile", "requirements.txt", "proxy.py")))
    return f"theseus-model-proxy:{dig}"


def ensure_proxy_image(timeout_s: int = 600) -> str:
    tag = proxy_image_tag()
    if not d.image_exists(tag):
        d.run(["build", "-t", tag, str(PROXY_DIR)], timeout=timeout_s)
    return tag
