"""SQLite application database: connection helper and schema.

Tables
------
master_cv_documents  Master CV files you approved (tracked by SHA-256 fingerprint).
profile_facts        Verified facts about you. Every fact must come from the
                     Master CV or from information you explicitly confirmed.
                     Later agents may ONLY use facts from this table.
jobs                 Job postings found (internship, thesis, Werkstudent, full-time).
cv_versions          Job-specific CV files that were generated.
cover_letters        Job-specific cover letters that were generated.
applications         One row per application, with its status and your approval.
employer_responses   Replies from employers (interview invite, rejection, ...).
open_questions       Questions the system needs you to answer (missing information).
job_sightings        Every source a job was seen on (duplicates collapse into one job).
job_matches          Latest explainable suitability score (0-100) per job.
source_runs          Every search run per source: success, counts, error (=> last sync).
search_terms         Search terms generated from the facts or found by expansion, with yield.
watch_employers      Employers added to the watch list by search expansion.
user_documents       Application documents (transcripts, certificates, permits) + sensitivity.
form_answers         Personal information you provided for application forms.
application_attempts Every form-automation run (inspect / fill / submit) with evidence.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

SCHEMA_VERSION = 9

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS master_cv_documents (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    file_name        TEXT    NOT NULL,
    sha256           TEXT    NOT NULL UNIQUE,
    size_bytes       INTEGER NOT NULL,
    approved_by_user INTEGER NOT NULL DEFAULT 0 CHECK (approved_by_user IN (0, 1)),
    registered_at    TEXT    NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS profile_facts (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    category      TEXT NOT NULL,          -- e.g. education, experience, skill, language
    content       TEXT NOT NULL,
    source        TEXT NOT NULL CHECK (source IN ('master_cv', 'user_confirmed')),
    master_cv_id  INTEGER REFERENCES master_cv_documents(id),
    confirmed_at  TEXT NOT NULL DEFAULT (datetime('now')),
    -- columns below added in schema v2 (see _MIGRATION_V2 for existing databases)
    fact_key      TEXT,                   -- stable ID, e.g. 'f01'
    heading       TEXT,                   -- e.g. employer/role a fact belongs to
    is_private    INTEGER NOT NULL DEFAULT 0 CHECK (is_private IN (0, 1)),
    CHECK (source <> 'master_cv' OR master_cv_id IS NOT NULL)
);

CREATE TABLE IF NOT EXISTS jobs (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    title         TEXT NOT NULL,
    company       TEXT NOT NULL,
    location      TEXT,
    country       TEXT,
    job_type      TEXT NOT NULL CHECK (job_type IN
                    ('internship', 'master_thesis', 'werkstudent', 'full_time')),
    url           TEXT UNIQUE,
    source        TEXT,                   -- platform where the posting was found
    description   TEXT,
    language      TEXT,                   -- e.g. 'en', 'de'
    deadline      TEXT,
    discovered_at TEXT NOT NULL DEFAULT (datetime('now')),
    -- columns below added in schema v3 (see _ADD_COLUMNS for existing databases)
    dedup_key       TEXT,                 -- normalised company|title|city fingerprint
    employment_type TEXT,                 -- raw label from the source, e.g. 'Full-time'
    required_skills TEXT,                 -- JSON list of skills detected in the posting
    posted_at       TEXT,
    apply_url       TEXT,
    external_id     TEXT,
    last_seen_at    TEXT,
    record_status   TEXT,                 -- v4: 'verified' | 'incomplete'
    record_note     TEXT,
    posted_precision  TEXT,               -- v7: 'datetime' | 'date' (posted_at is UTC)
    date_source       TEXT,               -- v7: source field the posting date came from
    source_updated_at TEXT,               -- v7: last update at the source (UTC) - not "new"
    republished_at    TEXT                -- v7: re-publication date - not "new"
);

CREATE TABLE IF NOT EXISTS job_sightings (   -- every source where a job was seen
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id      INTEGER NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
    source      TEXT NOT NULL,
    url         TEXT,
    external_id TEXT,
    first_seen  TEXT NOT NULL DEFAULT (datetime('now')),
    last_seen   TEXT NOT NULL DEFAULT (datetime('now')),
    query       TEXT,                         -- v6: search term that found it
    UNIQUE (job_id, source)
);

CREATE TABLE IF NOT EXISTS user_documents (    -- v8: application documents vault
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    doc_type    TEXT NOT NULL,                 -- transcript, enrollment_certificate, ...
    file_path   TEXT NOT NULL,
    sha256      TEXT NOT NULL,
    sensitive   INTEGER NOT NULL CHECK (sensitive IN (0, 1)),
    description TEXT,
    added_at    TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE (doc_type, sha256)
);

CREATE TABLE IF NOT EXISTS form_answers (       -- v8: personal info YOU provided for forms
    key         TEXT PRIMARY KEY,              -- first_name, last_name, city, ...
    value       TEXT NOT NULL,
    sensitive   INTEGER NOT NULL DEFAULT 0 CHECK (sensitive IN (0, 1)),
    approved_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS application_attempts (  -- v8: every automation run
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    application_id INTEGER NOT NULL REFERENCES applications(id),
    mode           TEXT NOT NULL CHECK (mode IN ('inspect', 'fill', 'submit')),
    started_at     TEXT NOT NULL DEFAULT (datetime('now')),
    finished_at    TEXT,
    outcome        TEXT,      -- inspected | ready_for_review | stopped | submitted_confirmed |
                              -- submission_unconfirmed | error
    stop_reason    TEXT,
    url            TEXT,
    fields         TEXT,      -- JSON: every field, mapping, value shown (sensitive masked)
    evidence_dir   TEXT,      -- screenshots / page snapshots
    confirmation_text TEXT
);

CREATE TABLE IF NOT EXISTS search_terms (    -- v6: generated / expanded search terms
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    term        TEXT NOT NULL UNIQUE,
    lang        TEXT,
    discipline  TEXT,
    origin      TEXT NOT NULL CHECK (origin IN ('profile', 'expansion')),
    status      TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'paused')),
    created_at  TEXT NOT NULL DEFAULT (datetime('now')),
    last_used   TEXT,
    runs        INTEGER NOT NULL DEFAULT 0,
    results     INTEGER NOT NULL DEFAULT 0,
    hits        INTEGER NOT NULL DEFAULT 0       -- jobs found that became category A/B
);

CREATE TABLE IF NOT EXISTS watch_employers (  -- v6: employers added by search expansion
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    name        TEXT NOT NULL UNIQUE,
    origin      TEXT NOT NULL DEFAULT 'expansion',
    status      TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'paused')),
    good_jobs   INTEGER NOT NULL DEFAULT 0,
    created_at  TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS source_runs (     -- v5: one row per source per search run
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    source      TEXT NOT NULL,
    started_at  TEXT NOT NULL,
    finished_at TEXT NOT NULL DEFAULT (datetime('now')),
    ok          INTEGER NOT NULL CHECK (ok IN (0, 1)),
    fetched     INTEGER NOT NULL DEFAULT 0,
    relevant    INTEGER NOT NULL DEFAULT 0,
    new_jobs    INTEGER NOT NULL DEFAULT 0,
    updated     INTEGER NOT NULL DEFAULT 0,
    error       TEXT
);

CREATE TABLE IF NOT EXISTS job_matches (     -- latest suitability score per job
    job_id      INTEGER PRIMARY KEY REFERENCES jobs(id) ON DELETE CASCADE,
    score       INTEGER NOT NULL CHECK (score BETWEEN 0 AND 100),
    details     TEXT NOT NULL,                -- JSON: breakdown, matched, unknown, flags
    facts_hash  TEXT NOT NULL,                -- which version of your facts was used
    computed_at TEXT NOT NULL DEFAULT (datetime('now')),
    category    TEXT,                         -- v6: A strong | B good | C stretch | D unsuitable
    disciplines TEXT                          -- v6: JSON list of engineering disciplines
);

CREATE TABLE IF NOT EXISTS cv_versions (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id      INTEGER REFERENCES jobs(id) ON DELETE SET NULL,
    file_path   TEXT NOT NULL,
    notes       TEXT,
    created_at  TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS cover_letters (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id      INTEGER REFERENCES jobs(id) ON DELETE SET NULL,
    file_path   TEXT NOT NULL,
    created_at  TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS applications (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id           INTEGER NOT NULL REFERENCES jobs(id),
    cv_version_id    INTEGER REFERENCES cv_versions(id),
    cover_letter_id  INTEGER REFERENCES cover_letters(id),
    status           TEXT NOT NULL DEFAULT 'draft' CHECK (status IN
                       ('draft', 'awaiting_approval', 'approved', 'submitted',
                        'interview', 'offer', 'rejected', 'withdrawn')),
    approved_by_user INTEGER NOT NULL DEFAULT 0 CHECK (approved_by_user IN (0, 1)),
    submitted_at     TEXT,
    notes            TEXT,
    created_at       TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at       TEXT NOT NULL DEFAULT (datetime('now')),
    -- Safety rule: an application can never be marked submitted without your approval.
    CHECK (status NOT IN ('approved', 'submitted') OR approved_by_user = 1)
);

CREATE TABLE IF NOT EXISTS employer_responses (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    application_id INTEGER NOT NULL REFERENCES applications(id) ON DELETE CASCADE,
    response_type  TEXT NOT NULL CHECK (response_type IN
                     ('acknowledgement', 'interview_invite', 'assessment',
                      'offer', 'rejection', 'other')),
    summary        TEXT,
    received_at    TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS open_questions (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    question    TEXT NOT NULL,
    context     TEXT,                     -- which agent / job raised the question
    status      TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'answered', 'dismissed')),
    answer      TEXT,
    created_at  TEXT NOT NULL DEFAULT (datetime('now')),
    answered_at TEXT
);

-- v9: LinkedIn drafts (posts, comments, outreach, profile updates). Nothing is sent from here;
-- 'published_sent' is set only when you confirm you published/sent it yourself.
CREATE TABLE IF NOT EXISTS linkedin_items (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    kind          TEXT NOT NULL CHECK (kind IN ('post', 'comment', 'outreach', 'profile')),
    status        TEXT NOT NULL DEFAULT 'draft' CHECK (status IN
                    ('draft', 'awaiting_review', 'approved', 'published_sent', 'failed',
                     'needs_information')),
    title         TEXT NOT NULL,
    file_path     TEXT,                   -- markdown draft in private/linkedin/
    job_id        INTEGER REFERENCES jobs(id),
    contact       TEXT,                   -- name/role as stated in a posting or given by you
    planned_for   TEXT,                   -- YYYY-MM-DD (editorial calendar)
    confirmation  TEXT,                   -- your confirmation that it was published/sent
    reply         TEXT,                   -- reply you report back
    created_at    TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at    TEXT NOT NULL DEFAULT (datetime('now')),
    CHECK (status != 'published_sent' OR confirmation IS NOT NULL)
);

CREATE INDEX IF NOT EXISTS idx_applications_status ON applications(status);
CREATE INDEX IF NOT EXISTS idx_jobs_type ON jobs(job_type);
CREATE INDEX IF NOT EXISTS idx_open_questions_status ON open_questions(status);
"""


