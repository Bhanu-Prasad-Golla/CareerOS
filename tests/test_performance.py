"""Regression tests for the discovery performance work: parallel == serial, known jobs are not
downloaded again, failures are isolated, rate limits are per host, retries honour Retry-After."""

import io
import json
import threading
import urllib.error
import urllib.request

import pytest

from careerpilot.config import Settings, ensure_directories
from careerpilot.database import connect, init_db
from careerpilot.jobs.connectors import http as http_mod
from careerpilot.jobs.connectors.base import ConnectorError
from careerpilot.jobs.connectors.bundesagentur import BundesagenturConnector
from careerpilot.jobs.connectors.http import HttpClient
from careerpilot.jobs.discovery import run_discovery
from careerpilot.profile.facts import import_facts
from tests.fakes import FakeHttp
from tests.test_matching import SAMPLE_FACTS

BA = "https://rest.arbeitsagentur.de/jobboerse/jobsuche-service"
GH_URL = "https://boards-api.greenhouse.io/v1/boards/exampleco/jobs"
LONG_TEXT = "Entwicklung in VHDL, Zynq, AXI und Python fuer FPGA Systeme. " * 8   # > 300 chars


def ba_listing(updated="2026-11-20T10:00:00"):
    return {"ergebnisliste": [
        {"stellenangebotsart": "PRAKTIKUM_TRAINEE", "stellenangebotsTitel": "Praktikum FPGA Entwicklung",
         "datumErsteVeroeffentlichung": "2026-11-18", "aenderungsdatum": updated,
         "stellenlokationen": [{"adresse": {"ort": "Muenchen", "region": "BAYERN",
                                            "land": "DEUTSCHLAND"}}],
         "firma": "Beispiel GmbH", "referenznummer": "10001-1"},
        {"stellenangebotsTitel": "Buchhalter", "firma": "Zahlen AG", "referenznummer": "10002-1",
         "stellenlokationen": [{"adresse": {"ort": "Koeln", "land": "DEUTSCHLAND"}}]},
    ]}


BA_DETAIL = {"stellenangebotsBeschreibung": LONG_TEXT}
GH_JOBS = {"jobs": [
    {"id": 1, "title": "FPGA Working Student (f/m/x)", "location": {"name": "Munich, Germany"},
     "absolute_url": "https://gh/1", "content": "VHDL, Zynq, AXI, Python. 20 hours per week."},
    {"id": 2, "title": "Office Manager", "location": {"name": "Munich"},
     "absolute_url": "https://gh/2", "content": "Organise the office."},
]}
MANUAL = ("Title: FPGA Working Student (m/w/d)\nCompany: ExampleCo GmbH\nLocation: Munich\n"
          "Source: linkedin\n\nVHDL, Zynq, AXI, Python.")
CONFIG = {"sources": {
    "manual": {"enabled": True, "inbox": "private/job_inbox"},
    "greenhouse": {"enabled": True, "boards": [{"token": "exampleco", "company": "ExampleCo"}]},
    "bundesagentur": {"enabled": True, "queries": ["Praktikum FPGA"], "offer_types": ["job"],
                      "min_interval": 0.75},
}}


def make_env(tmp_path):
    s = Settings(project_root=tmp_path, private_dir=tmp_path / "private", data_dir=tmp_path / "data")
    ensure_directories(s)
    init_db(s.db_path)
    conn = connect(s.db_path)
    import_facts(conn, [dict(f, source="user_confirmed") for f in SAMPLE_FACTS])
    inbox = tmp_path / "private" / "job_inbox"
    inbox.mkdir(parents=True, exist_ok=True)
    (inbox / "fpga.txt").write_text(MANUAL, encoding="utf-8")
    return s, conn


def fake():
    return FakeHttp({BA + "/pc/v6/jobs": ba_listing(), BA + "/pc/v4/jobdetails/": BA_DETAIL,
                     GH_URL: GH_JOBS})


