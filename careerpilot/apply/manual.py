"""Manual-submission helper for platforms that cannot be automated (e.g. SmartRecruiters 403).

sheet   One page with everything needed to apply by hand: link, approved documents
        (with fingerprints), field answers from approved facts / your answers, documents
        the posting asks for (vault status), declarations and sensitive items to decide.
record  Records that YOU submitted manually - only with confirmation evidence (text,
        reference, or a saved confirmation e-mail / screenshot). Never without it.
"""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from careerpilot.apply.mapping import load_sources
from careerpilot.jobs.freshness import BERLIN, to_berlin

# documents a posting may ask for: key, pattern in the posting text, sensitive?
REQUESTED_DOCS = [
    ("cv", re.compile(r"(?i)lebenslauf|\bcv\b|resume|résumé"), False),
    ("cover_letter", re.compile(r"(?i)anschreiben|cover letter|motivationsschreiben"), False),
    ("transcript", re.compile(r"(?i)notenspiegel|notenübersicht|transcript|leistungsnachweis"),
     False),
    ("enrollment_certificate", re.compile(r"(?i)immatrikulationsbescheinigung|"
                                          r"studienbescheinigung|enrol+ment certificate|"
                                          r"certificate of enrol+ment|proof of enrol+ment"), False),
    ("exam_regulations", re.compile(r"(?i)prüfungsordnung|studienordnung|examination "
                                    r"regulation"), False),
    ("certificates", re.compile(r"(?i)\bzeugnisse\b|arbeitszeugnis\w*|references|certificates"),
     False),
    ("residence_permit", re.compile(r"(?i)aufenthalt\w*|arbeitserlaubnis|work permit|"
                                    r"residence permit|aufenthaltstitel"), True),
]
FIELDS = [("first_name", "First name"), ("last_name", "Last name"), ("email", "E-mail"),
          ("phone", "Phone"), ("city", "City"), ("country", "Country"),
          ("linkedin", "LinkedIn"), ("earliest_start", "Earliest start"),
          ("salary", "Salary expectation")]


# 'Reference: ABC-123' style references (word boundaries, so 'reference not provided'
# never yields a fragment like 'ence')
REF_PATTERN = re.compile(
    r"(?i)\b(?:reference|ref\.?|application id|bewerbungs-?id|id|nr\.?|number|nummer)"
    r"\s*(?:no\.?|number|nummer)?\s*[:#]?\s*\b([A-Z0-9][A-Z0-9-]{3,})\b")


class ManualError(Exception):
    pass


def _sha(path: str) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _application(conn: sqlite3.Connection, job_id: int) -> dict:
    row = conn.execute(
        "SELECT a.*, j.title, j.company, j.location, j.description, j.url AS job_url, "
        "j.apply_url, j.posted_at, j.posted_precision, j.deadline, c.file_path AS cv_path, "
        "l.file_path AS letter_path FROM applications a JOIN jobs j ON j.id = a.job_id "
        "LEFT JOIN cv_versions c ON c.id = a.cv_version_id "
        "LEFT JOIN cover_letters l ON l.id = a.cover_letter_id WHERE a.job_id = ? "
        "ORDER BY a.id DESC LIMIT 1", (job_id,)).fetchone()
    if row is None:
        raise ManualError(f"No prepared application for job {job_id}")
    return dict(row)


@dataclass
class Sheet:
    path: Path
    text: str
    missing: list[str]


