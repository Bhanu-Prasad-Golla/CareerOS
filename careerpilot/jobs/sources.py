"""Registry of every job source CareerPilot AI knows about, and how it may be accessed.

`automated` describes the automated route:
    connector               a connector exists; it only counts as LIVE once a run
                            succeeded with results (see source_runs) - never assumed
    requires_authorization  an official route exists but needs a key / partner approval
    none                    no permitted automated route (no public API/feed, or the
                            platform's terms / robots.txt forbid automated access)

`imports` lists the permitted user-driven routes:
    alert_email   job-alert emails you receive and save as .eml (private/job_inbox/alerts)
    links         posting URLs you paste into private/job_inbox/links.txt
    manual_text   a posting you copy into a .txt file in private/job_inbox
"""

from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass, field

USER_IMPORTS = ["alert_email", "links", "manual_text"]


@dataclass(frozen=True)
class SourceInfo:
    key: str
    name: str
    region: str
    automated: str                      # connector | requires_authorization | none
    access: str                         # how it is accessed / why not
    connector: str | None = None        # name in jobs.connectors.CONNECTORS
    imports: list[str] = field(default_factory=list)
    sighting_prefixes: tuple[str, ...] = ()   # job_sightings.source values that belong here


SOURCES: list[SourceInfo] = [
    SourceInfo("bundesagentur", "Bundesagentur für Arbeit", "DE", "connector",
               "Public Jobsuche REST API v6 (jobsuche.api.bund.dev): keyword, city and "
               "employer searches", "bundesagentur", ["links", "manual_text"],
               ("bundesagentur",)),
    SourceInfo("smartrecruiters", "Company feeds: SmartRecruiters (Bosch/ETAS, Continental)",
               "DE/EU", "connector", "Public postings API that the companies publish",
               "smartrecruiters", ["links", "manual_text"], ("smartrecruiters",)),
    SourceInfo("adzuna", "Adzuna", "DE + 8 EU countries", "requires_authorization",
               "Official developer API; needs your free API key (terms reviewed: personal "
               "job search permitted, attribution required)", "adzuna", [], ("adzuna",)),
    SourceInfo("linkedin", "LinkedIn Jobs", "EU", "none",
               "No public job-search API (Job Posting API is partner-only, for posting); "
               "robots.txt disallows job search", None, USER_IMPORTS,
               ("alert:linkedin", "link:linkedin", "manual:linkedin")),
    SourceInfo("indeed", "Indeed", "EU", "none",
               "Publisher search API closed to new users; terms forbid scraping", None,
               USER_IMPORTS, ("alert:indeed", "link:indeed", "manual:indeed")),
    SourceInfo("stepstone", "StepStone", "DE/EU", "none",
               "No public API; terms forbid scraping", None, USER_IMPORTS,
               ("alert:stepstone", "link:stepstone", "manual:stepstone")),
    SourceInfo("xing", "XING Jobs", "DACH", "none",
               "No public job-search API for individuals; terms forbid scraping", None,
               USER_IMPORTS, ("alert:xing", "link:xing", "manual:xing")),
    SourceInfo("glassdoor", "Glassdoor", "EU", "none",
               "Public API discontinued; robots.txt disallows job pages", None, USER_IMPORTS,
               ("alert:glassdoor", "link:glassdoor", "manual:glassdoor")),
    SourceInfo("eures", "EURES (EU job mobility portal)", "EU/EEA", "requires_authorization",
               "No documented public API found (only third-party scrapers); robots.txt "
               "disallows search. German vacancies largely reach EURES via the Bundesagentur",
               None, USER_IMPORTS, ("alert:eures", "link:eures", "manual:eures")),
    SourceInfo("euraxess", "EURAXESS (research jobs)", "EU", "none",
               "No official feed or API found", None, USER_IMPORTS,
               ("alert:euraxess", "link:euraxess", "manual:euraxess")),
    SourceInfo("academics", "academics.de (research & universities)", "DE", "none",
               "No official feed or API found", None, USER_IMPORTS,
               ("alert:academics", "link:academics", "manual:academics")),
    SourceInfo("ingenieur", "ingenieur.de (VDI engineering jobs)", "DE", "none",
               "No official feed or API found", None, USER_IMPORTS,
               ("alert:ingenieur", "link:ingenieur", "manual:ingenieur")),
    SourceInfo("jobvector", "jobvector (science & engineering)", "DE", "none",
               "robots.txt disallows job pages", None, USER_IMPORTS,
               ("alert:jobvector", "link:jobvector", "manual:jobvector")),
    SourceInfo("stellenwerk", "Stellenwerk (university job portals)", "DE", "none",
               "robots.txt not readable (treated as disallowed); no feed found", None,
               USER_IMPORTS, ("alert:stellenwerk", "link:stellenwerk", "manual:stellenwerk")),
    SourceInfo("company_sites", "Company career sites without feeds (VW, CARIAD, HELLA/"
               "FORVIA, Vector, dSPACE)", "DE", "none",
               "No permitted feed (see config/company_sources.md)", None,
               ["links", "manual_text"], ("link:company", "manual:company")),
    SourceInfo("research_universities", "Universities & Fraunhofer", "DE", "connector",
               "Via Bundesagentur city + employer searches; portals themselves have no "
               "permitted feed", "bundesagentur", ["links", "manual_text"], ()),
    SourceInfo("greenhouse_lever_personio", "Company feeds: Greenhouse / Lever / Personio",
               "EU", "connector", "Public feeds; none of the target companies use them yet",
               "greenhouse", ["links"], ("greenhouse", "lever", "personio")),
    SourceInfo("rss", "Published RSS/Atom feeds", "EU", "connector",
               "Only feeds the site publishes and robots.txt allows; none configured yet",
               "rss", [], ("rss:",)),
]


