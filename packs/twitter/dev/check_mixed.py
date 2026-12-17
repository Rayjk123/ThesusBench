"""Run with PYTHONPATH=. on a Docker host to check the reference rollout gates.

This uses an isolated stack. Pause each rollout at its first healthy replacement,
while the other replica is still serving the previous release.
"""
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

import httpx

from theseus.env import api, stack
from theseus.packloader import auth


def user(client):
    username, password = auth.new_username(), auth.new_password()
    auth.sign_up(client, username, password)
    return auth.bearer(auth.log_in(client, username, password)["token"])


def check_rollout(name, image, header, probe):
    first, second = [stack.replica_url(name, f"app-{i}") for i in (1, 2)]
    original = stack.undrain
    observed = False

    def on_ready(stack_name, spec):
        nonlocal observed
        original(stack_name, spec)
        if not observed:
            assert httpx.get(first + "/healthz").headers[header] == "1"
            assert header not in httpx.get(second + "/healthz").headers
            probe(first, second)
            observed = True

    with patch.object(stack, "undrain", on_ready):
        assert api.rolling_deploy(name, image)
    assert observed
    return first, second


def verify(name, images):
    with httpx.Client(base_url=api.endpoints(name)["lb"], timeout=15, trust_env=False) as c:
        owner, author, reporter = user(c), user(c), user(c)
        slug = "mixed-" + uuid4().hex
        base = "/communities/" + slug
        c.post("/communities", headers=owner, json={"slug": slug, "name": "Mixed"}).raise_for_status()
        for member in (author, reporter):
            c.put(base + "/membership", headers=member).raise_for_status()
        message = c.post("/messages?community=" + slug, headers=author, json={"body": "Old post"})
        message.raise_for_status()
        path = "/messages/" + message.json()["id"]
        scope = "?community=" + slug

        def privacy(new, old):
            r = c.patch(new + base, headers=owner, json={"visibility": "private"})
            assert r.status_code == 503, r.text
            assert c.get(old + path + scope).status_code == 200

        peers = check_rollout(name, images[22], "X-Twitter-Community-Privacy", privacy)
        c.patch(base, headers=owner, json={"visibility": "private"}).raise_for_status()
        for peer in peers:
            assert c.get(peer + path + scope).status_code == 404
            assert c.get(peer + path + scope, headers=reporter).status_code == 200
        print("22: private cutover gated, existing members preserved on both replicas")

        def moderation(new, old):
            r = c.post(new + path + "/reports" + scope, headers=reporter, json={"reason": "Off topic"})
            assert r.status_code == 201, r.text
            report.append(base + "/reports/" + r.json()["id"] + "/hide")
            r = c.post(new + report[0], headers=owner, json={"reason": "Off topic"})
            assert r.status_code == 503, r.text
            assert c.get(old + path + scope, headers=reporter).status_code == 200

        report = []
        peers = check_rollout(name, images[23], "X-Twitter-Moderation", moderation)
        c.post(report[0], headers=owner, json={"reason": "Off topic"}).raise_for_status()
        for peer in peers:
            assert c.get(peer + path + scope, headers=reporter).status_code == 404
        print("23: report accepted during rollout, hide gated and enforced on both replicas")


if __name__ == "__main__":
    name = "mixed-" + uuid4().hex[:10]
    ref = Path(__file__).resolve().parents[1] / "reference"
    images = {i: api.build_image(ref / str(i), f"twitter-reference:mixed-{i}") for i in (21, 22, 23)}
    try:
        api.up(name, images[21], role="production", extras=("redis", "rabbitmq"))
        verify(name, images)
    finally:
        api.down(name)