def build_sheet(conn: sqlite3.Connection, job_id: int, location: str, out_dir: Path,
                blocked_reason: str | None = None) -> Sheet:
    app = _application(conn, job_id)
    if not app["approved_by_user"]:
        raise ManualError("Application not approved yet - review it and run: approve "
                          f"{job_id}")
    src = load_sources(conn, app, location)
    vault = {r["doc_type"]: r["file_path"] for r in
             conn.execute("SELECT doc_type, file_path FROM user_documents ORDER BY id")}
    missing: list[str] = []
    link = app["apply_url"] or app["job_url"] or "-"
    lines = [f"# Manual submission sheet - job {job_id}",
             f"**{app['title']}**  \n{app['company']} | {app['location'] or '-'}",
             f"\nApplication status: **{app['status']}** (approved by you: "
             f"{'yes' if app['approved_by_user'] else 'no'}) | Deadline: "
             f"{app['deadline'] or 'not stated'} | Posted: "
             f"{to_berlin(app['posted_at'], app['posted_precision'])}"]
    if blocked_reason:
        lines.append(f"Why manual: {blocked_reason}")
    lines += ["\n## 1. Open the official application page", link]

    lines.append("\n## 2. Upload your approved documents (do not use older versions)")
    for label, path in (("CV", app["cv_path"]), ("Cover letter", app["letter_path"])):
        if path and Path(path).is_file():
            lines.append(f"- [ ] {label}: `{path}`  (SHA-256 {_sha(path)[:16]})")
        else:
            lines.append(f"- [ ] {label}: **MISSING**")
            missing.append(label)

    lines.append("\n## 3. Field answers (approved facts / your answers only)")
    for key, label in FIELDS:
        if key in src.facts:
            lines.append(f"- {label}: `{src.facts[key][0]}`  (source: {src.facts[key][1]})")
        elif key in src.answers:
            lines.append(f"- {label}: `{src.answers[key]}`  (your answer)")
        elif key in ("first_name", "last_name"):
            lines.append(f"- {label}: **not provided** - set with: "
                         f"`python -m careerpilot answers set {key} \"...\"`")
            missing.append(label)
        else:
            lines.append(f"- {label}: not provided - leave empty unless the form requires it")

    lines.append("\n## 4. Documents the posting asks for")
    text = app["description"] or ""
    asked = [(k, s) for k, rx, s in REQUESTED_DOCS if rx.search(text)
             and k not in ("cv", "cover_letter")]
    if not asked:
        lines.append("- No additional documents recognised in the posting - check it yourself.")
    for key, sensitive in asked:
        name = key.replace("_", " ")
        have = vault.get(key)
        if sensitive:     # permits: list every stored permit document
            stored = [vault[t] for t in ("residence_permit", "work_permit") if t in vault]
            lines.append(f"- [ ] residence / work permit: **sensitive - your decision** whether "
                         f"to attach (the posting may say 'if applicable')"
                         + ("; stored:" + "".join(f"\n    - `{p}`" for p in stored)
                            if stored else "; not stored"))
        elif have:
            lines.append(f"- [ ] {name}: `{have}`")
        else:
            lines.append(f"- [ ] {name}: **not in your documents vault** - add with: "
                         f"`python -m careerpilot docs add {key} <file>`")
            missing.append(name)

    lines += ["\n## 5. Before you press Submit",
              "- Read every declaration / privacy consent yourself before ticking it.",
              "- Do not answer questions that are not covered above with guesses.",
              "- Keep the confirmation page / e-mail (screenshot or saved .eml).",
              "\n## 6. After submitting, record it",
              f"`python -m careerpilot record-submission {job_id} --confirmation \"<text or reference "
              f"from the confirmation>\" [--confirmation-file <saved e-mail/screenshot>] "
              f"[--at \"YYYY-MM-DD HH:MM\"]`"]
    if missing:
        lines.append("\n**Still missing:** " + ", ".join(missing))
    sheet_text = "\n".join(lines) + "\n"
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / "manual_submission_sheet.md"
    path.write_text(sheet_text, encoding="utf-8")
    return Sheet(path, sheet_text, missing)


def record_submission(conn: sqlite3.Connection, job_id: int, *, confirmation: str | None,
                      confirmation_file: Path | None, at: str | None, via: str,
                      extra_docs: list[str], evidence_root: Path) -> dict:
    app = _application(conn, job_id)
    if app["status"] == "submitted":
        raise ManualError(f"Already recorded as submitted on {app['submitted_at']}")
    if not (app["approved_by_user"] and app["status"] == "approved"):
        raise ManualError("Only approved applications can be recorded as submitted")
    if not (confirmation and confirmation.strip()) and not confirmation_file:
        raise ManualError("Confirmation evidence required: --confirmation \"...\" and/or "
                          "--confirmation-file <saved e-mail/screenshot>")
    if confirmation_file and not Path(confirmation_file).is_file():
        raise ManualError(f"Confirmation file not found: {confirmation_file}")
    if at:
        try:
            local = datetime.strptime(at, "%Y-%m-%d %H:%M").replace(tzinfo=BERLIN)
        except ValueError as exc:
            raise ManualError("--at must be 'YYYY-MM-DD HH:MM' (Berlin time)") from exc
    else:
        local = datetime.now(BERLIN)
    if local > datetime.now(BERLIN):
        raise ManualError("Submission time is in the future")
    submitted_utc = local.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    evidence = evidence_root / f"job{job_id}" / f"manual_{local:%Y%m%d_%H%M}"
    evidence.mkdir(parents=True, exist_ok=True)
    stored_file = None
    if confirmation_file:
        stored_file = evidence / Path(confirmation_file).name
        shutil.copy2(confirmation_file, stored_file)
    docs = {k: _sha(p) for k, p in (("cv", app["cv_path"]), ("cover_letter",
                                     app["letter_path"])) if p and Path(p).is_file()}
    vault = {r["doc_type"]: r["file_path"] for r in
             conn.execute("SELECT doc_type, file_path FROM user_documents")}
    for d in extra_docs:
        if d not in vault:
            raise ManualError(f"Document '{d}' is not in your documents vault")
        docs[d] = _sha(vault[d])
    ref = None
    for m in REF_PATTERN.finditer(confirmation or ""):
        if re.search(r"\d", m.group(1)):       # a real reference contains a digit
            ref = m
            break
    (evidence / "submission.json").write_text(json.dumps(
        {"job_id": job_id, "submitted_at_utc": submitted_utc, "via": via,
         "confirmation": confirmation, "confirmation_file": str(stored_file) if stored_file
         else None, "documents": docs, "recorded_by": "user (manual submission)"},
        ensure_ascii=False, indent=2), encoding="utf-8")
    with conn:
        conn.execute(
            "UPDATE applications SET status = 'submitted', submitted_at = ?, "
            "confirmation_text = ?, confirmation_ref = ?, submission_evidence = ?, "
            "submitted_documents = ?, notes = ?, updated_at = datetime('now') "
            "WHERE id = ? AND approved_by_user = 1",
            (submitted_utc, confirmation or f"confirmation file: {stored_file.name}",
             ref.group(1) if ref else None, str(evidence), json.dumps(docs),
             f"Submitted manually by the user via {via}", app["id"]))
    return {"submitted_at": submitted_utc, "evidence": evidence, "documents": docs}
