"""Skill-based search planning with controlled expansion.

1. plan_queries(): build search terms from the disciplines that the approved facts
   make 'core' or 'adjacent' (German + English, combined with job-type words),
   store them in search_terms, and pick a rotating budget (least recently used first).
2. expand(): after scoring, learn from REAL results:
   - recurring title phrases of category A/B jobs become new search terms
   - employers with >= 2 A/B jobs join the employer watch
   - terms that keep returning nothing are paused
All of it is visible with `python -m careerpilot terms`.
"""

from __future__ import annotations

import re
import sqlite3
from collections import Counter

from careerpilot.jobs.models import normalise_title
from careerpilot.matching.disciplines import DISCIPLINES, relevance
from careerpilot.matching.profile import CandidateProfile

TYPE_WORDS = {
    "de": {"core": ["Praktikum", "Werkstudent", "Masterarbeit", "Trainee"],
           "adjacent": ["Praktikum", "Masterarbeit"]},
    "en": {"core": ["Internship", "Working Student", "Master Thesis"],
           "adjacent": ["Internship"]},
}
EXPANSION_TYPE_WORDS = ["Praktikum", "Werkstudent", "Masterarbeit"]
MAX_NEW_TERMS_PER_RUN = 8
MAX_NEW_EMPLOYERS_PER_RUN = 5
PAUSE_AFTER_RUNS = 3

_STRIP = re.compile(
    r"(?i)\b(praktikum|praktikant\w*|pflichtpraktikum|werkstudent\w*|working student|"
    r"internship|intern|masterarbeit|abschlussarbeit|bachelorarbeit|master'?s? thesis|thesis|"
    r"masterand\w*|trainee\w*|junior|graduate|absolvent\w*|studentische\w*|hilfskraft|"
    r"im bereich|in der|in den|im|für|for|in|bei|the|and|und|oder|or|m|w|d|f|x|div|"
    r"all genders?|gn|ab sofort|befristet|vollzeit|teilzeit|remote|hybrid|\d+)\b")


def _profile_terms(profile: CandidateProfile) -> list[tuple[str, str, str, int]]:
    """(term, lang, discipline, priority) - lower priority number = more important."""
    rel = relevance(profile)
    out = []
    for d in DISCIPLINES:
        level = rel[d.key][0]
        if level == "none":
            continue
        prio = 0 if level == "core" else 1
        for lang, bases in (("de", d.terms_de), ("en", d.terms_en)):
            for base in bases:
                for word in TYPE_WORDS[lang][level]:
                    out.append((f"{word} {base}", lang, d.key, prio))
    return out


def sync_terms(conn: sqlite3.Connection, profile: CandidateProfile) -> None:
    """Make search_terms match the profile: add new terms, pause ones no longer justified."""
    wanted = {t[0]: t for t in _profile_terms(profile)}
    with conn:
        for term, lang, disc, _ in wanted.values():
            conn.execute("INSERT INTO search_terms (term, lang, discipline, origin) "
                         "VALUES (?, ?, ?, 'profile') ON CONFLICT (term) DO NOTHING",
                         (term, lang, disc))
        for (term,) in conn.execute("SELECT term FROM search_terms WHERE origin = 'profile' "
                                    "AND status = 'active'").fetchall():
            if term not in wanted:
                conn.execute("UPDATE search_terms SET status = 'paused' WHERE term = ?", (term,))


def plan_queries(conn: sqlite3.Connection, profile: CandidateProfile, budget: int) -> list[str]:
    """Pick up to `budget` active terms: never-used first, then least recently used;
    core disciplines before adjacent ones."""
    sync_terms(conn, profile)
    prio = {d.key: (0 if lvl == "core" else 1) for d, (lvl, _) in
            ((d, relevance(profile)[d.key]) for d in DISCIPLINES)}
    rows = conn.execute("SELECT term, discipline, origin, last_used FROM search_terms "
                        "WHERE status = 'active'").fetchall()
    rows = sorted(rows, key=lambda r: (r["last_used"] is not None, r["last_used"] or "",
                                       prio.get(r["discipline"], 1),
                                       r["origin"] != "profile", r["term"]))
    chosen = [r["term"] for r in rows[:budget]]
    with conn:
        for term in chosen:
            conn.execute("UPDATE search_terms SET last_used = datetime('now'), runs = runs + 1 "
                         "WHERE term = ?", (term,))
    return chosen


