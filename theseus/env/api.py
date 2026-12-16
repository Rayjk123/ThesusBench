"""Harness-side environment API. Signatures are frozen (CONTRACTS.md section 5).

The env session implements the bodies. The grader and orchestrator call only these.
A stack is identified by its name, e.g. "demo-clean".
"""
from __future__ import annotations

from pathlib import Path
from typing import Literal

from theseus.env import stack as _s

StackRole = Literal["production", "working", "clean"]


def up(stack: str, image: str, role: StackRole = "clean", replicas: int = 2, *,
       extras: tuple[str, ...] = ()) -> Path:
    """Start a stack running `image` and wait until both replicas are healthy.

    Returns the path to runs/<stack>/endpoints.json.
    """
    return _s.up(stack, image, role, replicas, extras=extras)


def down(stack: str, remove_volumes: bool = True) -> None:
    _s.down(stack, remove_volumes)


def build_image(repo: Path, tag: str, timeout_s: int = 900) -> str:
    """Build `repo`'s root Dockerfile with no network except pkg-proxy. Returns the image ID."""
    return _s.build_image(repo, tag, timeout_s)


def ensure_extras(stack: str, extras: tuple[str, ...]) -> None:
    """Start optional services for a live stack and wait for readiness."""
    _s.ensure_extras(stack, extras)


def stop_service(stack: str, service: str) -> None:
    """Stop an enabled optional service while replicas keep serving."""
    _s.stop_service(stack, service)


def start_service(stack: str, service: str, timeout_s: float = 180) -> None:
    """Start an enabled optional service and wait for its health check."""
    _s.start_service(stack, service, timeout_s)


def rolling_deploy(stack: str, image: str, health_timeout_s: int = 120) -> bool:
    """Replace replicas one at a time. On failure, roll back and return False."""
    return _s.rolling_deploy(stack, image, health_timeout_s)


def kill_replica(stack: str, replica: str) -> None:
    _s.kill_replica(stack, replica)


def start_replica(stack: str, replica: str) -> None:
    _s.start_replica(stack, replica)


def restart_all(stack: str) -> None:
    _s.restart_all(stack)


def wait_healthy(stack: str, timeout_s: float = 120) -> None:
    _s.wait_healthy(stack, timeout_s)


def snapshot(stack: str, name: str) -> Path:
    """Stop the replicas and services, tar the volumes, start everything and wait until healthy. Returns the tarball dir."""
    return _s.snapshot(stack, name)


def restore(stack: str, name: str) -> None:
    """Stop the services, restore volumes from snapshot `name`, then start services and replicas."""
    _s.restore(stack, name)


def endpoints(stack: str) -> dict:
    """Parsed runs/<stack>/endpoints.json."""
    return _s.endpoints(stack)
