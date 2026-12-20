"""Bug #304: a post edit must be visible in the project-scoped post list."""

from tests.integration.test_media_visuals import (  # noqa: F401  (fixtures + helpers)
    _hdr,
    _posts,
    _user,
    claude,
)


def test_patched_content_is_returned_by_project_list(client, db_session):
    u = _user(db_session, "rt-1")
    post = _posts(db_session, u.id, "rt1", n=1)[0]
    project_id, post_id = post.project_id, post.id
    new_text = "Edited copy that the Content tab must show."

    r = client.patch(f"/api/posts/{post_id}", json={"content": new_text}, headers=_hdr(u))
    assert r.status_code == 200, r.text

    listed = client.get(
        "/api/posts/", params={"project_id": project_id, "page_size": 500}, headers=_hdr(u)
    )
    assert listed.status_code == 200, listed.text
    item = next(i for i in listed.json()["items"] if i["id"] == post_id)
    assert item["content"] == new_text
    assert item["word_count"] == len(new_text.split())