def watched_employers(conn: sqlite3.Connection, limit: int = 10) -> list[str]:
    return [r[0] for r in conn.execute(
        "SELECT name FROM watch_employers WHERE status = 'active' ORDER BY good_jobs DESC "
        "LIMIT ?", (limit,))]


def _core_phrase(title: str) -> str:
    words = _STRIP.sub(" ", normalise_title(title)).split()
    return " ".join(w for w in words if len(w) > 1)[:40].strip()


def expand(conn: sqlite3.Connection, configured_employers: set[str] | None = None) -> dict:
    """Learn new terms/employers from category A/B results; pause dead terms."""
    configured_employers = {e.lower() for e in (configured_employers or set())}
    good = conn.execute("SELECT j.title, j.company FROM jobs j JOIN job_matches m "
                        "ON m.job_id = j.id WHERE m.category IN ('A', 'B')").fetchall()
    report = {"new_terms": [], "new_employers": [], "paused": []}
    with conn:
        # yield statistics per term
        for (term,) in conn.execute("SELECT term FROM search_terms").fetchall():
            results = conn.execute("SELECT COUNT(DISTINCT job_id) FROM job_sightings "
                                   "WHERE query = ?", (term,)).fetchone()[0]
            hits = conn.execute(
                "SELECT COUNT(DISTINCT s.job_id) FROM job_sightings s JOIN job_matches m "
                "ON m.job_id = s.job_id WHERE s.query = ? AND m.category IN ('A', 'B')",
                (term,)).fetchone()[0]
            conn.execute("UPDATE search_terms SET results = ?, hits = ? WHERE term = ?",
                         (results, hits, term))
        # new terms from recurring title phrases of good matches
        from careerpilot.matching.scorer import is_engineering_role
        phrases = Counter(p for p in (_core_phrase(t) for t, _ in good
                                      if is_engineering_role(t))
                          if len(p.split()) <= 4 and len(p) >= 4)
        existing = {r[0].lower() for r in conn.execute("SELECT term FROM search_terms")}
        for phrase, count in phrases.most_common():
            if count < 2 or len(report["new_terms"]) >= MAX_NEW_TERMS_PER_RUN:
                continue
            for word in EXPANSION_TYPE_WORDS:
                term = f"{word} {phrase}"
                if term.lower() not in existing:
                    conn.execute("INSERT INTO search_terms (term, lang, discipline, origin) "
                                 "VALUES (?, 'de', NULL, 'expansion')", (term,))
                    existing.add(term.lower())
                    report["new_terms"].append(term)
        # new employers with >= 2 good jobs - only Bundesagentur names (exact employer
        # names are needed for its employer filter)
        ba_good = conn.execute(
            "SELECT DISTINCT j.id, j.company FROM jobs j JOIN job_matches m ON m.job_id = j.id "
            "JOIN job_sightings s ON s.job_id = j.id WHERE m.category IN ('A', 'B') "
            "AND s.source = 'bundesagentur'").fetchall()
        per_company = Counter(c for _, c in ba_good if c)
        known = {r[0].lower() for r in conn.execute("SELECT name FROM watch_employers")}
        for company, count in per_company.most_common():
            if count < 2 or len(report["new_employers"]) >= MAX_NEW_EMPLOYERS_PER_RUN:
                continue
            if company.lower() in known or company.lower() in configured_employers:
                conn.execute("UPDATE watch_employers SET good_jobs = ? WHERE lower(name) = ?",
                             (count, company.lower()))
                continue
            conn.execute("INSERT INTO watch_employers (name, good_jobs) VALUES (?, ?)",
                         (company, count))
            report["new_employers"].append(company)
        # pause terms that keep finding nothing
        for (term,) in conn.execute(
                "SELECT term FROM search_terms WHERE status = 'active' AND runs >= ? AND "
                "results = 0", (PAUSE_AFTER_RUNS,)).fetchall():
            conn.execute("UPDATE search_terms SET status = 'paused' WHERE term = ?", (term,))
            report["paused"].append(term)
    return report
