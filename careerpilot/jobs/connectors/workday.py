"""Workday career sites (used by Airbus, ADI, Thales, NXP, ABB ...).

Every Workday career site is powered by a public JSON endpoint that the site's own search
box calls:  POST {base}/jobs  and  GET {base}{externalPath}.  Reading it is the same as
using the site's search - no login, no scraping of pages.
Config: tenants = [{ base = "https://ag.wd3.myworkdayjobs.com/wday/cxs/ag/Airbus", company = "Airbus" }]
"""

from __future__ import annotations

import re
from datetime import date, timedelta

from careerpilot.jobs.connectors.base import Connector, ConnectorError
from careerpilot.jobs.models import RawJob, html_to_text

DEFAULT_QUERIES = ["Praktikum", "Internship", "Masterarbeit", "Master Thesis", "Abschlussarbeit", "Intern"]
_COUNTRY_CODES = {"germany": "DE", "deutschland": "DE", "austria": "AT", "switzerland": "CH",
                  "netherlands": "NL", "france": "FR", "belgium": "BE", "italy": "IT",
                  "spain": "ES", "poland": "PL", "sweden": "SE", "denmark": "DK"}


def posted_date(label: str | None, today: date | None = None) -> str | None:
    """'Posted Today' / 'Posted 3 Days Ago' -> ISO date; '30+ days' -> None (unknown)."""
    if not label:
        return None
    today = today or date.today()
    low = label.lower()
    if "today" in low:
        return today.isoformat()
    if "yesterday" in low:
        return (today - timedelta(days=1)).isoformat()
    m = re.search(r"(\d+)\+?\s*day", low)
    if m and "+" not in low:
        return (today - timedelta(days=int(m.group(1)))).isoformat()
    return None


def germany_facet(facets: list, wanted: str = "germany") -> dict:
    """appliedFacets for 'country = Germany' if the site offers such a filter, else {}."""
    for facet in facets or []:
        param = facet.get("facetParameter") or ""
        if "country" not in param.lower():
            continue
        for value in facet.get("values") or []:
            if (value.get("descriptor") or "").strip().lower() == wanted and value.get("id"):
                return {param: [value["id"]]}
    return {}


MAX_CONSECUTIVE_FAILURES = 3      # detail requests failing in a row before a tenant is abandoned


class WorkdayConnector(Connector):
    name = "workday"
    access = "Public Workday career-site JSON endpoint (the one the site's own search uses)"

    def __init__(self, http, config: dict, relevant=None):
        super().__init__(http, config)
        self.relevant = relevant or (lambda job: True)

    def _search(self, base: str, company: str, query: str, facets: dict) -> list[RawJob]:
        jobs, offset = [], 0
        for _ in range(int(self.config.get("max_pages", 3))):
            if self.over_budget():
                break
            data = self.http.post_json(base + "/jobs", {"appliedFacets": facets, "limit": 20,
                                                        "offset": offset, "searchText": query})
            page = data.get("jobPostings") or []
            for p in page:
                title, path = p.get("title"), p.get("externalPath")
                if not title or not path:
                    continue
                posted = posted_date(p.get("postedOn"))
                jobs.append(RawJob(
                    source="workday", title=title, company=company,
                    location=p.get("locationsText"), url=None, external_id=path,
                    posted_at=posted,
                    date_source="workday:postedOn(relative label)" if posted else None))
            offset += 20
            if len(page) < 20 or offset >= int(data.get("total") or 0):
                break
        return jobs

    def _fetch_tenant(self, t: dict, found: dict[str, RawJob]) -> None:
        base, company = t["base"].rstrip("/"), t["company"]
        facets = dict(t.get("facets") or {})
        if not facets:
            first = self.http.post_json(base + "/jobs", {"appliedFacets": {}, "limit": 1,
                                                         "offset": 0, "searchText": ""})
            facets = germany_facet(first.get("facets") or [])
        for query in t.get("queries") or self.config.get("queries") or DEFAULT_QUERIES:
            if self.over_budget():
                break
            for job in self._search(base, company, query, facets):
                found.setdefault(f"{base}{job.external_id}", job)
        failures = 0
        for key, job in list(found.items()):
            if not key.startswith(base) or job.description or not self.relevant(job):
                continue
            if self.over_budget():
                self.count("details_not_fetched")
                continue
            try:
                detail = self.http.get_json(base + job.external_id).get("jobPostingInfo") or {}
            except (OSError, ValueError):
                self.count("details_failed")          # job kept; scored on its title
                failures += 1
                if failures >= MAX_CONSECUTIVE_FAILURES:
                    raise ConnectorError(f"{failures} detail requests failed in a row")
                continue
            failures = 0
            job.description = html_to_text(detail.get("jobDescription"))
            job.url = job.apply_url = detail.get("externalUrl") or job.url
            job.location = detail.get("location") or job.location
            country = ((detail.get("country") or {}).get("descriptor") or "").lower()
            job.country = _COUNTRY_CODES.get(country)

    def fetch(self) -> list[RawJob]:
        tenants = self.config.get("tenants") or []
        if not tenants:
            raise ConnectorError("No 'tenants' configured")
        found: dict[str, RawJob] = {}
        failed: list[str] = []
        for t in tenants:
            if self.over_budget():
                self.notes.append(f"time budget reached; {len(tenants) - len(failed)} "
                                  "tenants not all searched")
                break
            try:
                self._fetch_tenant(t, found)
            except (ConnectorError, OSError, ValueError) as exc:
                # one failing employer must not discard the others (jobs already found stay)
                failed.append(t["company"])
                self.notes.append(f"{t['company']} skipped: {str(exc) or exc.__class__.__name__}")
        if self.over_budget() and not any("time budget" in n for n in self.notes):
            self.notes.append("time budget reached; tenant searches or job details incomplete")
        self.count("tenants_failed", len(failed))
        if failed and len(failed) == len(tenants) and not found:
            raise ConnectorError("all tenants failed: " + "; ".join(self.notes))
        return list(found.values())
