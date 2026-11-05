"""Explainable job matching: a rule-based CATEGORY plus a 0-100 ranking score.

Category (decided by rules, so a high score cannot hide a missing requirement):
    A strong    >= 75% of mandatory skills verified (>= 3 recognised), education fits,
                no language gap
    B good      >= 50% of mandatory skills, or transferable skills in a core/adjacent
                discipline; education fits or is not stated
    C stretch   relevant, but important requirements are missing
    D unsuitable  fundamental mismatch: degree field, explicitly mandatory fluent German,
                senior role, far more experience, completed Master's required,
                mandatory-only internship, > 20 h/week, expired, outside Europe,
                or unrelated to the verified qualifications

Score (ranks jobs inside a category):
    Mandatory skills 40 | other skills 10 | education 15 | discipline 10 |
    job type 10 | location 5 | language 10  - penalties

Skills in a posting that are not in approved facts are reported as "not in your
verified facts" - they are never assumed.
"""

from __future__ import annotations

import json
import re
import sqlite3
from collections.abc import Mapping
from dataclasses import asdict, dataclass, field
from datetime import date

from careerpilot.jobs.models import EUROPE
from careerpilot.matching.disciplines import BY_KEY, classify_disciplines, relevance
from careerpilot.matching.profile import CandidateProfile, build_profile
from careerpilot.matching.requirements import education_fit, split_sections
from careerpilot.matching.taxonomy import display, find_skills

CEFR = {"A1": 1, "A2": 2, "B1": 3, "B2": 4, "C1": 5, "C2": 6}
MIN_EVIDENCE = 3          # fewer recognised mandatory skills => neutral padding, max B
SENIOR_PENALTY = 25
CATEGORY_NAMES = {"A": "Strong match", "B": "Good match", "C": "Stretch opportunity",
                  "D": "Unsuitable"}

_SENIOR = re.compile(
    r"(?i)\b(?:senior|sr|lead|principal|head of|team ?lead\w*|teamleit\w*|manager|director|"
    r"staff engineer|architect|expert)\b")
_JUNIOR = re.compile(r"(?i)\b(?:junior|graduate|absolvent\w*|berufseinst\w*|entry[- ]level|"
                     r"trainee)")
_REMOTE = re.compile(r"(?i)\bremote\b|home[- ]?office|mobiles? arbeiten|mobile work")
_NON_ENGINEERING = re.compile(
    r"(?i)\bsales\b|vertrieb\w*|marketing|recruit\w*|\bhr\b|personalwesen|human resources|"
    r"controlling|buchhalt\w*|accounting|einkauf|purchas\w*|procurement|kaufm\w*|"
    r"business development|account manager|go-to-market|steuerberat\w*|jurist\w*|\blegal\b")
_ENGINEERING_WORD = re.compile(r"(?i)engineer\w*|ingenieur\w*|techniker\w*|entwickl\w*|"
                               r"developer|technical|technisch\w*")


# Vocational / school / teaching roles: not positions for a Master's-level candidate.
NOT_TARGET_ROLE = re.compile(
    r"(?i)\bausbildung\w*|\bauszubildende\w*|\bazubi\w*|\bausbilder\w*|umschulung\w*|"
    r"duales? studium|dualer student\w*|schülerpraktik\w*|\blehrkraft|\blehrer\w*|"
    r"\bapprentice\w*|vocational training|trainer\b|beruflichen orientierung|"
    r"orientierungspraktik\w*|schnupperpraktik\w*")


def is_engineering_role(title: str) -> bool:
    """False for clearly non-target roles: non-engineering (sales, HR, marketing, ...)
    and vocational/teaching roles (Ausbildung, Ausbilder, Umschulung, ...)."""
    if NOT_TARGET_ROLE.search(title or ""):
        return False
    return not (_NON_ENGINEERING.search(title or "") and
                not _ENGINEERING_WORD.search(title or ""))

