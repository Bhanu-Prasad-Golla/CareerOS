"""Mandatory 3-step recruiter review: enforced before an application can be approved."""

import copy
import json

import pytest

from careerpilot.cv import recruiter_review as rr
from careerpilot.cv.reviewed import render_reviewed
from tests.test_cv import CFG, _job, facts  # noqa: F401  (fixture re-use)

TITLE = "Werkstudent Test FPGA"
FINAL_BULLET = ("Verified ECU features on HIL rigs by writing Python test scripts and "
                "reviewing VHDL test benches")


def _base_spec():
    return {"cv": {"role": f"{TITLE} - Embedded Test",
                   "profile": [{"text": "Embedded tester with HIL and FPGA practice",
                                "sources": ["p1", "j1"]}],
                   "experience": [{"title": "Test Engineer", "meta": "Example Corp",
                                   "sources": ["x1"], "bullets": [
                                       {"text": FINAL_BULLET, "sources": ["x1"]}]}]},
            "cover_letter": {"subject": "Application", "paragraphs": [
                {"text": "I study embedded systems.", "sources": ["e1"]}]}}


def _review():
    return {"initial_spec": "review_spec_initial.json",
            "step1": {"completed_at": "2026-11-10T10:00:00", "score": 72,
                      "score_rationale": ["Python/VHDL match", "no CAN tooling named"],
                      "missing_keywords": [
                          {"keyword": "HIL", "status": "wording_only", "sources": ["x1"]},
                          {"keyword": "VHDL", "status": "wording_only", "sources": ["x1"]},
                          {"keyword": "AUTOSAR", "status": "not_possessed"},
                          {"keyword": "LabVIEW", "status": "not_possessed"},
                          {"keyword": "Python", "status": "wording_only", "sources": ["s1"]}],
                      "red_flags": [{"flag": "Role title missing", "fix": "header role"},
                                    {"flag": "Vague bullets", "fix": "XYZ"},
                                    {"flag": "Skills not job-specific", "fix": "trim"}]},
            "step2": {"completed_at": "2026-11-10T10:05:00", "rewrites": [
                {"before": "Wrote Python test scripts", "after": FINAL_BULLET,
                 "x": "Verified ECU features", "y": None, "z": "Python scripts, VHDL review"}]},
            "step3": {"completed_at": "2026-11-10T10:10:00", "skipped_sections": [
                {"section": "Summary", "reason": "generic", "rewrite": "Embedded tester ..."}]}}


def reviewed_spec(folder, spec=None, review=None):
    folder.mkdir(parents=True, exist_ok=True)
    initial = _base_spec()
    initial["cv"]["experience"][0]["bullets"][0]["text"] = "Wrote Python test scripts"
    (folder / "review_spec_initial.json").write_text(json.dumps(initial), encoding="utf-8")
    spec = spec or _base_spec()
    spec["three_step_review"] = review or _review()
    path = folder / "review_spec.json"
    path.write_text(json.dumps(spec), encoding="utf-8")
    return path


def _status(conn):
    return conn.execute("SELECT status FROM applications ORDER BY id DESC").fetchone()[0]


def test_complete_review_makes_application_ready_and_saves_evidence(facts, tmp_path):
    jid = _job(facts, title=TITLE)
    out = render_reviewed(facts, jid, reviewed_spec(tmp_path / "a"), CFG, tmp_path)
    assert out["review_passed"], out["review_error"]
    assert _status(facts) == "awaiting_approval"
    folder = out["cv"].parent
    report = (folder / rr.REPORT_FILE).read_text(encoding="utf-8")
    for step in ("Step1_Senior_Recruiter_Review", "Step2_XYZ_Rewrite",
                 "Step3_ATS_Hiring_Manager_Review"):
        assert step in report
    assert report.index("Step1_") < report.index("Step2_") < report.index("Step3_")
    assert "NOT an employer ATS score" in report
    assert (folder / "review_spec_initial.json").is_file()        # initial draft kept
    assert rr.review_passed(out["cv"])


