"""CV tailoring and application-queue tests with GENERIC sample facts."""

import json

import pytest

from careerpilot.cv.content import build_content
from careerpilot.cv.pdf import page_count, render_cv
from careerpilot.cv.prepare import PrepareError, cover_letter_text, prepare_application
from careerpilot.jobs.models import RawJob
from careerpilot.jobs.store import save_job
from careerpilot.matching.scorer import score_jobs
from careerpilot.profile.facts import import_facts

HEAD = "Example Corp | Test Engineer | full-time | 01/2020 – 12/2022 | Berlin, Germany"
FACTS = [
    ("c1", "contact", "Alex Example", None, False),
    ("c2", "contact", "alex@example.com", None, False),
    ("c3", "contact", "+49 1234 567890", None, False),
    ("c4", "contact", "Hamburg, Germany", None, False),
    ("p1", "profile", "Three years of experience in embedded testing", None, False),
    ("p2", "profile", "Interests: robotics", None, False),
    ("e1", "education", "M.Sc. Embedded Systems, Example University, 04/2025 – expected 09/2027",
     None, False),
    ("e2", "education", "Bachelor's in Electrical Engineering, Example College, Ulm, "
     "06/2016 – 04/2020, 85%", None, False),
    ("x1", "experience", "Wrote Python test scripts for HIL rigs; reviewed VHDL test benches",
     HEAD, False),
    ("x2", "experience", "Manual tests: booked rigs in SECRETTOOL, measured CAN signals", HEAD,
     False),
    ("x3", "experience", "Created test plans for every feature", HEAD, False),
    ("j1", "project", "Own work: VHDL UART core; FPGA timing analysis. Team work: Java GUI",
     "UART on FPGA | M.Sc., Example University | WiSe 2025/26 | team", False),
    ("j2", "project", "Analog filter design; ADC calibration",
     "Sensor Board | M.Sc., Example University | SoSe 2025 | solo", False),
    ("s1", "skill", "Programming: Python, C, VHDL", None, False),
    ("s2", "skill", "Tools: Git, JIRA", None, False),
    ("k1", "certification", "Certifications (2024): ISTQB; Safety course", None, False),
    ("l1", "language", "English C1; German B1 (no certificate)", None, False),
    ("a1", "achievement", "Team award, Example Corp, 2022 (reason not recorded)", HEAD, False),
    ("v1", "work_authorisation", "Student visa until 2028", None, True),
    ("r1", "cv_rule", "SECRETTOOL is internal", None, True),
]
CFG = {"cv": {"exclude_terms": ["SECRETTOOL"], "bullets_per_entry": 5,
              "min_bullets_per_entry": 3, "max_projects": 4, "max_pages": 2,
              "location": "Bremen, Germany"},
       "cover_letter": {"generate_for_categories": ["A", "B"]}}
DESC = ("Your tasks:\nTesting embedded ECUs.\nYour profile:\nStudies in electrical engineering."
        " Python, VHDL, FPGA, CAN and HIL experience.")


@pytest.fixture
def facts(conn):
    import_facts(conn, [{"key": k, "category": c, "content": t, "heading": h, "private": p,
                         "source": "user_confirmed"} for k, c, t, h, p in FACTS])
    return conn


def _job(conn, title="Werkstudent Test FPGA", description=DESC, url="https://x/1"):
    jid, _ = save_job(conn, RawJob(source="bundesagentur", title=title, company="Target GmbH",
                                   location="Munich", url=url, description=description,
                                   external_id="REF-1"), [])
    conn.commit()
    score_jobs(conn, [jid])
    return jid


def _content(conn, jid):
    job = dict(conn.execute("SELECT * FROM jobs WHERE id=?", (jid,)).fetchone())
    return build_content(conn, job, {"python", "vhdl", "fpga", "can", "hil"}, CFG)


def _all_text(c):
    parts = [c.name, *c.contact] + [x.text for x in c.profile + c.skills + c.certifications
                                    + c.languages + c.awards]
    for e in c.education + c.experience + c.projects:
        parts += [e.title, e.meta] + [b.text for b in e.bullets]
    return "\n".join(parts)


