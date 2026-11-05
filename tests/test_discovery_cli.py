"""End-to-end discovery tests with sample listings and a fake network."""

import pytest

from careerpilot.cli import main
from careerpilot.database import connect
from careerpilot.jobs.discovery import run_discovery
from careerpilot.profile.facts import import_facts
from tests.fakes import FakeHttp
from tests.test_matching import SAMPLE_FACTS

GH_URL = "https://boards-api.greenhouse.io/v1/boards/exampleco/jobs"
GH_JOBS = {"jobs": [
    {"id": 1, "title": "FPGA Working Student (f/m/x)", "location": {"name": "Munich, Germany"},
     "absolute_url": "https://gh/1", "content": "VHDL, Zynq, AXI, Python. 20 hours per week."},
    {"id": 2, "title": "Office Manager", "location": {"name": "Munich"},
     "absolute_url": "https://gh/2", "content": "Organise the office."},
    {"id": 3, "title": "Embedded Intern", "location": {"name": "San Francisco, CA, USA"},
     "absolute_url": "https://gh/3", "content": "C and VHDL"},
    {"id": 4, "title": "Senior Embedded Engineer", "location": {"name": "Berlin"},
     "absolute_url": "https://gh/4", "content": "C++, Yocto, 8+ years of experience"},
]}
MANUAL = ("Title: FPGA Working Student (m/w/d)\nCompany: ExampleCo GmbH\nLocation: Munich\n"
          "Source: linkedin\n\nVHDL, Zynq, AXI, Python.")
CONFIG = {"sources": {
    "manual": {"enabled": True, "inbox": "private/job_inbox"},
    "greenhouse": {"enabled": True, "boards": [{"token": "exampleco", "company": "ExampleCo"}]},
    "bundesagentur": {"enabled": False, "queries": ["x"]},
}}


@pytest.fixture
def env(settings, conn):
    import_facts(conn, [dict(f, source="user_confirmed") for f in SAMPLE_FACTS])
    inbox = settings.project_root / "private" / "job_inbox"
    inbox.mkdir(parents=True)
    (inbox / "linkedin_fpga.txt").write_text(MANUAL, encoding="utf-8")
    return settings, conn


def test_discovery_filters_dedups_and_scores(env):
    settings, conn = env
    http = FakeHttp({GH_URL: GH_JOBS})
    reports, _ = run_discovery(conn, CONFIG, http, settings.project_root)
    by = {r.source: r for r in reports}
    assert (by["manual"].new, by["manual"].error) == (1, None)
    gh = by["greenhouse"]
    assert (gh.fetched, gh.relevant, gh.outside_europe, gh.new, gh.duplicates) == (4, 2, 1, 1, 1)

    assert conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0] == 2  # FPGA job stored once
    sources = {r[0] for r in conn.execute(
        "SELECT s.source FROM job_sightings s JOIN jobs j ON j.id = s.job_id "
        "WHERE j.title LIKE 'FPGA%'")}
    assert sources == {"manual:linkedin", "greenhouse"}
    scores = dict(conn.execute("SELECT j.title, m.score FROM jobs j JOIN job_matches m "
                               "ON m.job_id = j.id").fetchall())
    assert scores["FPGA Working Student (m/w/d)"] > scores["Senior Embedded Engineer"]


def test_disabled_source_is_never_contacted(env):
    settings, conn = env
    http = FakeHttp({})
    reports, _ = run_discovery(conn, CONFIG, http, settings.project_root, only=["bundesagentur"])
    assert "disabled" in reports[0].error and http.calls == []


def test_failing_source_does_not_stop_others(env):
    settings, conn = env
    reports, _ = run_discovery(conn, CONFIG, FakeHttp({}), settings.project_root)
    by = {r.source: r for r in reports}
    assert by["greenhouse"].error and by["manual"].new == 1


def test_rerun_creates_no_duplicates(env):
    settings, conn = env
    http = FakeHttp({GH_URL: GH_JOBS})
    run_discovery(conn, CONFIG, http, settings.project_root)
    reports, _ = run_discovery(conn, CONFIG, http, settings.project_root)
    assert sum(r.new for r in reports) == 0
    assert conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0] == 2


def test_cli_search_shortlist_job_rescore(env, capsys):
    settings, _ = env
    cfg = settings.project_root / "config"
    cfg.mkdir()
    (cfg / "search.toml").write_text(
        '[sources.manual]\nenabled = true\ninbox = "private/job_inbox"\n'
        '[sources.bundesagentur]\nenabled = false\nqueries = ["x"]\n', encoding="utf-8")

    assert main(["search"], settings=settings, http=FakeHttp({})) == 0
    assert "manual" in capsys.readouterr().out

    assert main(["shortlist"], settings=settings) == 0
    out = capsys.readouterr().out
    assert "FPGA Working Student" in out

    c = connect(settings.db_path)
    job_id = c.execute("SELECT id FROM jobs").fetchone()[0]
    c.close()
    assert main(["job", str(job_id)], settings=settings) == 0
    out = capsys.readouterr().out
    assert "CATEGORY" in out and "not in your verified facts" in out and "facts: s0" in out

    assert main(["rescore"], settings=settings) == 0
    assert "Re-scored 1" in capsys.readouterr().out


def test_shortlist_hides_mandatory_german_jobs(env, capsys):
    settings, _ = env
    inbox = settings.project_root / "private" / "job_inbox"
    (inbox / "de.txt").write_text(
        "Title: Praktikum FPGA\nCompany: DE GmbH\nLocation: Ulm\n\n"
        "VHDL.\nFließende Deutschkenntnisse sind zwingend erforderlich.", encoding="utf-8")
    cfg = settings.project_root / "config"
    cfg.mkdir()
    (cfg / "search.toml").write_text('[sources.manual]\nenabled = true\n', encoding="utf-8")
    main(["search"], settings=settings, http=FakeHttp({}))
    capsys.readouterr()

    main(["shortlist"], settings=settings)
    out = capsys.readouterr().out
    assert "FPGA Working Student" in out and "Praktikum FPGA" not in out
    assert "1 job(s) in category D (unsuitable) are hidden" in out

    main(["shortlist", "--show-language-mismatch"], settings=settings)
    out = capsys.readouterr().out
    assert "LANGUAGE MISMATCH" in out and "Praktikum FPGA" in out and "C1+MUST" in out


def test_cli_search_disabled_source_reports_error(env, capsys):
    settings, _ = env
    cfg = settings.project_root / "config"
    cfg.mkdir()
    (cfg / "search.toml").write_text('[sources.manual]\nenabled = false\n', encoding="utf-8")
    assert main(["search", "--source", "manual"], settings=settings, http=FakeHttp({})) == 1
    assert "disabled" in capsys.readouterr().out


def test_shortlist_separates_priority_and_future(env, capsys):
    settings, _ = env
    inbox = settings.project_root / "private" / "job_inbox"
    (inbox / "ft.txt").write_text("Title: Junior Embedded Software Engineer\nCompany: FT GmbH\n"
                                  "Location: Berlin\n\nVHDL, C, Python.", encoding="utf-8")
    cfg = settings.project_root / "config"
    cfg.mkdir()
    (cfg / "search.toml").write_text('[sources.manual]\nenabled = true\n', encoding="utf-8")
    main(["search"], settings=settings, http=FakeHttp({}))
    capsys.readouterr()
    main(["shortlist"], settings=settings)
    out = capsys.readouterr().out
    assert "CATEGORY" in out
    assert out.index("FPGA Working Student") < out.index("Junior Embedded")  # priority type first
    assert "incomplete" in out          # manual files without URL are not 'verified'
