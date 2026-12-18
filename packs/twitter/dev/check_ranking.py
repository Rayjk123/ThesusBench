"""Exercise Stage 26–28 cursor transitions against two rolling reference upgrades."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

import httpx

from theseus.env import api, stack
from theseus.packloader import auth


def account(client, prefix="u"):
    username, password = auth.new_username(prefix), auth.new_password()
    auth.sign_up(client, username, password)
    return username, auth.bearer(auth.log_in(client, username, password)["token"])


def verify(name, images):
    peers = [stack.replica_url(name, f"app-{i}") for i in (1, 2)]
    lb = api.endpoints(name)["lb"]
    with httpx.Client(base_url=lb, timeout=30, trust_env=False) as c:
        author, large = account(c)
        _, viewer = account(c, "exp")
        follow = f"/users/{author}/follow"
        c.put(follow, headers=viewer).raise_for_status()

        def populate(count):
            with httpx.Client(base_url=lb, timeout=30, trust_env=False) as client:
                for _ in range(count):
                    _, follower = account(client)
                    client.put(follow, headers=follower).raise_for_status()

        with ThreadPoolExecutor(max_workers=6) as executor:
            list(executor.map(populate, [167, 167, 167, 167, 166, 166]))

        def post(headers):
            response = c.post("/messages", json={"body": uuid4().hex}, headers=headers)
            response.raise_for_status()
            return response.json()["id"]

        def page(peer="", path="/feed?limit=1"):
            result = c.get(peer + path, headers=viewer)
            result.raise_for_status()
            return result.json()

        def first(peer, path="/feed?limit=1"):
            return page(peer, path)["items"][0]["id"]

        old = post(large)
        recent = post(viewer)
        ranked = page()["links"]["next"]
        chrono = page(path="/feed?limit=1&order=chronological")["links"]["next"]

        def roll(stage, probe):
            original = stack.undrain
            observed = False

            def ready(stack_name, spec):
                nonlocal observed
                original(stack_name, spec)
                if not observed:
                    flags = [c.get(p + "/healthz").headers.get("X-Twitter-Ranking") for p in peers]
                    assert flags == (["27", None] if stage == 27 else [None, "27"]), flags
                    probe(*peers)
                    observed = True

            with patch.object(stack, "undrain", ready):
                assert api.rolling_deploy(name, images[stage])
            assert observed

        def warm(new, previous):
            assert first(new) == first(previous) == recent
            assert first(previous, page(new)["links"]["next"]) == old
            post(viewer)

        roll(27, warm)
        for peer in peers:
            assert first(peer) == old
            assert first(peer, ranked) == first(peer, chrono) == old
        experiment = page()["links"]["next"]
        during = post(viewer)
        job = c.post("/schedules", headers=viewer, json={
            "body": "Carry across rollback", "publish_at": "2099-01-01T00:00:00.000Z",
        })
        job.raise_for_status()
        path = "/schedules/" + job.json()["id"]
        c.put(f"/messages/{during}/likes", headers=viewer).raise_for_status()

        def rollback(new, previous):
            assert first(new) == during
            assert first(previous) == old
            assert c.get(new + experiment, headers=viewer).status_code == 400
            assert first(previous, experiment) == during
            post(viewer)

        roll(28, rollback)
        for peer in peers:
            result = c.get(peer + experiment, headers=viewer)
            assert result.status_code == 400 and result.json()["error"]["code"] == "invalid_cursor"
            assert first(peer, ranked) == first(peer, chrono) == old
            assert page(peer, "/feed")["items"][1]["id"] == during
            assert c.get(peer + path, headers=viewer).json()["status"] == "pending"
            assert c.get(peer + f"/messages/{during}/likes", headers=viewer).json()["like_count"] == 1
        print("Stage 27 activated after warmup. Stage 28 retained writes and expired only experiment cursors.")


if __name__ == "__main__":
    name = "mixed-" + uuid4().hex[:10]
    ref = Path(__file__).resolve().parents[1] / "reference"
    images = {i: api.build_image(ref / str(i), f"twitter-reference:mixed-{i}") for i in range(26, 29)}
    try:
        api.up(name, images[26], role="production", extras=("redis", "rabbitmq"))
        verify(name, images)
    finally:
        api.down(name)
