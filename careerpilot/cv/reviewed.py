"""Render a reviewed (hand-refined) CV + cover letter from a JSON spec - with checks.

The spec (stored next to the drafts in private/generated/...) contains the refined
wording. Every line must name its sources: approved fact IDs (e.g. "f21") and/or
"MASTER_CV" (the registered, approved Master CV). Rendering is refused if a source is
unknown or private, or a line contains an excluded term (config/cv.toml).
A private fact may appear in the cover letter only if the spec records the user's
approval for that document ("user_approved_private_facts": {"cover_letter": {...},
"cv": {...}}). Without such a per-document approval a private fact is never printed.
Sections not in the spec (header, education, certifications, awards, languages) are
taken unchanged from the approved facts.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from careerpilot.cv.content import Entry, Line, build_content
from careerpilot.cv.pdf import _cv_story, _render, page_count, render_letter
from careerpilot.cv.prepare import _slug, _versioned
from careerpilot.cv import recruiter_review as rr
from careerpilot.jobs.freshness import BERLIN, utc_now
from careerpilot.matching.taxonomy import find_skills

MASTER_CV = "MASTER_CV"


class ReviewError(Exception):
    pass


def _check(conn: sqlite3.Connection, text: str, sources: list[str], exclude: list[str],
           allowed_private: set[str] = frozenset()) -> None:
    if not sources:
        raise ReviewError(f"No source given for: {text!r}")
    for src in sources:
        if src == MASTER_CV:
            if not conn.execute("SELECT 1 FROM master_cv_documents WHERE approved_by_user = 1"
                                ).fetchone():
                raise ReviewError("MASTER_CV cited but no approved Master CV is registered")
            continue
        row = conn.execute("SELECT is_private FROM profile_facts WHERE fact_key = ?",
                           (src,)).fetchone()
        if row is None:
            raise ReviewError(f"Unknown fact {src!r} cited for: {text!r}")
        if row[0] and src not in allowed_private:
            raise ReviewError(f"Private fact {src!r} may not be printed: {text!r}")
    for term in exclude:
        if term.lower() in text.lower():
            raise ReviewError(f"Excluded term {term!r} in: {text!r}")


def _lines(conn, items, exclude, allowed: set[str] = frozenset()) -> list[Line]:
    out = []
    for it in items:
        _check(conn, it["text"], it.get("sources", []), exclude, allowed)
        out.append(Line(it["text"], ",".join(it["sources"])))
    return out


def render_reviewed(conn: sqlite3.Connection, job_id: int, spec_path: Path,
                    cv_settings: dict, out_root: Path) -> dict:
    spec = json.loads(Path(spec_path).read_text(encoding="utf-8"))
    exclude = cv_settings.get("cv", {}).get("exclude_terms", [])
    job = conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
    if job is None:
        raise ReviewError(f"No job with ID {job_id}")
    job = dict(job)
    base = build_content(conn, job, set(find_skills(f"{job['title']}\n{job['description']}")),
                         cv_settings)
    cv = spec["cv"]
    approvals = spec.get("user_approved_private_facts") or {}
    cv_allowed = set(approvals.get("cv", {}))
    base.role = cv.get("role", "")
    if "profile" in cv:
        base.profile = _lines(conn, cv["profile"], exclude)
    for section in ("experience", "projects"):
        if section in cv:
            entries = []
            for e in cv[section]:
                _check(conn, e["title"], e.get("sources", []), exclude)
                entries.append(Entry(e["title"], e.get("meta", ""),
                                     _lines(conn, e["bullets"], exclude),
                                     fact=",".join(e["sources"])))
            setattr(base, section, entries)
    if "skills" in cv:
        base.skills = _lines(conn, cv["skills"], exclude)
    if "additional" in cv:      # e.g. Availability / Interests lines
        base.additional = [(it["label"], ln) for it, ln in
                           zip(cv["additional"], _lines(conn, cv["additional"], exclude,
                                                        cv_allowed))]
    base.evidence = {}
    for ln in base.profile + base.skills + [ln for _, ln in base.additional]:
        base.evidence[ln.text] = ln.fact
    for e in base.experience + base.projects:
        for b in e.bullets:
            base.evidence[b.text] = b.fact

    max_pages = int(cv_settings.get("cv", {}).get("max_pages", 2))
    pdf = _render(_cv_story(base), "Curriculum Vitae", base.name)   # exactly as reviewed
    printed, pages = base, page_count(pdf)
    if pages > max_pages:
        raise ReviewError(f"Reviewed CV needs {pages} pages (max {max_pages}) - shorten it")

    now = utc_now().astimezone(BERLIN)
    folder = Path(spec_path).parent if Path(spec_path).parent.is_relative_to(out_root) else \
        out_root / f"{now:%Y-%m-%d}_job{job_id}_{_slug(job['company'])}"
    folder.mkdir(parents=True, exist_ok=True)

    # Mandatory 3-step recruiter review: without it the documents stay a DRAFT.
    review_error = None
    try:
        rr.validate(conn, job, spec, Path(spec_path).parent)
    except rr.ThreeStepError as exc:
        review_error = str(exc)
    name = _slug(printed.name)
    cv_path = _versioned(folder / f"CV_{name}_{_slug(job['company'])}_reviewed.pdf")
    cv_path.write_bytes(pdf)

    letter_path = None
    motivation: list[str] = []
    if "cover_letter" in spec:
        cl = spec["cover_letter"]
        # private facts only where the user approved them for THIS document
        allowed = set(approvals.get("cover_letter", {}))
        paras = []
        for p in cl["paragraphs"]:
            sources = p.get("sources", [])
            if sources == ["MOTIVATION"]:
                # opinion / motivation, not a factual claim: listed for the user's review
                for term in exclude:
                    if term.lower() in p["text"].lower():
                        raise ReviewError(f"Excluded term {term!r} in: {p['text']!r}")
                motivation.append(p["text"])
            elif sources != ["CLOSING"]:
                _check(conn, p["text"], sources, exclude, allowed)
            paras.append(p["text"])
        letter = render_letter(printed.name, printed.contact, f"Bremen, {now:%d.%m.%Y}",
                               cl.get("recipient", [job["company"], job["location"] or ""]),
                               cl["subject"], paras + ["Kind regards,", printed.name])
        letter_path = _versioned(folder / f"Cover_Letter_{name}_{_slug(job['company'])}"
                                          f"_reviewed.pdf")
        letter_path.write_bytes(letter)

    (folder / "evidence_reviewed.json").write_text(json.dumps(
        {"job_id": job_id, "cv": str(cv_path), "cover_letter": str(letter_path),
         "printed_lines_to_sources": printed.evidence, "cv_pages": pages,
         "motivation_statements_not_facts": motivation,
         "three_step_review": "passed" if review_error is None else f"NOT passed: {review_error}",
         "status": ("REVIEWED - awaiting your approval; nothing has been submitted"
                    if review_error is None else
                    "DRAFT - 3-step recruiter review incomplete; not ready for approval")},
        ensure_ascii=False, indent=2), encoding="utf-8")
    report = None
    if review_error is None:
        report = rr.write_report(folder, job, spec, cv_path, letter_path)
    (folder / rr.REVIEW_FILE).write_text(json.dumps(
        {"passed": review_error is None, "error": review_error, "cv": cv_path.name,
         "cover_letter": letter_path.name if letter_path else None,
         "initial_spec": (spec.get("three_step_review") or {}).get("initial_spec"),
         "report": report.name if report else None, "checked_at": now.isoformat()},
        ensure_ascii=False, indent=2), encoding="utf-8")
    status = "awaiting_approval" if review_error is None else "draft"
    note = ("Reviewed (3-step passed) - awaiting approval, not submitted" if review_error is None
            else f"Draft - 3-step review incomplete: {review_error}"[:300])

    with conn:
        cv_id = conn.execute("INSERT INTO cv_versions (job_id, file_path, notes) VALUES "
                             "(?, ?, ?)", (job_id, str(cv_path),
                                           f"reviewed wording, {pages} page(s)")).lastrowid
        cl_id = conn.execute("INSERT INTO cover_letters (job_id, file_path) VALUES (?, ?)",
                             (job_id, str(letter_path))).lastrowid if letter_path else None
        app = conn.execute("SELECT id, status FROM applications WHERE job_id = ? ORDER BY id "
                           "DESC LIMIT 1", (job_id,)).fetchone()
        if app and app["status"] in ("draft", "awaiting_approval"):
            conn.execute("UPDATE applications SET cv_version_id = ?, cover_letter_id = ?, "
                         "status = ?, notes = ?, updated_at = datetime('now') WHERE id = ?",
                         (cv_id, cl_id, status, note, app["id"]))
        elif not app:
            conn.execute("INSERT INTO applications (job_id, cv_version_id, cover_letter_id, "
                         "status, approved_by_user, notes) VALUES (?, ?, ?, ?, 0, ?)",
                         (job_id, cv_id, cl_id, status, note))
    return {"cv": cv_path, "letter": letter_path, "pages": pages, "motivation": motivation,
            "review_passed": review_error is None, "review_error": review_error,
            "report": report}
