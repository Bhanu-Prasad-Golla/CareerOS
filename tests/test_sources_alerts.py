"""Alert-email / link import, source registry, sync log, cache, coverage + daily commands."""

import io
import urllib.request
from email.message import EmailMessage

import pytest

from careerpilot.cli import main
from careerpilot.database import connect
from careerpilot.jobs.connectors.alerts import (
    identify,
    parse_alert_file,
    parse_alert_html,
    parse_alert_text,
    parse_links,
)
from careerpilot.jobs.connectors.http import HttpClient
from careerpilot.jobs.discovery import run_discovery
from careerpilot.jobs.sources import SOURCES, classify, last_runs
from careerpilot.profile.facts import import_facts
from tests.fakes import FakeHttp
from tests.test_matching import SAMPLE_FACTS

LINKEDIN_HTML = """<html><head><style>.x{color:red}</style></head><body>
<a href="https://www.linkedin.com/comm/jobs/view/4012345678/?trackingId=abc&refId=xyz">
  <img src="logo.png"></a>
<a href="https://www.linkedin.com/comm/jobs/view/4012345678/?trackingId=abc">
  Werkstudent FPGA Entwicklung (m/w/d)</a>
<p>Example Semiconductors GmbH · Dresden, Saxony, Germany</p>
<a href="https://www.linkedin.com/comm/jobs/view/4012345678/">View job</a>
<a href="https://www.linkedin.com/comm/jobs/view/4099999999/?trk=x">Master Thesis HIL Testing</a>
<p>Example Automotive AG</p><p>Munich, Bavaria</p>
<a href="https://www.linkedin.com/comm/jobs/search/?keywords=fpga">See all jobs</a>
</body></html>"""


def test_identify_platform_links_and_tracking_redirects():
    assert identify("https://www.linkedin.com/comm/jobs/view/4012345678/?trackingId=1") == \
        ("linkedin", "https://www.linkedin.com/jobs/view/4012345678/")
    wrapped = ("https://click.example-mail.com/r?u=https%3A%2F%2Fde.indeed.com%2Frc%2Fclk"
               "%3Fjk%3Dabcdef1234567890%26from%3Dja")
    assert identify(wrapped) == ("indeed", "https://de.indeed.com/viewjob?jk=abcdef1234567890")
    assert identify("https://www.stepstone.de/stellenangebote--FPGA-Entwickler-Ulm-Ex-GmbH"
                    "--12345678-inline.html?rltr=1")[1].endswith("--12345678-inline.html")
    assert identify("https://www.xing.com/jobs/muenchen-embedded-engineer-123456789")[0] == "xing"
    assert identify("https://europa.eu/eures/portal/jv-se/jv-details/MTIzNDU2?lang=de")[0] == \
        "eures"
    assert identify("https://www.linkedin.com/jobs/search/?keywords=x") is None


def test_linkedin_html_alert():
    jobs = parse_alert_html(LINKEDIN_HTML)
    assert [(j.title, j.company, j.location, j.url) for j in jobs] == [
        ("Werkstudent FPGA Entwicklung (m/w/d)", "Example Semiconductors GmbH",
         "Dresden, Saxony, Germany", "https://www.linkedin.com/jobs/view/4012345678/"),
        ("Master Thesis HIL Testing", "Example Automotive AG", "Munich, Bavaria",
         "https://www.linkedin.com/jobs/view/4099999999/"),
    ]
    assert all(j.source == "alert:linkedin" and j.apply_url == j.url for j in jobs)


def test_eml_file_with_html_part(tmp_path):
    msg = EmailMessage()
    msg["Subject"] = "Neue Jobs für FPGA"
    msg["Date"] = "Mon, 02 Nov 2026 07:00:00 +0100"
    msg.set_content("plain fallback")
    msg.add_alternative(LINKEDIN_HTML, subtype="html")
    path = tmp_path / "alert.eml"
    path.write_bytes(bytes(msg))
    assert len(parse_alert_file(path)) == 2


def test_text_alert_stepstone():
    text = """Neue Stellen für "Embedded":

Praktikum Embedded Software (m/w/d)
Example Elektronik GmbH
Stuttgart
https://www.stepstone.de/stellenangebote--Praktikum-Embedded-Stuttgart--11112222-inline.html?suid=1

Werkstudent Testautomatisierung
Example Test GmbH - Berlin
Zum Job: https://www.stepstone.de/stellenangebote--Werkstudent-Test-Berlin--33334444-inline.html
"""
    jobs = parse_alert_text(text)
    assert [(j.title, j.company, j.location) for j in jobs] == [
        ("Praktikum Embedded Software (m/w/d)", "Example Elektronik GmbH", "Stuttgart"),
        ("Werkstudent Testautomatisierung", "Example Test GmbH", "Berlin"),
    ]


def test_links_file():
    text = """# my links
https://www.linkedin.com/jobs/view/4012345678/?trk=share | FPGA Intern | Example GmbH | Ulm
https://careers.example-company.de/job/123
https://www.linkedin.com/jobs/view/4012345678/
not a link
"""
    jobs = parse_links(text)
    assert len(jobs) == 2
    assert (jobs[0].source, jobs[0].title, jobs[0].company, jobs[0].location) == (
        "link:linkedin", "FPGA Intern", "Example GmbH", "Ulm")
    assert jobs[1].source == "link:company" and "title not in link" in jobs[1].title


