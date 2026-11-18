"""Job Discovery Agent: read enabled sources, keep relevant European jobs,
store unique vacancies, and score them against the approved facts.

It only READS job postings. It never applies, logs in, or contacts anyone.
"""

from __future__ import annotations

import sqlite3
import tomllib
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from careerpilot.jobs.connectors import CONNECTORS, ConnectorError
from careerpilot.jobs.models import EUROPE, RawJob, infer_country
from careerpilot.jobs.store import save_job
from careerpilot.jobs.planner import expand, plan_queries, watched_employers
from careerpilot.matching.disciplines import relevance
from careerpilot.matching.profile import build_profile
from careerpilot.matching.scorer import is_relevant as _profile_relevant
from careerpilot.matching.scorer import score_jobs
from careerpilot.matching.taxonomy import detect_skills


@dataclass
class SourceReport:
    source: str
    fetched: int = 0
    relevant: int = 0
    new: int = 0
    duplicates: int = 0
    outside_europe: int = 0
    error: str | None = None
    skipped: str | None = None      # e.g. searched too recently (rate-limit protection)


def load_search_config(path: Path) -> dict:
    with open(path, "rb") as fh:
        return tomllib.load(fh)


def enabled_sources(config: dict) -> list[str]:
    return [n for n, c in (config.get("sources") or {}).items() if c.get("enabled")]


def make_relevance(profile):
    """Relevance filter built from the approved facts (core/adjacent disciplines or
    >= 2 verified skills) - not from a fixed list of fields."""
    rel = relevance(profile)
    return lambda job: _profile_relevant(job.title, job.description, profile, rel)


def build_connector(name: str, config: dict, http, base_dir: Path, relevant=None,
                    extra: dict | None = None):
    cls = CONNECTORS.get(name)
    if cls is None:
        raise ConnectorError(f"Unknown source '{name}'. Known: {', '.join(CONNECTORS)}")
    source_cfg = {**((config.get("sources") or {}).get(name) or {}), **(extra or {})}
    if name in ("manual", "alerts", "links"):
        return cls(http, source_cfg, base_dir)
    if name in ("smartrecruiters", "bundesagentur", "workday"):
        return cls(http, source_cfg, relevant=relevant or (lambda job: True))
    return cls(http, source_cfg)


FOUND_SOURCES_FILE = Path("private") / "company_targets" / "careers_sources.json"


def with_found_sources(config: dict, base_dir: Path) -> dict:
    """Add the company sources that `careers-find` verified (if that file exists)."""
    from careerpilot.jobs.careers_finder import load_results, merge_found_sources
    results = load_results(Path(base_dir) / FOUND_SOURCES_FILE)
    return merge_found_sources(config, results) if results else config


def hours_since_last_success(conn: sqlite3.Connection, source: str) -> float | None:
    row = conn.execute("SELECT (julianday('now') - julianday(MAX(finished_at))) * 24 "
                       "FROM source_runs WHERE source = ? AND ok = 1", (source,)).fetchone()
    return row[0] if row and row[0] is not None else None


def run_discovery(conn: sqlite3.Connection, config: dict, http, base_dir: Path,
                  only: list[str] | None = None, overrides: dict | None = None,
                  min_interval_hours: float | None = None
                  ) -> tuple[list[SourceReport], list[int]]:
    """overrides: per-source config overrides (e.g. fresh-only scans);
    min_interval_hours: skip online sources searched successfully more recently."""
    overrides = overrides or {}
    config = with_found_sources(config, base_dir)
    enabled = enabled_sources(config)
    names = only or enabled
    reports: list[SourceReport] = []
    touched: list[int] = []
    profile = build_profile(conn)
    relevant = make_relevance(profile)

    for name in names:
        rep = SourceReport(name)
        reports.append(rep)
        if name not in enabled:
            rep.error = "disabled in config/search.toml - enable it there first"
            continue
        if min_interval_hours and name not in USER_SOURCES:
            since = hours_since_last_success(conn, name)
            if since is not None and since < min_interval_hours:
                rep.skipped = (f"searched {since:.1f} h ago (< {min_interval_hours:g} h) - "
                               "skipped to avoid duplicate requests")
                continue
        started = _now()
        extra = dict(overrides.get(name) or {})
        ba_cfg = {**((config.get("sources") or {}).get("bundesagentur") or {}),
                  **(overrides.get("bundesagentur") or {})}
        if name == "bundesagentur" and ba_cfg.get("skill_based"):
            extra.update(generated_queries=plan_queries(
                             conn, profile, int(ba_cfg.get("generated_query_budget", 80))),
                         watch_employers=watched_employers(conn))
        try:
            jobs = build_connector(name, config, http, base_dir, relevant, extra).fetch()
        except (ConnectorError, OSError, ValueError) as exc:
            rep.error = str(exc) or exc.__class__.__name__
            record_run(conn, rep, started)
            continue
        rep.fetched = len(jobs)
        for job in jobs:
            user_provided = job.source.startswith(USER_PROVIDED_PREFIXES)
            if not user_provided and not relevant(job):
                continue
            country = infer_country(job.location, job.country)
            if not user_provided and country and country not in EUROPE:
                rep.outside_europe += 1
                continue
            rep.relevant += 1
            job_id, is_new = save_job(conn, job, detect_skills(f"{job.title}\n{job.description}"))
            rep.new += is_new
            rep.duplicates += not is_new
            touched.append(job_id)
        conn.commit()
        record_run(conn, rep, started)

    score_jobs(conn, sorted(set(touched)), profile)
    if any(r.error is None and r.fetched for r in reports):
        configured = {e["name"] for e in
                      ((config.get("sources") or {}).get("bundesagentur") or {}).get("employers", [])}
        expand(conn, configured)
    return reports, touched


# Jobs the user supplied (files, alert emails, links) are never dropped by the filters.
USER_PROVIDED_PREFIXES = ("manual", "alert:", "link:")
USER_SOURCES = {"manual", "alerts", "links"}       # local files: no rate limits


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def record_run(conn: sqlite3.Connection, rep: SourceReport, started: str) -> None:
    with conn:
        conn.execute(
            "INSERT INTO source_runs (source, started_at, ok, fetched, relevant, new_jobs, "
            "updated, error) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (rep.source, started, int(rep.error is None), rep.fetched, rep.relevant, rep.new,
             rep.duplicates, rep.error))
