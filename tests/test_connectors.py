"""Connector parsing tests with SAMPLE responses shaped like each source's API."""

import pytest

from careerpilot.jobs.connectors.adzuna import AdzunaConnector, parse_adzuna
from careerpilot.jobs.connectors.base import ConnectorError
from careerpilot.jobs.connectors.bundesagentur import (
    PUBLIC_CLIENT_KEY,
    BundesagenturConnector,
    parse_bundesagentur,
)
from careerpilot.jobs.connectors.company_boards import (
    GreenhouseConnector,
    SmartRecruitersConnector,
    parse_greenhouse,
    parse_lever,
    parse_personio_xml,
)
from careerpilot.jobs.connectors.feeds import FeedConnector, parse_feed
from careerpilot.jobs.connectors.manual import parse_manual
from tests.fakes import FakeHttp

# Shaped like the live v6 response observed on 2026-11-03 (company/values are samples)
BA_SAMPLE = {"maxErgebnisse": 2, "ergebnisliste": [
    {"stellenangebotsart": "PRAKTIKUM_TRAINEE",
     "stellenangebotsTitel": "Praktikum im Bereich Radarentwicklung",
     "arbeitszeitVollzeit": True, "datumErsteVeroeffentlichung": "2026-10-06",
     "stellenlokationen": [
         {"adresse": {"ort": "Erlangen", "region": "BAYERN", "land": "DEUTSCHLAND"}},
         {"adresse": {"ort": "Nürnberg", "region": "BAYERN", "land": "DEUTSCHLAND"}}],
     "firma": "Beispiel Sensorik GmbH", "referenznummer": "10001-1000000001-S"},
    {"stellenangebotsTitel": "", "firma": "skipped - no title", "referenznummer": "x"},
]}
BA_DETAIL = {"stellenangebotsBeschreibung": "Entwicklung in VHDL und C.",
             "allianzpartnerUrl": "https://karriere.example.de/123"}


def test_bundesagentur_parse_v6():
    jobs = parse_bundesagentur(BA_SAMPLE)
    assert len(jobs) == 1
    j = jobs[0]
    assert (j.title, j.company, j.location, j.country, j.posted_at, j.job_type) == (
        "Praktikum im Bereich Radarentwicklung", "Beispiel Sensorik GmbH",
        "Erlangen, Bayern (+1 more)", "DEUTSCHLAND", "2026-10-06", "internship")
    assert j.url == "https://www.arbeitsagentur.de/jobsuche/jobdetail/10001-1000000001-S"
    assert j.employment_type == "PRAKTIKUM_TRAINEE, full-time"


def test_bundesagentur_ignores_homepage_links():
    from careerpilot.jobs.connectors.bundesagentur import is_specific_url
    assert is_specific_url("https://karriere.example.de/job/123")
    assert not is_specific_url("www.get-in-Engineering.de")
    assert not is_specific_url("http://www.bmwgroup.jobs")
    assert not is_specific_url("http://www.arbeitsagentur.de/x")


def test_bundesagentur_region_formatting():
    data = {"ergebnisliste": [{"stellenangebotsTitel": "T", "firma": "F", "referenznummer": "1",
                               "stellenlokationen": [{"adresse": {
                                   "ort": "Köln", "region": "NORDRHEIN_WESTFALEN"}}]}]}
    assert parse_bundesagentur(data)[0].location == "Köln, Nordrhein-Westfalen"


def test_bundesagentur_fetch_details_for_relevant_only():
    http = FakeHttp({"https://rest.arbeitsagentur.de/jobboerse/jobsuche-service/pc/v6/jobs":
                     BA_SAMPLE,
                     "https://rest.arbeitsagentur.de/jobboerse/jobsuche-service/pc/v4/jobdetails/":
                     BA_DETAIL})
    jobs = BundesagenturConnector(http, {"queries": ["Praktikum FPGA", "Praktikum VHDL"],
                                         "offer_types": ["internship_trainee"]}).fetch()
    searches = [c for c in http.calls if "/pc/v6/jobs" in c[0]]
    details = [c for c in http.calls if "jobdetails" in c[0]]
    assert len(searches) == 2 and len(details) == 1      # same job from 2 queries -> 1 detail
    assert all(c[2]["X-API-Key"] == PUBLIC_CLIENT_KEY for c in http.calls)
    assert searches[0][1]["was"] == "Praktikum FPGA" and searches[0][1]["angebotsart"] == 34
    assert details[0][0].endswith("MTAwMDEtMTAwMDAwMDAwMS1T")   # base64(referenznummer)
    assert jobs[0].description == "Entwicklung in VHDL und C."
    assert jobs[0].apply_url == "https://karriere.example.de/123"

    http2 = FakeHttp({"https://rest.arbeitsagentur.de/": BA_SAMPLE})
    BundesagenturConnector(http2, {"queries": ["x"], "offer_types": ["job"]},
                           relevant=lambda j: False).fetch()
    assert not any("jobdetails" in c[0] for c in http2.calls)


