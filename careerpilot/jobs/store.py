"""Save jobs to SQLite, collapsing duplicates into one vacancy.

Two postings are the same vacancy if they share the same URL or the same
normalised company + title + city (see models.dedup_key). Every source a job
was seen on is kept in job_sightings.
"""

from __future__ import annotations

import json
import re
import sqlite3

from careerpilot.jobs.freshness import day_bounds_utc, earliest_instant, parse_timestamp
from careerpilot.jobs.models import (
    RawJob,
    classify_job_type,
    dedup_key,
    detect_language,
    infer_country,
)

# Fields filled in later if the first source did not provide them.
_FILLABLE = ("location", "country", "employment_type", "deadline", "apply_url", "language",
             "source_updated_at", "republished_at")


def _better_posting(old: tuple, new: tuple) -> bool:
    """Should the new (posted_at, precision, source) replace the stored original date?

    The EARLIEST original publication wins (a repost elsewhere must not make a job new).
    On the same Berlin day a precise timestamp beats a plain date.
    """
    if not new[0]:
        return False
    if not old[0]:
        return True
    old_start, new_start = earliest_instant(old[0], old[1]), earliest_instant(new[0], new[1])
    if old[1] == "date" and new[1] == "datetime":
        start, end = day_bounds_utc(old[0])
        if start <= new_start < end:
            return True
    if new[1] == "date" and old[1] == "datetime":
        start, end = day_bounds_utc(new[0])
        if start <= old_start < end:
            return False
    return new_start < old_start


def save_job(conn: sqlite3.Connection, job: RawJob, required_skills: list[str]) -> tuple[int, bool]:
    """Insert or merge a job. Returns (job_id, is_new). Caller commits."""
    key = dedup_key(job)
    posted, precision = parse_timestamp(job.posted_at)
    updated, _ = parse_timestamp(job.source_updated_at)
    republished, _ = parse_timestamp(job.republished_at)
    values = {
        "title": job.title.strip(),
        "company": job.company.strip(),
        "location": job.location,
        "country": infer_country(job.location, job.country),
        "job_type": job.job_type or classify_job_type(job.title, job.employment_type),
        "url": job.url or None,
        "source": job.source,
        "description": job.description or "",
        "language": detect_language(job.description),
        "deadline": job.deadline,
        "dedup_key": key,
        "employment_type": job.employment_type,
        "required_skills": json.dumps(sorted(required_skills)),
        "posted_at": posted,
        "posted_precision": precision,
        "date_source": job.date_source if posted else None,
        "source_updated_at": updated,
        "republished_at": republished,
        "apply_url": job.apply_url,
        "external_id": job.external_id,
    }

    row = conn.execute(
        "SELECT * FROM jobs WHERE dedup_key = ? OR (url IS NOT NULL AND url = ?) LIMIT 1",
        (key, values["url"]),
    ).fetchone()

    if row is None:
        cols = list(values) + ["last_seen_at"]
        conn.execute(
            f"INSERT INTO jobs ({', '.join(cols)}) "
            f"VALUES ({', '.join('?' * len(values))}, datetime('now'))",
            list(values.values()),
        )
        job_id = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
        is_new = True
    else:
        job_id, is_new = row["id"], False
        updates = {f: values[f] for f in _FILLABLE if not row[f] and values[f]}
        if _better_posting((row["posted_at"], row["posted_precision"], row["date_source"]),
                           (posted, precision, values["date_source"])):
            updates.update(posted_at=posted, posted_precision=precision,
                           date_source=values["date_source"])
        # keep the most complete description (e.g. full text beats a search snippet)
        if len(values["description"]) > len(row["description"] or ""):
            updates["description"] = values["description"]
            updates["required_skills"] = values["required_skills"]
            updates["language"] = values["language"]
        if not row["url"] and values["url"]:
            clash = conn.execute("SELECT 1 FROM jobs WHERE url = ?", (values["url"],)).fetchone()
            if not clash:
                updates["url"] = values["url"]
        sets = ", ".join(f"{k} = ?" for k in updates)
        conn.execute(
            f"UPDATE jobs SET {sets + ', ' if sets else ''}last_seen_at = datetime('now') "
            "WHERE id = ?",
            [*updates.values(), job_id],
        )

    conn.execute(
        "INSERT INTO job_sightings (job_id, source, url, external_id, query) "
        "VALUES (?, ?, ?, ?, ?) ON CONFLICT (job_id, source) DO UPDATE SET "
        "last_seen = datetime('now'), query = COALESCE(job_sightings.query, excluded.query)",
        (job_id, job.source, job.url, job.external_id, job.query),
    )
    update_record_status(conn, job_id)
    return job_id, is_new


def remove_source(conn: sqlite3.Connection, source: str) -> tuple[int, int]:
    """Delete a source's sightings, and jobs that no other source has seen.

    Jobs also seen elsewhere are kept, but text that came only from the removed
    source cannot be told apart, so their description is kept as-is.
    """
    with conn:
        job_ids = [r[0] for r in conn.execute(
            "SELECT DISTINCT job_id FROM job_sightings WHERE source = ?", (source,))]
        sightings = conn.execute("DELETE FROM job_sightings WHERE source = ?",
                                 (source,)).rowcount
        orphans = [j for j in job_ids if not conn.execute(
            "SELECT 1 FROM job_sightings WHERE job_id = ?", (j,)).fetchone()]
        for j in orphans:
            conn.execute("DELETE FROM job_matches WHERE job_id = ?", (j,))
            conn.execute("DELETE FROM jobs WHERE id = ?", (j,))
    return sightings, len(orphans)


# Sources whose descriptions are only search snippets, never the full posting.
SNIPPET_SOURCES = {"adzuna"}
MIN_DESCRIPTION = 300


def _specific_url(url: str | None) -> bool:
    if not url or not re.match(r"(?i)https?://", url):
        return False
    return bool(re.sub(r"(?i)^https?://", "", url).split("?")[0].partition("/")[2].strip("/"))


def assess_record(row, sources: set[str]) -> tuple[str, str]:
    """'verified' = specific source URL + full description from a non-snippet source."""
    problems = []
    if not _specific_url(row["url"]):
        problems.append("no link to the specific posting")
    desc = row["description"] or ""
    if not desc:
        problems.append("no description")
    elif sources and sources <= SNIPPET_SOURCES:
        problems.append("description is only a search snippet")
    elif len(desc) < MIN_DESCRIPTION:
        problems.append(f"description very short ({len(desc)} chars)")
    return ("incomplete", "; ".join(problems)) if problems else ("verified", "")


def update_record_status(conn: sqlite3.Connection, job_id: int) -> None:
    row = conn.execute("SELECT url, description FROM jobs WHERE id = ?", (job_id,)).fetchone()
    sources = {r[0] for r in conn.execute(
        "SELECT source FROM job_sightings WHERE job_id = ?", (job_id,))}
    status, note = assess_record(row, sources)
    conn.execute("UPDATE jobs SET record_status = ?, record_note = ? WHERE id = ?",
                 (status, note, job_id))
