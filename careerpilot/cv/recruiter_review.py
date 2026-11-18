"""Mandatory 3-step recruiter review for every new application (user's exact rule).

  Step 1  Senior recruiter evaluation: match score /100 (internal heuristic, never an
          employer ATS score), top 5 missing keywords, 3 ten-second red flags.
  Step 2  Google XYZ rewrite of experience bullets ("Accomplish X as measured by Y by
          doing Z"); Y only when a verified measurement exists - never invented.
  Step 3  ATS + "200 resumes in one sitting" scan: sections that get skipped, rewritten.

The review itself is written by the assistant/user into the reviewed spec
("three_step_review" block). This module ENFORCES it: render_reviewed() only marks an
application ready for approval when validate() passes, and `approve` refuses otherwise.
Nothing here calls an AI service or submits anything.
"""

from __future__ import annotations

import json
import re
import sqlite3
from datetime import datetime
from pathlib import Path

REVIEW_FILE = "three_step_review.json"
REPORT_FILE = "Three_Step_Review.md"
SCORE_LABEL = "Internal heuristic estimate - NOT an employer ATS score"

# Required CV section order (user's rule); the renderer prints sections in this order.
SECTION_ORDER = ["Name", "Job-specific Role", "Professional Summary", "Technical Skills",
                 "Professional Experience", "Projects", "Education", "Additional Information"]

# Keyword findings from Step 1
KW_VERIFIED_WORDING = "wording_only"       # I have it (fact-backed), CV just did not say it
KW_NOT_POSSESSED = "not_possessed"         # genuinely missing - must never be claimed
KW_STATUSES = {KW_VERIFIED_WORDING, KW_NOT_POSSESSED}

# Metric-like claims: percentages, multipliers, durations/counts of saved effort.
_METRIC = re.compile(
    r"\b\d+(?:[.,]\d+)?\s*(?:%|percent\b|x\b|×|times\b|hours?\b|hrs?\b|minutes?\b|days?\b|"
    r"weeks?\b|test cases\b|tests\b|defects\b|bugs\b|ECUs\b|signals\b)", re.I)


class ThreeStepError(Exception):
    pass


def _norm(s: str) -> str:
    s = s.replace("–", "-").replace("—", "-").lower()
    return re.sub(r"[\s\-_/|,&()]+", " ", s).strip()


def _ts(step: dict, name: str) -> datetime:
    try:
        return datetime.fromisoformat(step["completed_at"])
    except (KeyError, TypeError, ValueError):
        raise ThreeStepError(f"{name}: missing/invalid 'completed_at' (ISO date-time)")


def _fact_text(conn: sqlite3.Connection, keys: list[str]) -> str:
    out = []
    for k in keys:
        row = conn.execute("SELECT content, heading FROM profile_facts WHERE fact_key = ?",
                           (k,)).fetchone()
        if row:
            out.append(f"{row[0]} {row[1] or ''}")
    return " ".join(out)


def unsupported_metrics(conn: sqlite3.Connection, text: str, sources: list[str]) -> list[str]:
    """Metric-like phrases in `text` whose number does not occur in the cited facts."""
    facts = _fact_text(conn, [s for s in sources if s not in ("MASTER_CV", "MOTIVATION",
                                                             "CLOSING")])
    if "MASTER_CV" in sources:
        row = conn.execute("SELECT extracted_text FROM master_cv_documents WHERE "
                           "approved_by_user = 1 ORDER BY id DESC LIMIT 1").fetchone() \
            if _has_col(conn, "master_cv_documents", "extracted_text") else None
        facts += " " + (row[0] if row and row[0] else "")
    bad = []
    for m in _METRIC.finditer(text):
        number = re.match(r"\d+(?:[.,]\d+)?", m.group(0)).group(0)
        if not re.search(rf"(?<![\d.,]){re.escape(number)}(?![\d.,]*\d)", facts):
            bad.append(m.group(0))
    return bad