def test_content_uses_only_approved_public_facts(facts):
    c = _content(facts, _job(facts))
    text = _all_text(c)
    assert c.name == "Alex Example" and c.contact[0] == "Bremen, Germany"   # decided location
    assert "Hamburg" not in text                       # location fact replaced by setting
    assert "visa" not in text.lower() and "Student visa" not in text        # private
    assert "SECRETTOOL" not in text                     # excluded term
    assert "Manual tests: measured CAN signals" in text  # rest of that fact kept
    assert "Java" not in text                           # team work never shown as own
    assert "robotics" not in text.lower()               # interests are not a profile claim
    assert "reason not recorded" not in text and "no certificate" not in text


def test_team_and_solo_projects_labelled_and_dates(facts):
    c = _content(facts, _job(facts))
    metas = {e.title: e.meta for e in c.projects}
    assert "Team project - own contribution" in metas["UART on FPGA"]
    assert "Individual project" in metas["Sensor Board"]
    assert "WiSe 2025/26" in metas["UART on FPGA"]
    assert c.projects[0].title == "UART on FPGA"        # most relevant to the job first


def test_education_and_certification_formatting(facts):
    c = _content(facts, _job(facts))
    assert c.education[1].title.endswith("| Grade: 85%") and ", ," not in c.education[1].title
    assert [x.text for x in c.certifications] == ["ISTQB (2024)", "Safety course (2024)"]


def test_every_printed_line_has_fact_evidence(facts):
    c = _content(facts, _job(facts))
    for e in c.experience + c.projects:
        for b in e.bullets:
            assert c.evidence[b.text] == b.fact


def test_pdf_is_a4_and_fits_two_pages_even_when_long(facts):
    c = _content(facts, _job(facts))
    pdf, printed, pages = render_cv(c)
    assert pdf.startswith(b"%PDF") and 1 <= pages <= 2 and b"/MediaBox [ 0 0 595.2756" in pdf
    long = _content(facts, _job(facts))
    for e in long.experience + long.projects:
        e.bullets = (e.bullets * 12)[:12]
    long.projects = long.projects * 4
    pdf, printed, pages = render_cv(long)
    assert pages <= 2 or all(len(e.bullets) == 3 for e in printed.experience)
    assert all(len(e.bullets) >= 3 for e in printed.experience)


def test_cover_letter_only_states_verified_content(facts):
    jid = _job(facts)
    c = _content(facts, jid)
    job = dict(facts.execute("SELECT * FROM jobs WHERE id=?", (jid,)).fetchone())
    details = json.loads(facts.execute("SELECT details FROM job_matches WHERE job_id=?",
                                       (jid,)).fetchone()[0])
    text = "\n".join(cover_letter_text(c, job, details))
    assert "Werkstudent Test FPGA" in text and "Target GmbH" in text
    assert "M.Sc. Embedded Systems" in text and "own contribution" in text
    for forbidden in ("visa", "permit", "available", "SECRETTOOL", "Java", "TOEFL"):
        assert forbidden.lower() not in text.lower()


def test_prepare_creates_files_and_review_queue_without_submitting(facts, tmp_path):
    jid = _job(facts)
    p = prepare_application(facts, jid, CFG, tmp_path)
    assert p.cv_path.is_file() and p.letter_path.is_file()
    assert (p.folder / "job_snapshot.txt").is_file()
    ev = json.loads((p.folder / "evidence.json").read_text(encoding="utf-8"))
    assert "nothing has been submitted" in ev["status"]
    app = facts.execute("SELECT * FROM applications WHERE id=?", (p.application_id,)).fetchone()
    assert (app["status"], app["approved_by_user"]) == ("awaiting_approval", 0)
    # preparing again: new CV version, SAME application (no duplicates)
    p2 = prepare_application(facts, jid, CFG, tmp_path)
    assert p2.application_id == p.application_id
    assert facts.execute("SELECT COUNT(*) FROM applications").fetchone()[0] == 1
    assert facts.execute("SELECT COUNT(*) FROM cv_versions").fetchone()[0] == 2


def test_prepare_refuses_unsuitable_or_incomplete_jobs(facts, tmp_path):
    no_desc = _job(facts, title="Praktikum FPGA ohne Text", description="", url="https://x/2")
    with pytest.raises(PrepareError, match="description"):
        prepare_application(facts, no_desc, CFG, tmp_path)
    bad = _job(facts, title="Senior Lead FPGA Architect", url="https://x/3")
    with pytest.raises(PrepareError, match="Category D"):
        prepare_application(facts, bad, CFG, tmp_path)
    assert facts.execute("SELECT COUNT(*) FROM applications").fetchone()[0] == 0


