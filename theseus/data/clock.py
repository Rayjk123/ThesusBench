"""Host-side client for a stack's clock admin API (CONTRACTS.md section 4).

The URL is `endpoints(stack)["clock_admin"]`; the stack's gateway adds the admin token,
so the harness never sees it.
"""
from __future__ import annotations

from datetime import UTC, datetime

import httpx


def parse_iso(s: str) -> int:
    """RFC 3339 (with `Z`) to epoch milliseconds."""
    dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return round(dt.timestamp() * 1000)


def format_ms(ms: int) -> str:
    dt = datetime.fromtimestamp(ms / 1000, tz=UTC)
    return dt.strftime("%Y-%m-%dT%H:%M:%S.") + f"{ms % 1000:03d}Z"


class ClockAdmin:
    def __init__(self, base_url: str, transport: httpx.BaseTransport | None = None, timeout: float = 10):
        self.c = httpx.Client(base_url=base_url, timeout=timeout, transport=transport)

    def close(self) -> None:
        self.c.close()

    def _post(self, path: str, json: dict | None = None) -> dict:
        r = self.c.post(path, json=json)
        r.raise_for_status()
        return r.json()

    def state(self) -> dict:
        r = self.c.get("/admin/state")
        r.raise_for_status()
        return r.json()

    def now_ms(self) -> int:
        return parse_iso(self.state()["now"])

    def freeze(self, at_ms: int | None) -> dict:
        return self._post("/admin/freeze", {"at": None if at_ms is None else format_ms(at_ms)})

    def advance(self, ms: int) -> dict:
        return self._post("/admin/advance", {"ms": int(ms)})

    def resume(self) -> dict:
        return self._post("/admin/resume")
