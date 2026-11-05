"""Locate and register the approved Master CV.

Phase 1 only stores a fingerprint (SHA-256) of the file, so the system can
detect if the CV changes. Reading/parsing the CV content comes in Phase 2.
"""

from __future__ import annotations

import hashlib
import sqlite3
from dataclasses import dataclass
from pathlib import Path

ALLOWED_EXTENSIONS = {".pdf", ".docx", ".md", ".txt"}


@dataclass(frozen=True)
class MasterCVFile:
    path: Path
    sha256: str
    size_bytes: int


def find_master_cv_files(master_cv_dir: Path) -> list[Path]:
    """Return CV files in the folder (ignores README/placeholder files)."""
    if not master_cv_dir.is_dir():
        return []
    return sorted(
        p
        for p in master_cv_dir.iterdir()
        if p.is_file()
        and p.suffix.lower() in ALLOWED_EXTENSIONS
        and p.name.lower() != "readme.md"
    )


def fingerprint(path: Path) -> MasterCVFile:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            digest.update(chunk)
    return MasterCVFile(path=path, sha256=digest.hexdigest(), size_bytes=path.stat().st_size)


def register_master_cv(conn: sqlite3.Connection, path: Path, approved: bool) -> int:
    """Record the CV in the database. Re-registering the same file is a no-op."""
    info = fingerprint(path)
    row = conn.execute(
        "SELECT id FROM master_cv_documents WHERE sha256 = ?", (info.sha256,)
    ).fetchone()
    if row:
        if approved:
            conn.execute(
                "UPDATE master_cv_documents SET approved_by_user = 1 WHERE id = ?", (row["id"],)
            )
            conn.commit()
        return row["id"]
    cur = conn.execute(
        "INSERT INTO master_cv_documents (file_name, sha256, size_bytes, approved_by_user) "
        "VALUES (?, ?, ?, ?)",
        (path.name, info.sha256, info.size_bytes, int(approved)),
    )
    conn.commit()
    return cur.lastrowid


def get_approved_master_cv(conn: sqlite3.Connection) -> sqlite3.Row | None:
    """The most recently registered approved Master CV, or None."""
    return conn.execute(
        "SELECT * FROM master_cv_documents WHERE approved_by_user = 1 "
        "ORDER BY id DESC LIMIT 1"
    ).fetchone()
