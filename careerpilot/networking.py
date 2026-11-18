"""LinkedIn networking contacts: discovery records, relevance scoring, duplicate checks,
English connection-note drafts and a MANUAL sending queue.

Nothing here logs in to LinkedIn, scrapes, or sends. A contact can only reach
'request_sent' / 'message_sent' with the user's confirmation text. Contacts must carry a
profile URL and a source (evidence); names are never invented.
"""

from __future__ import annotations

import re
import sqlite3

STATES = ("discovered", "shortlisted", "awaiting_approval", "ready_manual", "request_sent",
          "request_pending", "connected", "follow_up_prepared", "message_sent", "replied",
          "not_interested", "do_not_contact", "blocked", "status_unknown")
CONFIRM_REQUIRED = ("request_sent", "message_sent")
NOTE_LIMIT = 200  # the user's LinkedIn "Add a note" limit (user-reported, per account)
CATEGORIES = ("A", "B", "C")  # A recruiter, B hiring manager, C engineer / alumnus

SCHEMA = """
CREATE TABLE IF NOT EXISTS contacts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    employer TEXT NOT NULL,
    title TEXT NOT NULL,
    location TEXT,
    profile_url TEXT NOT NULL UNIQUE,
    category TEXT NOT NULL,
    domain TEXT,
    source_evidence TEXT NOT NULL,
    verified_on TEXT,
    related_job_id INTEGER,
    score INTEGER NOT NULL DEFAULT 0,
    score_reason TEXT,
    state TEXT NOT NULL DEFAULT 'discovered',
    note TEXT,
    confirmation TEXT,
    history TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now'))
);
"""


class NetworkingError(Exception):
    pass


def ensure_table(conn: sqlite3.Connection) -> None:
    with conn:
        conn.executescript(SCHEMA)


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (s or "").lower()).strip()


def score_contact(category: str, title: str, employer: str, target_companies: set[str],
                  has_open_vacancy: bool, location: str | None) -> tuple[int, str]:
    """Rubric from the spec: domain 30, target employer 25, vacancy link 20, Germany 15,
    student/early-careers relevance 10. An estimate of relevance, not of reply probability."""
    t = _norm(title)
    pts, why = 0, []
    if category == "A" or "recruit" in t or "talent" in t or "personal" in t:
        domain_hit = any(k in t for k in ("technical", "engineering", "embedded", "technisch",
                                          "automotive", "semiconductor"))
        pts += 30 if domain_hit else 18
        why.append("technical recruiting" if domain_hit else "recruiting (domain not stated)")
    elif category == "B":
        pts += 26
        why.append("engineering hiring manager")
    else:
        pts += 12
        why.append("industry peer")
    if any(_norm(c) and _norm(c) in _norm(employer) for c in target_companies):
        pts += 25
        why.append("target employer")
    if has_open_vacancy:
        pts += 20
        why.append("open relevant vacancy")
    if location and re.search(r"germany|deutschland|münchen|munich|berlin|hamburg|bremen|"
                              r"stuttgart|köln|frankfurt|nürnberg|dresden|hannover|ingolstadt|"
                              r"wolfsburg", location, re.I):
        pts += 15
        why.append("Germany-based")
    if any(k in t for k in ("campus", "university", "early career", "graduate", "student",
                            "hochschul", "praktik")):
        pts += 10
        why.append("student/early-careers")
    return min(pts, 100), ", ".join(why)


def priority(score: int) -> str:
    return ("Highest" if score >= 85 else "High" if score >= 70 else "Medium" if score >= 55
            else "Skip")


def find_duplicates(conn: sqlite3.Connection, name: str, employer: str,
                    profile_url: str) -> list[str]:
    """Everything that says this person was already handled (never assume 'new')."""
    ensure_table(conn)
    found = []
    if conn.execute("SELECT 1 FROM contacts WHERE profile_url = ?", (profile_url,)).fetchone():
        found.append("same profile URL already in contacts")
    n = _norm(name)
    for r in conn.execute("SELECT id, status, contact FROM linkedin_items "
                          "WHERE kind='outreach' AND contact IS NOT NULL"):
        if n and n in _norm(r["contact"]):
            found.append(f"linkedin_items #{r['id']} already covers this person ({r['status']})")
    return found


def company_application_status(conn: sqlite3.Connection, employer: str) -> list[str]:
    key = f"%{employer.split()[0]}%"
    rows = conn.execute(
        "SELECT a.status, j.id, j.title FROM applications a JOIN jobs j ON j.id = a.job_id "
        "WHERE j.company LIKE ? ORDER BY a.id DESC", (key,)).fetchall()
    return [f"job {r['id']} [{r['status']}] {r['title'][:50]}" for r in rows]