def test_label_kept_when_excluded_clause_removed(facts):
    c = _content(facts, _job(facts))
    texts = [b.text for e in c.experience for b in e.bullets]
    assert "Manual tests: measured CAN signals" in texts


def test_new_version_never_overwrites_previous(facts, tmp_path):
    jid = _job(facts)
    first = prepare_application(facts, jid, CFG, tmp_path)
    second = prepare_application(facts, jid, CFG, tmp_path)
    assert first.cv_path != second.cv_path and first.cv_path.is_file()
    assert second.cv_path.stem.endswith("_v2")


def _spec(tmp_path, bullets, letter_sources=("e1",)):
    spec = {"cv": {"profile": [{"text": "Embedded tester", "sources": ["p1"]}],
                   "projects": [{"title": "UART on FPGA", "meta": "M.Sc. | WiSe 2025/26",
                                 "sources": ["j1"], "bullets": bullets}]},
            "cover_letter": {"subject": "Application", "paragraphs": [
                {"text": "I study embedded systems.", "sources": list(letter_sources)}]}}
    path = tmp_path / "spec.json"
    path.write_text(json.dumps(spec), encoding="utf-8")
    return path


def test_reviewed_render_checks_every_source(facts, tmp_path):
    from careerpilot.cv.reviewed import ReviewError, render_reviewed
    jid = _job(facts)
    for bullets, msg in (([{"text": "Built X", "sources": ["zz9"]}], "Unknown fact"),
                         ([{"text": "Visa holder", "sources": ["v1"]}], "Private fact"),
                         ([{"text": "Used SECRETTOOL", "sources": ["x2"]}], "Excluded term"),
                         ([{"text": "No source", "sources": []}], "No source")):
        with pytest.raises(ReviewError, match=msg):
            render_reviewed(facts, jid, _spec(tmp_path, bullets), CFG, tmp_path)
    assert facts.execute("SELECT COUNT(*) FROM applications").fetchone()[0] == 0


def test_reviewed_render_prints_exactly_and_queues_for_approval(facts, tmp_path):
    from careerpilot.cv.reviewed import render_reviewed
    jid = _job(facts)
    bullets = [{"text": f"VHDL UART core detail {i}", "sources": ["j1"]} for i in range(5)]
    out = render_reviewed(facts, jid, _spec(tmp_path, bullets), CFG, tmp_path)
    assert out["cv"].is_file() and out["letter"].is_file() and out["pages"] == 1
    ev = json.loads((out["cv"].parent / "evidence_reviewed.json").read_text(encoding="utf-8"))
    assert sum("VHDL UART core detail" in k for k in ev["printed_lines_to_sources"]) == 5
    app = facts.execute("SELECT status, approved_by_user FROM applications").fetchone()
    assert tuple(app) == ("draft", 0)          # no 3-step review -> not ready for approval
    assert not out["review_passed"] and "3-step" in out["review_error"]


def test_private_fact_only_with_per_document_approval(facts, tmp_path):
    from careerpilot.cv.reviewed import ReviewError, render_reviewed
    jid = _job(facts)
    bullets = [{"text": "VHDL UART core", "sources": ["j1"]}]
    with pytest.raises(ReviewError, match="Private fact"):
        render_reviewed(facts, jid, _spec(tmp_path, bullets, ("v1",)), CFG, tmp_path)
    path = _spec(tmp_path, bullets, ("v1",))
    spec = json.loads(path.read_text(encoding="utf-8"))
    spec["user_approved_private_facts"] = {"cover_letter": {"v1": "approved for this letter"}}
    path.write_text(json.dumps(spec), encoding="utf-8")
    assert render_reviewed(facts, jid, path, CFG, tmp_path)["letter"].is_file()
    # approval for the letter never lets a private fact into the CV
    spec["cv"]["projects"][0]["bullets"] = [{"text": "Visa holder", "sources": ["v1"]}]
    path.write_text(json.dumps(spec), encoding="utf-8")
    with pytest.raises(ReviewError, match="Private fact"):
        render_reviewed(facts, jid, path, CFG, tmp_path)