def snapshot(conn, reports):
    jobs = [tuple(r) for r in conn.execute(
        "SELECT title, company, dedup_key, description, record_status, required_skills, "
        "source_updated_at FROM jobs ORDER BY dedup_key")]
    sightings = sorted(tuple(r) for r in conn.execute(
        "SELECT j.dedup_key, s.source FROM job_sightings s JOIN jobs j ON j.id = s.job_id"))
    matches = sorted(tuple(r) for r in conn.execute(
        "SELECT j.dedup_key, m.score, m.category FROM job_matches m JOIN jobs j ON j.id = m.job_id"))
    counts = [(r.source, r.fetched, r.relevant, r.new, r.duplicates, r.outside_europe, r.error)
              for r in reports]
    return jobs, sightings, matches, counts


# ------------------------------------------------------------------ parallel == serial
def test_parallel_and_serial_give_identical_results(tmp_path):
    results = []
    for workers in (1, 4):
        s, conn = make_env(tmp_path / f"w{workers}")
        reports, touched = run_discovery(conn, CONFIG, fake(), s.project_root, max_workers=workers)
        results.append((snapshot(conn, reports), len(touched)))
        conn.close()
    assert results[0] == results[1]
    (jobs, sightings, matches, counts), _ = results[0]
    assert len(jobs) == 2                                  # FPGA job collapsed across 3 sources
    assert {src for key, src in sightings} >= {"manual:linkedin", "greenhouse", "bundesagentur"}
    assert any(c[0] == "bundesagentur" and c[3] + c[4] == 1 for c in counts)


def test_repeated_parallel_runs_are_deterministic_and_create_no_duplicates(tmp_path):
    s, conn = make_env(tmp_path)
    run_discovery(conn, CONFIG, fake(), s.project_root)
    first = snapshot(conn, [])[:3]
    reports, _ = run_discovery(conn, CONFIG, fake(), s.project_root)
    assert sum(r.new for r in reports) == 0
    assert snapshot(conn, [])[:3] == first


# ------------------------------------------------------------------ known jobs are not re-downloaded
def test_known_unchanged_job_skips_detail_and_changes_nothing(tmp_path):
    s, conn = make_env(tmp_path)
    http1 = fake()
    run_discovery(conn, CONFIG, http1, s.project_root, only=["bundesagentur"])
    assert sum("jobdetails" in c[0] for c in http1.calls) == 1
    before = snapshot(conn, [])[:3]

    http2 = fake()
    reports, _ = run_discovery(conn, CONFIG, http2, s.project_root, only=["bundesagentur"])
    assert sum("jobdetails" in c[0] for c in http2.calls) == 0      # not downloaded again
    assert sum("/pc/v6/jobs" in c[0] for c in http2.calls) == 1     # search coverage unchanged
    assert reports[0].new == 0 and reports[0].duplicates == 1 and reports[0].relevant == 1
    assert snapshot(conn, [])[:3] == before                         # identical stored result
    sighting = conn.execute("SELECT last_seen FROM job_sightings WHERE source='bundesagentur'").fetchone()
    assert sighting[0]                                              # still marked as seen


def test_changed_or_incomplete_known_job_is_downloaded_again(tmp_path):
    s, conn = make_env(tmp_path)
    run_discovery(conn, CONFIG, fake(), s.project_root, only=["bundesagentur"])

    changed = FakeHttp({BA + "/pc/v6/jobs": ba_listing(updated="2026-11-25T09:00:00"),
                        BA + "/pc/v4/jobdetails/": BA_DETAIL})
    run_discovery(conn, CONFIG, changed, s.project_root, only=["bundesagentur"])
    assert sum("jobdetails" in c[0] for c in changed.calls) == 1    # changed at source

    conn.execute("UPDATE jobs SET description = 'short' WHERE title LIKE 'Praktikum FPGA%'")
    conn.commit()
    incomplete = fake()
    run_discovery(conn, CONFIG, incomplete, s.project_root, only=["bundesagentur"])
    assert sum("jobdetails" in c[0] for c in incomplete.calls) == 1  # stored text too short
    assert conn.execute("SELECT length(description) FROM jobs WHERE title LIKE 'Praktikum FPGA%'"
                        ).fetchone()[0] > 300


