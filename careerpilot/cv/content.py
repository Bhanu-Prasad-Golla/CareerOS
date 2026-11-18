"""Build tailored CV content from the approved Career Knowledge Base - nothing else.

Rules
- Only approved, NON-private facts are used. Every printed line keeps the ID of the
  fact it came from (saved next to the PDF as evidence).
- "Team work:" parts of a fact are never printed as own work; team projects are
  labelled "Team project - own contribution".
- Lines containing excluded terms (config/cv.toml, e.g. internal tools) are dropped,
  internal notes such as "(reason not recorded)" are removed.
- Selection for a job: experience bullets and projects are ranked by how many of the
  job's skills (taxonomy) and discipline words they show; the order of sections is fixed.
The wording is the wording of the approved facts; refine it in review (Claude Code).
"""

from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass, field

from careerpilot.matching.taxonomy import find_skills

_NOTE = re.compile(r"\s*[\(;.]?\s*(?:reason not recorded|level and provider not recorded|"
                   r"no certificate|validation, not development|"
                   r"confirmed by the user on \d{4}-\d{2}-\d{2}[^)]*)\s*\)?", re.IGNORECASE)
_OWN = re.compile(r"^\s*own work:\s*", re.IGNORECASE)
_TEAM = re.compile(r"\bTeam work:.*$", re.IGNORECASE | re.DOTALL)


@dataclass
class Line:
    text: str
    fact: str
    relevance: float = 0.0


@dataclass
class Entry:
    title: str
    meta: str                       # organisation / dates / team note
    bullets: list[Line] = field(default_factory=list)
    fact: str = ""
    relevance: float = 0.0


@dataclass
class CVContent:
    name: str
    contact: list[str]
    profile: list[Line]
    education: list[Entry]
    experience: list[Entry]
    projects: list[Entry]
    skills: list[Line]
    certifications: list[Line]
    languages: list[Line]
    awards: list[Line]
    evidence: dict[str, str] = field(default_factory=dict)   # printed text -> fact id
    additional: list[tuple[str, Line]] = field(default_factory=list)  # reviewed specs only
    role: str = ""      # job-specific role under the name (3-step reviewed CVs)


def _clean(text: str, exclude: list[str]) -> str | None:
    text = _NOTE.sub("", text).strip(" ;,")
    if any(term.lower() in text.lower() for term in exclude):
        return None
    return text


def _sentence(fragment: str) -> str:
    fragment = fragment.strip(" ;,.")
    return fragment[:1].upper() + fragment[1:] if fragment else fragment


def _fragments(text: str, exclude: list[str]) -> list[str]:
    """Split a fact into printable fragments, dropping excluded / empty ones."""
    out = []
    for part in re.split(r";\s*|\.\s+(?=[A-Z])", text):
        cleaned = _clean(part, exclude)
        if cleaned:
            # a fragment like "booked rigs in CIARA, selected signals ..." loses the
            # excluded clause only (comma-separated clauses)
            out.append(_sentence(cleaned))
        elif "," in part:
            clauses = part.split(",")
            label = ""
            if ":" in clauses[0]:                     # "Label: excluded clause, rest"
                label = clauses[0].split(":", 1)[0].strip() + ": "
            kept = [c.strip() for c in clauses if _clean(c, exclude)]
            if kept:
                out.append(_sentence(label + ", ".join(kept)))
    return [f for f in out if len(f) > 3]


def _relevance(text: str, job_skills: set[str], job_words: set[str]) -> float:
    skills = set(find_skills(text))
    words = {w for w in re.findall(r"[a-zäöüß]{4,}", text.lower())}
    return 2.0 * len(skills & job_skills) + 0.5 * len(words & job_words)


