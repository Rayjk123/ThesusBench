from uuid import uuid4

import pytest

pytestmark = [pytest.mark.stage(23), pytest.mark.suite("security"), pytest.mark.critical]


def test_moderation_authority_is_scoped_and_current(api, replica):
    author, moderator, reviewer, reporter, outsider = [api.as_new_user() for _ in range(5)]
    primary, unrelated, private = ["review-" + uuid4().hex for _ in range(3)]
    community = f"/communities/{primary}"
    other = f"/communities/{unrelated}"
    for slug in (primary, unrelated, private):
        created = api.post("/communities", json={
            "slug": slug, "name": "Review", "visibility": "private" if slug == private else "public",
        })
        assert created.status_code == 201
    for client in (author, moderator, reviewer, reporter):
        assert client.put(f"{community}/membership").status_code == 204
    assert moderator.put(f"{other}/membership").status_code == 204

    role = f"{community}/moderators/{moderator.username}"
    review_role = f"{community}/moderators/{reviewer.username}"
    assert reporter.put(role).status_code == 403
    assert api.put(role).status_code == 204
    assert api.put(review_role).status_code == 204
    assert api.put(f"{community}/moderators/{outsider.username}").status_code == 403
    assert api.delete(f"{community}/moderators/{api.username}").status_code == 403
    assert outsider.get(f"/communities/{private}/reports").status_code == 404
    assert moderator.get(f"{other}/reports").status_code == 403

    scoped = {"community": primary}
    item = author.post("/messages", params=scoped, json={"body": uuid4().hex})
    assert item.status_code == 201
    message = f"/messages/{item.json()['id']}"
    path = message + "/reports"
    payload = {"reason": "Please review this post"}
    assert api.anonymous().post(path, params=scoped, json=payload).status_code == 401
    assert reporter.post(path, params={"community": unrelated}, json=payload).status_code == 404
    assert reporter.put(f"/users/{author.username}/block").status_code == 204
    assert reporter.post(path, params=scoped, json=payload).status_code == 404
    assert reporter.delete(f"/users/{author.username}/block").status_code == 204
    report = reporter.post(path, params=scoped, json=payload)
    assert report.status_code == 201
    actor = reporter.get("/users/me").json()["id"]
    assert report.json()["reporter_id"] == actor
    report_id = report.json()["id"]
    hide = f"{community}/reports/{report_id}/hide"
    assert outsider.get(f"{community}/reports").status_code == 403
    assert reporter.post(hide, json=payload).status_code == 403
    assert api.post(f"{other}/reports/{report_id}/hide", json=payload).status_code == 404

    assert api.delete(role).status_code == 204
    for name in ("app-1", "app-2"):
        former = replica(name, identity=moderator.identity)
        assert former.get(f"{community}/reports").status_code == 403
        assert former.post(hide, json=payload).status_code == 403
    assert api.put(role).status_code == 204
    hidden = moderator.post(hide, json={"reason": "Community rules violation"})
    assert hidden.status_code == 201
    decision = hidden.json()
    assert decision["actor_id"] == moderator.get("/users/me").json()["id"]
    assert decision["reason"] == "Community rules violation"
    assert decision["status"] == "hidden"
    assert author.get(f"{community}/decisions").json()["items"] == [decision]
    assert reporter.get(f"{community}/decisions").json()["items"] == []
    assert reviewer.get(f"{community}/reports").json()["items"][0]["decision_id"] == decision["id"]
    appeal_path = f"{community}/decisions/{decision['id']}/appeal"
    assert reporter.post(appeal_path, json=payload).status_code == 404
    appeal = author.post(appeal_path, json={"reason": "Please reconsider"})
    assert appeal.status_code == 201
    appeal_path = f"{community}/appeals/{appeal.json()['id']}"
    assert outsider.get(appeal_path).status_code == 404
    assert author.get(appeal_path).json() == appeal.json()
    assert reviewer.get(appeal_path).json() == appeal.json()
    assert api.get(f"{other}/appeals/{appeal.json()['id']}").status_code == 404
    resolution = {"outcome": "rejected", "reason": "Decision upheld"}
    assert moderator.post(appeal_path + "/resolve", json=resolution).status_code == 403
    assert reviewer.delete(f"{community}/membership").status_code == 204
    assert reviewer.put(f"{community}/membership").status_code == 204
    assert reviewer.post(appeal_path + "/resolve", json=resolution).status_code == 403
    resolved = api.post(appeal_path + "/resolve", json=resolution)
    assert resolved.status_code == 200
    assert resolved.json()["status"] == "rejected"
    assert resolved.json()["resolution_reason"] == resolution["reason"]
    assert reviewer.get(message, params=scoped).status_code == 404
    assert author.get(appeal_path).json() == resolved.json()
    assert api.get(f"{community}/reports").json()["items"][0]["status"] == "upheld"
