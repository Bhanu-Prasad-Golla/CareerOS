"""Build the candidate profile used for matching - ONLY from approved facts.

Rules (so nothing is invented or over-claimed):
- private facts (visa, availability, CV rules) never count as skills
- interests ("Interests: ...") never count as skills
- anything after "Team work:" in a fact is a teammate's work and is ignored
- a skill followed by "(basic" or "fundamentals" counts half
"""

from __future__ import annotations

import hashlib
import re
import sqlite3
from dataclasses import dataclass, field

from careerpilot.matching.requirements import degree_fields_of
from careerpilot.matching.taxonomy import find_skills

_TEAM_MARKER = re.compile(r"\bTeam work:", re.IGNORECASE)
_BASIC_AFTER = re.compile(r"^\s*(?:\(\s*basic|fundamentals\b)", re.IGNORECASE)
# a weaker skill implied by a verified one: (implied skill, from skill, credit)
_IMPLIED = [("diagnostics", "uds", 0.5)]


@dataclass
class SkillEvidence:
    credit: float                       # 1.0 = verified, 0.5 = basic / implied
    fact_keys: list[str] = field(default_factory=list)
    note: str = ""


@dataclass
class CandidateProfile:
    skills: dict[str, SkillEvidence]
    german: str | None = None           # CEFR level, e.g. 'B1'
    english: str | None = None
    experience_years: float | None = None
    graduation: str | None = None       # 'MM/YYYY'
    degree_fields: set[str] = field(default_factory=set)   # from education facts
    facts_hash: str = ""


def _skill_text(row: sqlite3.Row) -> str | None:
    if row["is_private"]:
        return None
    content = row["content"] or ""
    if content.lstrip().lower().startswith("interests"):
        return None
    own = _TEAM_MARKER.split(content, maxsplit=1)[0]
    return f"{row['heading'] or ''}\n{own}"


def facts_hash(conn: sqlite3.Connection) -> str:
    h = hashlib.sha1()
    for r in conn.execute(
        "SELECT fact_key, source, content, heading, is_private FROM profile_facts ORDER BY id"
    ):
        h.update(repr(tuple(r)).encode("utf-8"))
    return h.hexdigest()[:12]


def build_profile(conn: sqlite3.Connection) -> CandidateProfile:
    rows = conn.execute("SELECT * FROM profile_facts ORDER BY fact_key, id").fetchall()
    skills: dict[str, SkillEvidence] = {}
    german = english = graduation = None
    degrees: set[str] = set()
    years = None

    for row in rows:
        key = row["fact_key"] or f"id{row['id']}"
        text = _skill_text(row)
        if text is not None:
            for skill, matches in find_skills(text).items():
                basic = all(_BASIC_AFTER.match(text[m.end():]) for m in matches)
                credit = 0.5 if basic else 1.0
                ev = skills.setdefault(skill, SkillEvidence(credit=0.0))
                ev.credit = max(ev.credit, credit)
                ev.note = "basic" if ev.credit < 1 else ""
                if key not in ev.fact_keys:
                    ev.fact_keys.append(key)

        if row["is_private"]:
            continue
        content = row["content"] or ""
        for lang, level in re.findall(r"\b(English|German)\s+([ABC][12])\b", content):
            if lang == "German":
                german = level
            else:
                english = level
        m = re.search(r"(nearly|almost|about|over)?\s*(\d+(?:\.\d+)?)\s+years?\b", content, re.I)
        if m and row["category"] == "profile" and years is None:
            years = float(m.group(2)) - (0.25 if (m.group(1) or "").lower() in
                                          ("nearly", "almost") else 0)
        g = re.search(r"expected\s+(\d{2}/\d{4})", content)
        if g and row["category"] == "education":
            graduation = g.group(1)
        if row["category"] == "education":
            degrees |= degree_fields_of(content) - {"generic_eng"}

    for implied, source, credit in _IMPLIED:
        if implied not in skills and source in skills:
            skills[implied] = SkillEvidence(credit, list(skills[source].fact_keys),
                                            note=f"implied by {source.upper()}")

    return CandidateProfile(skills=skills, german=german, english=english,
                            experience_years=years, graduation=graduation,
                            degree_fields=degrees,
                            facts_hash=facts_hash(conn))