def add_contact(conn: sqlite3.Connection, *, name: str, employer: str, title: str,
                profile_url: str, category: str, source_evidence: str,
                location: str | None = None, domain: str | None = None,
                related_job_id: int | None = None, verified_on: str | None = None,
                target_companies: set[str] | None = None) -> int:
    ensure_table(conn)
    if category not in CATEGORIES:
        raise NetworkingError(f"category must be one of {CATEGORIES}")
    if not re.match(r"^https://([a-z]{2,3}\.)?linkedin\.com/in/\S+$", profile_url):
        raise NetworkingError("profile_url must be a real linkedin.com/in/... link "
                              "(never invent one)")
    if not (name.strip() and employer.strip() and title.strip() and source_evidence.strip()):
        raise NetworkingError("name, employer, title and source evidence are all required")
    dups = find_duplicates(conn, name, employer, profile_url)
    if dups:
        raise NetworkingError("duplicate: " + "; ".join(dups))
    score, why = score_contact(category, title, employer, target_companies or set(),
                               related_job_id is not None, location)
    with conn:
        return conn.execute(
            "INSERT INTO contacts (name, employer, title, location, profile_url, category, "
            "domain, source_evidence, verified_on, related_job_id, score, score_reason, state) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (name, employer, title, location, profile_url, category, domain, source_evidence,
             verified_on, related_job_id, score, why,
             "shortlisted" if score >= 55 else "discovered")).lastrowid


def draft_note(first_name: str, employer: str, category: str, *,
               applied_title: str | None = None,
               topic: str = "embedded systems and automotive software") -> str:
    """Professional English note <= 200 chars. States only facts from the approved profile
    (M.Sc. Embedded Systems Design; EEE background). 'Applied' wording is used ONLY when the
    caller passes the title of an application whose status is submitted."""
    if applied_title:
        note = (f"Hi {first_name}, I've applied for the {applied_title} role at {employer}. "
                f"My background is embedded systems and electronics; I'd be glad to connect.")
    elif category == "B":
        note = (f"Hi {first_name}, I'm an Embedded Systems Design master's student interested in "
                f"your team's work at {employer}. I'd appreciate connecting with you.")
    else:
        note = (f"Hi {first_name}, I'm pursuing an MSc in Embedded Systems Design in Germany, "
                f"interested in {topic}. I'd be glad to connect and follow your work at "
                f"{employer}.")
    if len(note) > NOTE_LIMIT:
        note = (f"Hi {first_name}, I'm an MSc Embedded Systems Design student in Germany "
                f"interested in {employer}'s engineering work. I'd be glad to connect.")
    if len(note) > NOTE_LIMIT:
        raise NetworkingError(f"note is {len(note)} chars (limit {NOTE_LIMIT}); shorten names")
    return note


def set_note(conn: sqlite3.Connection, contact_id: int, note: str) -> None:
    if len(note) > NOTE_LIMIT:
        raise NetworkingError(f"note is {len(note)} chars; limit is {NOTE_LIMIT}")
    with conn:
        conn.execute("UPDATE contacts SET note=?, updated_at=datetime('now') WHERE id=?",
                     (note, contact_id))


def set_state(conn: sqlite3.Connection, contact_id: int, state: str,
              confirmation: str | None = None) -> None:
    if state not in STATES:
        raise NetworkingError(f"state must be one of {STATES}")
    if state in CONFIRM_REQUIRED and not (confirmation or "").strip():
        raise NetworkingError("request_sent / message_sent need your confirmation text "
                              "(e.g. 'sent manually 2026-11-19 09:10')")
    row = conn.execute("SELECT state, note FROM contacts WHERE id=?", (contact_id,)).fetchone()
    if row is None:
        raise NetworkingError(f"No contact #{contact_id}")
    if state == "ready_manual" and not row["note"]:
        raise NetworkingError("add a note before marking ready for manual sending")
    if row["state"] in ("do_not_contact", "not_interested", "blocked") and state in (
            "ready_manual", "awaiting_approval", "follow_up_prepared"):
        raise NetworkingError(f"contact is '{row['state']}' - do not prepare further outreach")
    with conn:
        conn.execute("UPDATE contacts SET state=?, confirmation=COALESCE(?, confirmation), "
                     "history = history || ?, updated_at=datetime('now') WHERE id=?",
                     (state, confirmation, f"{state}: {confirmation or ''}\n", contact_id))


def manual_queue(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    ensure_table(conn)
    return conn.execute("SELECT * FROM contacts WHERE state IN ('shortlisted','awaiting_approval',"
                        "'ready_manual') ORDER BY score DESC, id").fetchall()
