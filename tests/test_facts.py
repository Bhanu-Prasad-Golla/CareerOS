import json
import sqlite3

import pytest

from careerpilot.cli import main
from careerpilot.database import SCHEMA_VERSION, connect, get_schema_version, init_db
from careerpilot.profile.facts import FactError, fact_summary, import_facts, list_facts
from careerpilot.profile.master_cv import register_master_cv

SAMPLE = [
    {"key": "t1", "category": "skill", "source": "master_cv", "content": "C"},
    {"key": "t2", "category": "skill", "source": "user_confirmed", "from_cv": True, "content": "VHDL"},
    {"key": "t3", "category": "availability", "source": "user_confirmed", "private": True,
     "content": "private detail"},
]


@pytest.fixture
def cv_conn(settings, conn):
    cv = settings.master_cv_dir / "cv.txt"
    cv.write_text("test cv")
    register_master_cv(conn, cv, approved=True)
    return conn


def test_import_and_summary(cv_conn):
    assert import_facts(cv_conn, SAMPLE) == (3, 0)
    assert fact_summary(cv_conn) == {"total": 3, "master_cv": 1, "user_confirmed": 2, "private": 1}


def test_cv_based_facts_linked_to_master_cv(cv_conn):
    import_facts(cv_conn, SAMPLE)
    rows = {r["fact_key"]: r["master_cv_id"] for r in list_facts(cv_conn)}
    assert rows["t1"] is not None and rows["t2"] is not None and rows["t3"] is None


def test_reimport_is_idempotent(cv_conn):
    import_facts(cv_conn, SAMPLE)
    assert import_facts(cv_conn, SAMPLE) == (0, 3)
    assert fact_summary(cv_conn)["total"] == 3


def test_changed_fact_is_not_overwritten(cv_conn):
    import_facts(cv_conn, SAMPLE)
    changed = [dict(SAMPLE[0], content="C and Java")]
    with pytest.raises(FactError):
        import_facts(cv_conn, changed)
    assert list_facts(cv_conn)[0]["content"] == "C"


def test_master_cv_fact_rejected_without_approved_cv(conn):
    with pytest.raises(FactError):
        import_facts(conn, SAMPLE[:1])
    assert fact_summary(conn)["total"] == 0


def test_invalid_source_rejects_whole_batch(cv_conn):
    bad = SAMPLE + [{"key": "t4", "category": "skill", "source": "guessed", "content": "X"}]
    with pytest.raises(FactError):
        import_facts(cv_conn, bad)
    assert fact_summary(cv_conn)["total"] == 0


def test_duplicate_keys_rejected(cv_conn):
    with pytest.raises(FactError):
        import_facts(cv_conn, [SAMPLE[1], SAMPLE[1]])


def test_private_facts_hidden_when_requested(cv_conn):
    import_facts(cv_conn, SAMPLE)
    keys = [r["fact_key"] for r in list_facts(cv_conn, include_private=False)]
    assert keys == ["t1", "t2"]


def test_migration_from_v1_keeps_data(tmp_path):
    db = tmp_path / "old.db"
    old = sqlite3.connect(db)
    old.executescript(
        "CREATE TABLE master_cv_documents (id INTEGER PRIMARY KEY, file_name TEXT);"
        "CREATE TABLE profile_facts (id INTEGER PRIMARY KEY, category TEXT, content TEXT,"
        " source TEXT, master_cv_id INTEGER, confirmed_at TEXT);"
        "INSERT INTO master_cv_documents VALUES (1, 'cv.pdf');"
        "PRAGMA user_version = 1;"
    )
    old.close()
    init_db(db)
    c = connect(db)
    cols = {r[1] for r in c.execute("PRAGMA table_info(profile_facts)")}
    assert {"fact_key", "heading", "is_private"} <= cols
    assert get_schema_version(c) == SCHEMA_VERSION
    assert c.execute("SELECT file_name FROM master_cv_documents").fetchone()[0] == "cv.pdf"
    c.close()


def test_cli_import_and_list(settings, capsys):
    main(["init"], settings=settings)
    (settings.master_cv_dir / "cv.md").write_text("# cv")
    main(["register-cv", "--yes"], settings=settings)
    facts_file = settings.private_dir / "facts.json"
    facts_file.write_text(json.dumps(SAMPLE), encoding="utf-8")
    assert main(["import-facts", str(facts_file), "--yes"], settings=settings) == 0
    capsys.readouterr()
    assert main(["facts", "--public-only"], settings=settings) == 0
    out = capsys.readouterr().out
    assert "VHDL" in out and "private detail" not in out
