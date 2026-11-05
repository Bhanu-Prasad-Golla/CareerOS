"""Bundesagentur für Arbeit - Jobsuche API (Germany's federal job board).

Access: the public REST API behind the official Jobsuche web app, documented at
https://jobsuche.api.bund.dev/ (spec: github.com/bundesAPI/jobsuche-api) with the
public client ID 'jobboerse-jobsuche'. Format verified live on 2026-11-03:

    search : GET /pc/v6/jobs            -> {"ergebnisliste": [...], "maxErgebnisse": n}
    details: GET /pc/v4/jobdetails/{base64(referenznummer)}
             -> full text in "stellenangebotsBeschreibung"

Details are fetched only for jobs that pass the relevance filter, to keep the
number of requests low.
"""

from __future__ import annotations

import base64
import re

from careerpilot.jobs.connectors.base import Connector, ConnectorError
from careerpilot.jobs.models import RawJob, classify_job_type

BASE_URL = "https://rest.arbeitsagentur.de/jobboerse/jobsuche-service"
SEARCH_URL = BASE_URL + "/pc/v6/jobs"
DETAILS_URL = BASE_URL + "/pc/v4/jobdetails/{code}"
PUBLIC_CLIENT_KEY = "jobboerse-jobsuche"
OFFER_TYPES = {"job": 1, "internship_trainee": 34}
PAGE_URL = "https://www.arbeitsagentur.de/jobsuche/jobdetail/{ref}"


def _location(item: dict) -> tuple[str | None, str | None]:
    places = item.get("stellenlokationen") or []
    if not places:
        return None, None
    addr = places[0].get("adresse") or {}
    region = (addr.get("region") or "").replace("_", "-").title() or None
    parts = [addr.get("ort"), region]
    text = ", ".join(p for p in parts if p) or None
    if text and len(places) > 1:
        text += f" (+{len(places) - 1} more)"
    return text, addr.get("land")


def _employment(item: dict) -> str | None:
    hours = []
    if item.get("arbeitszeitVollzeit"):
        hours.append("full-time")
    if any(item.get(k) for k in ("arbeitszeitTeilzeitFlexibel", "arbeitszeitTeilzeitVormittag",
                                 "arbeitszeitTeilzeitNachmittag", "arbeitszeitTeilzeitAbend")):
        hours.append("part-time")
    label = ", ".join([item.get("stellenangebotsart") or "", *hours]).strip(", ")
    return label or None


def _job_type(item: dict, title: str) -> str:
    job_type = classify_job_type(title)
    if (job_type == "full_time" and item.get("stellenangebotsart") == "PRAKTIKUM_TRAINEE"
            and not re.search(r"(?i)trainee", title)):
        return "internship"
    return job_type


def _republished(item: dict) -> str | None:
    """Current publication period start, if later than the first publication (= repost)."""
    first = item.get("datumErsteVeroeffentlichung")
    current = (item.get("veroeffentlichungszeitraum") or {}).get("von")
    return current if first and current and current[:10] > first[:10] else None


def parse_bundesagentur(data: dict) -> list[RawJob]:
    jobs = []
    for item in data.get("ergebnisliste") or []:
        ref = item.get("referenznummer")
        title = item.get("stellenangebotsTitel")
        company = item.get("firma")
        if not (ref and title and company):
            continue
        location, country = _location(item)
        jobs.append(RawJob(
            source="bundesagentur", title=title, company=company,
            url=PAGE_URL.format(ref=ref), location=location, country=country,
            employment_type=_employment(item),
            posted_at=item.get("datumErsteVeroeffentlichung") or None,
            date_source="bundesagentur:datumErsteVeroeffentlichung"
            if item.get("datumErsteVeroeffentlichung") else None,
            source_updated_at=item.get("aenderungsdatum"),       # naive => Europe/Berlin
            republished_at=_republished(item),
            external_id=ref, job_type=_job_type(item, title),
        ))
    return jobs


def is_specific_url(url: str | None) -> bool:
    """True for a link to a specific page; False for bare homepages like www.example.de."""
    if not url or not re.match(r"(?i)https?://", url):
        return False
    host_and_path = re.sub(r"(?i)^https?://", "", url).split("?")[0]
    host, _, path = host_and_path.partition("/")
    return bool(path.strip("/")) and "arbeitsagentur.de" not in host.lower()


def apply_details(job: RawJob, detail: dict) -> RawJob:
    job.description = (detail.get("stellenangebotsBeschreibung") or "").strip()
    partner = detail.get("allianzpartnerUrl")
    if is_specific_url(partner):          # employer's own posting page
        job.apply_url = partner
    return job


class BundesagenturConnector(Connector):
    name = "bundesagentur"
    access = "Public Jobsuche REST API (documented at jobsuche.api.bund.dev)"

    def __init__(self, http, config: dict, relevant=None):
        super().__init__(http, config)
        self.relevant = relevant or (lambda job: True)
        self.headers = {"X-API-Key": PUBLIC_CLIENT_KEY}

    def searches(self) -> list[dict]:
        """All search requests: nationwide keywords, city searches, employer watch."""
        cfg = self.config
        common = {"veroeffentlichtseit": cfg.get("published_within_days", 30),
                  "size": cfg.get("page_size", 50), "page": 1}
        out = []
        for query in cfg.get("generated_queries") or []:    # skill-based planner
            out.append({**common, "was": query, "wo": cfg.get("where", "Deutschland")})
        for query in cfg.get("queries") or []:
            for offer in cfg.get("offer_types") or list(OFFER_TYPES):
                out.append({**common, "was": query, "wo": cfg.get("where", "Deutschland"),
                            "angebotsart": OFFER_TYPES[offer]})
        city = cfg.get("city_search") or {}
        for wo in city.get("cities") or []:
            for query in city.get("queries") or []:
                out.append({**common, "was": query, "wo": wo,
                            "umkreis": city.get("radius_km", 50)})
        watched = [{"name": n} for n in cfg.get("watch_employers") or []]
        for emp in (cfg.get("employers") or []) + watched:
            for query in emp.get("queries") or cfg.get("employer_queries") or [""]:
                params = {**common, "arbeitgeber": emp["name"]}
                if query:
                    params["was"] = query
                out.append(params)
        return out

    def fetch(self) -> list[RawJob]:
        searches = self.searches()
        if not searches:
            raise ConnectorError("No queries, city_search or employers configured")
        found: dict[str, RawJob] = {}
        for params in searches:
            data = self.http.get_json(SEARCH_URL, params, headers=self.headers)
            label = params.get("was") or ""
            if params.get("arbeitgeber"):
                label = f"employer:{params['arbeitgeber']}" + (f" {label}" if label else "")
            for job in parse_bundesagentur(data):
                job.query = label
                found.setdefault(job.external_id, job)   # same job from several searches
        jobs = []
        for job in found.values():
            if not self.relevant(job):
                jobs.append(job)              # discovery filters it out; no detail request
                continue
            code = base64.b64encode(job.external_id.encode()).decode()
            try:
                detail = self.http.get_json(DETAILS_URL.format(code=code), headers=self.headers)
                apply_details(job, detail)
            except (OSError, ValueError):
                pass                          # keep the job; it is scored on its title
            jobs.append(job)
        return jobs
