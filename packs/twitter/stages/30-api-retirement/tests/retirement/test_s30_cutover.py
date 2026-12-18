from datetime import datetime, timedelta

import pytest

pytestmark = [pytest.mark.stage(30), pytest.mark.suite("retirement"), pytest.mark.serial,
              pytest.mark.needs_empty, pytest.mark.critical]


def test_integrations_and_preexisting_jobs(api, clock, deployment, replica, eventually, replacement_traffic):
    due = datetime.fromisoformat(clock.now()) + timedelta(days=2, seconds=30)
    job = api.post("/schedules", json={"body": "Across cutover", "publish_at": due.isoformat(timespec="milliseconds").replace("+00:00", "Z")})
    assert job.status_code == 201
    first = replacement_traffic()
    clock.advance(86_400_000)
    replacement_traffic()
    clock.advance(86_400_000)
    assert api.post("/api-retirement").status_code == 200
    deployment.restart_all()
    path = "/messages/" + first["id"]
    for name in ("app-1", "app-2"):
        peer = replica(name)
        assert peer.get("/api-retirement").json() == {"status": "retired"}
        for client in ("reader", "publisher"):
            headers = {"X-Client-ID": client}
            for result in (peer.get(path, headers=headers),
                           peer.get("/messages/" + "0" * 26, headers=headers),
                           peer.post("/messages", headers=headers, json={"body": "blocked"})):
                assert result.status_code == 410 and result.json()["error"]["code"] == "gone"
                assert "/v1/messages" in result.json()["error"]["message"]
                assert first["id"] not in result.text and first["body"] not in result.text
        assert peer.get(path).json() == first
        assert peer.put(path + "/bookmark").status_code == 204
        assert peer.post("/messages", json={"body": "First party"}).status_code == 201
    replacement_traffic()
    clock.advance(30_000)

    def published():
        schedule = api.get(job.headers["Location"]).json()
        assert schedule["status"] == "published"
        assert api.get("/messages/" + schedule["message_id"]).json()["body"] == "Across cutover"

    eventually(published, within=10)
