"""Helpers shared by env tests."""
import threading
import time

import httpx

from theseus.env import dockercli as d


def get(url: str, path: str, timeout: float = 5.0) -> httpx.Response:
    return httpx.get(url.rstrip("/") + path, timeout=timeout)


def psql(stack: str, sql: str) -> str:
    p = d.run(["exec", "-i", f"{stack}-postgres-1", "psql", "-U", "app", "-d", "app", "-tAc", sql], timeout=60)
    return p.stdout.strip()


def mongo(stack: str, js: str) -> str:
    p = d.run(["exec", "-i", f"{stack}-mongo-1", "mongosh", "--quiet", "app", "--eval", js], timeout=60)
    return p.stdout.strip()


class Hammer:
    """Background GET loop against a URL; records status codes (0 = connection error)."""

    def __init__(self, url: str, path: str = "/whoami", interval: float = 0.05):
        self.url, self.path, self.interval = url, path, interval
        self.results: list[tuple[float, int, str]] = []
        self._stop = threading.Event()
        self._t = threading.Thread(target=self._run, daemon=True)

    def _run(self):
        with httpx.Client(timeout=5) as c:
            while not self._stop.is_set():
                try:
                    r = c.get(self.url + self.path)
                    body = r.json().get("version", "") if r.status_code == 200 else ""
                    self.results.append((time.time(), r.status_code, body))
                except (httpx.HTTPError, ValueError):
                    self.results.append((time.time(), 0, ""))
                time.sleep(self.interval)

    def __enter__(self):
        self._t.start()
        return self

    def __exit__(self, *a):
        self._stop.set()
        self._t.join(10)

    def errors(self):
        return [r for r in self.results if r[1] != 200]
