"""Is a posting still open? Checked against the EMPLOYER'S OWN system before any CV is tailored.

Verdicts:
  live     - the employer's official feed/API currently lists the posting
  closed   - the employer's system says it is inactive / no longer lists it
  unknown  - no official employer check is possible (e.g. site blocks automated access);
             the user must open the employer page before we tailor anything

A job-board listing (Bundesagentur) alone is never treated as proof that a job is open.
Only official, documented feeds/APIs are used; nothing is scraped and no block is bypassed.
"""

from __future__ import annotations

import base64
import html
import json
import re
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass

UA = {"User-Agent": "CareerPilot/1.0 (personal job search)"}
BA_KEY = {"X-API-Key": "jobboerse-jobsuche"}


@dataclass
class Liveness:
    verdict: str          # live | closed | unknown
    evidence: str
    apply_url: str | None = None


def _get(url: str, headers: dict | None = None, opener=None) -> tuple[int, bytes]:
    req = urllib.request.Request(url, headers={**UA, **(headers or {})})
    try:
        resp = (opener or urllib.request.urlopen)(req, timeout=30)
        return resp.status, resp.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read() if exc.fp else b""
    except urllib.error.URLError as exc:
        return 0, str(exc).encode()


def _norm(text: str) -> str:
    text = re.sub(r"\((?:[mwfdx]/?){2,4}(?:/div\.?)?\)|\(w/m/div\.?\)", " ", text or "", flags=re.I)
    return re.sub(r"[^a-z0-9äöüß]+", " ", text.lower()).strip()


def _smartrecruiters(job, opener) -> Liveness:
    m = re.search(r"smartrecruiters\.com/([^/]+)/", job["url"] or "")
    company = m.group(1) if m else "BoschGroup"
    status, body = _get(f"https://api.smartrecruiters.com/v1/companies/{company}/postings/"
                        f"{job['external_id']}", opener=opener)
    if status != 200:
        return Liveness("closed", f"SmartRecruiters {company}: HTTP {status} for this posting")
    data = json.loads(body or b"{}")
    if data.get("active") is False:
        return Liveness("closed", f"SmartRecruiters {company}: posting marked inactive")
    return Liveness("live", f"SmartRecruiters {company}: posting active", data.get("applyUrl"))


_SR_INDEX: dict[str, list] = {}


def _sr_index(company: str, opener) -> list | None:
    """All of a company's current SmartRecruiters postings in Germany (cached per run)."""
    if company in _SR_INDEX:
        return _SR_INDEX[company]
    items, offset = [], 0
    while offset < 5000:
        status, body = _get(f"https://api.smartrecruiters.com/v1/companies/{company}/postings"
                            f"?country=de&limit=100&offset={offset}", opener=opener)
        if status != 200:
            return None
        page = json.loads(body).get("content", [])
        items += page
        if len(page) < 100:
            break
        offset += 100
    _SR_INDEX[company] = items
    return items


def _sr_search(company: str, title: str, opener, ref: str | None = None) -> Liveness:
    items = _sr_index(company, opener)
    if items is None:
        return Liveness("unknown", f"SmartRecruiters {company} list not reachable")
    want = _norm(title)
    for p in items:
        if (ref and (p.get("refNumber") or "").upper() == ref.upper()) or                 _norm(p.get("name", "")) == want:
            return Liveness("live", f"Listed on {company}'s career site (ref {p.get('refNumber')})",
                            f"https://jobs.smartrecruiters.com/{company}/{p['id']}")
    return Liveness("closed", f"Not among {company}'s {len(items)} current postings in Germany")


def _bmw_rss(title: str, opener) -> Liveness:
    words = sorted(_norm(title).split(), key=len, reverse=True)
    q = urllib.parse.quote(words[0] if words else title)     # BMW's feed: one keyword works
    status, body = _get(f"https://jobs.bmwgroup.com/services/rss/job/?locale=de_DE&keywords={q}",
                        opener=opener)
    if status != 200:
        return Liveness("unknown", f"BMW job feed not reachable (HTTP {status})")
    want = _norm(title)
    for item in re.findall(r"<item>(.*?)</item>", body.decode("utf-8", "replace"), re.S):
        t = re.sub(r"<!\[CDATA\[|\]\]>", "", re.search(r"<title>(.*?)</title>", item, re.S)
                   .group(1))
        t = html.unescape(t).strip()
        if _norm(re.sub(r"\s*\([^()]*,\s*[A-Z]{2},\s*[A-Z]{2}[^()]*\)\s*$", "", t)) == want:
            link = re.search(r"<link>(.*?)</link>", item, re.S).group(1).strip()
            return Liveness("live", "Listed in BMW's official job feed", link.split("?")[0])
    return Liveness("closed", "Not listed in BMW's official job feed any more")


def _greenhouse(job, boards: dict, opener) -> Liveness:
    token = boards.get(job["company"])
    if not token:
        return Liveness("unknown", "Greenhouse board token unknown for this company")
    status, _ = _get(f"https://boards-api.greenhouse.io/v1/boards/{token}/jobs/"
                     f"{job['external_id']}", opener=opener)
    if status == 200:
        return Liveness("live", f"Greenhouse board '{token}': posting open", job["url"])
    return Liveness("closed", f"Greenhouse board '{token}': HTTP {status}")


def _personio(job, opener) -> Liveness:
    m = re.search(r"https://([^.]+)\.jobs\.personio\.de", job["url"] or "")
    if not m:
        return Liveness("unknown", "Personio subdomain unknown")
    status, body = _get(f"https://{m.group(1)}.jobs.personio.de/xml", opener=opener)
    if status != 200:
        return Liveness("unknown", f"Personio feed not reachable (HTTP {status})")
    if f"<id>{job['external_id']}</id>" in body.decode("utf-8", "replace"):
        return Liveness("live", f"Listed in {m.group(1)}'s Personio feed", job["url"])
    return Liveness("closed", f"No longer in {m.group(1)}'s Personio feed")


def _bundesagentur(job, opener) -> Liveness:
    ref = base64.b64encode(job["external_id"].encode()).decode()
    status, body = _get("https://rest.arbeitsagentur.de/jobboerse/jobsuche-service/pc/v4/"
                        f"jobdetails/{ref}", BA_KEY, opener)
    data = json.loads(body or b"{}") if status == 200 else {}
    if not data.get("stellenangebotsTitel"):
        return Liveness("closed", "No longer listed on the Bundesagentur job board")
    company = (job["company"] or "").lower()
    if "bmw" in company:
        return _bmw_rss(job["title"], opener)
    if "bosch" in company:
        m = re.search(r"REF\w+", job["external_id"] or "")
        return _sr_search("BoschGroup", job["title"], opener, m.group(0) if m else None)
    if "continental" in company:
        return _sr_search("Continental", job["title"], opener)
    return Liveness("unknown", "Still on the Bundesagentur job board, but the employer's own "
                    "site cannot be checked automatically - open the employer page first",
                    data.get("externeUrl"))


def check_live(job, greenhouse_boards: dict | None = None, opener=None) -> Liveness:
    src = (job["source"] or "").lower()
    if src.startswith("smartrecruiters"):
        return _smartrecruiters(job, opener)
    if src.startswith("greenhouse"):
        return _greenhouse(job, greenhouse_boards or {}, opener)
    if src.startswith("personio"):
        return _personio(job, opener)
    if src.startswith("bundesagentur"):
        return _bundesagentur(job, opener)
    return Liveness("unknown", f"No official live check for source '{job['source']}' - "
                    "open the employer page first")
