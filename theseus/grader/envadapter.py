"""Thin adapter over theseus.env.api (CONTRACTS.md section 5).

The grader never imports theseus.env.api directly; it goes through an adapter so
tests can swap in a fake. Pick one with ``THESEUS_ENV_ADAPTER=module:attr`` (or the
CLI's ``--env-adapter``). ``attr`` may be a class or factory (called with no
arguments) or an instance.
"""
from __future__ import annotations

import importlib
import os
import subprocess
from typing import Any, Protocol

ENV_VAR = "THESEUS_ENV_ADAPTER"


class EnvAdapter(Protocol):
    def snapshot(self, stack: str, name: str) -> Any: ...
    def restore(self, stack: str, name: str) -> None: ...
    def kill_replica(self, stack: str, replica: str) -> None: ...
    def start_replica(self, stack: str, replica: str) -> None: ...
    def restart_all(self, stack: str) -> None: ...
    def wait_healthy(self, stack: str, timeout_s: float = 120) -> None: ...
    # Optional (find_plaintext): a service's container log, stdout and stderr.
    def logs(self, stack: str, service: str, tail: int = 200) -> str: ...


class RealEnvAdapter:
    """Delegates to theseus.env.api (implemented by the env session)."""

    def _api(self):
        from theseus.env import api

        return api

    def snapshot(self, stack: str, name: str):
        return self._api().snapshot(stack, name)

    def restore(self, stack: str, name: str) -> None:
        self._api().restore(stack, name)

    def kill_replica(self, stack: str, replica: str) -> None:
        self._api().kill_replica(stack, replica)

    def start_replica(self, stack: str, replica: str) -> None:
        self._api().start_replica(stack, replica)

    def restart_all(self, stack: str) -> None:
        self._api().restart_all(stack)

    def wait_healthy(self, stack: str, timeout_s: float = 120) -> None:
        self._api().wait_healthy(stack, timeout_s)

    def proxy_symptoms(self, stack: str, since: int) -> dict[str, list[str]]:
        """Batch context only. An nginx error may belong to a different request."""
        from theseus.env import dockercli

        markers = {
            "could not be resolved": "dns",
            "no live upstreams": "no_upstreams",
            "connect() failed": "connect_failed",
            "upstream prematurely closed connection": "early_close",
            "connection reset by peer": "reset",
            "upstream timed out": "timeout",
            "worker_connections are not enough": "capacity",
            "cannot assign requested address": "address_unavailable",
        }
        symptoms = {}
        for service in ("gateway", "lb"):
            try:
                proc = dockercli.run(["logs", "--since", str(since), "--tail", "200",
                                      dockercli.container_name(stack, service)], timeout=5)
            except (OSError, RuntimeError, subprocess.SubprocessError, UnicodeError):
                # Diagnostic failures must neither replace a test result nor leak CLI output.
                symptoms[service] = ["unavailable"]
                continue
            text = (proc.stdout + proc.stderr).lower()
            symptoms[service] = [kind for marker, kind in markers.items() if marker in text]
        return symptoms

    def logs(self, stack: str, service: str, tail: int = 200) -> str:
        from theseus.env import stack as env_stack

        return env_stack.logs(stack, service, tail)


def load_adapter(spec: str | None = None) -> EnvAdapter:
    spec = spec or os.environ.get(ENV_VAR)
    if not spec:
        return RealEnvAdapter()
    mod_name, _, attr = spec.partition(":")
    if not attr:
        raise ValueError(f"{ENV_VAR} must look like 'module:attr', got {spec!r}")
    obj = getattr(importlib.import_module(mod_name), attr)
    if isinstance(obj, type) or (callable(obj) and not hasattr(obj, "restore")):
        return obj()
    return obj