def test_cv_additional_line_needs_cv_specific_approval(facts, tmp_path):
    from careerpilot.cv.reviewed import ReviewError, render_reviewed
    jid = _job(facts)
    path = _spec(tmp_path, [{"text": "VHDL UART core", "sources": ["j1"]}])
    spec = json.loads(path.read_text(encoding="utf-8"))
    spec["cv"]["additional"] = [{"label": "Availability", "text": "From April",
                                 "sources": ["v1"]}]
    spec["user_approved_private_facts"] = {"cover_letter": {"v1": "letter only"}}
    path.write_text(json.dumps(spec), encoding="utf-8")
    with pytest.raises(ReviewError, match="Private fact"):     # letter approval is not enough
        render_reviewed(facts, jid, path, CFG, tmp_path)
    spec["user_approved_private_facts"]["cv"] = {"v1": "approved for this CV"}
    path.write_text(json.dumps(spec), encoding="utf-8")
    out = render_reviewed(facts, jid, path, CFG, tmp_path)
    ev = json.loads((out["cv"].parent / "evidence_reviewed.json").read_text(encoding="utf-8"))
    assert ev["printed_lines_to_sources"]["From April"] == "v1"


def test_approve_records_approval_without_submitting(facts, tmp_path, settings, capsys):
    from careerpilot.cli import main
    jid = _job(facts)
    prepare_application(facts, jid, CFG, settings.generated_dir)
    assert main(["approve", str(jid)], settings=settings) == 1      # 3-step review missing
    assert "3-step" in capsys.readouterr().out
    from tests.test_three_step_review import reviewed_spec
    from careerpilot.cv.reviewed import render_reviewed
    out = render_reviewed(facts, jid, reviewed_spec(settings.generated_dir / "app"), CFG,
                          settings.generated_dir)
    assert out["review_passed"], out["review_error"]
    assert main(["approve", str(jid)], settings=settings) == 0
    app = facts.execute("SELECT status, approved_by_user, submitted_at FROM applications"
                        ).fetchone()
    assert tuple(app) == ("approved", 1, None)
    assert "Nothing was submitted" in capsys.readouterr().out
    assert main(["approve", str(jid)], settings=settings) == 1      # not twice


def test_skills_are_filtered_to_the_job():
    from careerpilot.cv.content import select_skills
    facts = [("s1", "Programming: Python, C, VHDL, C++ (basic)"),
             ("s2", "Protocols (good knowledge): CAN, LIN, FlexRay"),
             ("s3", "Tools: JIRA, Confluence, Notepad++"),
             ("s4", "FPGA/SoC: Vivado, Zynq-7000 (ZedBoard, Arty Z7)")]
    job = {"title": "Praktikum Regelungstechnik", "description":
           "Python oder MATLAB/Simulink. Anzeige von Pathlines und Splines."}
    lines = [s.text for s in select_skills(facts, job, {"python", "matlab"})]
    assert lines[0].startswith("Programming: Python")
    assert not any("LIN" in t for t in lines)                 # 'Pathlines' is not LIN
    assert not any("Notepad" in t or "Vivado" in t for t in lines)
    assert all(len(t.split(",")) <= 6 for t in lines) and len(lines) <= 4
    assert "Protocols:" not in " ".join(lines) and "(good knowledge)" not in " ".join(lines)


def test_motivation_sentences_are_listed_not_treated_as_facts(facts, tmp_path):
    from careerpilot.cv.reviewed import ReviewError, render_reviewed
    jid = _job(facts)
    path = _spec(tmp_path, [{"text": "VHDL UART core", "sources": ["j1"]}])
    spec = json.loads(path.read_text(encoding="utf-8"))
    spec["cover_letter"]["paragraphs"].append({"text": "Renewables motivate me.",
                                                "sources": ["MOTIVATION"]})
    path.write_text(json.dumps(spec), encoding="utf-8")
    out = render_reviewed(facts, jid, path, CFG, tmp_path)
    assert out["motivation"] == ["Renewables motivate me."]
    spec["cover_letter"]["paragraphs"].append({"text": "I used SECRETTOOL daily.",
                                                "sources": ["MOTIVATION"]})
    path.write_text(json.dumps(spec), encoding="utf-8")
    with pytest.raises(ReviewError, match="Excluded term"):
        render_reviewed(facts, jid, path, CFG, tmp_path)