def classify(info: SourceInfo, enabled: set[str], last_ok: dict[str, sqlite3.Row]) -> str:
    """Coverage category, derived from real sync results - not from assumptions."""
    if info.automated == "connector":
        run = last_ok.get(info.connector or "")
        if info.connector in enabled and run is not None and run["fetched"] > 0:
            return "live (verified)"
        return "connector built, not yet verified" if info.connector in enabled \
            else "connector built, disabled"
    if info.automated == "requires_authorization":
        return "requires authorization"
    if info.imports:
        return "alerts / manual import"
    return "unsupported"


def last_runs(conn: sqlite3.Connection) -> tuple[dict, dict]:
    """(last successful run, last run) per connector name."""
    ok = {r["source"]: r for r in conn.execute(
        "SELECT * FROM source_runs WHERE id IN (SELECT MAX(id) FROM source_runs "
        "WHERE ok = 1 GROUP BY source)")}
    last = {r["source"]: r for r in conn.execute(
        "SELECT * FROM source_runs WHERE id IN (SELECT MAX(id) FROM source_runs "
        "GROUP BY source)")}
    return ok, last


RESEARCH_EMPLOYER = re.compile(
    r"(?i)fraunhofer|universit|hochschule|forschungszentrum|institut|max-planck|helmholtz|"
    r"leibniz|\bdlr\b|luft- und raumfahrt|\bkit\b|rwth")


def jobs_per_source(conn: sqlite3.Connection, info: SourceInfo) -> int:
    if info.key == "research_universities":     # counted by employer, any source
        return sum(1 for (company,) in conn.execute("SELECT company FROM jobs")
                   if RESEARCH_EMPLOYER.search(company or ""))
    if info.key == "company_sites":   # manual entries no platform claims
        return conn.execute(
            "SELECT COUNT(DISTINCT job_id) FROM job_sightings WHERE source IN "
            "('manual:company', 'link:company', 'manual:manual')").fetchone()[0]
    if not info.sighting_prefixes:
        return 0
    clauses = " OR ".join("source = ? OR source LIKE ?" for _ in info.sighting_prefixes)
    params = [p for prefix in info.sighting_prefixes for p in (prefix, prefix + "%")]
    return conn.execute(f"SELECT COUNT(DISTINCT job_id) FROM job_sightings WHERE {clauses}",
                        params).fetchone()[0]
