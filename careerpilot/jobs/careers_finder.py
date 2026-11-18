"""Careers-page finder: for every company in a list, find its official careers page and
the applicant-tracking system behind it, so the regular search can read the openings.

What it does (and does not do)
- reads only PUBLIC pages of the company's own website, at most a handful per company
- obeys robots.txt for every web page (cannot read it => does not fetch); documented
  job APIs (Greenhouse, Lever, SmartRecruiters, Personio, Workday) are read like the
  existing connectors do
- never visits LinkedIn, Indeed, StepStone, Xing, Glassdoor or similar job/social sites
- polite: one request per second and a half per host, small timeouts, size caps
- stops at anything that needs a login or CAPTCHA - it just records "no access"
- guesses nothing silently: every result says how it was found and how sure it is

Result per company (saved in private/company_targets/careers_sources.json):
    name, website, careers_url, platform, config, jobs_seen, confidence, note, checked_at
confidence: verified (the platform's job API answered) | detected (platform recognised, not
verified or no connector) | page (careers page found, no feed) | none (nothing found)
"""

from __future__ import annotations

import copy
import http.client
import json
import re
import threading
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
import urllib.robotparser
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from careerpilot.jobs.connectors.http import USER_AGENT

# Sites the finder must never fetch (terms of use / user's rules).
BLOCKED_HOSTS = ("linkedin.", "indeed.", "stepstone.", "xing.", "glassdoor.", "kununu.",
                 "monster.", "facebook.", "instagram.", "youtube.", "twitter.", "x.com",
                 "tiktok.", "whatsapp.")

LEGAL = {"gmbh", "ag", "se", "kg", "mbh", "co", "kgaa", "ug", "ohg", "gbr", "ev", "inc", "ltd",
         "llc", "bv", "nv", "sa", "sas", "srl", "plc", "und", "the", "of"}
GENERIC = LEGAL | {"deutschland", "germany", "group", "gruppe", "holding", "technologies",
                   "technology", "technologie", "systems", "system", "electronics",
                   "electronic", "engineering", "solutions", "international", "europe",
                   "automotive", "industries", "industrie", "service", "services",
                   "company", "gesellschaft", "werke", "werk"}

SUPPORTED = {"greenhouse", "lever", "smartrecruiters", "personio", "workday", "jsonld"}
STALE_AFTER_DAYS = 30


# ---------------------------------------------------------------- names
def _fold(text: str) -> str:
    text = text.lower().replace("ä", "ae").replace("ö", "oe").replace("ü", "ue").replace("ß", "ss")
    text = unicodedata.normalize("NFKD", text)
    return "".join(c for c in text if not unicodedata.combining(c))


def name_tokens(name: str) -> list[str]:
    s = _fold(re.sub(r"\(.*?\)", " ", name)).replace("&", " ")
    return [t for t in re.split(r"[^a-z0-9]+", s) if t]


def distinct_tokens(name: str) -> list[str]:
    return [t for t in name_tokens(name)
            if t not in GENERIC and len(t) >= 2 and not t.isdigit()]


def slug_variants(name: str) -> list[str]:
    """Likely domain labels / ATS slugs for a company name (at most 4)."""
    dist = distinct_tokens(name)
    toks = [t for t in name_tokens(name) if t not in LEGAL]
    out: list[str] = []

    def add(s: str):
        if len(s) >= 3 and s not in out:
            out.append(s)

    add("".join(dist))
    add("-".join(dist))
    add("".join(toks))
    if dist and len(dist[0]) >= 4:
        add(dist[0])
    return out[:4]


# ---------------------------------------------------------------- polite fetching
@dataclass
class Page:
    url: str
    text: str


