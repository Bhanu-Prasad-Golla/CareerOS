"""Adzuna job search API - Germany plus several other European countries.

Access: official developer API (https://developer.adzuna.com/), free key.
Terms reviewed 2026-11-03 (developer.adzuna.com/docs/terms_of_service):
- personal job search is a permitted use; quotas are shown in the account
- listings must be attributed to Adzuna with a link to the local Adzuna site
- on termination all Adzuna data must be removed (`careerpilot remove-source adzuna`)
Keys come from environment variables, never from files in the project:
    CAREERPILOT_ADZUNA_APP_ID, CAREERPILOT_ADZUNA_APP_KEY
Descriptions are short snippets, so skill matching is less complete.
"""

from __future__ import annotations

import os

from careerpilot.jobs.connectors.base import Connector, ConnectorError
from careerpilot.jobs.models import RawJob, html_to_text

API_URL = "https://api.adzuna.com/v1/api/jobs/{country}/search/1"


def parse_adzuna(data: dict, country: str) -> list[RawJob]:
    jobs = []
    for item in data.get("results") or []:
        title = item.get("title")
        company = (item.get("company") or {}).get("display_name")
        if not (title and company):
            continue
        jobs.append(RawJob(
            source="adzuna", title=html_to_text(title), company=company,
            url=item.get("redirect_url"),
            location=(item.get("location") or {}).get("display_name"),
            country=country.upper(),
            description=html_to_text(item.get("description")),
            employment_type=item.get("contract_time"),
            posted_at=item.get("created") or None,
            date_source="adzuna:created" if item.get("created") else None,
            external_id=str(item.get("id")) if item.get("id") else None,
        ))
    return jobs


class AdzunaConnector(Connector):
    name = "adzuna"
    access = "Official Adzuna developer API (free key, environment variables)"

    def fetch(self) -> list[RawJob]:
        app_id = os.environ.get("CAREERPILOT_ADZUNA_APP_ID")
        app_key = os.environ.get("CAREERPILOT_ADZUNA_APP_KEY")
        if not (app_id and app_key):
            raise ConnectorError("Adzuna keys missing: set CAREERPILOT_ADZUNA_APP_ID and "
                                 "CAREERPILOT_ADZUNA_APP_KEY")
        jobs: list[RawJob] = []
        budget = int(self.config.get("max_requests_per_run", 30))  # stay well inside quota
        pairs = [(c, q) for c in self.config.get("countries") or ["de"]
                 for q in self.config.get("queries") or []]
        for country, query in pairs[:budget]:
            params = {"app_id": app_id, "app_key": app_key, "what": query,
                      "results_per_page": self.config.get("page_size", 50),
                      "max_days_old": self.config.get("published_within_days", 30),
                      "content-type": "application/json"}
            data = self.http.get_json(API_URL.format(country=country.lower()), params)
            jobs.extend(parse_adzuna(data, country))
        return jobs


ATTRIBUTION = {"de": "https://www.adzuna.de", "at": "https://www.adzuna.at",
               "nl": "https://www.adzuna.nl", "fr": "https://www.adzuna.fr",
               "it": "https://www.adzuna.it", "es": "https://www.adzuna.es",
               "pl": "https://www.adzuna.pl", "be": "https://www.adzuna.be",
               "ch": "https://www.adzuna.ch"}