def build_content(conn: sqlite3.Connection, job: dict, job_skills: set[str],
                  settings: dict) -> CVContent:
    cv = settings.get("cv", {})
    exclude = [t for t in cv.get("exclude_terms", [])]
    n_bullets = int(cv.get("bullets_per_entry", 5))
    max_projects = int(cv.get("max_projects", 4))
    job_words = {w for w in re.findall(r"[a-zäöüß]{4,}",
                                       f"{job['title']} {job.get('description') or ''}".lower())}
    facts = conn.execute("SELECT * FROM profile_facts WHERE is_private = 0 "
                         "ORDER BY fact_key, id").fetchall()
    by_cat: dict[str, list] = {}
    for f in facts:
        by_cat.setdefault(f["category"], []).append(f)
    evidence: dict[str, str] = {}

    def line(text, fact):
        evidence[text] = fact
        return Line(text, fact, _relevance(text, job_skills, job_words))

    # --- header (contact facts identified by their form, not by position)
    name, contact = "", []
    for f in by_cat.get("contact", []):
        c = f["content"].strip()
        if "@" in c or "linkedin" in c.lower() or re.fullmatch(r"\+?[\d\s()/-]{7,}", c):
            contact.append(c)
        elif "," in c:
            continue                                   # location: from settings
        elif not name:
            name = c
    contact.insert(0, cv.get("location", "Bremen, Germany"))

    # --- profile: experience summary (not interests)
    profile = [line(_sentence(_clean(f["content"], exclude) or ""), f["fact_key"])
               for f in by_cat.get("profile", []) if not f["content"].lower().startswith("interests")
               and _clean(f["content"], exclude)]

    # --- education (fixed order: as stored = newest first)
    education = []
    for f in by_cat.get("education", []):
        text = _clean(f["content"], exclude)
        if not text:
            continue
        m = re.search(r"(\d{2}/\d{4}\s*[–-]\s*(?:expected\s+)?\d{2}/\d{4}|\d{2}/\d{4}\s*[–-]\s*"
                      r"\w+)", text)
        if not m:   # a degree entry always has dates; notes like "studied X" are not degrees
            continue
        dates = m.group(1)
        body = re.sub(r"(,\s*)+,", ",", text.replace(dates, "")).strip(" ,")
        body = re.sub(r",\s*(\d{2,3}(?:[.,]\d+)?\s*%)$", r" | Grade: \1", body)
        evidence[body] = f["fact_key"]
        education.append(Entry(body, dates, fact=f["fact_key"]))

    # --- experience: group by heading, rank bullets by relevance
    exp_groups: dict[str, list] = {}
    for f in by_cat.get("experience", []):
        exp_groups.setdefault(f["heading"] or "", []).append(f)
    experience = []
    for heading, rows in exp_groups.items():
        parts = [p.strip() for p in heading.split("|")]
        title = parts[1] if len(parts) > 1 else heading
        org = parts[0] if parts else ""
        dates = next((p for p in parts if re.search(r"\d{2}/\d{4}", p)), "")
        place = parts[-1] if len(parts) > 4 else ""
        bullets = []
        for f in rows:
            for frag in _fragments(f["content"], exclude):
                bullets.append(line(frag, f["fact_key"]))
        bullets = _pick(bullets, n_bullets)
        experience.append(Entry(f"{title}", f"{org} | {place} | {dates}".strip(" |"),
                                bullets, fact=",".join(r["fact_key"] for r in rows)))

    # --- projects: own work only, ranked
    projects = []
    for f in by_cat.get("project", []):
        parts = [p.strip() for p in (f["heading"] or "").split("|")]
        title = parts[0] if parts else f["fact_key"]
        when = next((p for p in parts[1:] if re.search(
            r"\d{2}/\d{4}|SoSe|WiSe|\b(?:19|20)\d{2}\b(?![-\d])", p)), "")
        where = parts[1] if len(parts) > 1 else ""
        team = any(p.lower() == "team" for p in parts)
        own_text = _OWN.sub("", _TEAM.sub("", f["content"])).strip()
        bullets = [line(frag, f["fact_key"]) for frag in _fragments(own_text, exclude)]
        meta = " | ".join(x for x in (where, when,
                                      "Team project - own contribution" if team else
                                      ("Individual project" if any(p.lower() == "solo"
                                                                   for p in parts) else "")) if x)
        entry = Entry(title, meta, _pick(bullets, n_bullets), fact=f["fact_key"])
        entry.relevance = sum(b.relevance for b in bullets) + \
            _relevance(title, job_skills, job_words)
        evidence[title] = f["fact_key"]
        projects.append(entry)
    projects = sorted(projects, key=lambda e: -e.relevance)[:max_projects]

    # --- skills: ONLY items relevant to this job, compact groups
    skills = select_skills([(f["fact_key"], _clean(f["content"], exclude) or "")
                            for f in by_cat.get("skill", [])], job, job_skills)
    for s in skills:
        evidence[s.text] = s.fact
    certs = []
    for f in by_cat.get("certification", []):
        t = _clean(f["content"], exclude)
        if not t:
            continue
        m = re.match(r"(?i)certifications?\s*\((\d{4})\)\s*:\s*(.+)$", t)
        if m:     # "Certifications (2024): A; B" -> "A (2024)", "B (2024)"
            certs.extend(line(f"{_sentence(c)} ({m.group(1)})", f["fact_key"])
                         for c in m.group(2).split(";") if c.strip())
        else:
            certs.append(line(_sentence(t), f["fact_key"]))
    langs = [line(_sentence(t), f["fact_key"]) for f in by_cat.get("language", [])
             if (t := _clean(f["content"], exclude))]
    awards = [line(_sentence(t), f["fact_key"]) for f in by_cat.get("achievement", [])
              if (t := _clean(f["content"], exclude))]
    return CVContent(name, contact, profile, education, experience, projects, skills, certs,
                     langs, awards, evidence)


