"""Prepare a tailored application package for review - never submits anything.

For one job: CV PDF (1-2 A4 pages) + cover letter PDF (category A/B) + job snapshot +
evidence file, stored in private/generated/<date>_job<id>_<company>/ and linked in the
database (cv_versions, cover_letters, applications with status 'awaiting_approval').
One application row per job: preparing again adds a new CV version and updates it.
"""

from __future__ import annotations

import json
import re
import sqlite3
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from careerpilot.cv.content import CVContent, build_content
from careerpilot.cv.pdf import render_cv, render_letter
from careerpilot.jobs.freshness import BERLIN, freshness, to_berlin, utc_now
from careerpilot.matching.taxonomy import find_skills


class PrepareError(Exception):
    pass


@dataclass
class Prepared:
    job_id: int
    folder: Path
    cv_path: Path
    cv_pages: int
    letter_path: Path | None
    application_id: int


def _slug(text: str) -> str:
    return re.sub(r"[^A-Za-z0-9]+", "_", text).strip("_")[:40] or "job"


def _versioned(path: Path) -> Path:
    """path, or path_v2/_v3... if a previous version exists (never overwrite)."""
    n, candidate = 1, path
    while candidate.exists():
        n += 1
        candidate = path.with_name(f"{path.stem}_v{n}{path.suffix}")
    return candidate


def _lower_first(text: str) -> str:
    return text[:1].lower() + text[1:] if text and not text[:2].isupper() else text


def cover_letter_text(c: CVContent, job: dict, details: dict) -> list[str]:
    """Paragraphs built ONLY from printed CV content (approved facts) and the job."""
    paras = []
    edu = [e.title for e in c.education[:2]]
    p1 = f"I am applying for the position \"{job['title']}\" at {job['company']}."
    if edu:
        p1 += f" I am currently studying for an {edu[0]}"
        if c.education[0].meta:
            p1 += f" ({c.education[0].meta.replace('–', 'to')})"
        p1 += "."
        if len(edu) > 1:
            p1 += f" Before that, I completed a {edu[1].split('|')[0].strip()}."
    paras.append(p1)
    if c.experience:
        e = c.experience[0]
        tasks = [_lower_first(b.text) for b in e.bullets[:3]]
        org = e.meta.split("|")[0].strip()
        p2 = f"As {e.title} at {org}"
        dates = re.search(r"\d{2}/\d{4}\s*[–-]\s*\d{2}/\d{4}", e.meta)
        if dates:
            p2 += f" ({dates.group(0).replace('–', 'to')})"
        p2 += ", my work included the following: " + "; ".join(tasks) + "."
        paras.append(p2)
    matched = [m["skill"] for m in details.get("matched", []) if m.get("kind") == "mandatory"]
    if matched:
        paras.append("Your requirements match my verified experience in "
                     + ", ".join(matched[:6]) + ".")
    if c.projects:
        pr = c.projects[0]
        own = "my own contribution" if "Team project" in pr.meta else "my work"
        items = [_lower_first(b.text) for b in pr.bullets[:3]]
        paras.append(f"In my Master's project \"{pr.title}\", {own} covered: "
                     + "; ".join(items) + ".")
    if c.languages:
        paras.append(f"Languages: {'; '.join(x.text for x in c.languages)}.")
    paras.append("I would welcome the opportunity to discuss how my background fits your "
                  "team. Thank you for considering my application.")
    paras.append(f"Kind regards,\n{c.name}")
    return paras