def connect(db_path: Path | str) -> sqlite3.Connection:
    """Open the database with foreign keys enforced and dict-like rows."""
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


# Columns added after v1. Existing databases get them via ALTER TABLE (data is kept).
_ADD_COLUMNS = {
    "profile_facts": [  # v2
        ("fact_key", "TEXT"),
        ("heading", "TEXT"),
        ("is_private", "INTEGER NOT NULL DEFAULT 0 CHECK (is_private IN (0, 1))"),
    ],
    "jobs": [  # v3
        ("dedup_key", "TEXT"),
        ("employment_type", "TEXT"),
        ("required_skills", "TEXT"),
        ("posted_at", "TEXT"),
        ("apply_url", "TEXT"),
        ("external_id", "TEXT"),
        ("last_seen_at", "TEXT"),
        ("record_status", "TEXT"),   # v4: 'verified' | 'incomplete'
        ("record_note", "TEXT"),     # v4: why a record is incomplete
        ("posted_precision", "TEXT"),   # v7
        ("date_source", "TEXT"),        # v7
        ("source_updated_at", "TEXT"),  # v7
        ("republished_at", "TEXT"),     # v7
    ],
    "applications": [                   # v8: submission evidence
        ("confirmation_ref", "TEXT"),
        ("confirmation_text", "TEXT"),
        ("submission_evidence", "TEXT"),
        ("submitted_documents", "TEXT"),   # JSON: file -> sha256 actually uploaded
    ],
    "linkedin_items": [("approved_sha256", "TEXT"),   # v9: exact text you approved
                       ("external_urn", "TEXT")],     # v9: LinkedIn post URN after publishing
    "job_sightings": [("query", "TEXT")],                              # v6
    "job_matches": [("category", "TEXT"), ("disciplines", "TEXT")],    # v6
}


