import sqlite3

from careerpilot.database import SCHEMA_VERSION, connect, get_schema_version, init_db
from careerpilot.jobs.models import (
    RawJob,
    classify_job_type,
    dedup_key,
    html_to_text,
    infer_country,
)
from careerpilot.jobs.store import save_job


def _job(**kw):
    base = dict(source="manual", title="Embedded Software Intern (m/w/d)",
                company="Example GmbH", location="München, Germany", description="desc")
    base.update(kw)
    return RawJob(**base)


# ------------------------------------------------------------ helpers
def test_job_type_classification():
    assert classify_job_type("Werkstudent Embedded Software (m/w/d)") == "werkstudent"
    assert classify_job_type("Working Student FPGA") == "werkstudent"
    assert classify_job_type("Masterarbeit: HIL-Testautomatisierung") == "master_thesis"
    assert classify_job_type("Master Thesis - Functional Safety") == "master_thesis"
    assert classify_job_type("Praktikum Fahrzeugelektronik") == "internship"
    assert classify_job_type("Internship Embedded AI") == "internship"
    assert classify_job_type("Embedded Software Engineer") == "full_time"
    assert classify_job_type("Some title", employment_type="working_student") == "werkstudent"


def test_country_inference():
    assert infer_country("Stuttgart") == "DE"
    assert infer_country("Remote", "DE") == "DE"
    assert infer_country("Vienna, Austria") == "AT"
    assert infer_country("Eindhoven, Netherlands") == "NL"
    assert infer_country("Somewhere") is None
    assert infer_country("San Francisco, CA, USA") == "US"
    assert infer_country("Bangalore, India") == "IN"


def test_html_to_text():
    text = html_to_text("&lt;p&gt;Hello &amp;amp; welcome&lt;/p&gt;&lt;ul&gt;&lt;li&gt;VHDL&lt;/li&gt;&lt;/ul&gt;")
    assert "Hello & welcome" in text and "- VHDL" in text


def test_dedup_key_ignores_gender_tags_and_company_suffix():
    a = _job(title="FPGA Engineer (m/w/d)", company="Example GmbH")
    b = _job(title="FPGA Engineer (f/m/x)", company="Example", location="München")
    assert dedup_key(a) == dedup_key(b)
    assert dedup_key(a) != dedup_key(_job(title="FPGA Engineer", location="Berlin"))


# ------------------------------------------------------------ store
def test_duplicate_from_two_sources_stored_once(conn):
    id1, new1 = save_job(conn, _job(source="greenhouse", url="https://a/1"), ["vhdl"])
    id2, new2 = save_job(conn, _job(source="adzuna", url="https://b/2",
                                    title="Embedded Software Intern (f/m/x)"), ["vhdl"])
    conn.commit()
    assert id1 == id2 and new1 and not new2
    assert conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0] == 1
    sources = {r[0] for r in conn.execute("SELECT source FROM job_sightings")}
    assert sources == {"greenhouse", "adzuna"}


def test_same_url_is_duplicate(conn):
    save_job(conn, _job(url="https://x/1"), [])
    _, new = save_job(conn, _job(url="https://x/1", title="Different title"), [])
    assert not new


def test_different_city_is_different_job(conn):
    save_job(conn, _job(), [])
    _, new = save_job(conn, _job(location="Berlin"), [])
    assert new


def test_longer_description_replaces_snippet(conn):
    jid, _ = save_job(conn, _job(description="short snippet"), [])
    save_job(conn, _job(source="greenhouse", description="full text " * 20), ["c"])
    row = conn.execute("SELECT description, required_skills FROM jobs WHERE id=?", (jid,)).fetchone()
    assert row["description"].startswith("full text") and row["required_skills"] == '["c"]'


