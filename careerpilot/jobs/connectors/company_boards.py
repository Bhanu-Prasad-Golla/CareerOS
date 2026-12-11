"""Company career sites that publish their jobs through public applicant-tracking feeds.

These feeds exist precisely so job boards and candidates can read the openings:
    Greenhouse       https://boards-api.greenhouse.io/v1/boards/{token}/jobs
    Lever            https://api.lever.co/v0/postings/{site}
    SmartRecruiters  https://api.smartrecruiters.com/v1/companies/{id}/postings
    Personio         https://{subdomain}.jobs.personio.de/xml
Each company is listed in config/search.toml with the identifier from its
career page URL.
"""

from __future__ import annotations

import xml.etree.ElementTree as ET
from datetime import datetime, timezone

from careerpilot.jobs.connectors.base import Connector, ConnectorError
from careerpilot.jobs.models import RawJob, html_to_text


# ---------------------------------------------------------------- Greenhouse
def parse_greenhouse(data: dict, company: str) -> list[RawJob]:
    jobs = []
    for item in data.get("jobs") or []:
        if not item.get("title"):
            continue
        jobs.append(RawJob(
            source="greenhouse", title=item["title"], company=company,
            url=item.get("absolute_url"),
            location=(item.get("location") or {}).get("name"),
            description=html_to_text(item.get("content")),
            posted_at=item.get("first_published") or None,          # never updated_at
            date_source="greenhouse:first_published" if item.get("first_published") else None,
            source_updated_at=item.get("updated_at"),
            apply_url=item.get("absolute_url"), external_id=str(item.get("id")),
        ))
    return jobs


class GreenhouseConnector(Connector):
    name = "greenhouse"
    access = "Public Greenhouse job-board API published by each company"

    def fetch(self) -> list[RawJob]:
        def one(board):
            url = f"https://boards-api.greenhouse.io/v1/boards/{board['token']}/jobs"
            return parse_greenhouse(self.http.get_json(url, {"content": "true"}), board["company"])
        return _fetch_feeds(self, _entries(self.config, "boards", ("token", "company")), one,
                            "Greenhouse")


# ---------------------------------------------------------------- Lever
def _ms_to_date(ms) -> str | None:
    try:
        return datetime.fromtimestamp(int(ms) / 1000, tz=timezone.utc).date().isoformat()
    except (TypeError, ValueError):
        return None


def parse_lever(data: list, company: str) -> list[RawJob]:
    jobs = []
    for item in data or []:
        if not item.get("text"):
            continue
        cats = item.get("categories") or {}
        lists = "\n".join(f"{l.get('text', '')}\n{html_to_text(l.get('content'))}"
                          for l in item.get("lists") or [])
        description = "\n".join(p for p in (item.get("descriptionPlain"), lists,
                                            item.get("additionalPlain")) if p)
        jobs.append(RawJob(
            source="lever", title=item["text"], company=company, url=item.get("hostedUrl"),
            location=cats.get("location"), description=description.strip(),
            employment_type=cats.get("commitment"), posted_at=item.get("createdAt"),
            date_source="lever:createdAt" if item.get("createdAt") else None,
            apply_url=item.get("applyUrl"), external_id=item.get("id"),
        ))
    return jobs


class LeverConnector(Connector):
    name = "lever"
    access = "Public Lever postings API published by each company"

    def fetch(self) -> list[RawJob]:
        def one(site):
            host = "api.eu.lever.co" if site.get("region") == "eu" else "api.lever.co"
            data = self.http.get_json(f"https://{host}/v0/postings/{site['site']}",
                                      {"mode": "json"})
            return parse_lever(data, site["company"])
        return _fetch_feeds(self, _entries(self.config, "sites", ("site", "company")), one, "Lever")


# ---------------------------------------------------------------- SmartRecruiters
def parse_smartrecruiters_list(data: dict, company: str) -> list[RawJob]:
    jobs = []
    for item in data.get("content") or []:
        if not item.get("name"):
            continue
        loc = item.get("location") or {}
        location = ", ".join(p for p in (loc.get("city"), loc.get("region")) if p) or None
        jobs.append(RawJob(
            source="smartrecruiters", title=item["name"],
            company=(item.get("company") or {}).get("name") or company,
            location=location, country=(loc.get("country") or "").upper() or None,
            employment_type=(item.get("typeOfEmployment") or {}).get("label"),
            posted_at=item.get("releasedDate") or None,
            date_source="smartrecruiters:releasedDate" if item.get("releasedDate") else None,
            external_id=item.get("id"), url=item.get("ref"),
        ))
    return jobs


def apply_smartrecruiters_detail(job: RawJob, detail: dict) -> RawJob:
    sections = ((detail.get("jobAd") or {}).get("sections") or {})
    parts = [html_to_text((sections.get(k) or {}).get("text"))
             for k in ("jobDescription", "qualifications", "additionalInformation")]
    job.description = "\n\n".join(p for p in parts if p)
    job.url = detail.get("postingUrl") or job.url
    job.apply_url = detail.get("applyUrl") or job.url
    return job


