"""Run the fake app and fake clock admin under uvicorn in background threads."""
from __future__ import annotations

import json
import socket
import threading
import time
from pathlib import Path

import uvicorn

from tests.grader.fakeapp.app import FakeState, make_app, make_clock_app


class _ThreadServer:
    def __init__(self, app) -> None:
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind(("127.0.0.1", 0))
        self.port = self.sock.getsockname()[1]
        cfg = uvicorn.Config(app, log_level="warning", access_log=False, lifespan="off",
                             limit_concurrency=1000, backlog=2048)
        self.server = uvicorn.Server(cfg)
        self.thread = threading.Thread(target=self.server.run, kwargs={"sockets": [self.sock]}, daemon=True)

    def start(self) -> None:
        self.thread.start()
        deadline = time.monotonic() + 10
        while not self.server.started:
            if time.monotonic() > deadline:
                raise RuntimeError("fake server didn't start")
            time.sleep(0.01)

    def stop(self) -> None:
        self.server.should_exit = True
        self.thread.join(timeout=5)
        self.sock.close()

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}"


class FakeStack:
    """``with FakeStack() as fs: fs.write_endpoints(path)``"""

    def __init__(self, stack: str = "fake-clean") -> None:
        self.stack = stack
        self.state = FakeState()
        self.app = _ThreadServer(make_app(self.state))
        self.clock = _ThreadServer(make_clock_app(self.state))

    def __enter__(self) -> FakeStack:
        self.app.start()
        self.clock.start()
        return self

    def __exit__(self, *exc) -> None:
        self.app.stop()
        self.clock.stop()

    def endpoints(self) -> dict:
        return {
            "stack": self.stack,
            "lb": self.app.url,
            "replicas": {"app-1": self.app.url, "app-2": self.app.url},
            "clock_admin": self.clock.url,
            "postgres_dsn": "postgresql://app:app@127.0.0.1:1/app",
            "mongo_url": "mongodb://127.0.0.1:1/app",
        }

    def write_endpoints(self, path: Path) -> Path:
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(self.endpoints(), indent=2))
        return path
