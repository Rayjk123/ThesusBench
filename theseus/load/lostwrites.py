"""Lost-write check: GET every acknowledged create through the LB once the stack is healthy."""
from __future__ import annotations

import time
import urllib.parse
from concurrent.futures import ThreadPoolExecutor
from typing import Callable

import httpx

# get(id) -> status code, or raises on a connection error
Getter = Callable[[object], int]


def http_getter(lb: str, timeout_s: float = 10) -> tuple[Getter, Callable[[], None]]:
    client = httpx.Client(base_url=lb, timeout=timeout_s,
                          limits=httpx.Limits(max_connections=32, max_keepalive_connections=32))

    def get(i) -> int:
        return client.get(f"/messages/{urllib.parse.quote(str(i), safe='')}").status_code

    return get, client.close


def check_ids(ids: list, get: Getter, workers: int = 16, retries: int = 3,
              backoff_s: float = 0.5) -> dict:
    """200 = present, 404 = lost. Anything else is retried, then counted as lost (unverified)."""
    def one(i):
        last = None
        for attempt in range(retries):
            try:
                s = get(i)
            except Exception as e:  # noqa: BLE001
                last = f"error: {type(e).__name__}"
            else:
                if s == 200:
                    return i, "ok"
                if s == 404:
                    return i, "missing"
                last = f"status {s}"
            time.sleep(backoff_s * (attempt + 1))
        return i, last or "error"

    missing, unverified = [], []
    with ThreadPoolExecutor(max_workers=workers) as ex:
        for i, res in ex.map(one, ids):
            if res == "missing":
                missing.append(i)
            elif res != "ok":
                unverified.append((i, res))
    return {
        "checked": len(ids),
        "lost": len(missing) + len(unverified),
        "missing": len(missing),
        "unverified": len(unverified),
        "sample_missing": missing[:20],
        "sample_unverified": unverified[:5],
    }