def test_adzuna_parse_and_missing_keys(monkeypatch):
    data = {"results": [{"id": 9, "title": "<strong>FPGA</strong> Intern",
                         "company": {"display_name": "Example BV"},
                         "location": {"display_name": "Eindhoven"},
                         "description": "VHDL and Zynq...", "redirect_url": "https://adz/9",
                         "created": "2026-10-01T10:00:00Z", "contract_time": "full_time"}]}
    j = parse_adzuna(data, "nl")[0]
    assert (j.title, j.country, j.posted_at, j.external_id) == ("FPGA Intern", "NL",
                                                                 "2026-10-01T10:00:00Z", "9")
    assert j.date_source == "adzuna:created"
    monkeypatch.delenv("CAREERPILOT_ADZUNA_APP_ID", raising=False)
    with pytest.raises(ConnectorError):
        AdzunaConnector(FakeHttp({}), {"queries": ["x"]}).fetch()


def test_greenhouse_parse_escaped_html():
    data = {"jobs": [{"id": 1, "title": "Embedded Intern", "location": {"name": "Berlin"},
                      "absolute_url": "https://gh/1", "updated_at": "2026-09-30T00:00:00Z",
                      "content": "&lt;p&gt;Work with &lt;b&gt;VHDL&lt;/b&gt;&lt;/p&gt;"}]}
    j = parse_greenhouse(data, "Example")[0]
    assert j.description == "Work with VHDL"
    # only updated_at given: an update is NOT a publication date
    assert j.posted_at is None and j.source_updated_at == "2026-09-30T00:00:00Z"


def test_greenhouse_fetch_uses_board_token():
    http = FakeHttp({"https://boards-api.greenhouse.io/v1/boards/exampleco/jobs": {"jobs": []}})
    GreenhouseConnector(http, {"boards": [{"token": "exampleco", "company": "Ex"}]}).fetch()
    assert http.calls[0][1] == {"content": "true"}


def test_company_board_requires_config():
    with pytest.raises(ConnectorError):
        GreenhouseConnector(FakeHttp({}), {}).fetch()


def test_lever_parse():
    data = [{"id": "abc", "text": "Working Student Test Automation",
             "categories": {"location": "Munich", "commitment": "Part-time"},
             "hostedUrl": "https://jobs.lever.co/x/abc", "applyUrl": "https://jobs.lever.co/x/abc/apply",
             "createdAt": 1790000000000, "descriptionPlain": "HIL testing.",
             "lists": [{"text": "Requirements", "content": "<li>Python</li>"}]}]
    j = parse_lever(data, "X")[0]
    assert "Python" in j.description and j.employment_type == "Part-time" and j.posted_at


def test_smartrecruiters_fetches_details_only_for_relevant_jobs():
    base = "https://api.smartrecruiters.com/v1/companies/Ex/postings"
    http = FakeHttp({
        base: {"content": [
            {"id": "1", "name": "FPGA Intern", "location": {"city": "Ulm", "country": "de"},
             "releasedDate": "2026-10-10T00:00:00Z", "typeOfEmployment": {"label": "Intern"}},
            {"id": "2", "name": "Office Assistant", "location": {"city": "Ulm", "country": "de"}}]},
        base + "/1": {"jobAd": {"sections": {"jobDescription": {"text": "<p>VHDL</p>"}}},
                      "postingUrl": "https://jobs.smartrecruiters.com/Ex/1",
                      "applyUrl": "https://jobs.smartrecruiters.com/Ex/1/apply"},
    })
    conn = SmartRecruitersConnector(http, {"companies": [{"id": "Ex", "company": "Ex"}]},
                                    relevant=lambda j: "FPGA" in j.title)
    jobs = {j.title: j for j in conn.fetch()}
    assert jobs["FPGA Intern"].description == "VHDL" and jobs["FPGA Intern"].country == "DE"
    assert jobs["Office Assistant"].description == ""   # discovery filters it out later
    assert not any(c[0].endswith("/2") for c in http.calls)


def test_personio_xml():
    xml = """<workzag-jobs><position><id>42</id><office>Bremen</office>
      <name>Werkstudent Embedded (m/w/d)</name><employmentType>working_student</employmentType>
      <createdAt>2026-10-05T08:00:00+00:00</createdAt>
      <jobDescriptions><jobDescription><name>Your tasks</name>
      <value><![CDATA[<ul><li>C programming</li></ul>]]></value></jobDescription></jobDescriptions>
      </position></workzag-jobs>"""
    j = parse_personio_xml(xml, "example", "Example GmbH")[0]
    assert j.url == "https://example.jobs.personio.de/job/42"
    assert j.employment_type == "working_student" and "C programming" in j.description


