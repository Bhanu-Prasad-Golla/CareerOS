"""Skill-based search planning and controlled expansion (generic sample facts)."""

import json

import pytest

from careerpilot.cli import _top_jobs
from careerpilot.jobs.connectors.bundesagentur import BundesagenturConnector
from careerpilot.jobs.models import RawJob
from careerpilot.jobs.planner import expand, plan_queries, sync_terms, watched_employers
from careerpilot.jobs.store import save_job
from careerpilot.matching.profile import build_profile
from careerpilot.profile.facts import import_facts
from tests.fakes import FakeHttp
from tests.test_matching import SAMPLE_FACTS


@pytest.fixture
def profile(conn):
    import_facts(conn, [dict(f, source="user_confirmed") for f in SAMPLE_FACTS])
    return build_profile(conn)


def test_terms_generated_from_facts_in_german_and_english(conn, profile):
    sync_terms(conn, profile)
    terms = {r["term"]: r for r in conn.execute("SELECT * FROM search_terms")}
    assert "Praktikum FPGA" in terms and "Internship FPGA" in terms       # core, both languages
    assert "Werkstudent Hardwareentwicklung" in terms                    # core electronics
    assert "Praktikum Energietechnik" in terms                           # adjacent via degree
    assert "Werkstudent Energietechnik" not in terms                     # adjacent: fewer types
    assert "Internship Embedded AI" in terms and "Working Student Embedded AI" not in terms
    assert {r["lang"] for r in terms.values()} == {"de", "en"}
    assert all(r["origin"] == "profile" for r in terms.values())


def test_budget_and_rotation(conn, profile):
    first = plan_queries(conn, profile, 10)
    second = plan_queries(conn, profile, 10)
    assert len(first) == len(second) == 10 and not set(first) & set(second)
    total = conn.execute("SELECT COUNT(*) FROM search_terms").fetchone()[0]
    seen = set(first) | set(second)
    while len(seen) < total:
        seen |= set(plan_queries(conn, profile, 10))
    again = plan_queries(conn, profile, 10)          # all used once => oldest first again
    assert set(again) <= set(first) | set(second)


def _good_job(conn, title, company, source="bundesagentur", category="A", query=None):
    jid, _ = save_job(conn, RawJob(source=source, title=title, company=company,
                                   location="Bremen", url=f"https://x/{title}/{company}",
                                   query=query), [])
    conn.execute("INSERT INTO job_matches (job_id, score, details, facts_hash, category) "
                 "VALUES (?, 80, '{}', 'h', ?)", (jid, category))
    return jid


def test_expansion_learns_terms_and_employers_from_real_results(conn, profile):
    _good_job(conn, "Werkstudent Leiterplattendesign (m/w/d)", "Alpha GmbH")
    _good_job(conn, "Praktikum Leiterplattendesign", "Alpha GmbH")
    _good_job(conn, "Masterarbeit Leiterplattendesign", "Beta AG", category="B")
    _good_job(conn, "Werkstudent Marketing", "Gamma GmbH", category="D")
    _good_job(conn, "Praktikum X", "Bosch Group", source="smartrecruiters")
    _good_job(conn, "Praktikum Y", "Bosch Group", source="smartrecruiters")
    report = expand(conn)
    assert "Praktikum leiterplattendesign" in report["new_terms"]
    assert report["new_employers"] == ["Alpha GmbH"]          # SmartRecruiters names excluded
    assert watched_employers(conn) == ["Alpha GmbH"]
    assert "Gamma" not in " ".join(report["new_terms"])        # category D never expands


def test_expansion_is_capped_and_records_yield(conn, profile):
    sync_terms(conn, profile)
    _good_job(conn, "FPGA Intern A", "Alpha", query="Praktikum FPGA")
    _good_job(conn, "FPGA Intern B", "Beta", query="Praktikum FPGA", category="C")
    expand(conn)
    row = conn.execute("SELECT results, hits FROM search_terms WHERE term = 'Praktikum FPGA'"
                       ).fetchone()
    assert tuple(row) == (2, 1)


def test_dead_terms_are_paused(conn, profile):
    sync_terms(conn, profile)
    conn.execute("UPDATE search_terms SET runs = 3 WHERE term = 'Praktikum Energietechnik'")
    report = expand(conn)
    assert "Praktikum Energietechnik" in report["paused"]
    assert "Praktikum Energietechnik" not in plan_queries(conn, profile, 1000)


def test_bundesagentur_uses_generated_queries_and_labels_jobs():
    sample = {"ergebnisliste": [{"stellenangebotsTitel": "Praktikum Leistungselektronik",
                                 "firma": "Ex GmbH", "referenznummer": "1"}]}
    http = FakeHttp({"https://rest.arbeitsagentur.de/jobboerse/jobsuche-service/pc/v6/jobs":
                     sample, "https://rest.arbeitsagentur.de/jobboerse/jobsuche-service/pc/v4/"
                     "jobdetails/": {"stellenangebotsBeschreibung": "text"}})
    conn = BundesagenturConnector(http, {"generated_queries": ["Praktikum Leistungselektronik"],
                                         "watch_employers": ["Ex GmbH"],
                                         "employer_queries": ["Praktikum"]})
    searches = conn.searches()
    assert searches[0]["was"] == "Praktikum Leistungselektronik" and "angebotsart" not in searches[0]
    assert searches[1]["arbeitgeber"] == "Ex GmbH"
    jobs = conn.fetch()
    assert jobs[0].query == "Praktikum Leistungselektronik"


def test_top_list_spreads_across_disciplines(conn):
    for i, disc in enumerate(["FPGA"] * 5 + ["Control"] * 2 + ["Power"]):
        jid, _ = save_job(conn, RawJob(source="x", title=f"Praktikum {disc} {i}", company="C",
                                       location="Ulm", url=f"https://x/{i}"), [])
        conn.execute("INSERT INTO job_matches (job_id, score, details, facts_hash, category) "
                     "VALUES (?, ?, ?, 'h', 'A')",
                     (jid, 90 - i, json.dumps({"disciplines": [disc]})))
    top = _top_jobs(conn, 4, diverse=True)
    discs = [json.loads(r["details"])["disciplines"][0] for r in top]
    assert set(discs) == {"FPGA", "Control", "Power"}
    plain = _top_jobs(conn, 4)
    assert [json.loads(r["details"])["disciplines"][0] for r in plain] == ["FPGA"] * 4


def test_expansion_ignores_vocational_titles(conn, profile):
    _good_job(conn, "Ausbildung Elektroniker Energie (m/w/d)", "Alpha GmbH")
    _good_job(conn, "Ausbildung Elektroniker Energie", "Beta GmbH")
    report = expand(conn)
    assert not any("ausbildung" in t.lower() for t in report["new_terms"])


def test_top_list_keeps_priority_types_before_full_time(conn):
    specs = [("FPGA", "full_time", 99), ("Control", "full_time", 98),
             ("FPGA", "master_thesis", 70), ("Power", "internship", 60)]
    for i, (disc, jt, score) in enumerate(specs):
        jid, _ = save_job(conn, RawJob(source="x", title=f"Job {i}", company="C", location="Ulm",
                                       url=f"https://y/{i}", job_type=jt), [])
        conn.execute("INSERT INTO job_matches (job_id, score, details, facts_hash, category) "
                     "VALUES (?, ?, ?, 'h', 'A')", (jid, score, json.dumps({"disciplines": [disc]})))
    types = [r["job_type"] for r in _top_jobs(conn, 4, diverse=True)]
    assert types == ["master_thesis", "internship", "full_time", "full_time"]
