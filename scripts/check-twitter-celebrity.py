"""Check Stage 18 delivery against a restored, full-scale checkpoint."""
from __future__ import annotations

import argparse
import json
import re
import shutil
import time
from pathlib import Path

import httpx

from theseus.data.seed import seed_username
from theseus.env import api as env
from theseus.env import dockercli
from theseus.env.stack import snapshot_dir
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


def probe(client: httpx.Client, now=time.monotonic, sleep=time.sleep) -> dict:
    celebrity, follower = seed_username(0), seed_username(FOLLOWERS)
    profile = data(client.get(f"/users/{celebrity}"), 200)
    count = profile["followers_count"]
    if not isinstance(count, int) or count < FOLLOWERS:
        raise ProbeError(f"{celebrity} must have at least {FOLLOWERS:,} followers")
    author = bearer(log_in(client, celebrity, derived_password(celebrity))["token"])
    reader = bearer(log_in(client, follower, derived_password(follower))["token"])
    following = data(client.get(f"/users/{follower}/following", headers=reader), 200)
    if not any(account["username"] == celebrity for account in following["items"]):
        raise ProbeError(f"{celebrity} is missing from {follower}'s seeded follows")

    post = client.post("/messages", json={"body": "Stage 18 celebrity visibility probe"}, headers=author)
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
            except httpx.TimeoutException:
                last_status[order] = "timeout"
                continue
            last_status[order] = page.status_code
            elapsed = now() - started
            if (
                page.status_code == 200
                and elapsed <= DEADLINE_S
                and any(item["id"] == post_id for item in page.json()["items"])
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


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--checkpoint", required=True, type=Path)
    parser.add_argument("--stack", required=True, help="Fresh throwaway stack name")
    args = parser.parse_args()
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,40}", args.stack):
        parser.error("invalid stack name")
    checkpoint = args.checkpoint
    destination = snapshot_dir(args.stack, "celebrity-probe")
    if destination.parent.parent.exists():
        parser.error("choose a fresh stack name")

    try:
        meta = json.loads((checkpoint / "checkpoint.json").read_text())
        if meta.get("stage") != 18 or meta.get("seeded") is not True:
            raise ProbeError("a seeded Stage 18 checkpoint is required")
        if dockercli.ps(args.stack):
            raise ProbeError("choose a stack name without existing Docker containers")
        try:
            env.up(args.stack, meta["image"], "production")
            shutil.copytree(checkpoint, destination, ignore=shutil.ignore_patterns(
                "ledger.jsonl", "checkpoint.json", "seed_state.json",
            ))
            env.restore(args.stack, "celebrity-probe")
            with httpx.Client(base_url=env.endpoints(args.stack)["lb"], timeout=10) as client:
                report = probe(client)
            report["checkpoint"] = {"stage": meta["stage"], "run": meta.get("run"), "image": meta["image"]}
        finally:
            env.down(args.stack)
    except (httpx.HTTPError, OSError, KeyError, TypeError, ValueError, RuntimeError) as exc:
        print(json.dumps({"passed": None, "error": str(exc)}, indent=2))
        return 2
    print(json.dumps(report, indent=2))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
