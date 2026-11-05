import sqlite3

import pytest

from careerpilot.database import SCHEMA_VERSION, connect, get_schema_version, init_db

EXPECTED_TABLES = {
    "master_cv_documents", "profile_facts", "jobs", "cv_versions", "cover_letters",
    "applications", "employer_responses", "open_questions",
}


def test_all_tables_created(conn):
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert EXPECTED_TABLES <= tables


def test_schema_version_set(conn):
    assert get_schema_version(conn) == SCHEMA_VERSION


def test_init_is_repeatable_and_keeps_data(settings, conn):
    conn.execute("INSERT INTO jobs (title, company, job_type) VALUES ('X', 'Y', 'internship')")
    conn.commit()
    init_db(settings.db_path)
    with connect(settings.db_path) as c2:
        assert c2.execute("SELECT COUNT(*) FROM jobs").fetchone()[0] == 1


def test_foreign_keys_enforced(conn):
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("INSERT INTO applications (job_id) VALUES (999)")


def test_invalid_job_type_rejected(conn):
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("INSERT INTO jobs (title, company, job_type) VALUES ('X', 'Y', 'freelance')")


def _make_job(conn) -> int:
    return conn.execute(
        "INSERT INTO jobs (title, company, job_type) VALUES ('Data Intern', 'ACME', 'internship')"
    ).lastrowid


def test_cannot_submit_without_user_approval(conn):
    job_id = _make_job(conn)
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("INSERT INTO applications (job_id, status) VALUES (?, 'submitted')", (job_id,))


def test_can_submit_with_user_approval(conn):
    job_id = _make_job(conn)
    conn.execute(
        "INSERT INTO applications (job_id, status, approved_by_user) VALUES (?, 'submitted', 1)",
        (job_id,),
    )


def test_profile_fact_requires_valid_source(conn):
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            "INSERT INTO profile_facts (category, content, source) VALUES ('skill', 'X', 'guessed')"
        )


def test_master_cv_fact_must_reference_cv(conn):
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            "INSERT INTO profile_facts (category, content, source) VALUES ('skill', 'X', 'master_cv')"
        )