_DE_HIGH = re.compile(
    r"(?i)(?:fließend\w*|verhandlungssicher\w*|sehr gute\w*|exzellente?\w*|ausgezeichnete?\w*|"
    r"hervorragende?\w*)\s+(?:deutsch|deutschkenntnisse)|"
    r"deutsch\w*\s*[(:\-–]?\s*(?:c1|c2|fließend|verhandlungssicher|muttersprach)|"
    r"(?:fluent|business[- ]fluent|excellent|very good|native)\s+(?:command of\s+|knowledge of\s+|"
    r"skills in\s+|in\s+)?(?:english\s+(?:and|&)\s+)?german|"
    r"german\s*[(:\-–]?\s*(?:c1|c2|fluent|native|business[- ]fluent)")
_STRONG_LEVEL = re.compile(
    r"(?i)sehr gute\w*|fundierte\w*|exzellente\w*|hervorragende\w*|ausgezeichnete\w*|"
    r"\bsichere\w*|tiefgehende\w*|umfassende\w*|expert\w*|very good|\bstrong\b|"
    r"excellent|advanced|profound|in-depth|extensive|\bsolid\b")
_DE_MID = re.compile(
    r"(?i)\bsichere\w*\s+deutsch|\bgute\w*\s+deutsch|good\s+(?:command of\s+|knowledge of\s+)?german|"
    r"german\s*[(:\-–]?\s*b2|deutsch\w*\s*[(:\-–]?\s*b2|german (?:is )?required|"
    r"deutschkenntnisse\s+(?:sind\s+)?erforderlich")
_DE_PLUS = re.compile(
    r"(?i)german\s+(?:language\s+)?(?:skills\s+|knowledge\s+)?(?:is\s+|are\s+|would be\s+)?"
    r"(?:a plus|an advantage|beneficial|nice to have|desirable)|"
    r"deutsch\w*\s+(?:sind\s+|ist\s+)?(?:von vorteil|wünschenswert|ein plus)")
_MANDATORY_WORD = re.compile(
    r"(?i)zwingend|unbedingt|unabdingbar|voraussetzung|erforderlich|setzen\s+\w*\s*voraus|"
    r"\bmuss\b|\bmust\b|required|mandatory|essential|\bpflicht\b")

_YEARS = re.compile(r"(?i)(\d{1,2})\s*\+?\s*(?:(?:-|–|to|bis)\s*\d{1,2}\s*)?(?:years?|jahre?n?)\b")
_EXPERIENCE_WORD = re.compile(r"(?i)experience|erfahrung")
_MASTER_DONE = re.compile(
    r"(?i)(?:abgeschlossene\w*|completed|finished)\s+(?:\w+\s+){0,3}?(?:master|m\.\s?sc|diplom)")
_DEGREE_DONE = re.compile(
    r"(?i)abgeschlossene\w*\s+(?:\w+\s+){0,2}?(?:\w*studium)|"
    r"(?:completed|finished)\s+(?:\w+\s+){0,3}?(?:degree|studies)")
_MANDATORY = re.compile(r"(?i)pflichtpraktik\w*|mandatory internship|compulsory internship|"
                        r"curricular internship")
_VOLUNTARY = re.compile(r"(?i)freiwillig\w*|voluntary")
# "...study regulations for the mandatory internship (if applicable)" = documents to send
# IF it is mandatory - not "mandatory internships only".
_OPTIONAL_NEAR = re.compile(r"(?i)if applicable|where applicable|if required|if any|falls "
                            r"(?:zutreffend|vorhanden|notwendig)|\bggf\.?|gegebenenfalls|sofern|"
                            r"soweit vorhanden|wenn vorhanden")


def _mandatory_only(text: str) -> bool:
    for m in _MANDATORY.finditer(text):
        window = text[max(0, m.start() - 80): m.end() + 80]
        if not _OPTIONAL_NEAR.search(window):
            return True
    return False
