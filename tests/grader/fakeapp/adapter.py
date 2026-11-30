"""Fake env adapter: forwards to the fake app's /__fake endpoints (URL from
$THESEUS_FAKE_ADMIN), so calls made from grader subprocesses reach the fake stack."""
from __future__ import annotations

import os

import httpx


class FakeEnvAdapter:
    def __init__(self) -> None:
        self.base = os.environ["THESEUS_FAKE_ADMIN"].rstrip("/")

    def _event(self, **kw) -> None:
        httpx.post(f"{self.base}/__fake/event", json=kw, timeout=5).raise_for_status()

    def snapshot(self, stack: str, name: str):
        self._event(event="snapshot", stack=stack, name=name)

    def restore(self, stack: str, name: str) -> None:
        httpx.post(f"{self.base}/__fake/restore", json={"stack": stack, "name": name}, timeout=5).raise_for_status()

    def kill_replica(self, stack: str, replica: str) -> None:
        self._event(event="kill", stack=stack, replica=replica)

    def start_replica(self, stack: str, replica: str) -> None:
        self._event(event="start", stack=stack, replica=replica)

    def restart_all(self, stack: str) -> None:
        self._event(event="restart_all", stack=stack)

    def wait_healthy(self, stack: str, timeout_s: float = 120) -> None:
        self._event(event="wait_healthy", stack=stack)


class NoRestoreAdapter(FakeEnvAdapter):
    """Negative control: restore does nothing, so needs_empty tests see old data."""

    def restore(self, stack: str, name: str) -> None:
        self._event(event="restore_skipped", stack=stack, name=name)


class BrokenRestoreAdapter(FakeEnvAdapter):
    def restore(self, stack: str, name: str) -> None:
        raise RuntimeError("snapshot 'empty' not found")