def _has_col(conn, table, col) -> bool:
    return any(r[1] == col for r in conn.execute(f"PRAGMA table_info({table})"))


def _contains_word(text: str, kw: str) -> bool:
    return re.search(rf"(?<![A-Za-z0-9]){re.escape(kw.lower())}(?![A-Za-z0-9])",
                     text.lower()) is not None


def printed_lines(spec: dict) -> list[dict]:
    """Every factual line printed in the final CV and letter ({'text','sources','doc'})."""
    cv = spec.get("cv", {})
    out = [dict(it, doc="cv") for key in ("profile", "skills", "additional")
           for it in cv.get(key, [])]
    for sec in ("experience", "projects"):
        for e in cv.get(sec, []):
            out += [dict(b, doc="cv") for b in e.get("bullets", [])]
    for p in spec.get("cover_letter", {}).get("paragraphs", []):
        out.append(dict(p, doc="letter"))
    return out


def validate(conn: sqlite3.Connection, job: dict, spec: dict, folder: Path) -> dict:
    """Raise ThreeStepError unless the 3-step review is complete and consistent."""
    r = spec.get("three_step_review")
    if not r:
        raise ThreeStepError("3-step recruiter review missing (Steps 1-3 required)")
    s1, s2, s3 = (r.get(k) or {} for k in ("step1", "step2", "step3"))
    for name, s in (("Step 1", s1), ("Step 2", s2), ("Step 3", s3)):
        if not s:
            raise ThreeStepError(f"{name} missing")
    t1, t2, t3 = _ts(s1, "Step 1"), _ts(s2, "Step 2"), _ts(s3, "Step 3")
    if not (t1 <= t2 <= t3):
        raise ThreeStepError("Steps must be completed in order 1 -> 2 -> 3")

    # initial draft kept separately
    initial = r.get("initial_spec")
    if not initial or not (folder / initial).is_file():
        raise ThreeStepError("Initial draft spec (before review) not saved next to the final")
    if json.loads((folder / initial).read_text(encoding="utf-8")).get("cv") == spec.get("cv"):
        raise ThreeStepError("Final CV is identical to the initial draft - review not applied")

    # exact vacancy title in the CV header
    role = spec.get("cv", {}).get("role", "")
    if not role or _norm(job["title"]) not in _norm(role):
        raise ThreeStepError(f"CV header role must contain the exact vacancy title "
                             f"{job['title']!r} (got {role!r})")

    # Step 1
    score = s1.get("score")
    if not isinstance(score, int) or not 0 <= score <= 100 or not s1.get("score_rationale"):
        raise ThreeStepError("Step 1: integer score 0-100 with a rationale required")
    kws = s1.get("missing_keywords") or []
    if len(kws) != 5:
        raise ThreeStepError("Step 1: exactly 5 missing keywords required")
    if len(s1.get("red_flags") or []) != 3:
        raise ThreeStepError("Step 1: exactly 3 red flags required")
    lines = printed_lines(spec)
    cv_text = " ".join(l["text"] for l in lines if l["doc"] == "cv") + " " + role
    for kw in kws:
        st = kw.get("status")
        if st not in KW_STATUSES:
            raise ThreeStepError(f"Step 1 keyword {kw.get('keyword')!r}: status must be one "
                                 f"of {sorted(KW_STATUSES)}")
        if st == KW_VERIFIED_WORDING:
            for src in kw.get("sources") or [None]:
                if src is None or not conn.execute(
                        "SELECT 1 FROM profile_facts WHERE fact_key = ?", (src,)).fetchone():
                    raise ThreeStepError(f"Keyword {kw['keyword']!r} marked as possessed "
                                         f"but has no verified fact source")
        elif _contains_word(cv_text, kw["keyword"]):
            raise ThreeStepError(f"Keyword {kw['keyword']!r} is NOT possessed but appears in "
                                 f"the CV - remove it")

    # Step 2 - XYZ rewrites
    rewrites = s2.get("rewrites") or []
    if not rewrites:
        raise ThreeStepError("Step 2: no XYZ rewrites recorded")
    final_texts = {l["text"] for l in lines}
    for rw in rewrites:
        if rw.get("after") not in final_texts:
            raise ThreeStepError(f"Step 2 rewrite not in final documents: {rw.get('after')!r}")
        if not rw.get("x") or not rw.get("z"):
            raise ThreeStepError(f"Step 2 rewrite needs X and Z: {rw['after']!r}")
        if rw.get("y") and not rw.get("y_sources"):
            raise ThreeStepError(f"Step 2 measurement Y without verified source: {rw['y']!r}")

    # Step 3 - skipped sections rewritten
    skipped = s3.get("skipped_sections") or []
    if not skipped or any(not s.get("section") or not s.get("rewrite") for s in skipped):
        raise ThreeStepError("Step 3: list skipped sections, each with its rewrite")

    # no invented metrics anywhere in the final documents
    for l in lines:
        bad = unsupported_metrics(conn, l["text"], l.get("sources", []))
        if bad:
            raise ThreeStepError(f"Unverified metric {bad} in: {l['text']!r}")
    return {"score": score, "keywords": kws, "red_flags": s1["red_flags"]}