def test_known_job_without_source_date_is_downloaded(tmp_path):
    """No change date at the source -> cannot prove it is unchanged -> download as before."""
    s, conn = make_env(tmp_path)
    listing = ba_listing()
    del listing["ergebnisliste"][0]["aenderungsdatum"]
    mk = lambda: FakeHttp({BA + "/pc/v6/jobs": listing, BA + "/pc/v4/jobdetails/": BA_DETAIL})
    run_discovery(conn, CONFIG, mk(), s.project_root, only=["bundesagentur"])
    second = mk()
    run_discovery(conn, CONFIG, second, s.project_root, only=["bundesagentur"])
    assert sum("jobdetails" in c[0] for c in second.calls) == 1


# ------------------------------------------------------------------ errors, budgets, isolation
class FailingAfter(FakeHttp):
    """Search calls numbered in `fail` raise a network error."""
    def __init__(self, responses, fail):
        super().__init__(responses)
        self.fail, self.n = set(fail), 0

    def get_json(self, url, params=None, headers=None):
        if "/pc/v6/jobs" in url:
            self.n += 1
            if self.n in self.fail:
                raise OSError("getaddrinfo failed")
        return super().get_json(url, params, headers)


def test_three_consecutive_network_errors_stop_the_source_quickly():
    http = FailingAfter({BA + "/pc/v6/jobs": ba_listing()}, fail=range(1, 100))
    cfg = {"queries": [f"q{i}" for i in range(10)], "offer_types": ["job"]}
    with pytest.raises(ConnectorError, match="3 consecutive"):
        BundesagenturConnector(http, cfg).fetch()
    assert http.n == 3                                   # did not try the other 7 queries


def test_isolated_search_failure_keeps_results_and_reports_partial():
    http = FailingAfter({BA + "/pc/v6/jobs": ba_listing(), BA + "/pc/v4/jobdetails/": BA_DETAIL},
                        fail={2})
    cfg = {"queries": [f"q{i}" for i in range(4)], "offer_types": ["job"]}
    conn_ = BundesagenturConnector(http, cfg)
    jobs = conn_.fetch()
    assert len(jobs) == 2 and http.n == 4
    assert any("1 of 4 searches failed" in n for n in conn_.notes)


def test_time_budget_returns_partial_result_with_explicit_note():
    http = FakeHttp({BA + "/pc/v6/jobs": ba_listing()})
    c = BundesagenturConnector(http, {"queries": ["a", "b"], "offer_types": ["job"],
                                      "max_seconds": 1e-9})
    assert c.fetch() == [] and any("time budget" in n for n in c.notes)


def test_partial_run_is_visible_and_not_recorded_as_success(tmp_path):
    s, conn = make_env(tmp_path)
    cfg = {"sources": {"bundesagentur": {"enabled": True, "queries": ["a", "b", "c"],
                                         "offer_types": ["job"]}}}
    http = FailingAfter({BA + "/pc/v6/jobs": ba_listing(), BA + "/pc/v4/jobdetails/": BA_DETAIL},
                        fail={2})
    reports, _ = run_discovery(conn, cfg, http, s.project_root)
    assert reports[0].error is None and "failed" in reports[0].note
    row = conn.execute("SELECT ok, error FROM source_runs WHERE source='bundesagentur'").fetchone()
    assert row[0] == 0 and row[1].startswith("partial:")   # will be searched again, not "fresh"


def test_unexpected_exception_in_one_source_does_not_stop_others(tmp_path, monkeypatch):
    from careerpilot.jobs.connectors.company_boards import GreenhouseConnector
    monkeypatch.setattr(GreenhouseConnector, "fetch",
                        lambda self: (_ for _ in ()).throw(KeyError("boom")))
    s, conn = make_env(tmp_path)
    reports, _ = run_discovery(conn, CONFIG, fake(), s.project_root)
    by = {r.source: r for r in reports}
    assert by["greenhouse"].error.startswith("KeyError") and by["manual"].new == 1
    assert by["bundesagentur"].error is None


class RecordingHttp(FakeHttp):
    def __init__(self, *a, **k):
        super().__init__(*a, **k)
        self.intervals = {}

    def set_host_interval(self, host, seconds):
        self.intervals[host] = seconds


