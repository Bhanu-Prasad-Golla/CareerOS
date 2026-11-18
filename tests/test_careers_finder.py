"""Careers-page finder, Workday and JSON-LD connectors. No network: fakes only."""

import json
from datetime import date

from careerpilot.jobs.careers_finder import (
    CareersFinder, Page, PoliteFetcher, count_jsonld_jobs, detect_platform, is_stale,
    load_results, merge_found_sources, run_finder, seed_to_record, slug_variants, summary,
    verify_site)
from careerpilot.jobs.connectors.jsonld import JsonLdConnector, parse_jsonld_jobs
from careerpilot.jobs.connectors.workday import WorkdayConnector, germany_facet, posted_date
from tests.fakes import FakeHttp


class FakeFetcher:
    """pages: url -> html (a missing url = not reachable / robots disallow)."""

    def __init__(self, pages=None, apis=None, posts=None, texts=None):
        self.pages, self.apis, self.posts, self.texts = pages or {}, apis or {}, posts or {}, texts or {}
        self.fetched: list[str] = []

    def get_page(self, url):
        if PoliteFetcher.blocked(url):
            raise AssertionError(f"finder must never fetch {url}")
        self.fetched.append(url)
        return Page(url, self.pages[url]) if url in self.pages else None

    def get_json(self, url):
        return self.apis.get(url)

    def get_text(self, url):
        return self.texts.get(url)

    def post_json(self, url, body):
        return self.posts.get(url)


HOME = ('<html><head><title>Beispiel Robotics GmbH - Startseite</title></head><body>'
        '<a href="/impressum">Impressum</a><a href="https://www.linkedin.com/company/x/jobs">Jobs</a>'
        '<a href="/karriere">Karriere</a></body></html>')


# ---------------------------------------------------------------- names & recognition
def test_slug_variants_strip_legal_forms_and_umlauts():
    assert slug_variants("Müller Maschinenbau GmbH & Co. KG")[0] == "muellermaschinenbau"
    assert "robertbosch" in slug_variants("Robert Bosch GmbH")
    assert all(len(s) >= 3 for s in slug_variants("3M Deutschland"))


def test_detect_platform_variants():
    assert detect_platform('<a href="https://boards.greenhouse.io/acme">') == ("greenhouse", {"token": "acme"})
    assert detect_platform("https://job-boards.eu.greenhouse.io/acme/jobs/1")[1] == {"token": "acme"}
    assert detect_platform("https://jobs.lever.co/acme-co") == ("lever", {"site": "acme-co"})
    assert detect_platform("https://jobs.smartrecruiters.com/AcmeCorp/123")[1] == {"id": "AcmeCorp"}
    assert detect_platform("https://acme.jobs.personio.de/job/1")[1] == {"subdomain": "acme"}
    wd = detect_platform("https://ag.wd3.myworkdayjobs.com/en-US/Airbus/job/x")
    assert wd == ("workday", {"base": "https://ag.wd3.myworkdayjobs.com/wday/cxs/ag/Airbus"})
    assert detect_platform("https://boards.greenhouse.io/embed/job_board?for=acme")[1] == {"token": "acme"}
    assert detect_platform("<p>no ats here</p>") is None


def test_jsonld_marker_counted():
    html = '<script type="application/ld+json">{"@type":"JobPosting","title":"A"}</script>' * 2
    assert count_jsonld_jobs(html) == 2


def test_verify_site_requires_company_name():
    ok = Page("https://www.beispiel-robotics.de/", HOME)
    assert verify_site("Beispiel Robotics GmbH", ok)
    other = Page("https://www.beispiel-robotics.de/", "<title>Domain for sale</title>")
    assert not verify_site("Beispiel Robotics GmbH", other)


def test_blocked_hosts_are_never_fetched():
    for url in ("https://www.linkedin.com/jobs/x", "https://de.indeed.com/q", "https://www.stepstone.de/j",
                "https://www.xing.com/jobs", "ftp://x.de/file"):
        assert PoliteFetcher.blocked(url)
    assert not PoliteFetcher.blocked("https://www.siemens.com/karriere")


# ---------------------------------------------------------------- finder flow
def test_finder_follows_career_link_to_greenhouse_and_verifies_api():
    f = FakeFetcher(
        pages={"https://www.beispielrobotics.de/": HOME,
               "https://www.beispielrobotics.de/karriere":
                   '<a href="https://boards.greenhouse.io/beispiel">Offene Stellen</a>'},
        apis={"https://boards-api.greenhouse.io/v1/boards/beispiel/jobs": {"jobs": [{"id": 1}, {"id": 2}]}})
    rec = CareersFinder(f).find("Beispiel Robotics GmbH")
    assert rec["platform"] == "greenhouse" and rec["config"] == {"token": "beispiel"}
    assert rec["confidence"] == "verified" and rec["jobs_seen"] == 2
    assert not any("linkedin" in u for u in f.fetched)