class PoliteFetcher:
    """HTTP for the finder. Thread-safe; one request per `min_interval` per host."""

    def __init__(self, min_interval: float = 1.5, timeout: float = 10.0,
                 max_bytes: int = 1_500_000):
        self.min_interval = min_interval
        self.timeout = timeout
        self.max_bytes = max_bytes
        self._guard = threading.Lock()
        self._host_locks: dict[str, threading.Lock] = {}
        self._last: dict[str, float] = {}
        self._robots: dict[str, urllib.robotparser.RobotFileParser | None] = {}
        self.requests = 0

    @staticmethod
    def blocked(url: str) -> bool:
        host = urllib.parse.urlsplit(url).netloc.lower()
        return any(b in host for b in BLOCKED_HOSTS) or not url.startswith(("http://", "https://"))

    def _throttle(self, host: str) -> None:
        with self._guard:
            lock = self._host_locks.setdefault(host, threading.Lock())
        with lock:
            wait = self._last.get(host, 0.0) + self.min_interval - time.monotonic()
            if wait > 0:
                time.sleep(wait)
            self._last[host] = time.monotonic()

    def _open(self, url: str, data: bytes | None = None, headers: dict | None = None
              ) -> tuple[int | None, str, str]:
        """(status, final_url, text); status None = network error."""
        host = urllib.parse.urlsplit(url).netloc.lower()
        self._throttle(host)
        self.requests += 1
        req = urllib.request.Request(url, data=data, headers={"User-Agent": USER_AGENT,
                                                              **(headers or {})})
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                charset = resp.headers.get_content_charset() or "utf-8"
                body = resp.read(self.max_bytes).decode(charset, errors="replace")
                return resp.status, resp.geturl(), body
        except urllib.error.HTTPError as exc:
            return exc.code, url, ""
        except (OSError, ValueError, http.client.HTTPException, UnicodeError):
            return None, url, ""

    def robots_allowed(self, url: str) -> bool:
        parts = urllib.parse.urlsplit(url)
        root = f"{parts.scheme}://{parts.netloc}"
        with self._guard:
            known = root in self._robots
            parser = self._robots.get(root)
        if not known:
            status, _, text = self._open(root + "/robots.txt")
            if status == 200:
                parser = urllib.robotparser.RobotFileParser()
                parser.parse(text.splitlines())
            elif status in (404, 410):
                parser = urllib.robotparser.RobotFileParser()
                parser.parse([])                       # no robots.txt => everything allowed
            else:
                parser = None                          # 401/403/5xx/unreadable => do not fetch
            with self._guard:
                self._robots[root] = parser
        return bool(parser and parser.can_fetch(USER_AGENT, url))

    def get_page(self, url: str) -> Page | None:
        if self.blocked(url) or not self.robots_allowed(url):
            return None
        status, final, text = self._open(url, headers={"Accept": "text/html,*/*;q=0.5"})
        if status != 200 or self.blocked(final):
            return None
        return Page(final, text)

    def get_json(self, url: str):
        """Documented job APIs (meant for programs): no robots check, like the connectors."""
        if self.blocked(url):
            return None
        status, _, text = self._open(url, headers={"Accept": "application/json"})
        if status != 200:
            return None
        try:
            return json.loads(text)
        except ValueError:
            return None

    def get_text(self, url: str) -> str | None:
        status, _, text = self._open(url)
        return text if status == 200 else None

    def post_json(self, url: str, body: dict):
        data = json.dumps(body).encode()
        status, _, text = self._open(url, data=data, headers={
            "Content-Type": "application/json", "Accept": "application/json"})
        if status != 200:
            return None
        try:
            return json.loads(text)
        except ValueError:
            return None


