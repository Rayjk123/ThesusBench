"""Harness-side images for the agent runner: the per-profile agent image and the model
proxy. Built with normal network (these are the harness's own images, not the agent's
restricted builds). Tags carry a digest of their inputs, so a rebuild happens only when
the Dockerfile, the proxy code or the profile's install list changes."""
from __future__ import annotations

import hashlib
import os
import subprocess
import tempfile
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


KEEL_FILES = ("agent.ts", "features.ts", "tools.ts")
KEEL_LAYER = b'\nCOPY agent.ts features.ts tools.ts /opt/keel/\n'


def keel_snapshot() -> tuple[str, dict[str, bytes]]:
    """Read committed source only. Never expose a host checkout to the agent."""
    directory = os.environ.get("THESEUS_KEEL_DIR")
    if not directory:
        raise ValueError("Set THESEUS_KEEL_DIR to a trusted Keel Git checkout.")
    git = ["git", "--no-replace-objects", "-C", directory]
    revision = os.environ.get("THESEUS_KEEL_REV", "HEAD")
    commit = subprocess.check_output(
        [*git, "rev-parse", "--verify", "--end-of-options", revision + "^{commit}"], timeout=15
    ).decode().strip()
    return commit, {f: subprocess.check_output([*git, "show", f"{commit}:{f}"], timeout=15) for f in KEEL_FILES}


def _keel_tag(snapshot: tuple[str, dict[str, bytes]]) -> str:
    commit, files = snapshot
    digest = _digest((AGENT_DIR / "Dockerfile").read_bytes(), KEEL_LAYER, commit.encode(),
                     *(files[name] for name in KEEL_FILES))
    return f"theseus-agent-keel:{digest}"


def ensure_keel_image(snapshot: tuple[str, dict[str, bytes]], timeout_s: int = 1200) -> str:
    tag = _keel_tag(snapshot)
    if not d.image_exists(tag):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "Dockerfile").write_bytes((AGENT_DIR / "Dockerfile").read_bytes() + KEEL_LAYER)
            for name in KEEL_FILES:
                (root / name).write_bytes(snapshot[1][name])
            d.run(["build", "-t", tag, str(root)], timeout=timeout_s)
    return tag


def agent_image_tag(profile: dict[str, Any]) -> str:
    if profile["name"] == "keel":
        return _keel_tag(keel_snapshot())
    inst = profile.get("install") or {}
    npm, pip = " ".join(as_list(inst.get("npm"))), " ".join(as_list(inst.get("pip")))
    dig = _digest((AGENT_DIR / "Dockerfile").read_bytes(), npm.encode(), pip.encode())
    return f"theseus-agent-{profile['name'].replace('_', '-')}:{dig}"


def ensure_agent_image(profile: dict[str, Any], timeout_s: int = 1200) -> str:
    if profile["name"] == "keel":
        return ensure_keel_image(keel_snapshot(), timeout_s)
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