def test_finder_link_straight_to_ats_needs_no_extra_page():
    home = HOME.replace('<a href="/karriere">Karriere</a>', '<a href="https://acme.jobs.personio.de/">Jobs</a>')
    f = FakeFetcher(pages={"https://www.beispielrobotics.de/": home},
                    texts={"https://acme.jobs.personio.de/xml": "<?xml?><x><position><id>1</id></position></x>"})
    rec = CareersFinder(f).find("Beispiel Robotics")
    assert rec["platform"] == "personio" and rec["confidence"] == "verified" and rec["jobs_seen"] == 1


def test_finder_jsonld_page_and_unknown_page_and_nothing():
    ld = '<script type="application/ld+json">{"@type":"JobPosting","title":"Praktikant"}</script>'
    f = FakeFetcher(pages={"https://www.beispielrobotics.de/": HOME,
                           "https://www.beispielrobotics.de/karriere": ld})
    rec = CareersFinder(f).find("Beispiel Robotics")
    assert rec["platform"] == "jsonld" and rec["jobs_seen"] == 1

    f = FakeFetcher(pages={"https://www.beispielrobotics.de/": HOME,
                           "https://www.beispielrobotics.de/karriere": "<p>Bewerbung per Mail</p>"})
    rec = CareersFinder(f).find("Beispiel Robotics")
    assert rec["confidence"] == "page" and rec["platform"] == "unknown"

    rec = CareersFinder(FakeFetcher()).find("Gibtesnicht Systems")
    assert rec["confidence"] == "none" and "no verified" in rec["note"]


def test_detected_but_unanswered_api_is_not_verified_and_not_used():
    home = HOME.replace('<a href="/karriere">Karriere</a>', '<a href="https://jobs.lever.co/acme">Jobs</a>')
    rec = CareersFinder(FakeFetcher(pages={"https://www.beispielrobotics.de/": home})).find("Beispiel Robotics")
    assert rec["platform"] == "lever" and rec["confidence"] == "detected"
    assert merge_found_sources({"sources": {}}, {"x": rec})["sources"] == {}


def test_finder_follows_one_more_link_level_to_the_ats():
    f = FakeFetcher(
        pages={"https://www.beispielrobotics.de/": HOME,
               "https://www.beispielrobotics.de/karriere": '<a href="/karriere/stellen">Offene Stellen</a>',
               "https://www.beispielrobotics.de/karriere/stellen":
                   '<a href="https://beispiel.jobs.personio.de/">alle Jobs</a>'},
        texts={"https://beispiel.jobs.personio.de/xml": "<?xml?><x><position/></x>"})
    rec = CareersFinder(f).find("Beispiel Robotics")
    assert rec["platform"] == "personio" and rec["confidence"] == "verified"


def test_probe_accepts_only_a_matching_company_name():
    ok = FakeFetcher(apis={"https://boards-api.greenhouse.io/v1/boards/beispielrobotics": {"name": "Beispiel Robotics"},
                           "https://boards-api.greenhouse.io/v1/boards/beispielrobotics/jobs": {"jobs": [{}]}})
    rec = CareersFinder(ok).find("Beispiel Robotics GmbH")
    assert rec["platform"] == "greenhouse" and rec["confidence"] == "verified" and rec["website"] is None
    assert "name-checked" in rec["note"]
    wrong = FakeFetcher(apis={"https://boards-api.greenhouse.io/v1/boards/beispielrobotics": {"name": "Totally Other Inc"}})
    assert CareersFinder(wrong).find("Beispiel Robotics GmbH")["confidence"] == "none"
    sr_other = FakeFetcher(apis={"https://api.smartrecruiters.com/v1/companies/beispielrobotics/postings?limit=1":
                                 {"totalFound": 3, "content": [{"company": {"name": "Someone Else"}}]}})
    assert CareersFinder(sr_other).find("Beispiel Robotics GmbH")["confidence"] == "none"


