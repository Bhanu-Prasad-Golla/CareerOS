"""Job Discovery Agent: read enabled sources, keep relevant European jobs,
store unique vacancies, and score them against the approved facts.

It only READS job postings. It never applies, logs in, or contacts anyone.
"""

from __future__ import annotations

import json
import sqlite3
import time
import tomllib
from concurrent.futures import ThreadPoolExecutor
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
    note: str | None = None         # partial result (time budget, some searches failed)
    seconds: float = 0.0            # time spent fetching this source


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


DETAIL_STATE_FILE = Path("data") / "state" / "bundesagentur_detail_state.json"


def load_detail_state(base_dir: Path) -> dict:
    """{external_id: change date at which the detail page was last downloaded}."""
    try:
        data = json.loads((Path(base_dir) / DETAIL_STATE_FILE).read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save_detail_state(base_dir: Path, state: dict) -> None:
    path = Path(base_dir) / DETAIL_STATE_FILE
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(state, sort_keys=True), encoding="utf-8")
        tmp.replace(path)                  # atomic
    except OSError:
        pass                               # only an optimisation; never break a search


def known_bundesagentur_jobs(conn: sqlite3.Connection, state: dict | None = None) -> dict:
    """{external_id: (source_updated_at, stored description, last downloaded change date)}.
    Read-only; lets the connector skip the detail page of jobs that are known and unchanged."""
    state = state or {}
    return {r[0]: (r[1], r[2], state.get(r[0])) for r in conn.execute(
        "SELECT s.external_id, j.source_updated_at, j.description FROM job_sightings s "
        "JOIN jobs j ON j.id = s.job_id "
        "WHERE s.source = 'bundesagentur' AND s.external_id IS NOT NULL")}


MAX_PARALLEL_SOURCES = 4


def run_discovery(conn: sqlite3.Connection, config: dict, http, base_dir: Path,
                  only: list[str] | None = None, overrides: dict | None = None,
                  min_interval_hours: float | None = None,
                  max_workers: int = MAX_PARALLEL_SOURCES,
                  on_source=None,
                  ) -> tuple[list[SourceReport], list[int]]:
    """overrides: per-source config overrides (e.g. fresh-only scans);
    min_interval_hours: skip online sources searched successfully more recently.

    Three phases keep the results identical to a serial run:
      1. (main thread) decide which sources run and build their connectors,
      2. (thread pool) fetch - network only, no database access, one rate limiter per host,
      3. (main thread) filter, de-duplicate, save and log in the configured source order.
    max_workers=1 fetches the sources one after another.
    """
    overrides = overrides or {}
    config = with_found_sources(config, base_dir)
    enabled = enabled_sources(config)
    names = only or enabled
    reports: list[SourceReport] = []
    touched: list[int] = []
    scoring_seconds = 0.0
    profile = build_profile(conn)
    relevant = make_relevance(profile)

    # ---- phase 1: plan
    plan: dict[str, tuple] = {}            # name -> (connector, started)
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
        try:
            if name == "bundesagentur":
                if ba_cfg.get("skill_based"):
                    extra.update(generated_queries=plan_queries(
                                     conn, profile, int(ba_cfg.get("generated_query_budget", 80))),
                                 watch_employers=watched_employers(conn))
                extra["known_jobs"] = known_bundesagentur_jobs(conn, load_detail_state(base_dir))
            connector = build_connector(name, config, http, base_dir, relevant, extra)
            _apply_min_interval(connector, http)
        except (ConnectorError, OSError, ValueError) as exc:
            rep.error = str(exc) or exc.__class__.__name__
            record_run(conn, rep, started)
            continue
        plan[name] = (connector, started)

    # ---- phase 2: fetch (parallel, network only)
    def fetch_one(connector):
        t0 = time.perf_counter()
        try:
            connector.start_fetch()
            return connector.fetch(), None, time.perf_counter() - t0
        except Exception as exc:           # one broken source must never stop the others
            return [], exc, time.perf_counter() - t0

    # Futures stay alive while results are saved in deterministic source order.
    # A slow source no longer prevents earlier, completed sources being scored/shown.
    workers = max(1, min(max_workers, len(plan) or 1))
    with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="fetch") as pool:
        futures = {n: pool.submit(fetch_one, c) for n, (c, _) in plan.items()}
        # ---- phase 3: process in source order (deterministic de-duplication)
        metrics = []
        for rep in reports:
            name = rep.source
            if name not in plan:
                continue
            connector, started = plan[name]
            jobs, exc, seconds = futures[name].result()
            rep.seconds = round(seconds, 2)
            if exc is not None:
                rep.error = str(exc) or exc.__class__.__name__
                if not isinstance(exc, (ConnectorError, OSError, ValueError)):
                    rep.error = f"{exc.__class__.__name__}: {rep.error}"
                record_run(conn, rep, started)
                metrics.append(_metric(rep, connector))
                if on_source:
                    on_source(rep, [])
                continue
            source_ids = []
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
                source_ids.append(job_id)
            dates = getattr(connector, "detail_dates", None)
            if dates:
                state = load_detail_state(base_dir)
                state.update(dates)
                save_detail_state(base_dir, state)
            notes = getattr(connector, "notes", [])
            if notes:
                rep.note = "; ".join(notes)
            conn.commit()
            record_run(conn, rep, started)
            metrics.append(_metric(rep, connector))
            if on_source:
                score_started = time.perf_counter()
                score_jobs(conn, sorted(set(source_ids)), profile)
                scoring_seconds += time.perf_counter() - score_started
                on_source(rep, source_ids)

    t0 = time.perf_counter()
    if not on_source:
        score_jobs(conn, sorted(set(touched)), profile)
    scoring_seconds += time.perf_counter() - t0
    write_metrics(base_dir, metrics, http, scoring_seconds=scoring_seconds)
    if any(r.error is None and r.fetched for r in reports):
        configured = {e["name"] for e in
                      ((config.get("sources") or {}).get("bundesagentur") or {}).get("employers", [])}
        expand(conn, configured)
    return reports, touched