def test_source_min_interval_is_applied_only_when_configured(tmp_path):
    s, conn = make_env(tmp_path)
    http = RecordingHttp({BA + "/pc/v6/jobs": ba_listing(), BA + "/pc/v4/jobdetails/": BA_DETAIL})
    run_discovery(conn, CONFIG, http, s.project_root, only=["bundesagentur"])
    assert http.intervals == {"rest.arbeitsagentur.de": 0.75}
    no_cfg = {"sources": {"bundesagentur": {"enabled": True, "queries": ["a"],
                                            "offer_types": ["job"]}}}
    http2 = RecordingHttp({BA + "/pc/v6/jobs": ba_listing(), BA + "/pc/v4/jobdetails/": BA_DETAIL})
    run_discovery(conn, no_cfg, http2, s.project_root)
    assert http2.intervals == {}                         # default stays HttpClient's 1.5 s


def test_metrics_are_written_to_a_log_file_not_the_database(tmp_path):
    s, conn = make_env(tmp_path)
    run_discovery(conn, CONFIG, fake(), s.project_root)
    line = json.loads((tmp_path / "data" / "logs" / "source_metrics.jsonl").read_text().splitlines()[-1])
    by = {m["source"]: m for m in line["sources"]}
    assert by["bundesagentur"]["details_fetched"] == 1 and "seconds" in by["greenhouse"]


def test_database_schema_is_unchanged(tmp_path):
    s, conn = make_env(tmp_path)
    assert conn.execute("PRAGMA user_version").fetchone()[0] == 9


# ------------------------------------------------------------------ HttpClient
def sleeps(monkeypatch):
    rec = []
    monkeypatch.setattr(http_mod.time, "sleep", lambda s: rec.append(s))
    return rec


def test_rate_limit_is_per_host_and_thread_safe(monkeypatch):
    rec = sleeps(monkeypatch)
    c = HttpClient(min_interval=0.05)
    threads = [threading.Thread(target=c._wait, args=("same.example",)) for _ in range(8)]
    [t.start() for t in threads]; [t.join() for t in threads]
    delays = sorted(rec)
    assert len(delays) == 7 and delays[-1] >= 0.3                # same host: slots are spaced
    assert all(b - a >= 0.04 for a, b in zip(delays, delays[1:]))
    rec.clear()
    other = HttpClient(min_interval=0.05)
    for i in range(8):
        other._wait(f"host{i}.example")                          # different hosts: never wait
    assert rec == []


def test_host_interval_override_and_floor():
    c = HttpClient()
    assert c.set_host_interval("a", 0.75) == 0.75
    assert c.set_host_interval("b", 0.1) == 0.5                  # never faster than the floor
    assert c.min_interval == 1.5                                 # default untouched


class Resp(io.BytesIO):
    def __init__(self, body=b"{}"):
        super().__init__(body)
        self.headers = type("H", (), {"get_content_charset": lambda s: "utf-8"})()

    def __enter__(self): return self
    def __exit__(self, *a): return False


def http_error(code, retry_after=None):
    from email.message import Message
    h = Message()
    if retry_after:
        h["Retry-After"] = retry_after
    return urllib.error.HTTPError("https://x.example/a", code, "err", h, None)


def test_retry_after_is_honoured_and_counted(monkeypatch):
    rec = sleeps(monkeypatch)
    answers = [http_error(429, "3"), Resp(b'{"ok": 1}')]
    def fake_open(req, timeout):
        a = answers.pop(0)
        if isinstance(a, Exception):
            raise a
        return a
    monkeypatch.setattr(urllib.request, "urlopen", fake_open)
    c = HttpClient(min_interval=0)
    assert c.get_json("https://x.example/a") == {"ok": 1}
    assert 3.0 in rec
    st = c.stats_snapshot()["x.example"]
    assert (st["requests"], st["retries"], st["http_429"]) == (2, 1, 1)