# ---------------------------------------------------------------- persistence + merge
def test_run_finder_saves_resumes_and_skips_fresh(tmp_path):
    out = tmp_path / "found.json"
    f = FakeFetcher(pages={"https://www.beispielrobotics.de/": HOME,
                           "https://www.beispielrobotics.de/karriere": "<p>x</p>"})
    run_finder(["Beispiel Robotics", "Gibtesnicht Systems"], out, fetcher=f, workers=2)
    saved = load_results(out)
    assert set(saved) == {"Beispiel Robotics", "Gibtesnicht Systems"}
    seen = len(f.fetched)
    run_finder(["Beispiel Robotics", "Gibtesnicht Systems"], out, fetcher=f, workers=2)
    assert len(f.fetched) == seen
    assert summary(saved)["none"] == 1
    stale = dict(saved["Beispiel Robotics"], checked_at="2020-01-01T00:00:00+00:00")
    assert is_stale(stale) and not is_stale(saved["Beispiel Robotics"])


def test_merge_adds_verified_sources_without_duplicates_or_changes():
    base = {"sources": {"greenhouse": {"enabled": True, "boards": [{"token": "auterion", "company": "Auterion"}]},
                        "smartrecruiters": {"enabled": True, "companies": [{"id": "BoschGroup", "company": "Bosch"}]}}}
    found = {
        "A": {"name": "A", "platform": "greenhouse", "config": {"token": "auterion"}, "confidence": "verified"},
        "B": {"name": "B", "platform": "greenhouse", "config": {"token": "bnew"}, "confidence": "verified"},
        "C": {"name": "C", "platform": "smartrecruiters", "config": {"id": "boschgroup"}, "confidence": "verified"},
        "D": {"name": "D", "platform": "workday",
              "config": {"base": "https://x.wd3.myworkdayjobs.com/wday/cxs/x/S"}, "confidence": "verified"},
        "E": {"name": "E", "platform": "personio", "config": {"subdomain": "e"}, "confidence": "verified"},
        "F": {"name": "F", "platform": "jsonld", "config": {"url": "https://f.de/karriere"}, "confidence": "verified"},
        "G": {"name": "G", "platform": "workable", "config": {"id": "g"}, "confidence": "detected"},
    }
    merged = merge_found_sources(base, found)
    assert [b["token"] for b in merged["sources"]["greenhouse"]["boards"]] == ["auterion", "bnew"]
    assert len(merged["sources"]["smartrecruiters"]["companies"]) == 1
    assert merged["sources"]["workday"]["tenants"][0]["company"] == "D"
    assert merged["sources"]["personio"]["companies"][0]["subdomain"] == "e"
    assert merged["sources"]["jsonld"]["pages"][0]["url"] == "https://f.de/karriere"
    assert len(base["sources"]["greenhouse"]["boards"]) == 1            # input untouched


def test_one_failing_company_never_stops_the_run(tmp_path):
    class Exploding(FakeFetcher):
        def get_page(self, url):
            if "kaputt" in url:
                raise RuntimeError("boom")
            return super().get_page(url)

    f = Exploding(pages={"https://www.beispielrobotics.de/": HOME,
                         "https://www.beispielrobotics.de/karriere": "<p>x</p>"})
    results = run_finder(["Kaputt Systems", "Beispiel Robotics"], tmp_path / "f.json", fetcher=f, workers=2)
    assert results["Kaputt Systems"]["confidence"] == "none" and "error" in results["Kaputt Systems"]["note"]
    assert results["Beispiel Robotics"]["confidence"] == "page"


def test_fetcher_survives_malformed_redirects(monkeypatch):
    import http.client
    import urllib.request

    def bad(*a, **k):
        raise http.client.InvalidURL("URL can't contain control characters")

    monkeypatch.setattr(urllib.request, "urlopen", bad)
    status, _, text = PoliteFetcher(min_interval=0)._open("https://www.beispielrobotics.de/")
    assert status is None and text == ""


def test_seed_records():
    wd = seed_to_record({"name": "ABB", "platform": "workday", "careers_url": "u",
                         "config": {"api_base": "https://abb.wd3.myworkdayjobs.com/wday/cxs/abb/E",
                                    "facets": {"a": ["1"]}}})
    assert wd["config"]["base"].endswith("/abb/E") and wd["confidence"] == "verified"
    assert seed_to_record({"name": "X", "platform": "jsonld", "careers_url": "https://x/k"})["config"] == {"url": "https://x/k"}
    assert seed_to_record({"name": "Y", "platform": "unknown"}) is None


# ---------------------------------------------------------------- Workday connector
def test_posted_date_labels():
    today = date(2026, 11, 10)
    assert posted_date("Posted Today", today) == "2026-11-10"
    assert posted_date("Posted Yesterday", today) == "2026-11-09"
    assert posted_date("Posted 3 Days Ago", today) == "2026-11-07"
    assert posted_date("Posted 30+ Days Ago", today) is None


