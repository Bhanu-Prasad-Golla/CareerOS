"""Manual-submission sheet and recording (generic sample data)."""

import json

import pytest

from careerpilot.apply.manual import ManualError, build_sheet, record_submission
from careerpilot.cv.prepare import prepare_application
from careerpilot.profile.facts import import_facts
from tests.test_cv import CFG, FACTS, _job

DESC_BOSCH_STYLE = ("Your profile:\nStudies in electrical engineering. Python, VHDL.\n"
                    "Bitte füge deiner Bewerbung deinen Lebenslauf, deinen aktuellen "
                    "Notenspiegel, eine aktuelle Immatrikulationsbescheinigung, deine "
                    "Prüfungsordnung sowie ggf. eine gültige Arbeits- und "
                    "Aufenthaltserlaubnis bei.")


@pytest.fixture
def env(conn, tmp_path):
    import_facts(conn, [{"key": k, "category": c, "content": t, "heading": h, "private": p,
                         "source": "user_confirmed"} for k, c, t, h, p in FACTS])
    jid = _job(conn, description=DESC_BOSCH_STYLE)
    prepare_application(conn, jid, CFG, tmp_path / "gen")
    return conn, jid, tmp_path


def approve(conn, jid):
    with conn:
        conn.execute("UPDATE applications SET status='approved', approved_by_user=1")


def test_sheet_requires_approval(env):
    conn, jid, tmp = env
    with pytest.raises(ManualError, match="not approved"):
        build_sheet(conn, jid, "Bremen, Germany", tmp)


def test_sheet_lists_documents_answers_and_gaps(env):
    conn, jid, tmp = env
    approve(conn, jid)
    tr = tmp / "notenspiegel.pdf"
    tr.write_bytes(b"%PDF transcript")
    with conn:
        conn.execute("INSERT INTO user_documents (doc_type, file_path, sha256, sensitive) "
                     "VALUES ('transcript', ?, 'x', 0)", (str(tr),))
    s = build_sheet(conn, jid, "Bremen, Germany", tmp / "out", "Website refused access (403)")
    t = s.text
    assert "Website refused access (403)" in t and "https://x/1" in t
    assert "CV: `" in t and "SHA-256" in t and "Cover letter: `" in t
    assert "`alex@example.com`" in t and "`Bremen`" in t and "`Germany`" in t
    assert "First name: **not provided**" in t and "python -m careerpilot answers set" in t
    assert "transcript: `" in t                                   # in vault
    assert "enrollment certificate: **not in your documents vault**" in t
    assert "exam regulations: **not in your documents vault**" in t
    assert "residence / work permit: **sensitive - your decision**" in t
    assert "visa" not in t.lower() and "Student visa" not in t    # private fact never shown
    assert set(s.missing) >= {"First name", "Last name", "enrollment certificate",
                              "exam regulations"}
    assert s.path.is_file()


def test_record_requires_approval_and_confirmation_evidence(env):
    conn, jid, tmp = env
    kw = dict(confirmation_file=None, at=None, via="SmartRecruiters", extra_docs=[],
              evidence_root=tmp / "ev")
    with pytest.raises(ManualError, match="Only approved"):
        record_submission(conn, jid, confirmation="Thanks, ref APP-1", **kw)
    approve(conn, jid)
    with pytest.raises(ManualError, match="evidence required"):
        record_submission(conn, jid, confirmation="  ", **kw)
    with pytest.raises(ManualError, match="future"):
        record_submission(conn, jid, confirmation="ok", **{**kw, "at": "2099-01-01 10:00"})
    assert conn.execute("SELECT status FROM applications").fetchone()[0] == "approved"


def test_record_manual_submission_with_evidence(env):
    conn, jid, tmp = env
    approve(conn, jid)
    mail = tmp / "confirmation.eml"
    mail.write_text("Subject: Your application\n\nThank you. Reference: REF-77AB", "utf-8")
    out = record_submission(conn, jid, confirmation="Bosch confirmation e-mail, Reference: "
                            "REF-77AB", confirmation_file=mail, at="2026-11-03 10:30",
                            via="SmartRecruiters", extra_docs=[], evidence_root=tmp / "ev")
    assert out["submitted_at"] == "2026-11-03T09:30:00Z"           # Berlin CET -> UTC
    row = conn.execute("SELECT * FROM applications").fetchone()
    assert row["status"] == "submitted" and row["confirmation_ref"] == "REF-77AB"
    assert set(json.loads(row["submitted_documents"])) == {"cv", "cover_letter"}
    assert (out["evidence"] / "confirmation.eml").is_file()
    assert (out["evidence"] / "submission.json").is_file()
    with pytest.raises(ManualError, match="Already recorded"):
        record_submission(conn, jid, confirmation="again", confirmation_file=None, at=None,
                          via="x", extra_docs=[], evidence_root=tmp / "ev")


def test_record_extra_document_must_be_in_vault(env):
    conn, jid, tmp = env
    approve(conn, jid)
    with pytest.raises(ManualError, match="not in your documents vault"):
        record_submission(conn, jid, confirmation="ok ref X1234", confirmation_file=None,
                          at=None, via="x", extra_docs=["transcript"], evidence_root=tmp / "ev")


def test_reference_only_extracted_when_real(env):
    conn, jid, tmp = env
    approve(conn, jid)
    record_submission(conn, jid, confirmation="Confirmation e-mail received (reference not "
                      "provided)", confirmation_file=None, at=None, via="x", extra_docs=[],
                      evidence_root=tmp / "ev")
    assert conn.execute("SELECT confirmation_ref FROM applications").fetchone()[0] is None


def test_certificate_of_enrollment_wording_is_detected():
    from careerpilot.apply.manual import REQUESTED_DOCS
    rx = dict((k, r) for k, r, _ in REQUESTED_DOCS)["enrollment_certificate"]
    assert rx.search("a certificate of enrollment, and a transcript")
    assert rx.search("proof of enrolment")
