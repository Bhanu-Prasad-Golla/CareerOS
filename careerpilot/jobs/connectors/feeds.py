"""RSS/Atom feeds (e.g. university career portals) - only where robots.txt allows."""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from email.utils import parsedate_to_datetime
from html.entities import name2codepoint

from careerpilot.jobs.connectors.base import Connector, ConnectorError
from careerpilot.jobs.models import RawJob, html_to_text

_ATOM = "{http://www.w3.org/2005/Atom}"


def _date(value: str | None) -> str | None:
    if not value:
        return None
    try:
        return parsedate_to_datetime(value).date().isoformat()
    except (TypeError, ValueError):
        return value[:10] if len(value) >= 10 and value[4] == "-" else None


_XML_ENTITIES = {"amp", "lt", "gt", "quot", "apos"}


def _html_entities_to_numeric(text: str) -> str:
    """Many job feeds contain HTML entities (&nbsp; &uuml;) that strict XML rejects."""
    def repl(m):
        name = m.group(1)
        if name in _XML_ENTITIES or name not in name2codepoint:
            return m.group(0)
        return f"&#{name2codepoint[name]};"
    return re.sub(r"&([A-Za-z][A-Za-z0-9]*);", repl, text)


def parse_feed(xml_text: str, feed_name: str, default_company: str | None = None) -> list[RawJob]:
    try:
        root = ET.fromstring(_html_entities_to_numeric(xml_text))
    except ET.ParseError as exc:
        raise ConnectorError(f"Feed '{feed_name}' is not valid XML: {exc}") from exc
    jobs = []
    for item in root.iter("item"):                       # RSS 2.0
        title = (item.findtext("title") or "").strip()
        if title:
            jobs.append(RawJob(
                source=f"rss:{feed_name}", title=title,
                company=(item.findtext("author") or default_company or feed_name).strip(),
                url=(item.findtext("link") or "").strip() or None,
                description=html_to_text(item.findtext("description")),
                posted_at=(item.findtext("pubDate") or "").strip() or None,
                date_source="rss:pubDate" if item.findtext("pubDate") else None,
                external_id=(item.findtext("guid") or "").strip() or None))
    for entry in root.iter(f"{_ATOM}entry"):             # Atom
        title = (entry.findtext(f"{_ATOM}title") or "").strip()
        link = entry.find(f"{_ATOM}link")
        if title:
            jobs.append(RawJob(
                source=f"rss:{feed_name}", title=title,
                company=(entry.findtext(f"{_ATOM}author/{_ATOM}name") or default_company
                         or feed_name).strip(),
                url=link.get("href") if link is not None else None,
                description=html_to_text(entry.findtext(f"{_ATOM}summary")
                                         or entry.findtext(f"{_ATOM}content")),
                posted_at=(entry.findtext(f"{_ATOM}published") or "").strip() or None,
                date_source="atom:published" if entry.findtext(f"{_ATOM}published") else None,
                source_updated_at=entry.findtext(f"{_ATOM}updated"),
                external_id=entry.findtext(f"{_ATOM}id")))
    return jobs


class FeedConnector(Connector):
    name = "rss"
    access = "Public RSS/Atom feeds, fetched only where the site's robots.txt allows"

    def fetch(self) -> list[RawJob]:
        feeds = self.config.get("feeds") or []
        if not feeds:
            raise ConnectorError("No feeds configured")
        jobs: list[RawJob] = []
        for feed in feeds:
            if not self.http.robots_allowed(feed["url"]):
                raise ConnectorError(f"robots.txt does not allow fetching {feed['url']}")
            jobs.extend(parse_feed(self.http.get_text(feed["url"]), feed["name"],
                                   feed.get("company")))
        return jobs