def write_report(folder: Path, job: dict, spec: dict, cv_path: Path,
                 letter_path: Path | None) -> Path:
    r = spec["three_step_review"]
    s1, s2, s3 = r["step1"], r["step2"], r["step3"]
    md = [f"# 3-Step Recruiter Review - {job['company']}: {job['title']}", "",
          f"Final CV: `{cv_path.name}`  ", f"Final letter: `{letter_path.name if letter_path else '-'}`  ",
          f"Initial draft spec: `{r['initial_spec']}`", "",
          "## Step1_Senior_Recruiter_Review", f"_Completed {s1['completed_at']}_", "",
          f"**Match score: {s1['score']}/100** ({SCORE_LABEL})", ""]
    md += [f"- {x}" for x in s1["score_rationale"]]
    md += ["", "**Top 5 missing keywords**", ""]
    for k in s1["missing_keywords"]:
        how = ("possessed - wording added, sources " + ", ".join(k["sources"])
               if k["status"] == KW_VERIFIED_WORDING else "genuinely missing - NOT claimed")
        md.append(f"- {k['keyword']}: {how}")
    md += ["", "**3 red flags (10-second scan)**", ""]
    md += [f"- {f['flag']} -> fix: {f.get('fix', '-')}" for f in s1["red_flags"]]
    md += ["", "## Step2_XYZ_Rewrite", f"_Completed {s2['completed_at']}_", ""]
    for rw in s2["rewrites"]:
        md += [f"- Before: {rw.get('before', '-')}", f"  - After: {rw['after']}",
               f"  - X: {rw['x']} | Y: {rw.get('y') or 'no verified metric - not invented'}"
               f" | Z: {rw['z']}"]
    md += ["", "## Step3_ATS_Hiring_Manager_Review", f"_Completed {s3['completed_at']}_", ""]
    md += [f"- {s['section']}: {s.get('reason', '')}\n  - Rewrite: {s['rewrite']}"
           for s in s3["skipped_sections"]]
    md += ["", "The ATS part is a simulated text/keyword scan; the CV was not tested against "
           "the employer's real ATS.", ""]
    path = folder / REPORT_FILE
    path.write_text("\n".join(md), encoding="utf-8")
    return path


def review_passed(cv_path: str | Path) -> bool:
    """True if the 3-step review record next to this CV says it passed for this CV."""
    p = Path(cv_path).parent / REVIEW_FILE
    if not p.is_file():
        return False
    rec = json.loads(p.read_text(encoding="utf-8"))
    return bool(rec.get("passed")) and rec.get("cv") == Path(cv_path).name
