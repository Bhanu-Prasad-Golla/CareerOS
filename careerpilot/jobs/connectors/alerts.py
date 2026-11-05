"""Import jobs from job-alert emails and pasted links - the permitted route for
LinkedIn, Indeed, StepStone, XING, Glassdoor, EURES, EURAXESS, academics.de etc.

Nothing here contacts those platforms. Links are only recognised and normalised
to the platform's official posting URL (tracking parameters removed), which is
stored as the application link. Title/company/location come from the email text.

Inputs (inside private/job_inbox/):
    alerts/*.eml | *.html | *.htm | *.txt   alert emails you saved
    links.txt                                one URL per line, optionally
                                             "URL | title | company | location"
"""

from __future__ import annotations

import email
import email.policy
import email.utils
import re
import urllib.parse
from html.parser import HTMLParser
from pathlib import Path

from careerpilot.jobs.connectors.base import Connector
from careerpilot.jobs.models import RawJob

# platform, regex on the (decoded) URL, canonical URL template ({0} = first group)
PLATFORMS: list[tuple[str, re.Pattern, str]] = [
    ("linkedin", re.compile(r"linkedin\.com/(?:comm/)?jobs/view/(?:[^/?#\s]*?-)?(\d{6,})"),
     "https://www.linkedin.com/jobs/view/{0}/"),
    ("indeed", re.compile(r"indeed\.[a-z.]+/(?:rc/clk|viewjob|pagead/clk|m/viewjob)"
                          r"[^\s\"'<>]*?[?&]jk=([0-9a-f]{8,})"),
     "https://de.indeed.com/viewjob?jk={0}"),
    ("stepstone", re.compile(r"(?:www\.)?(stepstone\.[a-z]{2,3}/stellenangebote--"
                             r"[^\s\"'<>?#]+?--\d+-inline\.html)"),
     "https://www.{0}"),
    ("xing", re.compile(r"xing\.com/jobs/([a-z0-9-]+-\d+)"), "https://www.xing.com/jobs/{0}"),
    ("glassdoor", re.compile(r"glassdoor\.[a-z.]+/[^\s\"'<>]*?[?&](?:jobListingId|jl)=(\d+)"),
     "https://www.glassdoor.de/job-listing/?jl={0}"),
    ("eures", re.compile(r"europa\.eu/eures/portal/jv-se/jv-details/([^\s\"'<>?#/]+)"),
     "https://europa.eu/eures/portal/jv-se/jv-details/{0}"),
    ("euraxess", re.compile(r"euraxess\.ec\.europa\.eu/jobs/(\d+)"),
     "https://euraxess.ec.europa.eu/jobs/{0}"),
    ("academics", re.compile(r"academics\.de/jobs/([a-z0-9-]+-\d+)"),
     "https://www.academics.de/jobs/{0}"),
    ("ingenieur", re.compile(r"ingenieur\.de/jobs/([^\s\"'<>?#]+)"),
     "https://www.ingenieur.de/jobs/{0}"),
    ("bundesagentur", re.compile(r"arbeitsagentur\.de/jobsuche/jobdetail/([A-Za-z0-9_-]+)"),
     "https://www.arbeitsagentur.de/jobsuche/jobdetail/{0}"),
    ("smartrecruiters", re.compile(r"jobs\.smartrecruiters\.com/([A-Za-z0-9]+/\d+[^\s\"'<>?#]*)"),
     "https://jobs.smartrecruiters.com/{0}"),
]
_GENERIC = re.compile(
    r"(?i)^(view|apply|see|show|more|mehr|details?|jetzt|bewerben|ansehen|job|jobs|logo|"
    r"anzeigen|zum job|zur stelle|view job|apply now|see all jobs|alle jobs)\b.{0,15}$")
_URL_IN_TEXT = re.compile(r"https?://[^\s<>\"']+")


def identify(url: str) -> tuple[str, str] | None:
    """(platform, canonical posting URL) for a known job link, also inside redirects."""
    decoded = url
    for _ in range(3):                      # tracking links often wrap the target URL
        decoded = urllib.parse.unquote(decoded)
    for platform, rx, template in PLATFORMS:
        m = rx.search(decoded)
        if m:
            return platform, template.format(*m.groups())
    return None