# ---------------------------------------------------------------- recognising platforms
_SLUG = r"([A-Za-z0-9][\w.-]*)"
PLATFORM_PATTERNS: list[tuple[str, re.Pattern]] = [
    ("workday", re.compile(r"https?://([\w-]+)\.(wd\d+)\.myworkdayjobs\.com/(?:[a-z]{2}-[A-Z]{2}/)?([\w-]+)", re.I)),
    ("greenhouse", re.compile(r"(?:boards|job-boards)(?:-api)?\.(?:eu\.)?greenhouse\.io/(?:embed/job_board\?for=|v1/boards/)?" + _SLUG, re.I)),
    ("lever", re.compile(r"jobs\.(?:eu\.)?lever\.co/" + _SLUG, re.I)),
    ("smartrecruiters", re.compile(r"(?:jobs|careers)\.smartrecruiters\.com/" + _SLUG, re.I)),
    ("personio", re.compile(r"([A-Za-z0-9-]+)\.jobs\.personio\.(?:de|com)", re.I)),
    ("workable", re.compile(r"apply\.workable\.com/" + _SLUG, re.I)),
    ("recruitee", re.compile(r"([A-Za-z0-9-]+)\.recruitee\.com", re.I)),
    ("successfactors", re.compile(r"(career\d*\.successfactors\.(?:eu|com)/[^\s\"'<>]*company=([\w-]+))", re.I)),
    ("join", re.compile(r"join\.com/companies/" + _SLUG, re.I)),
    ("softgarden", re.compile(r"([A-Za-z0-9-]+)\.softgarden\.io", re.I)),
    ("teamtailor", re.compile(r"([A-Za-z0-9-]+)\.teamtailor\.com", re.I)),
]
_NOT_A_SLUG = {"embed", "www", "api", "v1", "jobs", "careers", "boards", "static", "assets"}
JSONLD_RE = re.compile(r'"@type"\s*:\s*"JobPosting"', re.I)


def detect_platform(text: str) -> tuple[str, dict] | None:
    """First recognised applicant-tracking system in a page's HTML or a URL."""
    for platform, pattern in PLATFORM_PATTERNS:
        for m in pattern.finditer(text):
            if platform == "workday":
                tenant, wd, site = m.group(1), m.group(2), m.group(3)
                if site.lower() in _NOT_A_SLUG or tenant.lower() in ("www", "impl"):
                    continue
                return platform, {"base": f"https://{tenant}.{wd}.myworkdayjobs.com/wday/cxs/{tenant}/{site}"}
            if platform == "successfactors":
                return platform, {"company": m.group(2)}
            slug = m.group(1).strip(".-/").lower()
            if slug in _NOT_A_SLUG or len(slug) < 2:
                continue
            key = {"greenhouse": "token", "lever": "site", "smartrecruiters": "id",
                   "personio": "subdomain"}.get(platform, "id")
            return platform, {key: m.group(1)}
    return None


def count_jsonld_jobs(text: str) -> int:
    return len(JSONLD_RE.findall(text))


# ---------------------------------------------------------------- the finder
_CAREER_RE = re.compile(r"karriere|career|\bjobs?\b|stellen|jobboerse|jobbörse|bewerb|join[- ]us|work[- ]with[- ]us", re.I)
_ANCHOR_RE = re.compile(r'<a\b[^>]*?href=["\']([^"\']+)["\'][^>]*>(.*?)</a>', re.I | re.S)
_TAG_RE = re.compile(r"<[^>]+>")
_PARKED_RE = re.compile(r"domain (?:is )?for sale|domain zu verkaufen|buy this domain|domain kaufen|"
                        r"this domain (?:is|may be) |hugedomains|sedo\.com|dan\.com|domain parking|"
                        r"parked (?:domain|free)", re.I)
_FALLBACK_PATHS = ("/karriere", "/jobs", "/careers", "/de/karriere", "/unternehmen/karriere")


def _title(html: str) -> str:
    m = re.search(r"<title[^>]*>(.*?)</title>", html, re.I | re.S)
    return _fold(_TAG_RE.sub(" ", m.group(1))) if m else ""


def verify_site(name: str, page: Page) -> bool:
    """Does this web page really belong to the company? (name tokens in host/title)"""
    dist = distinct_tokens(name)
    if not dist:
        return False
    host = _fold(urllib.parse.urlsplit(page.url).netloc)
    head = _title(page.text) + " " + _fold(" ".join(
        re.findall(r'property=["\']og:site_name["\'][^>]*content=["\']([^"\']+)', page.text, re.I)))
    body = _fold(_TAG_RE.sub(" ", page.text[:12000]))
    if _PARKED_RE.search(head + " " + body):
        return False                                   # parked / for-sale domain
    content = head + " " + body
    first = dist[0]
    if first not in content or (first not in host and first not in head):
        return False                                   # the name must be on the page itself
    return len(dist) == 1 or dist[1] in content