class SmartRecruitersConnector(Connector):
    name = "smartrecruiters"
    access = "Public SmartRecruiters posting API published by each company"

    def __init__(self, http, config: dict, relevant=None):
        super().__init__(http, config)
        self.relevant = relevant or (lambda job: True)  # avoid detail calls for unrelated jobs

    def _list(self, url: str, entry: dict, query: str | None) -> list[RawJob]:
        """One search, paginated (100 per page) up to max_pages."""
        jobs, offset = [], 0
        for _ in range(int(self.config.get("max_pages", 3))):
            if self.over_budget():
                break
            params = {"limit": 100, "offset": offset}
            if query:
                params["q"] = query
            if entry.get("country"):
                params["country"] = entry["country"]
            data = self.http.get_json(url, params)
            page = parse_smartrecruiters_list(data, entry["company"])
            jobs.extend(page)
            offset += 100
            if not page or offset >= int(data.get("totalFound") or 0):
                break
        return jobs

    def fetch(self) -> list[RawJob]:
        found: dict[str, RawJob] = {}
        for entry in _entries(self.config, "companies", ("id", "company")):
            url = f"https://api.smartrecruiters.com/v1/companies/{entry['id']}/postings"
            if self.over_budget():
                break
            for query in entry.get("queries") or [None]:
                if self.over_budget():
                    break
                for job in self._list(url, entry, query):
                    found.setdefault(f"{entry['id']}:{job.external_id}", job)
            for key, job in list(found.items()):
                if not key.startswith(f"{entry['id']}:") or job.description:
                    continue
                if not self.relevant(job):
                    continue
                if self.over_budget():
                    self.count("details_not_fetched")
                    continue
                try:
                    detail = self.http.get_json(f"{url}/{job.external_id}")
                    apply_smartrecruiters_detail(job, detail)
                except (OSError, ValueError):
                    self.count("details_failed")
        if self.over_budget():
            self.notes.append("time budget reached; employer searches or job details incomplete")
        if self.counters.get("details_failed"):
            self.notes.append(f"{self.counters['details_failed']} job details failed; listings kept")
        return list(found.values())   # discovery drops the irrelevant ones


# ---------------------------------------------------------------- Personio
_PERSONIO_TYPES = {"intern": "intern", "working_student": "working_student",
                   "trainee": "trainee", "permanent": "permanent", "temporary": "temporary"}


def parse_personio_xml(xml_text: str, subdomain: str, company: str) -> list[RawJob]:
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError as exc:
        raise ConnectorError(f"Personio feed for {subdomain} is not valid XML: {exc}") from exc
    jobs = []
    for pos in root.iter("position"):
        title = (pos.findtext("name") or "").strip()
        if not title:
            continue
        pid = (pos.findtext("id") or "").strip()
        sections = []
        for jd in pos.iter("jobDescription"):
            sections.append(f"{jd.findtext('name') or ''}\n{html_to_text(jd.findtext('value'))}")
        url = f"https://{subdomain}.jobs.personio.de/job/{pid}" if pid else None
        jobs.append(RawJob(
            source="personio", title=title, company=company,
            url=url, apply_url=url, location=(pos.findtext("office") or "").strip() or None,
            description="\n\n".join(sections).strip(),
            employment_type=_PERSONIO_TYPES.get((pos.findtext("employmentType") or "").strip()),
            posted_at=(pos.findtext("createdAt") or "").strip() or None,
            date_source="personio:createdAt" if pos.findtext("createdAt") else None,
            external_id=pid or None,
        ))
    return jobs


class PersonioConnector(Connector):
    name = "personio"
    access = "Public Personio XML job feed published by each company"

    def fetch(self) -> list[RawJob]:
        def one(entry):
            xml_text = self.http.get_text(
                f"https://{entry['subdomain']}.jobs.personio.de/xml", {"language": "en"})
            return parse_personio_xml(xml_text, entry["subdomain"], entry["company"])
        return _fetch_feeds(self, _entries(self.config, "companies", ("subdomain", "company")),
                            one, "Personio")


# ---------------------------------------------------------------- helpers
def _fetch_feeds(connector: Connector, entries: list[dict], fetch_one, label: str) -> list[RawJob]:
    """Read one public feed per company. A removed or broken feed (HTTP 404/429, bad XML) is
    skipped and named in connector.notes; the other companies' jobs are kept. Only when every
    feed fails does the source report an error."""
    jobs: list[RawJob] = []
    failed = 0
    for entry in entries:
        if connector.over_budget():
            connector.notes.append("time budget reached; some employer feeds not checked")
            break
        try:
            jobs.extend(fetch_one(entry))
        except (ConnectorError, OSError, ValueError) as exc:
            failed += 1
            connector.notes.append(f"{entry['company']} skipped: {str(exc) or exc.__class__.__name__}")
    connector.count("feeds_failed", failed)
    if entries and failed == len(entries):
        raise ConnectorError(f"all {label} feeds failed: " + "; ".join(connector.notes))
    return jobs


def _entries(config: dict, key: str, required: tuple[str, ...]) -> list[dict]:
    entries = config.get(key) or []
    if not entries:
        raise ConnectorError(f"No '{key}' configured")
    for e in entries:
        missing = [r for r in required if not e.get(r)]
        if missing:
            raise ConnectorError(f"Entry {e} is missing {', '.join(missing)}")
    return entries
