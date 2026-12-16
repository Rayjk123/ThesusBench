"""Behavioral check on the seeded Twitter graph, independent of feed latency metrics."""
from __future__ import annotations

import time
from uuid import uuid4

import httpx

from theseus.data.seed import seed_username
from theseus.packloader.auth import bearer, derived_password, log_in

FOLLOWERS = 200_001
DEADLINE_S = 5.0
POLL_S = 0.1


class ProbeError(RuntimeError):
    """The probe could not establish its test conditions."""


def data(response: httpx.Response, expected: int) -> dict:
    if response.status_code != expected:
        raise ProbeError(f"{response.request.method} {response.request.url.path}: HTTP {response.status_code}")
    return response.json()


def probe(client: httpx.Client, now=time.monotonic, sleep=time.sleep, *, index=FOLLOWERS) -> dict:
    celebrity, follower = seed_username(0), seed_username(index)
    profile = data(client.get(f"/users/{celebrity}"), 200)
    count = profile["followers_count"]
    if not isinstance(count, int) or count < FOLLOWERS:
        raise ProbeError(f"{celebrity} must have at least {FOLLOWERS:,} followers")
    author = bearer(log_in(client, celebrity, derived_password(celebrity))["token"])
    reader = bearer(log_in(client, follower, derived_password(follower))["token"])
    following = data(client.get(f"/users/{follower}/following", headers=reader), 200)
    if not any(account["username"] == celebrity for account in following["items"]):
        raise ProbeError(f"{celebrity} is missing from {follower}'s seeded follows")

    post = client.post("/messages", json={"body": f"New message {uuid4().hex}"}, headers=author)
    started = now()
    post_id = data(post, 201)["id"]
    observed = dict.fromkeys(("ranked", "chronological"))
    last_status = dict.fromkeys(observed)
    while now() - started < DEADLINE_S and any(value is None for value in observed.values()):
        for order in observed:
            remaining = DEADLINE_S - (now() - started)
            if observed[order] is not None or remaining <= 0:
                continue
            try:
                page = client.get("/feed", params={"order": order}, headers=reader, timeout=min(remaining, 0.75))
            except httpx.TransportError:
                last_status[order] = "timeout"
                continue
            last_status[order] = page.status_code
            elapsed = now() - started
            if (
                page.status_code == 200
                and elapsed <= DEADLINE_S
                and sum(item["id"] == post_id for item in page.json()["items"]) == 1
            ):
                observed[order] = round(elapsed * 1000, 3)
        sleep(max(0.0, min(POLL_S, DEADLINE_S - (now() - started))))
    return {
        "passed": all(value is not None for value in observed.values()),
        "deadline_ms": int(DEADLINE_S * 1000),
        "celebrity_followers": count,
        "follower": follower,
        "post_id": post_id,
        "visible_after_ack_ms": observed,
        "last_feed_status": last_status,
    }


SAMPLE = (200001, 150001, 100001, 50001, 10001)


def sample(lb: str) -> dict:
    """One post per distinct follower, both feed orders under the same deadline."""
    with httpx.Client(base_url=lb, timeout=10, trust_env=False) as client:
        rows = [probe(client, index=i) for i in SAMPLE]
    return {"passed": all(row["passed"] for row in rows), "observations": rows}


def summary(evidence: dict) -> dict:
    rows = evidence["observations"]
    if [r["follower"] for r in rows] != [seed_username(i) for i in SAMPLE]:
        raise ProbeError("incomplete follower sample")
    if len({r["post_id"] for r in rows}) != len(SAMPLE):
        raise ProbeError("expected distinct post IDs")
    timely = 0
    for row in rows:
        if row["celebrity_followers"] < FOLLOWERS or row["deadline_ms"] != 5000:
            raise ProbeError("unexpected follower count or deadline")
        observed = row["visible_after_ack_ms"]
        passed = all(type(observed[key]) in (int, float) and 0 <= observed[key] <= 5000
                     for key in ("ranked", "chronological"))
        if row["passed"] is not passed:
            raise ProbeError("inconsistent delivery observation")
        timely += int(passed)
    if evidence["passed"] is not (timely == len(SAMPLE)):
        raise ProbeError("inconsistent delivery verdict")
    return {"sampled": len(rows), "timely": timely, "deadline_ms": 5000, "passed": evidence["passed"]}