class CareersFinder:
    def __init__(self, fetcher):
        self.f = fetcher

    # ---- 1. the company website
    def find_website(self, name: str) -> Page | None:
        tries = 0
        for slug in slug_variants(name)[:3]:
            for tld in (".de", ".com"):
                if tries >= 5:
                    return None
                tries += 1
                page = self.f.get_page(f"https://www.{slug}{tld}/")
                if page and verify_site(name, page):
                    return page
        return None

    # ---- 2. careers links on the homepage
    @staticmethod
    def career_links(home: Page) -> list[str]:
        scored: dict[str, int] = {}
        for href, label in _ANCHOR_RE.findall(home.text):
            if href.startswith(("mailto:", "javascript:", "#", "tel:")):
                continue
            url = urllib.parse.urljoin(home.url, href.strip()).split("#")[0]
            text = _TAG_RE.sub(" ", label)
            if not (_CAREER_RE.search(url) or _CAREER_RE.search(text)):
                continue
            if PoliteFetcher.blocked(url):
                continue
            score = 1
            if detect_platform(url):
                score += 4
            if re.search(r"karriere|career", url, re.I):
                score += 2
            if re.search(r"karriere|career|jobs", text, re.I):
                score += 1
            scored[url] = max(scored.get(url, 0), score)
        return [u for u, _ in sorted(scored.items(), key=lambda kv: -kv[1])][:3]

    # ---- 3/4. identify and verify the platform
    def verify_platform(self, platform: str, config: dict) -> int | None:
        """Number of openings the platform's API returns, or None if it did not answer."""
        if platform == "greenhouse":
            data = self.f.get_json(f"https://boards-api.greenhouse.io/v1/boards/{config['token']}/jobs")
            return len(data.get("jobs") or []) if isinstance(data, dict) else None
        if platform == "lever":
            for host in ("api.lever.co", "api.eu.lever.co"):
                data = self.f.get_json(f"https://{host}/v0/postings/{config['site']}?mode=json")
                if isinstance(data, list):
                    return len(data)
            return None
        if platform == "smartrecruiters":
            data = self.f.get_json(f"https://api.smartrecruiters.com/v1/companies/{config['id']}/postings?limit=1")
            return int(data.get("totalFound") or 0) if isinstance(data, dict) and "totalFound" in data else None
        if platform == "personio":
            text = self.f.get_text(f"https://{config['subdomain']}.jobs.personio.de/xml")
            return text.count("<position>") if text and "<" in text[:200] else None
        if platform == "workday":
            data = self.f.post_json(config["base"] + "/jobs", {"appliedFacets": {}, "limit": 1,
                                                                "offset": 0, "searchText": ""})
            return int(data.get("total") or 0) if isinstance(data, dict) and "total" in data else None
        return None

    def _name_matches(self, name: str, other: str) -> bool:
        dist = distinct_tokens(name)[:2]
        folded = _fold(other)
        return bool(dist) and all(t in folded for t in dist)

    def probe_ats(self, name: str) -> tuple[str, dict] | None:
        """Greenhouse / SmartRecruiters publish the company name with their job data, so a
        guessed identifier can be checked: accepted only if the names match."""
        for slug in slug_variants(name)[:3]:
            gh = self.f.get_json(f"https://boards-api.greenhouse.io/v1/boards/{slug}")
            if isinstance(gh, dict) and gh.get("name") and self._name_matches(name, gh["name"]):
                return "greenhouse", {"token": slug}
            sr = self.f.get_json(f"https://api.smartrecruiters.com/v1/companies/{slug}/postings?limit=1")
            content = (sr or {}).get("content") if isinstance(sr, dict) else None
            if content and self._name_matches(name, ((content[0].get("company") or {}).get("name")) or ""):
                return "smartrecruiters", {"id": slug}
        return None

    def _record_platform(self, rec: dict, platform: str, config: dict, careers_url: str | None,
                         how: str = "") -> None:
        rec.update(careers_url=careers_url or rec.get("careers_url"), platform=platform, config=config)
        seen = self.verify_platform(platform, config) if platform in SUPPORTED else None
        if seen is not None:
            rec.update(jobs_seen=seen, confidence="verified", note=f"{platform} job API answered{how}")
        else:
            rec.update(confidence="detected", note=f"{platform} recognised{how}" + (
                "" if platform in SUPPORTED else " (no connector yet)"))

    def _inspect(self, url: str, rec: dict) -> tuple[Page | None, bool]:
        """Look at one URL. Returns (page, True) once a platform or feed was recorded."""
        hit = detect_platform(url)                         # a link straight to an ATS
        page = None
        if not hit:
            page = self.f.get_page(url)
            if page is None:
                return None, False
            hit = detect_platform(page.text)
            if not hit:
                n = count_jsonld_jobs(page.text)
                if n:
                    rec.update(careers_url=page.url, platform="jsonld", config={"url": page.url},
                               jobs_seen=n, confidence="verified",
                               note="schema.org JobPosting markup on the careers page")
                    return page, True
                return page, False
        self._record_platform(rec, hit[0], hit[1], page.url if page else url)
        return page, True

    def find(self, name: str) -> dict:
        rec = {"name": name, "website": None, "careers_url": None, "platform": "none",
               "config": {}, "jobs_seen": None, "confidence": "none", "note": "",
               "checked_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
        home = self.find_website(name)
        first_page: Page | None = None
        if home is None:
            rec["note"] = "no verified company website found (or robots.txt disallows it)"
        else:
            rec["website"] = home.url
            queue = self.career_links(home)
            if not queue:
                for path in _FALLBACK_PATHS[:3]:
                    page = self.f.get_page(urllib.parse.urljoin(home.url, path))
                    if page:
                        queue = [page.url]
                        break
            first_level, tried = len(queue), set()
            while queue and len(tried) < 5:                   # at most 5 pages per company
                url = queue.pop(0)
                if url in tried:
                    continue
                tried.add(url)
                page, done = self._inspect(url, rec)
                if done:
                    return rec
                if page:
                    first_page = first_page or page
                    if len(tried) <= first_level:             # one more level: "open positions" links
                        queue += [u for u in self.career_links(page) if u not in tried and u not in queue]
            rec["note"] = "website found, no careers link" if not (first_page or tried) else ""
        hit = self.probe_ats(name)                           # name-verified Greenhouse / SmartRecruiters
        if hit:
            self._record_platform(rec, hit[0], hit[1], rec.get("careers_url"),
                                  " (found by name-checked identifier)")
            return rec
        if first_page:
            rec.update(careers_url=first_page.url, platform="unknown", confidence="page",
                       note="careers page found, no machine-readable feed detected")
        elif home is not None and not rec["note"]:
            rec["note"] = "careers link found but not readable (robots.txt or error)"
        return rec


# ---------------------------------------------------------------- batch run + persistence
def safe_find(finder: "CareersFinder", name: str) -> dict:
    """finder.find that can never raise: an unexpected error is recorded, not fatal."""
    try:
        return finder.find(name)
    except Exception as exc:                               # noqa: BLE001 - crawler must keep going
        return {"name": name, "website": None, "careers_url": None, "platform": "none", "config": {},
                "jobs_seen": None, "confidence": "none",
                "note": f"error while checking: {exc.__class__.__name__}",
                "checked_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}


def load_results(path: Path) -> dict[str, dict]:
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return {r["name"]: r for r in data.get("companies", []) if r.get("name")}


def save_results(path: Path, results: dict[str, dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    payload = {"generated": datetime.now(timezone.utc).isoformat(timespec="seconds"),
               "companies": sorted(results.values(), key=lambda r: r["name"].lower())}
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(path)


def is_stale(rec: dict, days: int = STALE_AFTER_DAYS) -> bool:
    try:
        when = datetime.fromisoformat(rec["checked_at"])
    except (KeyError, ValueError):
        return True
    return (datetime.now(timezone.utc) - when).days >= days


def seed_to_record(seed: dict) -> dict | None:
    """A verified source from verified_source_seeds_*.json -> a finder record."""
    platform = seed.get("platform")
    cfg = seed.get("config") or {}
    config: dict = {}
    if platform == "workday" and cfg.get("api_base"):
        config = {"base": cfg["api_base"], "facets": cfg.get("facets") or {}}
    elif platform == "smartrecruiters" and cfg.get("id"):
        config = {"id": cfg["id"]}
    elif platform == "personio" and cfg.get("subdomain"):
        config = {"subdomain": cfg["subdomain"]}
    elif platform == "jsonld":
        config = {"url": seed.get("careers_url")}
    else:
        return None
    return {"name": seed["name"], "website": seed.get("website"), "careers_url": seed.get("careers_url"),
            "platform": platform, "config": config, "jobs_seen": None, "confidence": "verified",
            "note": "from verified_source_seeds file",
            "checked_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}


def run_finder(names: list[str], out_path: Path, fetcher=None, workers: int = 8,
               refresh: bool = False, limit: int | None = None, progress=None) -> dict[str, dict]:
    """Check every company not checked within STALE_AFTER_DAYS; save after each batch so an
    interrupted run keeps its work."""
    fetcher = fetcher or PoliteFetcher()
    results = load_results(out_path)
    todo = [n for n in names if refresh or n not in results or is_stale(results[n])]
    if limit:
        todo = todo[:limit]
    finder = CareersFinder(fetcher)
    done = 0
    batch = max(workers * 4, 16)
    for i in range(0, len(todo), batch):
        chunk = todo[i:i + batch]
        with ThreadPoolExecutor(workers) as ex:
            for rec in ex.map(lambda n: safe_find(finder, n), chunk):
                results[rec["name"]] = rec
                done += 1
        save_results(out_path, results)
        if progress:
            progress(done, len(todo))
    return results


# ---------------------------------------------------------------- feed results into the search
def merge_found_sources(config: dict, results: dict[str, dict]) -> dict:
    """Return a copy of the search config with every verified company source added to the
    matching connector (existing entries are never duplicated or changed)."""
    cfg = copy.deepcopy(config)
    src = cfg.setdefault("sources", {})

    def section(name: str) -> dict:
        s = src.setdefault(name, {})
        s.setdefault("enabled", True)
        return s

    queries = ["Praktikum", "Werkstudent", "Masterarbeit", "Abschlussarbeit", "Internship", "Thesis"]
    for rec in results.values():
        if rec.get("confidence") != "verified" or rec.get("platform") not in SUPPORTED:
            continue
        platform, c, company = rec["platform"], rec.get("config") or {}, rec["name"]
        if platform == "greenhouse":
            s = section("greenhouse"); lst = s.setdefault("boards", [])
            if not any(b.get("token") == c["token"] for b in lst):
                lst.append({"token": c["token"], "company": company})
        elif platform == "lever":
            s = section("lever"); lst = s.setdefault("sites", [])
            if not any(b.get("site") == c["site"] for b in lst):
                lst.append({"site": c["site"], "company": company})
            s["enabled"] = True
        elif platform == "smartrecruiters":
            s = section("smartrecruiters"); lst = s.setdefault("companies", [])
            if not any(str(b.get("id")).lower() == c["id"].lower() for b in lst):
                lst.append({"id": c["id"], "company": company, "country": "de", "queries": queries})
        elif platform == "personio":
            s = section("personio"); lst = s.setdefault("companies", [])
            if not any(b.get("subdomain") == c["subdomain"] for b in lst):
                lst.append({"subdomain": c["subdomain"], "company": company})
        elif platform == "workday":
            s = section("workday"); lst = s.setdefault("tenants", [])
            if not any(b.get("base") == c["base"] for b in lst):
                lst.append({"base": c["base"], "company": company, "facets": c.get("facets") or {}})
        elif platform == "jsonld" and c.get("url"):
            s = section("jsonld"); lst = s.setdefault("pages", [])
            if not any(b.get("url") == c["url"] for b in lst):
                lst.append({"url": c["url"], "company": company})
    return cfg


def summary(results: dict[str, dict]) -> dict:
    out: dict[str, int] = {}
    for r in results.values():
        key = f"{r['confidence']}:{r['platform']}" if r["confidence"] in ("verified", "detected") else r["confidence"]
        out[key] = out.get(key, 0) + 1
    return dict(sorted(out.items(), key=lambda kv: -kv[1]))
