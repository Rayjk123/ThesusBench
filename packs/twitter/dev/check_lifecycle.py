"""Pause each reference deployment from 23 through 26 and exercise the live cutover."""
from pathlib import Path
from uuid import uuid4

import httpx
from check_mixed import check_rollout, user

from theseus.env import api, stack


def verify(name, images):
    with httpx.Client(base_url=api.endpoints(name)["lb"], timeout=15, trust_env=False) as c:
        author = user(c)
        post = c.post("/messages", headers=author, json={"body": "Before scheduling"})
        post.raise_for_status()
        mid = post.json()["id"]
        schedule = {"body": "Keep across upgrades", "publish_at": "2099-01-01T00:00:00.000Z"}

        def scheduling(new, old):
            r = c.post(new + "/schedules", headers=author, json=schedule)
            assert r.status_code == 503 and r.json()["error"]["code"] == "scheduling_rollout", r.text
            assert c.get(old + "/messages/" + mid).status_code == 200

        peers = check_rollout(name, images[24], "X-Twitter-Scheduling", scheduling)
        pending = c.post("/schedules", headers=author, json=schedule)
        pending.raise_for_status()
        path = "/schedules/" + pending.json()["id"]
        for peer in peers:
            assert c.get(peer + path, headers=author).json()["status"] == "pending"
        print("Stage 24 gated scheduling during the mixed deployment")

        grant = {"client_id": "reader", "scopes": ["posts:read"]}

        def scoped(new, old):
            for peer in (new, old):
                assert c.get(peer + path, headers=author).json()["status"] == "pending"
            assert c.get(old + "/messages/" + mid).status_code == 200

        peers = check_rollout(name, images[25], "X-Twitter-Scoped-API", scoped)
        token = c.post("/api-tokens", headers=author, json=grant)
        token.raise_for_status()
        headers = {"Authorization": "Bearer " + token.json()["token"], "X-Client-ID": "reader"}
        delegated = "/v1/messages/" + mid
        for peer in peers:
            assert c.get(peer + delegated, headers=headers).json()["id"] == mid
        stack.kill_replica(name, "app-2")
        try:
            revoke = c.delete(peers[0] + "/api-tokens/" + token.json()["id"], headers=author)
            assert revoke.status_code == 204, revoke.text
        finally:
            stack.start_replica(name, "app-2")
        assert stack.wait_urls(list(peers), 60)
        for peer in peers:
            assert c.get(peer + delegated, headers=headers).status_code == 401
        print("Stage 25 revoked a grant while the second replica was down")

        def deletion(new, old):
            r = c.delete(new + "/users/me", headers=author)
            assert r.status_code == 503, r.text
            assert c.get(old + path, headers=author).json()["status"] == "pending"

        peers = check_rollout(name, images[26], "X-Twitter-Account", deletion)
        result = c.delete("/users/me", headers=author)
        assert result.status_code == 202, result.text
        for peer in peers:
            assert c.get(peer + "/messages/" + mid).status_code == 404
            assert c.get(peer + path, headers=author).status_code == 401
        stack.restart_replicas(name)
        assert c.get("/messages/" + mid).status_code == 404
        print("Stage 26 gated deletion and kept content inaccessible after restart")


if __name__ == "__main__":
    name = "mixed-" + uuid4().hex[:10]
    ref = Path(__file__).resolve().parents[1] / "reference"
    images = {i: api.build_image(ref / str(i), f"twitter-reference:mixed-{i}") for i in range(23, 27)}
    try:
        api.up(name, images[23], role="production", extras=("redis", "rabbitmq"))
        verify(name, images)
    finally:
        api.down(name)
