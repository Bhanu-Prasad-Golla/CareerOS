"""LinkedIn drafts: posts, comments, recruiter outreach and profile updates.

CareerPilot only PREPARES LinkedIn content. It never logs in, scrapes, posts, comments or
sends messages. You publish/send manually and then confirm it here; an item can only be
marked 'published_sent' with your confirmation.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

STATUSES = ("draft", "awaiting_review", "approved", "published_sent", "failed",
            "needs_information")
KINDS = ("post", "comment", "outreach", "profile")


class LinkedInError(Exception):
    pass


def add_item(conn: sqlite3.Connection, kind: str, title: str, file_path: Path | None = None,
             job_id: int | None = None, contact: str | None = None,
             planned_for: str | None = None, status: str = "awaiting_review") -> int:
    if kind not in KINDS:
        raise LinkedInError(f"kind must be one of {KINDS}")
    if status == "published_sent":
        raise LinkedInError("New items cannot start as published/sent")
    if file_path is not None and not Path(file_path).is_file():
        raise LinkedInError(f"Draft file not found: {file_path}")
    with conn:
        return conn.execute(
            "INSERT INTO linkedin_items (kind, status, title, file_path, job_id, contact, "
            "planned_for) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (kind, status, title, str(file_path) if file_path else None, job_id, contact,
             planned_for)).lastrowid


def set_status(conn: sqlite3.Connection, item_id: int, status: str,
               confirmation: str | None = None, reply: str | None = None) -> None:
    if status not in STATUSES:
        raise LinkedInError(f"status must be one of {STATUSES}")
    if status == "published_sent" and not (confirmation or "").strip():
        raise LinkedInError("Marking as published/sent needs your confirmation text "
                            "(e.g. 'posted manually 2026-11-05 09:00')")
    with conn:
        cur = conn.execute(
            "UPDATE linkedin_items SET status = ?, confirmation = COALESCE(?, confirmation), "
            "reply = COALESCE(?, reply), updated_at = datetime('now') WHERE id = ?",
            (status, confirmation, reply, item_id))
    if cur.rowcount == 0:
        raise LinkedInError(f"No LinkedIn item #{item_id}")


def list_items(conn: sqlite3.Connection, status: str | None = None) -> list[sqlite3.Row]:
    sql, args = "SELECT * FROM linkedin_items", ()
    if status:
        sql, args = sql + " WHERE status = ?", (status,)
    return conn.execute(sql + " ORDER BY COALESCE(planned_for, created_at), id", args).fetchall()


# ---------------------------------------------------------------------------
# Publishing through LinkedIn's official API ("Share on LinkedIn", w_member_social).
# The access token is created by YOU in LinkedIn's Developer Portal token generator and saved
# by you in private/linkedin/token.txt. CareerPilot never asks for, prints or logs it.
# A post is published only if (1) you approved it, (2) the text is byte-identical to the
# approved text, and (3) it has not been published before.
# ---------------------------------------------------------------------------

import hashlib
import json
import re
import urllib.error
import urllib.request

API_VERSION = "202610"          # LinkedIn-Version header (YYYYMM); 202511 sunsets 16.11.2026
POSTS_URL = "https://api.linkedin.com/rest/posts"
USERINFO_URL = "https://api.linkedin.com/v2/userinfo"
_RESERVED = set("|{}@[]()<>#\*_~")


def post_text(file_path: Path) -> str:
    """The publishable text: everything between the first two lines that are exactly '---'."""
    lines = Path(file_path).read_text(encoding="utf-8").splitlines()
    marks = [i for i, ln in enumerate(lines) if ln.strip() == "---"]
    if len(marks) < 2:
        raise LinkedInError(f"{file_path}: post text must be between two '---' lines")
    return "\n".join(lines[marks[0] + 1:marks[1]]).strip()


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def to_little(text: str) -> str:
    """Escape LinkedIn 'little' reserved characters; '#word' stays a real hashtag."""
    out = []
    for i, ch in enumerate(text):
        if ch == "#" and i + 1 < len(text) and (text[i + 1].isalnum()) and \
                (i == 0 or not text[i - 1].isalnum()):
            out.append(ch)
        elif ch in _RESERVED:
            out.append("\\" + ch)
        else:
            out.append(ch)
    return "".join(out)


def approve_post(conn: sqlite3.Connection, item_id: int) -> str:
    row = conn.execute("SELECT * FROM linkedin_items WHERE id = ?", (item_id,)).fetchone()
    if row is None or row["kind"] != "post":
        raise LinkedInError(f"#{item_id} is not a post")
    if row["status"] == "published_sent":
        raise LinkedInError(f"#{item_id} is already published")
    text = post_text(row["file_path"])
    with conn:
        conn.execute("UPDATE linkedin_items SET status = 'approved', approved_sha256 = ?, "
                     "updated_at = datetime('now') WHERE id = ?", (_sha(text), item_id))
    return text


def _token(token_file: Path) -> str:
    if not token_file.is_file():
        raise LinkedInError(f"No access token file: {token_file} (see the setup guide)")
    token = token_file.read_text(encoding="utf-8").strip()
    if not token or any(c.isspace() for c in token):
        raise LinkedInError(f"{token_file} must contain only the access token on one line")
    return token


def _request(req, opener):
    try:
        resp = (opener or urllib.request.urlopen)(req, timeout=30)
        return resp.status, dict(resp.headers), resp.read()
    except urllib.error.HTTPError as exc:          # body explains the API error
        return exc.code, dict(exc.headers or {}), exc.read()


def whoami(token_file: Path, opener=None) -> dict:
    req = urllib.request.Request(USERINFO_URL,
                                 headers={"Authorization": f"Bearer {_token(token_file)}"})
    status, _, body = _request(req, opener)
    if status != 200:
        raise LinkedInError(f"LinkedIn userinfo failed (HTTP {status}): "
                            f"{body[:200].decode('utf-8', 'replace')}")
    data = json.loads(body)
    if not data.get("sub"):
        raise LinkedInError("LinkedIn did not return a member id - is 'openid profile' granted?")
    return {"person_urn": f"urn:li:person:{data['sub']}", "name": data.get("name", "")}


def publish_post(conn: sqlite3.Connection, item_id: int, token_file: Path,
                 opener=None) -> str:
    row = conn.execute("SELECT * FROM linkedin_items WHERE id = ?", (item_id,)).fetchone()
    if row is None or row["kind"] != "post":
        raise LinkedInError(f"#{item_id} is not a post")
    if row["status"] == "published_sent" or row["external_urn"]:
        raise LinkedInError(f"#{item_id} was already published ({row['external_urn']})")
    if row["status"] != "approved" or not row["approved_sha256"]:
        raise LinkedInError(f"#{item_id} is not approved - approve it first")
    text = post_text(row["file_path"])
    if _sha(text) != row["approved_sha256"]:
        raise LinkedInError(f"#{item_id} was edited after approval - approve the new text first")
    me = whoami(token_file, opener)
    body = json.dumps({
        "author": me["person_urn"], "commentary": to_little(text), "visibility": "PUBLIC",
        "distribution": {"feedDistribution": "MAIN_FEED", "targetEntities": [],
                         "thirdPartyDistributionChannels": []},
        "lifecycleState": "PUBLISHED", "isReshareDisabledByAuthor": False,
    }).encode("utf-8")
    req = urllib.request.Request(POSTS_URL, data=body, method="POST", headers={
        "Authorization": f"Bearer {_token(token_file)}", "Content-Type": "application/json",
        "X-Restli-Protocol-Version": "2.0.0", "LinkedIn-Version": API_VERSION})
    status, headers, resp = _request(req, opener)
    urn = {k.lower(): v for k, v in headers.items()}.get("x-restli-id")
    if status != 201 or not urn:
        set_status(conn, item_id, "failed")
        raise LinkedInError(f"LinkedIn rejected the post (HTTP {status}): "
                            f"{resp[:300].decode('utf-8', 'replace')}")
    with conn:
        conn.execute("UPDATE linkedin_items SET status = 'published_sent', external_urn = ?, "
                     "confirmation = ?, updated_at = datetime('now') WHERE id = ?",
                     (urn, f"LinkedIn API 201 Created, {urn}", item_id))
    return urn