def _apply_min_interval(connector, http) -> None:
    """Source-specific `min_interval` (seconds between requests to that source's host)."""
    value = connector.config.get("min_interval")
    host = getattr(connector, "rate_limit_host", None)
    setter = getattr(http, "set_host_interval", None)
    if value is not None and host and setter:
        setter(host, float(value))


def _metric(rep: SourceReport, connector) -> dict:
    return {"source": rep.source, "seconds": rep.seconds, "fetched": rep.fetched,
            "relevant": rep.relevant, "new": rep.new, "duplicates": rep.duplicates,
            "outside_europe": rep.outside_europe, "ok": rep.error is None and not rep.note,
            "error": rep.error, "note": rep.note, **getattr(connector, "counters", {})}


def write_metrics(base_dir: Path, metrics: list[dict], http, scoring_seconds: float) -> None:
    """Append one JSON line per run to data/logs/source_metrics.jsonl (not in the database)."""
    if not metrics:
        return
    record = {"at": _now(), "sources": metrics, "scoring_seconds": round(scoring_seconds, 2),
              "hosts": getattr(http, "stats_snapshot", lambda: {})()}
    try:
        log = Path(base_dir) / "data" / "logs" / "source_metrics.jsonl"
        log.parent.mkdir(parents=True, exist_ok=True)
        with open(log, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, ensure_ascii=False) + "\n")
    except OSError:
        pass                               # metrics must never break a search


# Jobs the user supplied (files, alert emails, links) are never dropped by the filters.
USER_PROVIDED_PREFIXES = ("manual", "alert:", "link:")
USER_SOURCES = {"manual", "alerts", "links"}       # local files: no rate limits


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def record_run(conn: sqlite3.Connection, rep: SourceReport, started: str) -> None:
    error = rep.error or (f"partial: {rep.note}" if rep.note else None)
    with conn:
        conn.execute(
            "INSERT INTO source_runs (source, started_at, ok, fetched, relevant, new_jobs, "
            "updated, error) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (rep.source, started, int(error is None), rep.fetched, rep.relevant, rep.new,
             rep.duplicates, error))
