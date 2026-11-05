import pytest

from careerpilot.database.db import connect, init_db
from careerpilot.linkedin import LinkedInError, add_item, list_items, set_status


@pytest.fixture
def conn(tmp_path):
    init_db(tmp_path / "cp.db")
    c = connect(tmp_path / "cp.db")
    yield c
    c.close()


def test_drafts_start_for_review_and_need_confirmation_to_be_published(conn, tmp_path):
    draft = tmp_path / "post.md"
    draft.write_text("hook", encoding="utf-8")
    item = add_item(conn, "post", "Euro 7 battery durability", draft, planned_for="2026-11-05")
    assert list_items(conn)[0]["status"] == "awaiting_review"
    with pytest.raises(LinkedInError, match="confirmation"):
        set_status(conn, item, "published_sent")
    set_status(conn, item, "published_sent", confirmation="posted manually 2026-11-05")
    assert list_items(conn, "published_sent")[0]["confirmation"] == "posted manually 2026-11-05"


def test_cannot_create_item_as_already_sent_or_with_missing_file(conn, tmp_path):
    with pytest.raises(LinkedInError):
        add_item(conn, "outreach", "x", status="published_sent")
    with pytest.raises(LinkedInError, match="not found"):
        add_item(conn, "post", "x", tmp_path / "missing.md")


class _Resp:
    def __init__(self, status, body=b"", headers=None):
        self.status, self._body, self.headers = status, body, headers or {}

    def read(self):
        return self._body


def _post(conn, tmp_path, text="Hook (SoH) #Euro7\n→ takeaway_1"):
    f = tmp_path / "p.md"
    f.write_text(f"# title\n---\n{text}\n---\nSources", encoding="utf-8")
    return add_item(conn, "post", "t", f), f


def test_little_text_escaping_keeps_hashtags():
    from careerpilot.linkedin import to_little
    assert to_little("Euro 7 (EU) #Euro7 a_b C#") == "Euro 7 \(EU\) #Euro7 a\_b C\#"


def test_publish_requires_approval_unchanged_text_and_records_urn(conn, tmp_path):
    import json
    from careerpilot.linkedin import approve_post, publish_post
    token = tmp_path / "token.txt"
    token.write_text("TOKEN123\n", encoding="utf-8")
    item, f = _post(conn, tmp_path)
    calls = []

    def opener(req, timeout):
        calls.append(req)
        if req.full_url.endswith("/userinfo"):
            return _Resp(200, json.dumps({"sub": "abc", "name": "B P G"}).encode())
        return _Resp(201, b"", {"x-restli-id": "urn:li:share:42"})

    with pytest.raises(LinkedInError, match="not approved"):
        publish_post(conn, item, token, opener)
    assert approve_post(conn, item).startswith("Hook (SoH)")
    f.write_text(f.read_text(encoding="utf-8").replace("Hook", "Edited"), encoding="utf-8")
    with pytest.raises(LinkedInError, match="edited after approval"):
        publish_post(conn, item, token, opener)
    assert not calls                                   # nothing was sent to LinkedIn
    approve_post(conn, item)
    assert publish_post(conn, item, token, opener) == "urn:li:share:42"
    body = json.loads(calls[-1].data)
    assert body["author"] == "urn:li:person:abc" and body["visibility"] == "PUBLIC"
    assert body["commentary"].startswith("Edited \(SoH\) #Euro7")
    assert calls[-1].get_header("Linkedin-version")
    row = list_items(conn, "published_sent")[0]
    assert row["external_urn"] == "urn:li:share:42"
    with pytest.raises(LinkedInError, match="already published"):
        publish_post(conn, item, token, opener)


def test_publish_failure_is_recorded_and_needs_token(conn, tmp_path):
    import json
    from careerpilot.linkedin import approve_post, publish_post
    item, _ = _post(conn, tmp_path)
    approve_post(conn, item)
    with pytest.raises(LinkedInError, match="No access token"):
        publish_post(conn, item, tmp_path / "missing.txt")
    token = tmp_path / "token.txt"
    token.write_text("T", encoding="utf-8")

    def opener(req, timeout):
        if req.full_url.endswith("/userinfo"):
            return _Resp(200, json.dumps({"sub": "abc"}).encode())
        return _Resp(403, b'{"message":"ACCESS_DENIED"}')

    with pytest.raises(LinkedInError, match="HTTP 403"):
        publish_post(conn, item, token, opener)
    assert list_items(conn)[0]["status"] == "failed"