_HOURS = re.compile(r"(?i)(\d{1,2})\s*(?:(?:-|–|bis|to)\s*(\d{1,2})\s*)?"
                    r"(?:stunden|std\.?|hours?|h)\s*(?:pro|per|/|a|je|in der)\s*(?:woche|week|wk)")
_MONTHS = re.compile(r"(?i)(\d{1,2})\s*(?:(?:-|–|bis|to)\s*(\d{1,2})\s*)?(?:monate|months?)\b")


def _english_only(text: str) -> bool:
    """A language requirement line asks for English and does not mention German."""
    for line in (text or "").splitlines():
        low = line.lower()
        if (("sprach" in low or "language" in low) and ("englisch" in low or "english" in low)
                and "deutsch" not in low and "german" not in low):
            return True
    return False


def _sentence_around(text: str, start: int, end: int) -> str:
    left = max(text.rfind(c, 0, start) for c in ".!?\n;") + 1
    rights = [i for i in (text.find(c, end) for c in ".!?\n;") if i != -1]
    return text[left: min(rights) if rights else len(text)].strip()


def _clip(text: str, width: int = 140) -> str:
    text = " ".join(text.split())
    return text if len(text) <= width else text[: width - 3] + "..."


@dataclass
class MatchResult:
    score: int
    category: str = "C"
    category_reasons: list[str] = field(default_factory=list)
    disciplines: list[str] = field(default_factory=list)      # display names
    breakdown: dict[str, dict] = field(default_factory=dict)  # part -> points, max, reason
    matched: list[dict] = field(default_factory=list)         # skill, credit, evidence, kind
    unknown: list[str] = field(default_factory=list)          # not in verified facts
    missing_mandatory: list[str] = field(default_factory=list)
    flags: list[str] = field(default_factory=list)
    penalties: list[dict] = field(default_factory=list)
    language: dict = field(default_factory=dict)
    education: dict = field(default_factory=dict)

    def to_json(self) -> str:
        return json.dumps(asdict(self), ensure_ascii=False)


def _part(points: float, maximum: int, reason: str) -> dict:
    return {"points": round(points, 1), "max": maximum, "reason": reason}


def is_relevant(title: str, description: str, profile: CandidateProfile,
                rel: dict | None = None) -> bool:
    """Keep a vacancy if its title is in a core/adjacent discipline, or the text
    mentions at least two verified skills."""
    rel = rel or relevance(profile)
    if not is_engineering_role(title):
        return False
    for key in classify_disciplines(title):
        if rel[key][0] in ("core", "adjacent"):
            return True
    verified = [k for k in find_skills(f"{title}\n{description}") if k in profile.skills]
    return len(verified) >= 2


