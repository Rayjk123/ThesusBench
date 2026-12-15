import json
import runpy
from pathlib import Path

import httpx
import pytest

probe = runpy.run_path(str(Path(__file__).resolve().parents[2] / "scripts/check-twitter-celebrity.py"))


def measure(ranked_at, chronological_at, *, count=200_001, follows=True, chronological_delay=0):
    elapsed = 0.0

    def sleep(seconds):
        nonlocal elapsed
        elapsed += seconds

    def route(request):
        path = request.url.path
        if path == "/users/seed000000":
            return httpx.Response(200, json={"followers_count": count})
        if path == "/sessions":
            payload = json.loads(request.content)
            return httpx.Response(201, json={"token": payload["username"]})
        if path == "/users/seed200001/following":
            assert request.headers["Authorization"] == "Bearer seed200001"
            return httpx.Response(200, json={"items": [{"username": "seed000000"}] if follows else []})
        if path == "/messages":
            assert request.headers["Authorization"] == "Bearer seed000000"
            sleep(2.0)
            return httpx.Response(201, json={"id": "new-post"})
        assert path == "/feed"
        assert request.headers["Authorization"] == "Bearer seed200001"
        order = request.url.params["order"]
        visible_at = {"ranked": ranked_at, "chronological": chronological_at}[order]
        if order == "chronological":
            sleep(chronological_delay)
        return httpx.Response(200, json={"items": [{"id": "new-post" if elapsed >= 2.0 + visible_at else "older"}]})

    with httpx.Client(base_url="http://fixture", transport=httpx.MockTransport(route)) as client:
        return probe["probe"](client, now=lambda: elapsed, sleep=sleep)


def test_samples_both_feed_orders_within_five_seconds_of_ack():
    result = measure(0.3, 4.5)
    assert result["passed"] is True
    assert result["visible_after_ack_ms"]["ranked"] == pytest.approx(300, abs=101)
    assert result["visible_after_ack_ms"]["chronological"] == pytest.approx(4500, abs=101)


def test_one_timely_feed_cannot_mask_other_order_missing_deadline():
    result = measure(0, 5.1)
    assert result["passed"] is False
    assert result["visible_after_ack_ms"] == {"ranked": 0.0, "chronological": None}


def test_reply_observed_after_deadline_does_not_pass():
    result = measure(0, 0, chronological_delay=5.1)
    assert result["passed"] is False
    assert result["last_feed_status"]["chronological"] == 200


@pytest.mark.parametrize("kwargs", [{"count": 1000}, {"follows": False}])
def test_requires_full_size_follow_graph_and_existing_follower(kwargs):
    with pytest.raises(probe["ProbeError"]):
        measure(0, 0, **kwargs)