def _split_items(text: str) -> list[str]:
    """Split on commas that are not inside parentheses."""
    items, depth, cur = [], 0, ""
    for ch in text:
        depth += ch == "("
        depth -= ch == ")"
        if ch == "," and depth == 0:
            items.append(cur.strip())
            cur = ""
        else:
            cur += ch
    return [i for i in items + [cur.strip()] if i]


def select_skills(skill_facts: list[tuple[str, str]], job: dict, job_skills: set[str],
                  max_groups: int = 4, max_items: int = 6) -> list[Line]:
    """Compact, job-specific skill groups from approved skill facts.

    An item is kept if a skill it names is asked for in the posting (weight 2) or is a
    core skill of the job's discipline (weight 1). Items naming no recognised skill
    (e.g. generic tools) are dropped unless the posting names them literally.
    """
    from careerpilot.matching.disciplines import BY_KEY, classify_disciplines

    related: set[str] = set()
    for key in classify_disciplines(job.get("title") or "", job.get("description") or ""):
        related |= set(BY_KEY[key].evidence) | set(BY_KEY[key].transferable)
    posting = f"{job.get('title') or ''} {job.get('description') or ''}".lower()
    groups = []
    for fact_key, text in skill_facts:
        if not text:
            continue
        label, sep, rest = text.partition(":")
        if not sep:
            label, rest = "Further skills", text
        label = re.sub(r"\s*\(.*?\)\s*$", "", label).strip()     # "Protocols (good knowledge)"
        kept = []
        for item in _split_items(rest):
            keys = set(find_skills(item))
            name = re.sub(r"\s*\(.*?\)", "", item).strip().lower()
            literal = bool(name) and len(name) > 2 and re.search(
                rf"(?<![\w/]){re.escape(name)}(?![\w/])", posting) is not None
            score = 2 * len(keys & job_skills) + len(keys & related) + (2 if literal else 0)
            if score:
                kept.append((score, item))
        if kept:
            kept.sort(key=lambda x: -x[0])
            items = [i for _, i in kept[:max_items]]
            groups.append((sum(s for s, _ in kept), Line(f"{label}: {', '.join(items)}",
                                                         fact_key, sum(s for s, _ in kept))))
    groups.sort(key=lambda g: -g[0])
    return [line for _, line in groups[:max_groups]]


def _pick(lines: list[Line], n: int) -> list[Line]:
    """Most relevant n lines, kept in their original (fact) order for readability."""
    keep = sorted(range(len(lines)), key=lambda i: (-lines[i].relevance, i))[:n]
    return [lines[i] for i in sorted(keep)]
