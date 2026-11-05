"""Application-form automation against SIMULATED forms (tests/forms/*.html), real Chromium."""

import json
from pathlib import Path

import pytest

playwright = pytest.importorskip("playwright.sync_api")

from careerpilot.apply.engine import ApplyError, authorization_phrase, run  # noqa: E402
from careerpilot.cv.prepare import prepare_application  # noqa: E402
from tests.test_cv import CFG, FACTS, _job  # noqa: E402
from careerpilot.profile.facts import import_facts  # noqa: E402

FORMS = Path(__file__).parent / "forms"


def url(name):
    return (FORMS / name).resolve().as_uri()


@pytest.fixture(scope="module")
def browser():
    with playwright.sync_playwright() as p:
        b = p.chromium.launch()
        yield b
        b.close()


@pytest.fixture
def app_env(conn, tmp_path):
    import_facts(conn, [{"key": k, "category": c, "content": t, "heading": h, "private": p,
                         "source": "user_confirmed"} for k, c, t, h, p in FACTS])
    jid = _job(conn)
    prepare_application(conn, jid, CFG, tmp_path / "generated")
    return conn, jid, tmp_path


def approve(conn, jid):
    with conn:
        conn.execute("UPDATE applications SET status='approved', approved_by_user=1 "
                     "WHERE job_id=?", (jid,))


def answers(conn, **kw):
    with conn:
        for k, v in kw.items():
            conn.execute("INSERT INTO form_answers (key, value) VALUES (?, ?)", (k, v))


def add_doc(conn, tmp_path, doc_type, sensitive=False):
    f = tmp_path / f"{doc_type}.pdf"
    f.write_bytes(b"%PDF-1.4 sample " + doc_type.encode())
    with conn:
        conn.execute("INSERT INTO user_documents (doc_type, file_path, sha256, sensitive) "
                     "VALUES (?, ?, 'x', ?)", (doc_type, str(f), int(sensitive)))


def go(conn, jid, tmp_path, browser, mode, page, **kw):
    return run(conn, jid, mode, location="Bremen, Germany", evidence_root=tmp_path / "ev",
               browser=browser, url=url(page), **kw)


def status(conn, jid):
    return conn.execute("SELECT status, submitted_at FROM applications WHERE job_id=?",
                        (jid,)).fetchone()


# ---------------------------------------------------------------- inspect
def test_inspect_opens_form_and_maps_fields_without_typing(app_env, browser):
    conn, jid, tmp = app_env
    r = go(conn, jid, tmp, browser, "inspect", "posting.html")
    assert r.outcome == "inspected"
    fields = {f["label"]: f for f in r.pages[0]["fields"]}
    assert fields["First name"]["status"] == "missing"            # never guessed from full name
    assert fields["E-mail"]["value"] == "alex@example.com" and fields["E-mail"]["required"]
    assert fields["Country"]["value"] == "Germany"                 # from the decided location
    assert (r.evidence_dir / "review.md").is_file() and (r.evidence_dir / "page1.png").is_file()
    assert json.loads(conn.execute("SELECT fields FROM application_attempts").fetchone()[0]
                      )["uploaded"] == {}
    assert status(conn, jid)[0] == "awaiting_approval"


# ---------------------------------------------------------------- approval gates
def test_fill_and_submit_require_approval_and_exact_authorization(app_env, browser):
    conn, jid, tmp = app_env
    with pytest.raises(ApplyError, match="not approved"):
        go(conn, jid, tmp, browser, "fill", "multi_page.html")
    approve(conn, jid)
    with pytest.raises(ApplyError, match="Exact authorization"):
        go(conn, jid, tmp, browser, "submit", "multi_page.html", authorization="yes")
    with pytest.raises(ApplyError, match="No reviewed fill run"):
        go(conn, jid, tmp, browser, "submit", "multi_page.html",
           authorization=authorization_phrase(jid))


# ---------------------------------------------------------------- fill
def test_fill_stops_for_missing_personal_information(app_env, browser):
    conn, jid, tmp = app_env
    approve(conn, jid)
    r = go(conn, jid, tmp, browser, "fill", "multi_page.html")
    assert r.outcome == "stopped" and "First name" in r.stop_reason and "Last name" in r.stop_reason


def test_fill_stops_at_declaration_without_explicit_acceptance(app_env, browser):
    conn, jid, tmp = app_env
    approve(conn, jid)
    answers(conn, first_name="Alex", last_name="Example")
    add_doc(conn, tmp, "transcript")
    r = go(conn, jid, tmp, browser, "fill", "multi_page.html")
    assert r.outcome == "stopped" and "privacy" in r.stop_reason.lower()
    assert len(r.pages) == 2                                       # page 1 done, multi-page ok


def test_fill_complete_stops_before_submit_for_review(app_env, browser):
    conn, jid, tmp = app_env
    approve(conn, jid)
    answers(conn, first_name="Alex", last_name="Example")
    add_doc(conn, tmp, "transcript")
    r = go(conn, jid, tmp, browser, "fill", "multi_page.html", accept_declarations=True)
    assert r.outcome == "ready_for_review"
    p2 = {f["label"]: f for f in r.pages[1]["fields"]}
    assert p2["Upload your CV (Lebenslauf)"]["status"] == "ok"
    assert p2["Cover letter"]["status"] == "ok"
    assert p2["Message to the hiring team"]["status"] == "skipped"  # optional text left empty
    assert {"page1.png", "page2.png", "review.md"} <= {p.name for p in r.evidence_dir.iterdir()}
    assert status(conn, jid)[0] == "approved"                      # NOT submitted