def _migrate(conn: sqlite3.Connection) -> None:
    for table, columns in _ADD_COLUMNS.items():
        existing = {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
        for column, ddl in columns:
            if column not in existing:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {ddl}")
    conn.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_profile_facts_key ON profile_facts(fact_key)"
    )
    conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_jobs_dedup ON jobs(dedup_key)")
    # v7 backfill: older rows stored a plain publication date
    conn.execute("UPDATE jobs SET posted_precision = 'date', "
                 "date_source = COALESCE(date_source, source || ':posted_at (legacy)') "
                 "WHERE posted_precision IS NULL AND posted_at GLOB "
                 "'[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'")


def _backup_before_upgrade(db_path: Path, old_version: int) -> Path:
    """Copy the database (using SQLite's online backup) before changing its schema."""
    target = db_path.with_name(f"{db_path.stem}.backup-schema-v{old_version}{db_path.suffix}")
    if target.exists():
        return target
    src, dst = sqlite3.connect(db_path), sqlite3.connect(target)
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()
    return target


def init_db(db_path: Path | str) -> None:
    """Create or upgrade all tables. Safe to run repeatedly (existing data is kept).

    An existing database with an older schema is backed up first.
    """
    db_path = Path(db_path)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    if db_path.exists():
        probe = sqlite3.connect(db_path)
        old_version = probe.execute("PRAGMA user_version").fetchone()[0]
        probe.close()
        if 0 < old_version < SCHEMA_VERSION:
            _backup_before_upgrade(db_path, old_version)
    conn = connect(db_path)
    try:
        with conn:
            conn.executescript(SCHEMA_SQL)
            _migrate(conn)
            conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
    finally:
        conn.close()


def get_schema_version(conn: sqlite3.Connection) -> int:
    return conn.execute("PRAGMA user_version").fetchone()[0]