# ---------------------------------------------------------------- discovery integration
@pytest.fixture
def env(settings, conn):
    import_facts(conn, [dict(f, source="user_confirmed") for f in SAMPLE_FACTS])
    alerts = settings.project_root / "private" / "job_inbox" / "alerts"
    alerts.mkdir(parents=True)
    (alerts / "linkedin.html").write_text(LINKEDIN_HTML, encoding="utf-8")
    (settings.project_root / "private" / "job_inbox" / "links.txt").write_text(
        "https://www.linkedin.com/jobs/view/4012345678/ | Werkstudent FPGA Entwicklung (m/w/d)\n"
        "https://careers.unrelated.example/job/9 | Office Manager | Unrelated GmbH\n",
        encoding="utf-8")
    return settings, conn


CFG = {"sources": {"alerts": {"enabled": True}, "links": {"enabled": True},
                   "manual": {"enabled": True},
                   "greenhouse": {"enabled": True, "boards": [{"token": "x", "company": "X"}]},
                   "adzuna": {"enabled": False}}}


def test_alerts_and_links_dedup_and_are_never_filtered(env):
    settings, conn = env
    reports, _ = run_discovery(conn, CFG, FakeHttp({}), settings.project_root,
                               only=["alerts", "links"])
    by = {r.source: r for r in reports}
    assert (by["alerts"].new, by["links"].new, by["links"].duplicates) == (2, 1, 1)
    # user-provided "Office Manager" is kept (not dropped by the relevance filter)
    assert conn.execute("SELECT COUNT(*) FROM jobs WHERE title='Office Manager'").fetchone()[0]
    status = conn.execute("SELECT record_status, record_note FROM jobs WHERE url LIKE "
                          "'%4012345678%'").fetchone()
    assert status[0] == "incomplete" and "no description" in status[1]


def test_source_runs_record_success_and_failure(env):
    settings, conn = env
    run_discovery(conn, CFG, FakeHttp({}), settings.project_root, only=["alerts", "greenhouse"])
    ok, last = last_runs(conn)
    assert ok["alerts"]["fetched"] == 2 and "greenhouse" not in ok
    assert last["greenhouse"]["ok"] == 0 and last["greenhouse"]["error"]


def test_live_status_only_after_successful_run_with_results(env):
    settings, conn = env
    info = next(s for s in SOURCES if s.key == "smartrecruiters")
    assert classify(info, {"smartrecruiters"}, {}) == "connector built, not yet verified"
    assert classify(info, set(), {}) == "connector built, disabled"
    assert classify(info, {"smartrecruiters"}, {"smartrecruiters": {"fetched": 0}}) == \
        "connector built, not yet verified"
    assert classify(info, {"smartrecruiters"}, {"smartrecruiters": {"fetched": 5}}) == \
        "live (verified)"
    linkedin = next(s for s in SOURCES if s.key == "linkedin")
    assert classify(linkedin, set(), {}) == "alerts / manual import"
    adzuna = next(s for s in SOURCES if s.key == "adzuna")
    assert classify(adzuna, {"adzuna"}, {"adzuna": {"fetched": 9}}) == "requires authorization"


def test_registry_covers_all_requested_platforms():
    keys = {s.key for s in SOURCES}
    assert {"linkedin", "indeed", "stepstone", "xing", "glassdoor", "bundesagentur", "adzuna",
            "eures", "company_sites", "research_universities", "euraxess", "academics"} <= keys
    for s in SOURCES:
        assert s.automated in ("connector", "requires_authorization", "none") and s.access


def test_http_cache_avoids_repeat_requests(tmp_path, monkeypatch):
    calls = []

    class Resp(io.BytesIO):
        headers = type("H", (), {"get_content_charset": lambda self: "utf-8"})()
        def __enter__(self): return self
        def __exit__(self, *a): pass

    def fake_urlopen(req, timeout):
        calls.append(req.full_url)
        return Resp(b'{"ok": 1}')

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    h = HttpClient(min_interval=0, cache_dir=tmp_path / "cache", cache_ttl=3600)
    assert h.get_json("https://api.example/x", {"key": "SECRET"}) == {"ok": 1}
    assert h.get_json("https://api.example/x", {"key": "SECRET"}) == {"ok": 1}
    assert len(calls) == 1 and h.cache_hits == 1
    files = list((tmp_path / "cache").iterdir())
    assert len(files) == 1 and "SECRET" not in files[0].name
    expired = HttpClient(min_interval=0, cache_dir=tmp_path / "cache", cache_ttl=0)
    expired.get_json("https://api.example/x", {"key": "SECRET"})
    assert len(calls) == 2


def _write_config(settings):
    cfg = settings.project_root / "config"
    cfg.mkdir(exist_ok=True)
    (cfg / "search.toml").write_text(
        "[sources.alerts]\nenabled = true\n[sources.links]\nenabled = true\n"
        "[sources.bundesagentur]\nenabled = false\nqueries = ['x']\n", encoding="utf-8")


def test_cli_sources_report(env, capsys):
    settings, _ = env
    _write_config(settings)
    main(["search"], settings=settings, http=FakeHttp({}))
    capsys.readouterr()
    assert main(["sources"], settings=settings) == 0
    out = capsys.readouterr().out
    assert "Total configured sources" in out and "LinkedIn Jobs" in out
    assert "alerts / manual import" in out and "requires authorization" in out
    assert "TOP" in out and "Werkstudent FPGA" in out
    assert "live (verified)" in out   # header row of counts


def test_cli_daily_writes_log_and_never_touches_applications(env, capsys):
    settings, conn = env
    _write_config(settings)
    assert main(["daily"], settings=settings, http=FakeHttp({})) == 0
    out = capsys.readouterr().out
    assert "New jobs in the last 24 h: 3" in out
    logs = list((settings.data_dir / "logs").glob("daily-*.log"))
    assert len(logs) == 1
    assert conn.execute("SELECT COUNT(*) FROM applications").fetchone()[0] == 0
    main(["daily"], settings=settings, http=FakeHttp({}))     # second run: no duplicates
    assert conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0] == 3