def test_job_fields_stored(conn):
    jid, _ = save_job(conn, _job(posted_at="2026-10-01", deadline="2026-12-01",
                                 apply_url="https://apply", employment_type="Full-time"), ["c"])
    row = conn.execute("SELECT * FROM jobs WHERE id=?", (jid,)).fetchone()
    assert (row["job_type"], row["country"], row["posted_at"], row["deadline"],
            row["apply_url"]) == ("internship", "DE", "2026-10-01", "2026-12-01", "https://apply")


# ------------------------------------------------------------ migration
def test_upgrade_from_v2_keeps_facts_and_makes_backup(tmp_path):
    db = tmp_path / "careerpilot.db"
    init_db(db)
    c = connect(db)
    c.execute("INSERT INTO profile_facts (category, content, source, fact_key) "
              "VALUES ('skill', 'VHDL', 'user_confirmed', 'f01')")
    c.execute("PRAGMA user_version = 2")
    c.commit()
    c.close()

    init_db(db)

    backup = tmp_path / "careerpilot.backup-schema-v2.db"
    assert backup.exists()
    c = connect(db)
    assert get_schema_version(c) == SCHEMA_VERSION >= 5
    assert c.execute("SELECT content FROM profile_facts").fetchone()[0] == "VHDL"
    cols = {r[1] for r in c.execute("PRAGMA table_info(jobs)")}
    assert {"dedup_key", "required_skills", "posted_at", "apply_url"} <= cols
    c.close()
    b = sqlite3.connect(backup)
    assert b.execute("SELECT content FROM profile_facts").fetchone()[0] == "VHDL"
    b.close()


# ------------------------------------------------------------ record status
def test_verified_record_needs_specific_url_and_full_description(conn):
    jid, _ = save_job(conn, _job(source="greenhouse", url="https://gh.example/jobs/1",
                                 description="x" * 400), [])
    row = conn.execute("SELECT record_status, record_note FROM jobs WHERE id=?", (jid,)).fetchone()
    assert tuple(row) == ("verified", "")


def test_incomplete_records_explain_why(conn):
    a, _ = save_job(conn, _job(url=None, description=""), [])
    b, _ = save_job(conn, _job(source="adzuna", title="Other", url="https://adz/1",
                               description="snippet " * 60), [])
    notes = dict(conn.execute("SELECT id, record_note FROM jobs").fetchall())
    assert "no link" in notes[a] and "no description" in notes[a]
    assert "snippet" in notes[b]


def test_snippet_upgraded_to_verified_when_full_source_found(conn):
    jid, _ = save_job(conn, _job(source="adzuna", url="https://adz/1", description="short"), [])
    save_job(conn, _job(source="greenhouse", url="https://gh.example/jobs/1",
                        description="full " * 100), [])
    assert conn.execute("SELECT record_status FROM jobs WHERE id=?", (jid,)).fetchone()[0] \
        == "verified"


def test_sighting_keeps_source_url_and_discovery_date(conn):
    jid, _ = save_job(conn, _job(source="bundesagentur", url="https://ba.example/job/1"), [])
    row = conn.execute("SELECT source, url, first_seen FROM job_sightings WHERE job_id=?",
                       (jid,)).fetchone()
    assert row["url"] == "https://ba.example/job/1" and row["first_seen"]


def test_remove_source_deletes_only_its_own_jobs(conn):
    from careerpilot.jobs.store import remove_source
    shared, _ = save_job(conn, _job(source="adzuna", url="https://adz/1"), [])
    save_job(conn, _job(source="greenhouse", url="https://gh.example/jobs/1"), [])  # same job
    only, _ = save_job(conn, _job(source="adzuna", title="Adzuna only", url="https://adz/2"), [])
    conn.execute("INSERT INTO profile_facts (category, content, source) "
                 "VALUES ('skill', 'C', 'user_confirmed')")
    sightings, jobs = remove_source(conn, "adzuna")
    ids = {r[0] for r in conn.execute("SELECT id FROM jobs")}
    assert (sightings, jobs) == (2, 1) and ids == {shared}
    assert conn.execute("SELECT COUNT(*) FROM profile_facts").fetchone()[0] == 1