def test_missing_required_document_is_asked_not_guessed(app_env, browser):
    conn, jid, tmp = app_env
    approve(conn, jid)
    answers(conn, first_name="Alex", last_name="Example")
    r = go(conn, jid, tmp, browser, "fill", "multi_page.html", accept_declarations=True)
    assert r.outcome == "stopped" and "transcript" in r.stop_reason.lower()


# ---------------------------------------------------------------- submit
def test_submit_after_review_records_confirmation(app_env, browser):
    conn, jid, tmp = app_env
    approve(conn, jid)
    answers(conn, first_name="Alex", last_name="Example")
    add_doc(conn, tmp, "transcript")
    go(conn, jid, tmp, browser, "fill", "multi_page.html", accept_declarations=True)
    r = go(conn, jid, tmp, browser, "submit", "multi_page.html", accept_declarations=True,
           authorization=authorization_phrase(jid))
    assert r.outcome == "submitted_confirmed"
    row = conn.execute("SELECT * FROM applications WHERE job_id=?", (jid,)).fetchone()
    assert row["status"] == "submitted" and row["submitted_at"].endswith("Z")
    assert row["confirmation_ref"] == "APP-2026-0042"
    assert "Thank you for your application" in row["confirmation_text"]
    assert set(json.loads(row["submitted_documents"])) == {"cv", "cover_letter", "transcript"}
    with pytest.raises(ApplyError, match="Already submitted"):
        go(conn, jid, tmp, browser, "submit", "multi_page.html",
           authorization=authorization_phrase(jid))


def test_submit_without_confirmation_is_never_marked_submitted(app_env, browser):
    conn, jid, tmp = app_env
    approve(conn, jid)
    answers(conn, first_name="Alex", last_name="Example")
    assert go(conn, jid, tmp, browser, "fill", "no_confirmation.html").outcome == \
        "ready_for_review"
    r = go(conn, jid, tmp, browser, "submit", "no_confirmation.html",
           authorization=authorization_phrase(jid), confirm_timeout_ms=1500)
    assert r.outcome == "submission_unconfirmed" and "NO confirmation" in r.stop_reason
    assert tuple(status(conn, jid)) == ("approved", None)


def test_documents_changed_after_review_blocks_submit(app_env, browser):
    conn, jid, tmp = app_env
    approve(conn, jid)
    answers(conn, first_name="Alex", last_name="Example")
    go(conn, jid, tmp, browser, "fill", "no_confirmation.html")
    cv = conn.execute("SELECT c.file_path FROM applications a JOIN cv_versions c "
                      "ON c.id = a.cv_version_id").fetchone()[0]
    Path(cv).write_bytes(Path(cv).read_bytes() + b"%changed")
    with pytest.raises(ApplyError, match="Documents changed"):
        go(conn, jid, tmp, browser, "submit", "no_confirmation.html",
           authorization=authorization_phrase(jid))


# ---------------------------------------------------------------- stops
@pytest.mark.parametrize("page, reason", [
    ("captcha.html", "CAPTCHA"), ("login.html", "Login required"),
    ("mfa.html", "Multi-factor"), ("assessment.html", "Assessment"),
])
def test_stops_for_captcha_login_mfa_assessment(app_env, browser, page, reason):
    conn, jid, tmp = app_env
    r = go(conn, jid, tmp, browser, "inspect", page)
    assert r.outcome == "stopped" and reason in r.stop_reason


def test_sensitive_document_needs_separate_approval(app_env, browser):
    conn, jid, tmp = app_env
    approve(conn, jid)
    answers(conn, first_name="Alex")
    add_doc(conn, tmp, "residence_permit", sensitive=True)
    r = go(conn, jid, tmp, browser, "fill", "sensitive.html")
    assert r.outcome == "stopped" and "separate approval" in r.stop_reason
    ok = go(conn, jid, tmp, browser, "fill", "sensitive.html",
            approved_sensitive={"residence_permit"})
    assert ok.outcome == "ready_for_review"
    assert ok.pages[0]["fields"][1]["value"] == "*** (sensitive)"   # masked in reports


def test_validation_error_stops_with_message(app_env, browser):
    conn, jid, tmp = app_env
    approve(conn, jid)
    answers(conn, first_name="Alex")
    r = go(conn, jid, tmp, browser, "fill", "server_error.html")
    assert r.outcome == "stopped" and "phone number format invalid" in r.stop_reason


def test_unknown_required_field_is_asked(app_env, browser):
    conn, jid, tmp = app_env
    approve(conn, jid)
    answers(conn, first_name="Alex")
    r = go(conn, jid, tmp, browser, "fill", "unknown_field.html")
    assert r.outcome == "stopped" and "Favourite colour" in r.stop_reason