def test_retries_are_bounded_and_dns_failures_are_not_retried(monkeypatch):
    sleeps(monkeypatch)
    calls = []
    def always_503(req, timeout):
        calls.append(1); raise http_error(503)
    monkeypatch.setattr(urllib.request, "urlopen", always_503)
    c = HttpClient(min_interval=0, max_retries=2)
    with pytest.raises(urllib.error.HTTPError):
        c.get_text("https://x.example/a")
    assert len(calls) == 3                                        # 1 try + 2 retries, then give up

    calls.clear()
    def dns(req, timeout):
        calls.append(1); raise urllib.error.URLError(OSError("getaddrinfo failed"))
    monkeypatch.setattr(urllib.request, "urlopen", dns)
    with pytest.raises(urllib.error.URLError):
        c.get_text("https://y.example/a")
    assert len(calls) == 1                                        # fail fast

    calls.clear()
    def missing(req, timeout):
        calls.append(1); raise http_error(404)
    monkeypatch.setattr(urllib.request, "urlopen", missing)
    with pytest.raises(urllib.error.HTTPError):
        c.get_text("https://z.example/a")
    assert len(calls) == 1                                        # 404 is not retried


def test_cache_behaviour_is_unchanged_and_leaves_no_temp_files(monkeypatch, tmp_path):
    calls = []
    def fake_open(req, timeout):
        calls.append(1); return Resp(b'{"a": 1}')
    monkeypatch.setattr(urllib.request, "urlopen", fake_open)
    c = HttpClient(min_interval=0, cache_dir=tmp_path / "cache", cache_ttl=3600)
    threads = [threading.Thread(target=c.get_json, args=("https://x.example/a",)) for _ in range(1)]
    [t.start() for t in threads]; [t.join() for t in threads]
    assert c.get_json("https://x.example/a") == {"a": 1}
    assert len(calls) == 1 and c.cache_hits == 1
    assert [p.suffix for p in (tmp_path / "cache").iterdir()] == [".cache"]


def test_job_changed_once_at_source_is_downloaded_once_not_every_run(tmp_path):
    """save_job never refreshes jobs.source_updated_at, so without the state file a job that
    changed once would be downloaded on every later run."""
    s, conn = make_env(tmp_path)
    run_discovery(conn, CONFIG, fake(), s.project_root, only=["bundesagentur"])
    mk = lambda: FakeHttp({BA + "/pc/v6/jobs": ba_listing(updated="2026-11-25T09:00:00"),
                           BA + "/pc/v4/jobdetails/": BA_DETAIL})
    counts = []
    for _ in range(3):
        h = mk()
        run_discovery(conn, CONFIG, h, s.project_root, only=["bundesagentur"])
        counts.append(sum("jobdetails" in c[0] for c in h.calls))
    assert counts == [1, 0, 0]
    state = (tmp_path / "data" / "state" / "bundesagentur_detail_state.json").read_text()
    assert "10001-1" in state
    assert conn.execute("PRAGMA user_version").fetchone()[0] == 9


def test_http_429_reverts_shortened_interval_to_default(monkeypatch):
    sleeps(monkeypatch)
    answers = [http_error(429, "1"), Resp(b"{}")]
    def fake_open(req, timeout):
        a = answers.pop(0)
        if isinstance(a, Exception):
            raise a
        return a
    monkeypatch.setattr(urllib.request, "urlopen", fake_open)
    c = HttpClient(min_interval=1.5)
    c.set_host_interval("x.example", 0.75)
    c.get_json("https://x.example/a")
    assert "x.example" not in c._host_interval                    # override dropped
    assert c.stats_snapshot()["x.example"]["interval_reverted"] == 1


def test_production_config_enables_075_for_bundesagentur_only():
    from pathlib import Path
    from careerpilot.jobs.discovery import load_search_config
    cfg = load_search_config(Path(__file__).resolve().parent.parent / "config" / "search.toml")
    assert cfg["sources"]["bundesagentur"]["min_interval"] == 0.75
    assert all("min_interval" not in c for n, c in cfg["sources"].items() if n != "bundesagentur")


# ------------------------------------------------------------------ Workday tenant isolation
WD_A = "https://a.wd3.myworkdayjobs.com/wday/cxs/a/Jobs"
WD_B = "https://b.wd3.myworkdayjobs.com/wday/cxs/b/Jobs"
WD_FACETS = {"locationCountry": ["g"]}