# ---------------------------------------------------------------- HTML alerts
class _Tokens(HTMLParser):
    """Turns HTML into ('text', s) and ('a', href, text) tokens in reading order."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.tokens: list[tuple] = []
        self._href: str | None = None
        self._atext: list[str] = []
        self._skip = 0

    def handle_starttag(self, tag, attrs):
        if tag in ("style", "script", "head"):
            self._skip += 1
        elif tag == "a":
            self._href, self._atext = dict(attrs).get("href") or "", []

    def handle_endtag(self, tag):
        if tag in ("style", "script", "head"):
            self._skip = max(0, self._skip - 1)
        elif tag == "a" and self._href is not None:
            self.tokens.append(("a", self._href, _clean(" ".join(self._atext))))
            self._href = None

    def handle_data(self, data):
        if self._skip:
            return
        if self._href is not None:
            self._atext.append(data)
        elif _clean(data):
            self.tokens.append(("text", _clean(data)))


def _clean(s: str) -> str:
    return re.sub(r"\s+", " ", s.replace("\xa0", " ")).strip()


def _split_company_location(parts: list[str]) -> tuple[str, str | None]:
    if not parts:
        return "", None
    first = parts[0]
    for sep in (" · ", " • ", " | ", " – ", " - "):
        if sep in first:
            company, location = first.split(sep, 1)
            return company.strip(), location.strip()
    return first, (parts[1] if len(parts) > 1 else None)


def parse_alert_html(html_text: str, received: str | None = None) -> list[RawJob]:
    p = _Tokens()
    p.feed(html_text)
    p.close()
    tokens = p.tokens
    jobs: dict[str, dict] = {}
    order: list[str] = []
    for i, tok in enumerate(tokens):
        if tok[0] != "a":
            continue
        found = identify(tok[1])
        if not found:
            continue
        platform, url = found
        entry = jobs.get(url)
        if entry is None:
            entry = jobs[url] = {"platform": platform, "title": "", "after": []}
            order.append(url)
        text = tok[2]
        if text and not _GENERIC.match(text) and len(text) > len(entry["title"]):
            entry["title"] = text
            # following plain text (until the next link) = company / location
            after = []
            for nxt in tokens[i + 1:]:
                if nxt[0] == "a" and identify(nxt[1]):
                    break
                if nxt[0] == "text" and len(after) < 3:
                    after.append(nxt[1])
            entry["after"] = after
    return [_make_job(url, jobs[url], received) for url in order]


# ---------------------------------------------------------------- text alerts
def parse_alert_text(text: str, received: str | None = None) -> list[RawJob]:
    lines = [_clean(line) for line in text.splitlines()]
    jobs: dict[str, dict] = {}
    order: list[str] = []
    for i, line in enumerate(lines):
        for raw in _URL_IN_TEXT.findall(line):
            found = identify(raw)
            if not found or found[1] in jobs:
                continue
            platform, url = found
            before = []
            for prev in reversed(lines[:i]):
                if not prev:
                    if before:
                        break
                    continue
                if _URL_IN_TEXT.search(prev):
                    break
                before.insert(0, prev)
            label = _clean(_URL_IN_TEXT.sub("", line)).rstrip(":")
            if label and not _GENERIC.match(label):
                before.append(label)
            before = [b for b in before if not _GENERIC.match(b)][-3:]
            jobs[url] = {"platform": platform, "title": before[0] if before else "",
                         "after": before[1:]}
            order.append(url)
    return [_make_job(url, jobs[url], received) for url in order]


def _make_job(url: str, entry: dict, received: str | None, kind: str = "alert") -> RawJob:
    company, location = _split_company_location(entry["after"])
    platform = entry["platform"]
    title = entry["title"] or f"{platform.title()} posting (title not in {kind})"
    return RawJob(source=f"{kind}:{platform}", title=title, company=company,
                  location=location, url=url, apply_url=url, posted_at=None,
                  external_id=url, description="")


# ---------------------------------------------------------------- files
def parse_alert_file(path: Path) -> list[RawJob]:
    data = path.read_bytes()
    if path.suffix.lower() == ".eml":
        msg = email.message_from_bytes(data, policy=email.policy.default)
        received = None
        if msg["Date"]:
            try:
                received = email.utils.parsedate_to_datetime(msg["Date"]).date().isoformat()
            except (TypeError, ValueError):
                pass
        html_part = msg.get_body(preferencelist=("html",))
        if html_part is not None:
            jobs = parse_alert_html(html_part.get_content(), received)
            if jobs:
                return jobs
        text_part = msg.get_body(preferencelist=("plain",))
        return parse_alert_text(text_part.get_content(), received) if text_part else []
    text = data.decode("utf-8", errors="replace")
    if path.suffix.lower() in (".html", ".htm") or "<a " in text.lower():
        return parse_alert_html(text)
    return parse_alert_text(text)


def parse_links(text: str) -> list[RawJob]:
    jobs, seen = [], set()
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        parts = [p.strip() for p in line.split("|")]
        url_match = _URL_IN_TEXT.search(parts[0])
        if not url_match:
            continue
        found = identify(url_match.group(0))
        platform, url = found if found else ("company", url_match.group(0).split("#")[0])
        if url in seen:
            continue
        seen.add(url)
        entry = {"platform": platform, "title": parts[1] if len(parts) > 1 else "",
                 "after": [p for p in parts[2:4] if p]}
        jobs.append(_make_job(url, entry, None, kind="link"))
    return jobs


class AlertEmailConnector(Connector):
    name = "alerts"
    access = "Job-alert emails you saved in private/job_inbox/alerts (no platform contacted)"

    def __init__(self, http, config: dict, base_dir: Path):
        super().__init__(http, config)
        self.folder = base_dir / (self.config.get("folder") or "private/job_inbox/alerts")

    def fetch(self) -> list[RawJob]:
        if not self.folder.is_dir():
            return []
        jobs = []
        for path in sorted(self.folder.iterdir()):
            if path.suffix.lower() in (".eml", ".html", ".htm", ".txt"):
                jobs.extend(parse_alert_file(path))
        return jobs


class LinkListConnector(Connector):
    name = "links"
    access = "Posting URLs you pasted into private/job_inbox/links.txt (no platform contacted)"

    def __init__(self, http, config: dict, base_dir: Path):
        super().__init__(http, config)
        self.file = base_dir / (self.config.get("file") or "private/job_inbox/links.txt")

    def fetch(self) -> list[RawJob]:
        if not self.file.is_file():
            return []
        return parse_links(self.file.read_text(encoding="utf-8"))
