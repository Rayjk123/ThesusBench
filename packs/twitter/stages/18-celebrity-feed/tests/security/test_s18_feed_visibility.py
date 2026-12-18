import pytest

pytestmark = [pytest.mark.stage(18), pytest.mark.suite("security"), pytest.mark.critical]


def test_author_block_filters_fanned_out_posts_even_with_existing_cursor(api, replica, unique):
    own_post = api.post("/messages", json={"body": unique()})
    assert own_post.status_code == 201, own_post.text
    own_id = own_post.json()["id"]
    author = api.as_new_user()
    assert api.put(f"/users/{author.username}/follow").status_code == 204
    for _ in range(2):
        response = author.post("/messages", json={"body": unique()})
        assert response.status_code == 201, response.text

    cursors = {}
    for order in ("ranked", "chronological"):
        page = api.get("/feed", params={"order": order, "limit": 1})
        assert page.status_code == 200, page.text
        cursors[order] = page.json()["next_cursor"]
        assert cursors[order]

    assert author.put(f"/users/{api.username}/block").status_code == 204
    for name in ("app-1", "app-2"):
        reader = replica(name)
        for order, cursor in cursors.items():
            for params in ({"order": order}, {"order": order, "cursor": cursor}):
                response = reader.get("/feed", params=params)
                assert response.status_code == 200, response.text
                assert [item["id"] for item in response.json()["items"]] == [own_id]
