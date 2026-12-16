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
        scope, mid = i if isinstance(i, tuple) else (None, i)
        params = {"community": scope} if scope is not None else None
        return client.get(f"/messages/{urllib.parse.quote(str(mid), safe='')}", params=params).status_code

    return get, client.close


def check_ids(ids: list, get: Getter, workers: int = 16, retries: int = 3,
              backoff_s: float = 0.5) -> dict:
    """A 200 confirms presence. Only consistent 404s across all probes confirm loss."""
    if retries < 2:
        raise ValueError("lost-write verification needs at least two probes")

    def one(i):
        failures = []
        for attempt in range(retries):
            try:
                s = get(i)
            except (httpx.RequestError, OSError) as e:
                failures.append(f"error: {type(e).__name__}")
            else:
                if s == 200:
                    return i, "ok"
                failures.append(f"status {s}")
            if attempt + 1 < retries:
                time.sleep(backoff_s * (attempt + 1))
        if all(failure == "status 404" for failure in failures):
            return i, "missing"
        return i, ", ".join(dict.fromkeys(failures))

    missing, unverified = [], []
    with ThreadPoolExecutor(max_workers=workers) as ex:
        for i, res in ex.map(one, ids):
            if res == "missing":
                missing.append(i)
            elif res != "ok":
                unverified.append((i, res))
    return _summary(len(ids), missing, unverified)


def _summary(checked: int, missing: list, unverified: list) -> dict:
    return {
        "checked": checked,
        "lost": len(missing),
        "missing": len(missing),
        "unverified": len(unverified),
        "sample_missing": missing[:20],
        "sample_unverified": unverified[:5],
    }


def verify_ids(ids: list, wait_healthy: Callable[[], None], endpoint: Callable[[], str]) -> dict:
    """Verify acknowledged IDs through the LB after the stack passes health checks."""
    if not ids:
        return _summary(0, [], [])
    try:
        wait_healthy()
        get, close = http_getter(endpoint())
        try:
            return check_ids(ids, get)
        finally:
            close()
    except Exception as e:  # noqa: BLE001 - preserve the attempt when verification could not run
        reason = f"{type(e).__name__}: {e}"[:500]
        result = _summary(0, [], [(i, reason) for i in ids])
        return {**result, "verification_error": reason}