def score_job(job: Mapping, profile: CandidateProfile, rel: dict | None = None) -> MatchResult:
    rel = rel or relevance(profile)
    title = job["title"] or ""
    description = job["description"] or ""
    text = f"{title}\n{description}"
    job_type = job["job_type"]
    r = MatchResult(score=0)
    penalties: list[tuple[int, str]] = []
    blockers: list[str] = []          # => category D
    caps: list[tuple[str, str]] = []  # (max category, reason)

    # --- skills: mandatory (40) + other (10)
    sec = split_sections(description)
    mand = set(find_skills(f"{title}\n{sec.required}"))
    optional = set(find_skills(sec.optional)) - mand
    other = set(find_skills(sec.other)) - mand - optional
    # A "basic" skill does not satisfy a requirement for very good / in-depth knowledge.
    gapped: set[str] = set()
    for line in sec.required.splitlines():
        if _STRONG_LEVEL.search(line):
            for key in find_skills(line):
                ev = profile.skills.get(key)
                if key in mand and ev and ev.credit < 1:
                    gapped.add(key)
    for kind, keys in (("mandatory", mand), ("optional", optional), ("tasks", other)):
        for key in sorted(keys):
            ev = profile.skills.get(key)
            if key in gapped and kind == "mandatory":
                label = f"{display(key)} (advanced level required; yours: {ev.note or 'basic'})"
                r.unknown.append(label)
                r.missing_mandatory.append(label)
                continue
            if ev:
                r.matched.append({"skill": display(key), "credit": ev.credit,
                                  "evidence": ev.fact_keys, "note": ev.note, "kind": kind})
            else:
                r.unknown.append(display(key) + ("" if kind == "mandatory" else f" ({kind})"))
                if kind == "mandatory":
                    r.missing_mandatory.append(display(key))
    m_credit = sum(profile.skills[k].credit for k in mand if k in profile.skills
                   and k not in gapped)
    n = len(mand)
    pad = max(0, MIN_EVIDENCE - n)
    m_cov = (m_credit + 0.5 * pad) / max(n, MIN_EVIDENCE)
    true_cov = m_credit / n if n else 0.0
    reason = (f"{m_credit:g} of {n} mandatory skills verified" if n else
              "No mandatory skills recognised - neutral")
    if pad and n:
        reason += f" (only {n} recognised - limited evidence)"
    if not sec.has_sections and description:
        reason += "; no requirement section found, whole text treated as requirements"
    r.breakdown["mandatory_skills"] = _part(40 * m_cov, 40, reason)
    o_keys = optional | other
    o_credit = sum(profile.skills[k].credit for k in o_keys if k in profile.skills)
    r.breakdown["other_skills"] = _part(10 * (o_credit / len(o_keys) if o_keys else 0.5), 10,
                                        f"{o_credit:g} of {len(o_keys)} nice-to-have/task "
                                        "skills verified")
    if not description:
        r.flags.append("No description available - requirements could not be checked")
    elif n < MIN_EVIDENCE:
        r.flags.append(f"Only {n} mandatory skill(s) recognised - check the posting yourself")

    # --- education (15)
    fit, why = education_fit(description, profile.degree_fields)
    r.education = {"fit": fit, "reason": why}
    edu_points = {"fits": 15, "not_stated": 12, "partial": 8, "no": 0}[fit]
    r.breakdown["education"] = _part(edu_points, 15, why)
    if fit == "no":
        blockers.append(f"Degree mismatch: {why}")
    elif fit == "partial":
        caps.append(("B", f"Degree only partly matches: {why}"))

    # --- discipline (10)
    keys = classify_disciplines(title, description)
    r.disciplines = [BY_KEY[k].name for k in keys]
    levels = [rel[k][0] for k in keys]
    if "core" in levels:
        r.breakdown["discipline"] = _part(10, 10, "Core field for your verified skills: "
                                          + ", ".join(r.disciplines))
    elif "adjacent" in levels:
        r.breakdown["discipline"] = _part(6, 10, "Adjacent field (transferable skills/degree): "
                                          + ", ".join(r.disciplines))
    else:
        r.breakdown["discipline"] = _part(0, 10, "Field not identified")

    # --- job type (10)
    senior = bool(_SENIOR.search(title))
    if senior:
        r.breakdown["job_type"] = _part(0, 10, "Senior / lead role")
        penalties.append((SENIOR_PENALTY, "Senior or lead role - above your experience level"))
        blockers.append("Senior or lead role")
    elif job_type in ("internship", "werkstudent", "master_thesis"):
        r.breakdown["job_type"] = _part(10, 10, f"{job_type.replace('_', ' ')} - a target type")
    elif _JUNIOR.search(title):
        r.breakdown["job_type"] = _part(10, 10, "Junior / graduate / trainee role")
    else:
        r.breakdown["job_type"] = _part(6, 10, "Full-time role, seniority not stated")
    if job_type == "full_time" and not senior:
        r.flags.append("FUTURE OPPORTUNITY: full-time/graduate role - verify start date, "
                       "availability and work authorisation before applying "
                       "(eligibility is not assumed either way)")

    # --- location (5)
    country, remote = job["country"], bool(_REMOTE.search(text))
    if country == "DE":
        r.breakdown["location"] = _part(5, 5, "Germany (1st priority)")
    elif country in EUROPE:
        r.breakdown["location"] = _part(3, 5, f"{country} - Europe (2nd priority)")
    elif country is None:
        r.breakdown["location"] = _part(2 if not remote else 4, 5,
                                        "Remote, country not stated" if remote else
                                        "Location unclear")
    else:
        r.breakdown["location"] = _part(0, 5, f"{country} - outside Europe")
        blockers.append(f"Outside Europe ({country})")

    # --- language (10 + penalties). Uses ONLY the verified German level.
    level = CEFR.get(profile.german or "", 0)
    yours = profile.german or "not verified"
    high = _DE_HIGH.search(text)
    if high and level < CEFR["C1"]:
        sentence = _sentence_around(text, high.start(), high.end())
        mandatory = bool(_MANDATORY_WORD.search(sentence))
        status = "fluent_german_mandatory" if mandatory else "fluent_german"
        r.breakdown["language"] = _part(0, 10, f"Fluent German required (you: {yours})")
        penalties.append((30 if mandatory else 20,
                          f"Language mismatch: {'MANDATORY ' if mandatory else ''}fluent/C1+ "
                          f"German - your verified level is {yours}. Posting says: "
                          f"\"{_clip(sentence)}\""))
        r.language = {"status": status, "required": "fluent / C1+", "yours": yours,
                      "evidence": _clip(sentence)}
        if mandatory:
            blockers.append(f"Fluent German explicitly mandatory (you: {yours})")
        else:
            caps.append(("C", f"Fluent German required (you: {yours})"))
    elif _DE_MID.search(text) and not _DE_PLUS.search(text) and level < CEFR["B2"]:
        r.breakdown["language"] = _part(5, 10, f"Good German (~B2) required (you: {yours})")
        r.flags.append(f"Requires good German (~B2) - your verified level is {yours}")
        r.language = {"status": "good_german", "required": "~B2", "yours": yours}
        caps.append(("B", f"Good German (~B2) required (you: {yours})"))
    elif _english_only(text):
        # e.g. "Sprachen: verhandlungssicheres Englisch" - English is the stated requirement
        r.breakdown["language"] = _part(10, 10, "Only English is required (you: "
                                        f"{profile.english or 'not verified'})")
        r.language = {"status": "ok", "yours": yours, "note": "English-only requirement"}
    elif job.get("language") == "de" and not _DE_PLUS.search(text) and level < CEFR["B2"]:
        r.breakdown["language"] = _part(7, 10, "Posting written in German")
        r.flags.append("Posting is in German - German skills are probably expected")
        r.language = {"status": "posting_in_german", "required": "not stated", "yours": yours}
    else:
        r.breakdown["language"] = _part(10, 10, "No German requirement above your level")
        r.language = {"status": "ok", "yours": yours}

    # --- eligibility checks
    if job_type == "full_time":
        if _MASTER_DONE.search(text):
            why = (f"Requires a completed Master's - you graduate "
                   f"{profile.graduation or '(date unknown)'}")
            penalties.append((15, why))
            blockers.append(why)
        elif _DEGREE_DONE.search(text):
            r.flags.append("Requires a completed degree - check whether your Bachelor's is enough")
        if profile.experience_years is not None:
            needed = [int(m.group(1)) for m in _YEARS.finditer(text)
                      if _EXPERIENCE_WORD.search(text[max(0, m.start() - 60): m.end() + 60])]
            if needed and max(needed) > profile.experience_years + 0.5:
                why = (f"Asks for {max(needed)}+ years' experience "
                       f"(you: about {profile.experience_years:g})")
                penalties.append((10, why))
                if max(needed) > profile.experience_years + 2:
                    blockers.append(why)
                else:
                    caps.append(("C", why))
    if job_type == "internship":
        if _mandatory_only(text) and not _VOLUNTARY.search(text):
            why = "Only mandatory internships (Pflichtpraktikum) - yours would be voluntary"
            penalties.append((10, why))
            blockers.append(why)
        months = [int(m.group(2) or m.group(1)) for m in _MONTHS.finditer(text)]
        if months and max(months) < 6:
            r.flags.append(f"Internship length {max(months)} months - you prefer 6+ months")
    if job_type == "werkstudent":
        hours = [int(m.group(1)) for m in _HOURS.finditer(text)]
        if hours and min(hours) > 20:
            why = (f"Requires {min(hours)}+ h/week - your limit is 20 h/week during the "
                   "semester")
            penalties.append((10, why))
            blockers.append(why)
    if not is_engineering_role(title):
        blockers.append("Not a target role (sales / HR / finance, or apprenticeship / "
                        "trainer / retraining)")
    deadline = job.get("deadline")
    if deadline and re.match(r"\d{4}-\d{2}-\d{2}$", deadline) and deadline < date.today().isoformat():
        blockers.append(f"Application deadline passed ({deadline})")

    # --- category
    defining = {s for k in keys for s in BY_KEY[k].evidence} & mand
    if defining and not any(s in profile.skills for s in defining):
        caps.append(("C", "Core skill(s) of this field not in your verified facts: " +
                     ", ".join(sorted(display(s) for s in defining))))
    if r.missing_mandatory and true_cov < 0.5:
        caps.append(("C", "Missing important mandatory skills: " +
                     ", ".join(r.missing_mandatory)))
    if n < MIN_EVIDENCE:
        caps.append(("B", "Too few recognised requirements for a strong-match verdict"))
    if blockers:
        category = "D"
        r.category_reasons = blockers
    else:
        if n >= MIN_EVIDENCE and true_cov >= 0.75:
            category, base = "A", f"{true_cov:.0%} of mandatory skills verified"
        elif true_cov >= 0.5:
            category, base = "B", f"{true_cov:.0%} of mandatory skills verified"
        elif n == 0 and ("core" in levels or "adjacent" in levels) and fit != "partial":
            category, base = "B", "Relevant field; no specific skills stated - transferable"
        elif "core" in levels or "adjacent" in levels or r.matched:
            category, base = "C", "Relevant, but few requirements match your verified skills"
        else:
            category, base = "D", "Not related to your verified qualifications"
        reasons = [base]
        for cap, why in caps:
            if cap > category:            # 'B' > 'A' alphabetically = worse
                category = cap
                reasons.append(f"capped at {cap}: {why}")
            elif category != "D":
                reasons.append(f"note: {why}")
        r.category_reasons = reasons

    total = sum(p["points"] for p in r.breakdown.values()) - sum(p for p, _ in penalties)
    r.penalties = [{"points": -p, "reason": why} for p, why in penalties]
    r.flags = [why for _, why in penalties] + r.flags
    r.score = max(0, min(100, round(total)))
    r.category = category
    return r


def score_jobs(conn: sqlite3.Connection, job_ids: list[int] | None = None,
               profile: CandidateProfile | None = None) -> int:
    """Score the given jobs (or all jobs) and store the results. Returns count."""
    profile = profile or build_profile(conn)
    rel = relevance(profile)
    sql = "SELECT * FROM jobs"
    params: list = []
    if job_ids is not None:
        if not job_ids:
            return 0
        sql += f" WHERE id IN ({', '.join('?' * len(job_ids))})"
        params = list(job_ids)
    rows = conn.execute(sql, params).fetchall()
    with conn:
        for row in rows:
            result = score_job(dict(row), profile, rel)
            conn.execute(
                "INSERT INTO job_matches (job_id, score, details, facts_hash, computed_at, "
                "category, disciplines) VALUES (?, ?, ?, ?, datetime('now'), ?, ?) "
                "ON CONFLICT (job_id) DO UPDATE SET score = excluded.score, "
                "details = excluded.details, facts_hash = excluded.facts_hash, "
                "computed_at = excluded.computed_at, category = excluded.category, "
                "disciplines = excluded.disciplines",
                (row["id"], result.score, result.to_json(), profile.facts_hash,
                 result.category, json.dumps(result.disciplines)),
            )
    return len(rows)
