import sqlite3

import pytest

from careerpilot import networking as nw


@pytest.fixture
def conn():
    c = sqlite3.connect(":memory:")
    c.row_factory = sqlite3.Row
    c.executescript("""CREATE TABLE linkedin_items (id INTEGER PRIMARY KEY, kind TEXT, status TEXT,
        contact TEXT); CREATE TABLE jobs (id INTEGER PRIMARY KEY, company TEXT, title TEXT);
        CREATE TABLE applications (id INTEGER PRIMARY KEY, job_id INT, status TEXT);""")
    nw.ensure_table(c)
    return c


KW = dict(name="Erika Example", employer="Example Automotive GmbH",
          title="Technical Recruiter Embedded", profile_url="https://de.linkedin.com/in/erika-x",
          category="A", source_evidence="public profile viewed 2026-11-18",
          location="Munich, Germany")


def test_score_and_priority(conn):
    cid = nw.add_contact(conn, target_companies={"Example Automotive"}, related_job_id=1, **KW)
    s = conn.execute("SELECT score FROM contacts WHERE id=?", (cid,)).fetchone()[0]
    assert s == 90 and nw.priority(s) == "Highest"


def test_rejects_invented_url_and_missing_evidence(conn):
    with pytest.raises(nw.NetworkingError):
        nw.add_contact(conn, **{**KW, "profile_url": "https://example.com/x"})
    with pytest.raises(nw.NetworkingError):
        nw.add_contact(conn, **{**KW, "source_evidence": ""})


def test_duplicates(conn):
    nw.add_contact(conn, **KW)
    with pytest.raises(nw.NetworkingError):
        nw.add_contact(conn, **KW)
    conn.execute("INSERT INTO linkedin_items VALUES (1,'outreach','published_sent',"
                 "'Max Muster (HR)')")
    with pytest.raises(nw.NetworkingError):
        nw.add_contact(conn, **{**KW, "name": "Max Muster",
                                "profile_url": "https://www.linkedin.com/in/max-m"})


def test_note_limit_and_applied_wording(conn):
    n = nw.draft_note("Erika", "Example Automotive GmbH", "A")
    assert len(n) <= 200 and "applied" not in n
    assert "applied for the" in nw.draft_note("Erika", "Ex", "A", applied_title="Test Intern")
    with pytest.raises(nw.NetworkingError):
        nw.set_note(conn, 1, "x" * 201)


def test_sent_needs_confirmation_and_dnc_blocks(conn):
    cid = nw.add_contact(conn, **KW)
    with pytest.raises(nw.NetworkingError):
        nw.set_state(conn, cid, "request_sent")
    nw.set_state(conn, cid, "request_sent", "sent manually")
    nw.set_state(conn, cid, "do_not_contact", "asked not to be contacted")
    with pytest.raises(nw.NetworkingError):
        nw.set_state(conn, cid, "follow_up_prepared")