@pytest.mark.parametrize("mutate, msg", [
    (lambda r: r.pop("step2"), "Step 2 missing"),
    (lambda r: r["step3"].update(completed_at="2026-11-10T09:00:00"), "in order"),
    (lambda r: r["step1"]["missing_keywords"].pop(), "exactly 5"),
    (lambda r: r["step1"]["red_flags"].pop(), "exactly 3"),
    (lambda r: r["step1"].update(score=140), "score"),
    (lambda r: r["step1"]["missing_keywords"][0].update(sources=["zz9"]), "no verified fact"),
    (lambda r: r["step2"]["rewrites"][0].update(y="cut test time by 40%"), "without verified"),
    (lambda r: r.update(initial_spec="missing.json"), "Initial draft"),
])
def test_incomplete_review_keeps_draft(facts, tmp_path, mutate, msg):
    jid = _job(facts, title=TITLE)
    review = _review()
    mutate(review)
    out = render_reviewed(facts, jid, reviewed_spec(tmp_path / "b", review=review), CFG,
                          tmp_path)
    assert not out["review_passed"] and msg in out["review_error"]
    assert _status(facts) == "draft"
    assert not rr.review_passed(out["cv"])


def test_not_possessed_keyword_may_not_be_claimed(facts, tmp_path):
    jid = _job(facts, title=TITLE)
    spec = _base_spec()
    spec["cv"]["profile"][0]["text"] += " and AUTOSAR"
    out = render_reviewed(facts, jid, reviewed_spec(tmp_path / "c", spec=spec), CFG, tmp_path)
    assert "AUTOSAR" in out["review_error"] and "NOT possessed" in out["review_error"]


def test_invented_metric_is_rejected(facts, tmp_path):
    jid = _job(facts, title=TITLE)
    spec = _base_spec()
    spec["cv"]["experience"][0]["bullets"].append(
        {"text": "Reduced regression time by 35% with Python automation", "sources": ["x1"]})
    out = render_reviewed(facts, jid, reviewed_spec(tmp_path / "d", spec=spec), CFG, tmp_path)
    assert "Unverified metric" in out["review_error"]


def test_metric_present_in_cited_fact_is_allowed(facts):
    # e2 contains "85%" -> quoting it is supported, a different number is not
    assert rr.unsupported_metrics(facts, "Bachelor's grade 85%", ["e2"]) == []
    assert rr.unsupported_metrics(facts, "Bachelor's grade 95%", ["e2"]) == ["95%"]


def test_header_must_carry_exact_vacancy_title(facts, tmp_path):
    jid = _job(facts, title=TITLE)
    spec = _base_spec()
    spec["cv"]["role"] = "Embedded Test Engineer"
    out = render_reviewed(facts, jid, reviewed_spec(tmp_path / "e", spec=spec), CFG, tmp_path)
    assert "exact vacancy title" in out["review_error"]


def test_final_identical_to_initial_is_rejected(facts, tmp_path):
    jid = _job(facts, title=TITLE)
    path = reviewed_spec(tmp_path / "f")
    final = json.loads(path.read_text(encoding="utf-8"))
    (path.parent / "review_spec_initial.json").write_text(
        json.dumps({"cv": copy.deepcopy(final["cv"])}), encoding="utf-8")
    out = render_reviewed(facts, jid, path, CFG, tmp_path)
    assert "identical" in out["review_error"]


def test_section_order_and_role_line_in_rendered_cv(facts):
    from careerpilot.cv.content import CVContent, Entry, Line
    from careerpilot.cv.pdf import _cv_story
    c = CVContent(name="A B", contact=["Bremen"], profile=[Line("p", "p1")],
                  education=[Entry("M.Sc.", "x", [], fact="e1")],
                  experience=[Entry("Job", "x", [Line("b", "x1")], fact="x1")],
                  projects=[Entry("Proj", "x", [Line("b", "j1")], fact="j1")],
                  skills=[Line("Programming: C", "s1")], certifications=[],
                  languages=[Line("English C1", "l1")], awards=[], role=f"{TITLE}")
    texts = []
    for flow in _cv_story(c):
        for f in getattr(flow, "_content", [flow]):
            if hasattr(f, "getPlainText"):
                texts.append(f.getPlainText())
    order = [TITLE, "Professional Summary", "Technical Skills", "Professional Experience",
             "Projects", "Education", "Additional Information"]
    idx = [next(i for i, t in enumerate(texts) if t.strip().upper() == o.upper()
                or t.strip() == o) for o in order]
    assert texts[0] == "A B" and idx == sorted(idx)