def test_germany_facet_found():
    facets = [{"facetParameter": "locationCountry", "values": [{"descriptor": "France", "id": "f"},
                                                              {"descriptor": "Germany", "id": "g"}]}]
    assert germany_facet(facets) == {"locationCountry": ["g"]}
    assert germany_facet([]) == {}


def test_workday_connector_filters_by_country_and_reads_detail():
    base = "https://ag.wd3.myworkdayjobs.com/wday/cxs/ag/Airbus"
    seen_facets = []

    def jobs(body):
        seen_facets.append(body["appliedFacets"])
        if body["limit"] == 1:
            return {"total": 1, "jobPostings": [], "facets": [
                {"facetParameter": "locationCountry", "values": [{"descriptor": "Germany", "id": "g"}]}]}
        return {"total": 1, "jobPostings": [{"title": "Internship Test", "externalPath": "/job/M/T_1",
                                             "locationsText": "Munich", "postedOn": "Posted Today"}]}

    detail = {"jobPostingInfo": {"jobDescription": "<p>Python and MATLAB</p>", "externalUrl": "https://ag.wd3/job/1",
                                 "location": "Munich", "country": {"descriptor": "Germany"}}}
    http = FakeHttp({base + "/jobs": jobs, base + "/job/M/T_1": detail})
    conn = WorkdayConnector(http, {"tenants": [{"base": base, "company": "Airbus"}], "queries": ["Intern"]})
    [job] = conn.fetch()
    assert {"locationCountry": ["g"]} in seen_facets
    assert job.company == "Airbus" and job.country == "DE" and "Python" in job.description
    assert job.posted_at == date.today().isoformat() and job.url == "https://ag.wd3/job/1"


# ---------------------------------------------------------------- JSON-LD connector
LD_PAGE = """<script type="application/ld+json">{"@context":"https://schema.org","@graph":[
 {"@type":"JobPosting","title":"Praktikum Embedded","datePosted":"2026-11-09",
  "description":"<p>C und Python</p>","hiringOrganization":{"name":"Beispiel GmbH"},
  "jobLocation":{"address":{"addressLocality":"Bremen","addressCountry":"DE"}},"url":"https://b.de/j/1"},
 {"@type":"Organization","name":"Beispiel"}]}</script>
<script type="application/ld+json">not json</script>"""


def test_parse_jsonld_jobs():
    [job] = parse_jsonld_jobs(LD_PAGE, "https://b.de/karriere", "Beispiel")
    assert job.title == "Praktikum Embedded" and job.country == "DE" and job.location == "Bremen"
    assert job.posted_at == "2026-11-09" and "Python" in job.description and job.url == "https://b.de/j/1"


def test_jsonld_connector_respects_robots():
    cfg = {"pages": [{"url": "https://b.de/karriere", "company": "Beispiel"}]}
    assert len(JsonLdConnector(FakeHttp({"https://b.de/karriere": LD_PAGE}), cfg).fetch()) == 1
    assert JsonLdConnector(FakeHttp({"https://b.de/karriere": LD_PAGE}, robots_ok=False), cfg).fetch() == []


# ---------------------------------------------------------------- the CLI
def test_cli_careers_find_uses_seeds_and_writes_results(settings, capsys):
    from careerpilot import cli
    targets = settings.private_dir / "company_targets"
    targets.mkdir(parents=True)
    (targets / "companies.csv").write_text("company_name,german_location\nBeispiel Robotics,Bremen\n", encoding="utf-8")
    (targets / "verified_source_seeds_x.json").write_text(json.dumps([
        {"name": "Magazino", "platform": "personio", "careers_url": "u", "config": {"subdomain": "magazino"}}]),
        encoding="utf-8")
    fetcher = FakeFetcher(pages={"https://www.beispielrobotics.de/": HOME,
                                 "https://www.beispielrobotics.de/karriere": '<a href="https://jobs.lever.co/bsp">x</a>'},
                          apis={"https://api.lever.co/v0/postings/bsp?mode=json": [{"id": "1"}]})
    args = type("A", (), {"csv": None, "only": None, "limit": None, "workers": 2, "refresh": False,
                          "_fetcher": fetcher})()
    assert cli.cmd_careers_find(settings, args) == 0
    found = load_results(settings.project_root / "private" / "company_targets" / "careers_sources.json")
    assert found["Beispiel Robotics"]["platform"] == "lever"
    assert found["Magazino"]["confidence"] == "verified"
    assert "verified job source" in capsys.readouterr().out