def wd_search(title, path):
    return lambda body: {"total": 1, "jobPostings": [
        {"title": title, "externalPath": path, "locationsText": "Munich"}]}


WD_DETAIL = {"jobPostingInfo": {"jobDescription": "<p>VHDL and Python</p>",
                                "country": {"descriptor": "Germany"}}}


def wd_tenants(*pairs):
    return {"tenants": [{"base": b, "company": c, "facets": WD_FACETS} for b, c in pairs],
            "queries": ["Intern"]}


def test_workday_failing_tenant_is_skipped_and_others_are_kept():
    from careerpilot.jobs.connectors.workday import WorkdayConnector
    http = FakeHttp({WD_B + "/jobs": wd_search("FPGA Intern", "/job/B_1"),
                     WD_B + "/job/B_1": WD_DETAIL})          # tenant A: every URL -> network error
    c = WorkdayConnector(http, wd_tenants((WD_A, "Alpha"), (WD_B, "Beta")))
    jobs = c.fetch()
    assert [j.company for j in jobs] == ["Beta"] and "VHDL" in jobs[0].description
    assert any("Alpha skipped" in n for n in c.notes) and c.counters["tenants_failed"] == 1


def test_workday_failed_detail_keeps_the_job_and_continues():
    from careerpilot.jobs.connectors.workday import WorkdayConnector
    http = FakeHttp({WD_A + "/jobs": wd_search("FPGA Intern", "/job/A_1")})   # detail URL missing
    c = WorkdayConnector(http, wd_tenants((WD_A, "Alpha")))
    jobs = c.fetch()
    assert len(jobs) == 1 and jobs[0].description == "" and c.counters["details_failed"] == 1
    assert not c.notes


def test_workday_all_tenants_failing_still_raises():
    from careerpilot.jobs.connectors.workday import WorkdayConnector
    c = WorkdayConnector(FakeHttp({}), wd_tenants((WD_A, "Alpha"), (WD_B, "Beta")))
    with pytest.raises(ConnectorError, match="all tenants failed"):
        c.fetch()


def test_workday_partial_run_is_reported_and_not_recorded_as_success(tmp_path):
    s, conn = make_env(tmp_path)
    cfg = {"sources": {"workday": {**wd_tenants((WD_A, "Alpha"), (WD_B, "Beta")), "enabled": True}}}
    http = FakeHttp({WD_B + "/jobs": wd_search("FPGA Intern", "/job/B_1"),
                     WD_B + "/job/B_1": WD_DETAIL})
    reports, _ = run_discovery(conn, cfg, http, s.project_root)
    r = reports[0]
    assert r.error is None and r.fetched == 1 and "Alpha skipped" in r.note
    row = conn.execute("SELECT ok, error FROM source_runs WHERE source='workday'").fetchone()
    assert row[0] == 0 and row[1].startswith("partial:")


# ------------------------------------------------------------------ Personio feed isolation
PERSONIO_XML = ("<?xml version='1.0'?><workzag-jobs><position><id>7</id><name>FPGA Intern</name>"
                "<office>Munich</office><createdAt>2026-12-01T08:00:00+00:00</createdAt>"
                "<jobDescriptions><jobDescription><name>Tasks</name><value>VHDL</value>"
                "</jobDescription></jobDescriptions></position></workzag-jobs>")
PERSONIO_CFG = {"companies": [{"subdomain": "gone", "company": "Gone GmbH"},
                              {"subdomain": "ok", "company": "Ok GmbH"}]}


def test_personio_failing_feed_is_skipped_and_others_are_kept():
    from careerpilot.jobs.connectors.company_boards import PersonioConnector
    http = FakeHttp({"https://ok.jobs.personio.de/xml": PERSONIO_XML})   # 'gone' -> network error
    c = PersonioConnector(http, PERSONIO_CFG)
    jobs = c.fetch()
    assert [j.company for j in jobs] == ["Ok GmbH"]
    assert any("Gone GmbH skipped" in n for n in c.notes) and c.counters["feeds_failed"] == 1