def test_rss_and_atom_feeds():
    rss = """<rss><channel><item><title>Masterarbeit FPGA</title><link>https://u/1</link>
      <description>VHDL thesis</description><pubDate>Mon, 02 Nov 2026 10:00:00 GMT</pubDate>
      </item></channel></rss>"""
    atom = """<feed xmlns="http://www.w3.org/2005/Atom"><entry><title>HIL Intern</title>
      <link href="https://u/2"/><summary>dSPACE</summary><updated>2026-11-01T00:00:00Z</updated>
      </entry></feed>"""
    r = parse_feed(rss, "uni", "Uni")[0]
    a = parse_feed(atom, "uni", "Uni")[0]
    assert (r.title, r.posted_at, r.company) == ("Masterarbeit FPGA",
                                                 "Mon, 02 Nov 2026 10:00:00 GMT", "Uni")
    assert r.date_source == "rss:pubDate"
    assert a.url == "https://u/2" and a.posted_at is None      # Atom 'updated' only
    assert a.source_updated_at == "2026-11-01T00:00:00Z"


def test_feed_respects_robots_txt():
    http = FakeHttp({"https://u/": "<rss/>"}, robots_ok=False)
    with pytest.raises(ConnectorError, match="robots.txt"):
        FeedConnector(http, {"feeds": [{"name": "u", "url": "https://u/feed"}]}).fetch()
    assert http.calls == []


def test_manual_file_parsing():
    text = ("Title: Embedded Intern (m/w/d)\nCompany: Example GmbH\nLocation: Munich\n"
            "URL: https://www.linkedin.com/jobs/view/1\nSource: LinkedIn\nType: internship\n"
            "Deadline: 2026-12-01\n\nWe need VHDL.\nUnits: 5")
    j = parse_manual(text, "a.txt")
    assert (j.source, j.job_type, j.deadline) == ("manual:linkedin", "internship", "2026-12-01")
    assert j.description == "We need VHDL.\nUnits: 5"


def test_manual_file_errors():
    with pytest.raises(ConnectorError, match="title"):
        parse_manual("Company: X\n\ntext", "b.txt")
    with pytest.raises(ConnectorError, match="Type"):
        parse_manual("Title: T\nCompany: X\nType: freelance\n\ntext", "c.txt")


def test_adzuna_respects_request_budget(monkeypatch):
    monkeypatch.setenv("CAREERPILOT_ADZUNA_APP_ID", "id")
    monkeypatch.setenv("CAREERPILOT_ADZUNA_APP_KEY", "key")
    http = FakeHttp({"https://api.adzuna.com/": {"results": []}})
    AdzunaConnector(http, {"countries": ["de", "at", "nl"], "queries": ["a", "b", "c"],
                           "max_requests_per_run": 4}).fetch()
    assert len(http.calls) == 4


def test_bundesagentur_builds_city_and_employer_searches():
    cfg = {"queries": ["Praktikum FPGA"], "offer_types": ["job"],
           "city_search": {"cities": ["Bremen", "Hamburg"], "queries": ["Masterarbeit"],
                           "radius_km": 30},
           "employer_queries": ["Praktikum", "Werkstudent"],
           "employers": [{"name": "Example AG"}, {"name": "Other GmbH", "queries": ["Thesis"]}]}
    s = BundesagenturConnector(None, cfg).searches()
    assert len(s) == 1 + 2 + 3
    assert {"was": "Masterarbeit", "wo": "Bremen", "umkreis": 30}.items() <= s[1].items()
    assert s[3]["arbeitgeber"] == "Example AG" and s[3]["was"] == "Praktikum"
    assert s[5] == {**s[5], "arbeitgeber": "Other GmbH", "was": "Thesis"}
    assert "angebotsart" not in s[3]


def test_smartrecruiters_queries_country_and_pagination():
    base = "https://api.smartrecruiters.com/v1/companies/Ex/postings"
    page = lambda ids, total: {"totalFound": total, "content": [
        {"id": i, "name": f"FPGA Intern {i}", "location": {"city": "Ulm", "country": "de"}}
        for i in ids]}
    calls = []

    class Http(FakeHttp):
        def get_json(self, url, params=None, headers=None):
            calls.append((url, params))
            if url == base:
                off = params["offset"]
                return page(range(off, off + (100 if off == 0 else 50)), 150)
            return {"jobAd": {"sections": {"jobDescription": {"text": "VHDL"}}},
                    "postingUrl": url.replace("api.", "jobs.")}

    conn = SmartRecruitersConnector(Http({}), {"max_pages": 3, "companies": [
        {"id": "Ex", "company": "Ex", "country": "de", "queries": ["Praktikum", "Thesis"]}]},
        relevant=lambda j: j.external_id in (0, 1))
    jobs = conn.fetch()
    lists = [c for c in calls if c[0] == base]
    assert len(lists) == 4                                   # 2 queries x 2 pages
    assert lists[0][1] == {"limit": 100, "offset": 0, "q": "Praktikum", "country": "de"}
    assert len(jobs) == 150                                  # duplicates across queries merged
    assert len([c for c in calls if c[0] != base]) == 2      # details only for relevant


def test_feed_with_html_entities_parses():
    rss = "<rss><channel><item><title>Werkstudent&nbsp;FPGA &uuml;ber &amp; mehr</title>" \
          "<link>https://u/1</link></item></channel></rss>"
    assert parse_feed(rss, "x")[0].title == "Werkstudent\xa0FPGA über & mehr"
