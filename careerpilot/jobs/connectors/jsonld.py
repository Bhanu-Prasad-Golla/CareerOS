"""Career pages that publish their openings as schema.org JobPosting markup (JSON-LD).

Search engines read this markup; so does this connector. It fetches only the careers page
URLs listed in config (found by `careers-find`), only where robots.txt allows, and only
reads the markup that is on that page - it does not crawl further.
"""

from __future__ import annotations

import json
import re

from careerpilot.jobs.connectors.base import Connector, ConnectorError
from careerpilot.jobs.models import RawJob, html_to_text

_SCRIPT_RE = re.compile(r'<script[^>]+type=["\']application/ld\+json["\'][^>]*>(.*?)</script>', re.I | re.S)


def _postings(node):
    """Yield every JobPosting object in a decoded JSON-LD value (lists, @graph, nesting)."""
    if isinstance(node, list):
        for item in node:
            yield from _postings(item)
    elif isinstance(node, dict):
        kind = node.get("@type")
        if kind == "JobPosting" or (isinstance(kind, list) and "JobPosting" in kind):
            yield node
        for key in ("@graph", "itemListElement", "item"):
            if key in node:
                yield from _postings(node[key])


def parse_jsonld_jobs(html: str, page_url: str, company: str) -> list[RawJob]:
    jobs = []
    for block in _SCRIPT_RE.findall(html):
        try:
            data = json.loads(block.strip())
        except ValueError:
            continue
        for p in _postings(data):
            title = (p.get("title") or "").strip()
            if not title:
                continue
            loc = p.get("jobLocation")
            if isinstance(loc, list):
                loc = loc[0] if loc else None
            addr = (loc or {}).get("address") or {} if isinstance(loc, dict) else {}
            if isinstance(addr, str):
                addr = {"addressLocality": addr}
            def _s(v):
                if isinstance(v, list):
                    v = next((i for i in v if isinstance(i, str) and i), None)
                return v if isinstance(v, str) else None
            location = ", ".join(x for x in (_s(addr.get("addressLocality")), _s(addr.get("addressRegion"))) if x) or None
            country = addr.get("addressCountry")
            if isinstance(country, list):
                country = country[0] if country else None
            if isinstance(country, dict):
                country = country.get("name")
            org = p.get("hiringOrganization")
            url = p.get("url") or page_url
            ident = p.get("identifier")
            ident = ident.get("value") if isinstance(ident, dict) else ident
            jobs.append(RawJob(
                source="jsonld", title=title,
                company=(org.get("name") if isinstance(org, dict) else None) or company,
                url=url, apply_url=url, location=location,
                country=(country or "").upper() if isinstance(country, str) and len(country) == 2 else None,
                description=html_to_text(p.get("description")),
                employment_type=(p.get("employmentType") if isinstance(p.get("employmentType"), str) else None),
                posted_at=p.get("datePosted"), deadline=p.get("validThrough"),
                date_source="jsonld:datePosted" if p.get("datePosted") else None,
                external_id=str(ident) if ident else url))
    return jobs


class JsonLdConnector(Connector):
    name = "jsonld"
    access = "schema.org JobPosting markup on the company's own careers page (robots.txt respected)"

    def fetch(self) -> list[RawJob]:
        pages = self.config.get("pages") or []
        if not pages:
            raise ConnectorError("No 'pages' configured")
        jobs: list[RawJob] = []
        for entry in pages:
            if not self.http.robots_allowed(entry["url"]):
                continue                       # not allowed => skip this company, no error
            jobs.extend(parse_jsonld_jobs(self.http.get_text(entry["url"]), entry["url"],
                                          entry["company"]))
        return jobs