def test_personio_all_feeds_failing_still_raises():
    from careerpilot.jobs.connectors.company_boards import PersonioConnector
    with pytest.raises(ConnectorError, match="all Personio feeds failed"):
        PersonioConnector(FakeHttp({}), PERSONIO_CFG).fetch()


def test_personio_partial_run_is_reported_not_recorded_as_success(tmp_path):
    s, conn = make_env(tmp_path)
    cfg = {"sources": {"personio": {**PERSONIO_CFG, "enabled": True}}}
    reports, _ = run_discovery(conn, cfg, FakeHttp({"https://ok.jobs.personio.de/xml": PERSONIO_XML}),
                               s.project_root)
    r = reports[0]
    assert r.error is None and r.fetched == 1 and "Gone GmbH skipped" in r.note
    row = conn.execute("SELECT ok, error FROM source_runs WHERE source='personio'").fetchone()
    assert row[0] == 0 and row[1].startswith("partial:")


# ------------------------------------------------------------------ Greenhouse / Lever feed isolation
GH_OK = {"jobs": [{"id": 1, "title": "FPGA Intern", "location": {"name": "Munich, Germany"},
                   "absolute_url": "https://gh/1", "content": "VHDL"}]}
LV_OK = [{"id": "x1", "text": "Embedded Intern", "hostedUrl": "https://lever/x1",
          "categories": {"location": "Berlin, Germany"}, "descriptionPlain": "C and VHDL",
          "createdAt": 1764500000000}]


def test_greenhouse_failing_board_is_skipped_and_others_are_kept():
    from careerpilot.jobs.connectors.company_boards import GreenhouseConnector
    cfg = {"boards": [{"token": "gone", "company": "Gone"}, {"token": "ok", "company": "Ok"}]}
    http = FakeHttp({"https://boards-api.greenhouse.io/v1/boards/ok/jobs": GH_OK})
    c = GreenhouseConnector(http, cfg)
    jobs = c.fetch()
    assert [j.company for j in jobs] == ["Ok"] and any("Gone skipped" in n for n in c.notes)
    with pytest.raises(ConnectorError, match="all Greenhouse feeds failed"):
        GreenhouseConnector(FakeHttp({}), cfg).fetch()


def test_lever_failing_site_is_skipped_and_others_are_kept():
    from careerpilot.jobs.connectors.company_boards import LeverConnector
    cfg = {"sites": [{"site": "gone", "company": "Gone"},
                     {"site": "ok", "company": "Ok", "region": "eu"}]}
    http = FakeHttp({"https://api.eu.lever.co/v0/postings/ok": LV_OK})
    c = LeverConnector(http, cfg)
    jobs = c.fetch()
    assert [j.company for j in jobs] == ["Ok"] and any("Gone skipped" in n for n in c.notes)
    with pytest.raises(ConnectorError, match="all Lever feeds failed"):
        LeverConnector(FakeHttp({}), cfg).fetch()


def test_company_feeds_honour_time_budget_and_misconfiguration_still_errors():
    from careerpilot.jobs.connectors.company_boards import LeverConnector
    c = LeverConnector(FakeHttp({}), {"sites": [{"site": "a", "company": "A"}], "max_seconds": 1e-9})
    assert c.fetch() == [] and any("time budget" in n for n in c.notes)
    with pytest.raises(ConnectorError, match="No 'sites' configured"):
        LeverConnector(FakeHttp({}), {}).fetch()


def test_greenhouse_partial_run_is_reported_not_recorded_as_success(tmp_path):
    s, conn = make_env(tmp_path)
    cfg = {"sources": {"greenhouse": {"enabled": True, "boards": [
        {"token": "gone", "company": "Gone"}, {"token": "ok", "company": "Ok"}]}}}
    http = FakeHttp({"https://boards-api.greenhouse.io/v1/boards/ok/jobs": GH_OK})
    reports, _ = run_discovery(conn, cfg, http, s.project_root)
    assert reports[0].error is None and "Gone skipped" in reports[0].note
    row = conn.execute("SELECT ok, error FROM source_runs WHERE source='greenhouse'").fetchone()
    assert row[0] == 0 and row[1].startswith("partial:")