def prepare_application(conn: sqlite3.Connection, job_id: int, cv_settings: dict,
                        out_root: Path, now: datetime | None = None) -> Prepared:
    now = now or utc_now()
    job = conn.execute("SELECT j.*, m.category, m.score, m.details FROM jobs j LEFT JOIN "
                       "job_matches m ON m.job_id = j.id WHERE j.id = ?", (job_id,)).fetchone()
    if job is None:
        raise PrepareError(f"No job with ID {job_id}")
    if job["category"] is None:
        raise PrepareError("Job is not scored yet - run: python -m careerpilot rescore")
    if job["category"] == "D":
        raise PrepareError("Category D (unsuitable) - no application is prepared")
    if not (job["description"] or "").strip():
        raise PrepareError("No job description stored - copy the full posting into "
                           "private/job_inbox/*.txt first (complete description required)")
    job = dict(job)
    details = json.loads(job["details"] or "{}")
    cv_cfg = cv_settings.get("cv", {})
    content = build_content(conn, job, set(find_skills(f"{job['title']}\n{job['description']}")),
                            cv_settings)
    pdf, printed, pages = render_cv(content, int(cv_cfg.get("max_pages", 2)),
                                    int(cv_cfg.get("min_bullets_per_entry", 3)))

    stamp = now.astimezone(BERLIN)
    folder = out_root / f"{stamp:%Y-%m-%d}_job{job_id}_{_slug(job['company'])}"
    folder.mkdir(parents=True, exist_ok=True)
    base = _slug(printed.name)
    cv_path = _versioned(folder / f"CV_{base}_{_slug(job['company'])}.pdf")
    cv_path.write_bytes(pdf)

    letter_path = None
    letter_cats = cv_settings.get("cover_letter", {}).get("generate_for_categories", ["A", "B"])
    if job["category"] in letter_cats:
        recipient = [job["company"], job["location"] or ""]
        subject = f"Application: {job['title']}"
        if job["external_id"] and job["source"] == "bundesagentur":
            subject += f" (Ref. {job['external_id']})"
        paras = cover_letter_text(printed, job, details)
        letter = render_letter(printed.name, printed.contact, f"Bremen, {stamp:%d.%m.%Y}",
                               recipient, subject, paras[:-1] + paras[-1].split("\n"))
        letter_path = _versioned(folder / f"Cover_Letter_{base}_{_slug(job['company'])}.pdf")
        letter_path.write_bytes(letter)

    fresh = freshness(job["posted_at"], job["posted_precision"], now)
    (folder / "job_snapshot.txt").write_text(
        f"{job['title']}\n{job['company']} | {job['location']}\n"
        f"Source URL: {job['url']}\nApply: {job['apply_url'] or job['url']}\n"
        f"Original publication: {to_berlin(job['posted_at'], job['posted_precision'])} "
        f"[{job['date_source']}] | Freshness: {fresh.priority} ({fresh.label})\n"
        f"Category {job['category']} | Score {job['score']}\n\n{job['description']}\n",
        encoding="utf-8")
    (folder / "evidence.json").write_text(json.dumps({
        "job_id": job_id, "category": job["category"], "category_reasons":
        details.get("category_reasons"), "missing_mandatory": details.get("missing_mandatory"),
        "printed_lines_to_fact_ids": printed.evidence, "cv_pages": pages,
        "status": "DRAFT - review wording before use; nothing has been submitted"},
        ensure_ascii=False, indent=2), encoding="utf-8")

    with conn:
        cv_id = conn.execute(
            "INSERT INTO cv_versions (job_id, file_path, notes) VALUES (?, ?, ?)",
            (job_id, str(cv_path), f"draft, {pages} page(s); generated from approved facts"
             )).lastrowid
        cl_id = None
        if letter_path:
            cl_id = conn.execute("INSERT INTO cover_letters (job_id, file_path) VALUES (?, ?)",
                                 (job_id, str(letter_path))).lastrowid
        app = conn.execute("SELECT id, status FROM applications WHERE job_id = ? AND status "
                           "NOT IN ('withdrawn', 'rejected') ORDER BY id DESC LIMIT 1",
                           (job_id,)).fetchone()
        if app and app["status"] in ("draft", "awaiting_approval"):
            conn.execute("UPDATE applications SET cv_version_id = ?, cover_letter_id = ?, "
                         "updated_at = datetime('now') WHERE id = ?", (cv_id, cl_id, app["id"]))
            app_id = app["id"]
        elif app:
            app_id = app["id"]        # already approved/submitted: never touched here
        else:
            app_id = conn.execute(
                "INSERT INTO applications (job_id, cv_version_id, cover_letter_id, status, "
                "approved_by_user, notes) VALUES (?, ?, ?, 'awaiting_approval', 0, ?)",
                (job_id, cv_id, cl_id, "Prepared for review - not submitted")).lastrowid
    return Prepared(job_id, folder, cv_path, pages, letter_path, app_id)
