"""Application-form automation with approval gates.

Modes
  inspect  open the form, read fields, show what would be filled / what is missing.
           Types nothing, uploads nothing (an upload can already transmit your CV).
  fill     requires an APPROVED application (careerpilot approve). Fills every page,
           uploads approved documents, ticks declarations only with --accept-declarations,
           stops BEFORE the final submit button and saves screenshots + a review report.
  submit   requires the exact authorization phrase "SUBMIT JOB <id>" AND a previous
           'fill' review of the SAME document versions. Clicks submit, then marks the
           application submitted ONLY if a confirmation message is detected.
Always stops for CAPTCHA, login/MFA, assessments, website restrictions, validation
errors, missing information, sensitive documents without approval, unsupported forms.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from careerpilot.apply import driver
from careerpilot.apply.mapping import Resolution, load_sources, resolve

BLOCKING = ("missing", "needs_approval", "declaration")


class ApplyError(Exception):
    pass


@dataclass
class RunResult:
    attempt_id: int
    outcome: str
    stop_reason: str | None
    evidence_dir: Path
    pages: list[dict] = field(default_factory=list)
    confirmation: str | None = None
    warnings: list[str] = field(default_factory=list)


def authorization_phrase(job_id: int) -> str:
    return f"SUBMIT JOB {job_id}"


def _sha(path: str) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _application(conn, job_id: int) -> dict:
    row = conn.execute(
        "SELECT a.*, j.title, j.company, j.url AS job_url, j.apply_url, "
        "c.file_path AS cv_path, l.file_path AS letter_path FROM applications a "
        "JOIN jobs j ON j.id = a.job_id LEFT JOIN cv_versions c ON c.id = a.cv_version_id "
        "LEFT JOIN cover_letters l ON l.id = a.cover_letter_id WHERE a.job_id = ? "
        "ORDER BY a.id DESC LIMIT 1", (job_id,)).fetchone()
    if row is None:
        raise ApplyError(f"No prepared application for job {job_id} - run: prepare {job_id}")
    return dict(row)


def _check_gates(conn, app: dict, mode: str, authorization: str | None) -> None:
    if app["status"] == "submitted":
        raise ApplyError("Already submitted - nothing to do")
    if mode in ("fill", "submit") and not (app["approved_by_user"] and
                                           app["status"] == "approved"):
        raise ApplyError("Application not approved - review it and run: approve "
                         f"{app['job_id']}")
    if mode == "submit":
        if authorization != authorization_phrase(app["job_id"]):
            raise ApplyError(f"Exact authorization required: --authorize "
                             f"\"{authorization_phrase(app['job_id'])}\"")
        docs = {k: _sha(p) for k, p in (("cv", app["cv_path"]), ("cover_letter",
                                         app["letter_path"])) if p}
        reviewed = conn.execute(
            "SELECT fields FROM application_attempts WHERE application_id = ? AND mode = "
            "'fill' AND outcome = 'ready_for_review' ORDER BY id DESC LIMIT 1",
            (app["id"],)).fetchone()
        if reviewed is None:
            raise ApplyError("No reviewed fill run - run 'apply fill' and review it first")
        if json.loads(reviewed["fields"]).get("documents") != docs:
            raise ApplyError("Documents changed since your review - run 'apply fill' again")


def run(conn: sqlite3.Connection, job_id: int, mode: str, *, location: str,
        evidence_root: Path, browser, url: str | None = None,
        approved_sensitive: set[str] | None = None, accept_declarations: bool = False,
        authorization: str | None = None, max_pages: int = 10,
        confirm_timeout_ms: int = 15000) -> RunResult:
    if mode not in ("inspect", "fill", "submit"):
        raise ApplyError(f"Unknown mode {mode}")
    app = _application(conn, job_id)
    _check_gates(conn, app, mode, authorization)
    target = url or app["apply_url"] or app["job_url"]
    if not target:
        raise ApplyError("No application URL stored for this job")
    src = load_sources(conn, app, location)
    approved_sensitive = approved_sensitive or set()
    docs = {k: _sha(p) for k, p in (("cv", app["cv_path"]), ("cover_letter",
                                     app["letter_path"])) if p}

    with conn:
        attempt_id = conn.execute("INSERT INTO application_attempts (application_id, mode, url) "
                                  "VALUES (?, ?, ?)", (app["id"], mode, target)).lastrowid
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    evidence = evidence_root / f"job{job_id}" / f"attempt{attempt_id}_{mode}_{stamp}"
    evidence.mkdir(parents=True, exist_ok=True)
    result = RunResult(attempt_id, "error", None, evidence)
    uploaded: dict[str, str] = {}

    page = browser.new_page()
    try:
        response = page.goto(target, wait_until="domcontentloaded")
        page.wait_for_load_state("networkidle", timeout=15000)
        status = response.status if response else None
        opened_form = False
        page_no = 0                              # counts FORM pages only
        for _step in range(max_pages + 1):
            stop = driver.detect_stop(page, status)
            status = None
            if stop:
                result.outcome, result.stop_reason = "stopped", stop
                break
            fields = driver.read_fields(page, page_no + 1)
            if not fields:
                button = None if opened_form else driver.find_button(page, driver.OPEN_FORM)
                if button:                                    # posting page -> open the form
                    button[1].click()
                    page.wait_for_load_state("networkidle", timeout=15000)
                    opened_form = True
                    continue
                result.outcome = "stopped"
                result.stop_reason = "No application form found (unsupported page)"
                break
            page_no += 1
            if driver.captcha_present(page):
                result.warnings.append("CAPTCHA protection present - the final submit may "
                                       "need you")
            resolutions = [resolve(f, src, approved_sensitive, accept_declarations)
                           for f in fields]
            entry = {"page": page_no, "url": page.url, "fields": [_row(r) for r in resolutions]}
            result.pages.append(entry)
            if mode == "inspect":
                page.screenshot(path=str(evidence / f"page{page_no}.png"), full_page=True)
                result.outcome = "inspected"
                break
            blocking = [r for r in resolutions if r.status in BLOCKING and r.field.required]
            for r in resolutions:
                if r.status == "ok":
                    driver.fill(page, r)
                    if r.field.kind == "file":
                        uploaded[r.key or f"file{r.field.index}"] = _sha(r.value)
            page.screenshot(path=str(evidence / f"page{page_no}.png"), full_page=True)
            if blocking:
                result.outcome = "stopped"
                result.stop_reason = "Needs your input: " + "; ".join(
                    f"{r.field.label or r.field.name} ({r.note})" for r in blocking)
                break
            nxt = driver.find_button(page, driver.NEXT)
            sub = driver.find_button(page, driver.SUBMIT)
            if nxt and not sub:
                nxt[1].click()
                page.wait_for_load_state("networkidle", timeout=15000)
                errors = driver.validation_errors(page)
                if errors:
                    page.screenshot(path=str(evidence / f"page{page_no}_errors.png"),
                                    full_page=True)
                    result.outcome = "stopped"
                    result.stop_reason = "Validation errors: " + "; ".join(errors[:5])
                    break
                continue
            if sub:
                if mode == "fill":
                    result.outcome = "ready_for_review"
                    break
                sub[1].click()                                   # mode == submit
                try:
                    page.wait_for_function(
                        "() => /thank you for|application (has been |was )?(received|submit"
                        "ted|sent)|vielen dank für (ihre|deine) bewerbung|bewerbung (ist |wu"
                        "rde )?(erfolgreich )?(eingegangen|übermittelt|versendet|abgeschickt)"
                        "/i.test(document.body.innerText)", timeout=confirm_timeout_ms)
                except Exception:
                    pass
                page.screenshot(path=str(evidence / "after_submit.png"), full_page=True)
                stop = driver.detect_stop(page)
                text, ref = driver.confirmation(page)
                if text:
                    result.outcome, result.confirmation = "submitted_confirmed", text
                    _mark_submitted(conn, app, text, ref, evidence, uploaded)
                else:
                    result.outcome = "submission_unconfirmed"
                    result.stop_reason = stop or ("Submit was clicked but NO confirmation "
                                                  "was detected - check your e-mail / the "
                                                  "portal before re-trying")
                break
            result.outcome = "stopped"
            result.stop_reason = "No next or submit button found (unsupported form)"
            break
        else:
            result.outcome, result.stop_reason = "stopped", f"More than {max_pages} pages"
    except Exception as exc:                                 # network, timeouts, selectors
        result.outcome, result.stop_reason = "error", f"{type(exc).__name__}: {exc}"[:500]
    finally:
        page.close()

    record = {"documents": docs, "uploaded": uploaded, "pages": result.pages,
              "warnings": result.warnings}
    with conn:
        conn.execute("UPDATE application_attempts SET finished_at = datetime('now'), outcome = ?, "
                     "stop_reason = ?, fields = ?, evidence_dir = ?, confirmation_text = ? "
                     "WHERE id = ?", (result.outcome, result.stop_reason, json.dumps(
                         record, ensure_ascii=False), str(evidence), result.confirmation,
                         attempt_id))
    _write_review(evidence, app, mode, result)
    return result


def _row(r: Resolution) -> dict:
    return {"label": r.field.label, "name": r.field.name, "kind": r.field.kind,
            "required": r.field.required, "options": r.field.options[:10], "key": r.key,
            "status": r.status, "source": r.source, "value": r.shown_value(), "note": r.note}


def _mark_submitted(conn, app: dict, text: str, ref: str | None, evidence: Path,
                    uploaded: dict) -> None:
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    with conn:
        conn.execute("UPDATE applications SET status = 'submitted', submitted_at = ?, "
                     "confirmation_text = ?, confirmation_ref = ?, submission_evidence = ?, "
                     "submitted_documents = ?, updated_at = datetime('now') WHERE id = ? "
                     "AND approved_by_user = 1",
                     (now, text, ref, str(evidence), json.dumps(uploaded), app["id"]))


def _write_review(evidence: Path, app: dict, mode: str, result: RunResult) -> None:
    lines = [f"# {mode.upper()} run - {app['title']} | {app['company']}",
             f"Outcome: **{result.outcome}**" + (f" - {result.stop_reason}"
                                                  if result.stop_reason else "")]
    for w in result.warnings:
        lines.append(f"Warning: {w}")
    if result.confirmation:
        lines.append(f"Confirmation: {result.confirmation}")
    for p in result.pages:
        lines.append(f"\n## Page {p['page']} - {p['url']}")
        lines.append("| Field | Req. | Status | Value / note | Source |\n|---|---|---|---|---|")
        for f in p["fields"]:
            value = f["value"] or f["note"]
            lines.append(f"| {f['label'] or f['name']} | {'yes' if f['required'] else ''} | "
                         f"{f['status']} | {value} | {f['source']} |")
    lines.append("\nNothing is submitted unless the outcome is 'submitted_confirmed'.")
    (evidence / "review.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
