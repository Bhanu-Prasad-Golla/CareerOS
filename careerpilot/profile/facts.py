"""Career Knowledge Base: verified facts about the user.

Facts are imported from a JSON file kept in the private folder (never in Git).
Each entry looks like:

    {"key": "f01", "category": "contact", "content": "...",
     "source": "master_cv" | "user_confirmed",
     "from_cv": true,          # optional: fact is based on the Master CV
     "heading": "...",         # optional: e.g. employer the fact belongs to
     "private": false}         # optional: true = never shown on CVs

Rules enforced here:
- source must be 'master_cv' or 'user_confirmed'
- facts based on the CV are linked to the approved Master CV (one must exist)
- an existing fact is never silently overwritten; changing one is an error
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from careerpilot.profile.master_cv import get_approved_master_cv

VALID_SOURCES = ("master_cv", "user_confirmed")
REQUIRED_FIELDS = ("key", "category", "content", "source")


class FactError(ValueError):
    pass


def load_facts_file(path: Path) -> list[dict]:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(data, list):
        raise FactError("Facts file must contain a JSON list.")
    return data


def _validate(facts: list[dict]) -> None:
    seen: set[str] = set()
    for i, fact in enumerate(facts, 1):
        missing = [f for f in REQUIRED_FIELDS if not str(fact.get(f, "")).strip()]
        if missing:
            raise FactError(f"Entry {i}: missing {', '.join(missing)}")
        if fact["source"] not in VALID_SOURCES:
            raise FactError(f"Entry {i} ({fact['key']}): invalid source '{fact['source']}'")
        if fact["key"] in seen:
            raise FactError(f"Duplicate key '{fact['key']}'")
        seen.add(fact["key"])


def import_facts(conn: sqlite3.Connection, facts: list[dict]) -> tuple[int, int]:
    """Insert facts. Returns (inserted, already_present). All-or-nothing."""
    _validate(facts)
    cv = get_approved_master_cv(conn)
    needs_cv = any(f["source"] == "master_cv" or f.get("from_cv") for f in facts)
    if needs_cv and cv is None:
        raise FactError("No approved Master CV registered - run register-cv first.")

    inserted = unchanged = 0
    with conn:  # one transaction: either every fact is saved or none
        for f in facts:
            cv_id = cv["id"] if (f["source"] == "master_cv" or f.get("from_cv")) else None
            row = (f["category"], f["content"], f["source"], cv_id,
                   f.get("heading"), int(bool(f.get("private", False))))
            existing = conn.execute(
                "SELECT category, content, source, master_cv_id, heading, is_private "
                "FROM profile_facts WHERE fact_key = ?", (f["key"],)
            ).fetchone()
            if existing:
                if tuple(existing) != row:
                    raise FactError(
                        f"Fact '{f['key']}' already exists with different content; "
                        "refusing to overwrite an approved fact."
                    )
                unchanged += 1
                continue
            conn.execute(
                "INSERT INTO profile_facts (fact_key, category, content, source, "
                "master_cv_id, heading, is_private) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (f["key"], *row),
            )
            inserted += 1
    return inserted, unchanged


def list_facts(conn: sqlite3.Connection, include_private: bool = True) -> list[sqlite3.Row]:
    sql = "SELECT * FROM profile_facts"
    if not include_private:
        sql += " WHERE is_private = 0"
    return conn.execute(sql + " ORDER BY fact_key, id").fetchall()


def fact_summary(conn: sqlite3.Connection) -> dict[str, int]:
    row = conn.execute(
        "SELECT COUNT(*) AS total,"
        " SUM(source = 'master_cv') AS master_cv,"
        " SUM(source = 'user_confirmed') AS user_confirmed,"
        " SUM(is_private) AS private"
        " FROM profile_facts"
    ).fetchone()
    return {k: (row[k] or 0) for k in ("total", "master_cv", "user_confirmed", "private")}
