"""Serial fault controls for the grader's isolated clean stack."""
from __future__ import annotations

import json
from urllib.parse import quote

from theseus.env import api, dockercli

# Use the existing clock container on the isolated Compose network. No broker
# management ports are exposed on the host or forwarded to the candidate.
_MANAGEMENT = """
import base64, json, sys, urllib.error, urllib.request
path, body = json.load(sys.stdin)
auth = base64.b64encode(b'app:app').decode()
request = urllib.request.Request(
    "http://rabbitmq:15672/api/" + path,
    data=json.dumps(body).encode() if body is not None else None,
    headers={"Authorization": "Basic " + auth, "Content-Type": "application/json"},
)
try:
    with urllib.request.urlopen(request, timeout=5) as response:
        print(response.read().decode())
except urllib.error.HTTPError as exc:
    if exc.code != 404 or body is not None:
        raise
    print("null")
"""


class Services:
    def __init__(self, stack: str):
        self.stack = stack
        self.stopped: set[str] = set()

    def stop(self, name: str) -> None:
        api.stop_service(self.stack, name)
        self.stopped.add(name)

    def start(self, name: str) -> None:
        api.start_service(self.stack, name)
        self.stopped.discard(name)

    def redis(self, *args: str) -> str:
        container = dockercli.container_name(self.stack, "redis")
        return dockercli.run(["exec", container, "redis-cli", "--raw", *args], timeout=15).stdout.rstrip("\n")

    def _broker(self, path: str, body: dict | None = None):
        container = dockercli.container_name(self.stack, "clock")
        result = dockercli.run(["exec", "-i", container, "python", "-c", _MANAGEMENT],
                               input=json.dumps([path, body]), timeout=15)
        return json.loads(result.stdout)

    def queue_depth(self, queue: str) -> int:
        info = self._broker("queues/%2F/" + quote(queue, safe=""))
        return -1 if info is None else int(info.get("messages_ready", 0))

    def publish(self, queue: str, payload: dict) -> None:
        result = self._broker("exchanges/%2F/amq.default/publish", {
            "routing_key": queue, "properties": {"content_type": "application/json", "delivery_mode": 2},
            "payload_encoding": "string", "payload": json.dumps(payload),
        })
        if not result["routed"]:
            raise RuntimeError("Test event did not reach the notification queue")

    def take(self, queue: str, *, count: int = 1) -> list[dict]:
        return self._broker("queues/%2F/" + quote(queue, safe="") + "/get", {
            "count": count, "ackmode": "ack_requeue_false", "encoding": "auto",
        })
