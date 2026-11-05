"""Posting-date handling and freshness priority (P1-P5 / Unknown).

Rules
- Internally every timestamp is UTC ('YYYY-MM-DDTHH:MM:SSZ'); a source that gives only
  a calendar date is stored as 'YYYY-MM-DD' with precision 'date'.
- Display is always Europe/Berlin.
- Only the ORIGINAL publication date counts. Update dates and re-publication dates are
  stored separately and never make a job "new".
- A date-only posting covers a whole Berlin calendar day, so its age is a range; the
  priority uses the OLDEST possible age (conservative): "today" can be P1, "yesterday"
  is at best P2.
- Missing or unreliable dates (e.g. in the future) => priority "Unknown", never guessed.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from zoneinfo import ZoneInfo

BERLIN = ZoneInfo("Europe/Berlin")
FUTURE_TOLERANCE = timedelta(minutes=10)      # clock skew allowance
PRIORITIES = [("P1", 24), ("P2", 48), ("P3", 7 * 24), ("P4", 14 * 24)]
FRESHNESS_BONUS = {"P1": 10, "P2": 6, "P3": 3, "P4": 1, "P5": 0, "Unknown": 0}
_DATE_ONLY = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def parse_timestamp(value, assume_tz=BERLIN) -> tuple[str | None, str | None]:
    """Normalise a source value to (UTC string, precision 'datetime'|'date').

    Accepts ISO 8601 (with or without offset / 'Z' / fractions), plain dates,
    RFC 822 (RSS) and epoch milliseconds. Naive datetimes are interpreted in
    `assume_tz` (German sources: Europe/Berlin). Unparseable => (None, None).
    """
    if value is None or value == "":
        return None, None
    if isinstance(value, (int, float)):
        dt = datetime.fromtimestamp(value / 1000, tz=timezone.utc)
        return _fmt(dt), "datetime"
    text = str(value).strip()
    if _DATE_ONLY.match(text):
        try:
            date.fromisoformat(text)
        except ValueError:
            return None, None
        return text, "date"
    dt = None
    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        try:
            dt = parsedate_to_datetime(text)
        except (TypeError, ValueError):
            return None, None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=assume_tz)
    return _fmt(dt), "datetime"


def _fmt(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _as_utc(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(timezone.utc)


def day_bounds_utc(day: str) -> tuple[datetime, datetime]:
    """Start and end (exclusive) of a Berlin calendar day, in UTC (DST-aware)."""
    d = date.fromisoformat(day)
    start = datetime(d.year, d.month, d.day, tzinfo=BERLIN)
    nxt = d + timedelta(days=1)
    end = datetime(nxt.year, nxt.month, nxt.day, tzinfo=BERLIN)
    return start.astimezone(timezone.utc), end.astimezone(timezone.utc)


def earliest_instant(value: str | None, precision: str | None) -> datetime | None:
    if not value:
        return None
    return day_bounds_utc(value)[0] if precision == "date" else _as_utc(value)


@dataclass
class Freshness:
    priority: str                 # P1..P5 | Unknown
    age_min_h: float | None
    age_max_h: float | None
    label: str                    # e.g. "5 h", "<= 22 h", "1-2 d", "unknown"
    note: str = ""


def _priority(hours: float) -> str:
    for name, limit in PRIORITIES:
        if hours <= limit:
            return name
    return "P5"


def _age_text(hours: float) -> str:
    if hours < 48:
        return f"{hours:.0f} h"
    return f"{hours / 24:.0f} d"


def freshness(posted: str | None, precision: str | None,
              now: datetime | None = None) -> Freshness:
    now = now or utc_now()
    if not posted:
        return Freshness("Unknown", None, None, "unknown", "Posting date unknown")
    try:
        if precision == "date":
            start, end = day_bounds_utc(posted)
            if start > now + FUTURE_TOLERANCE:
                return Freshness("Unknown", None, None, "unknown",
                                 f"Posting date {posted} is in the future - unreliable")
            age_max = (now - start).total_seconds() / 3600
            age_min = max(0.0, (now - end).total_seconds() / 3600)
            label = (f"<= {age_max:.0f} h" if age_min == 0 else
                     f"{_age_text(age_min)}-{_age_text(age_max)}")
            return Freshness(_priority(age_max), round(age_min, 1), round(age_max, 1), label,
                             "Source gives the date only; age is a range")
        dt = _as_utc(posted)
    except ValueError:
        return Freshness("Unknown", None, None, "unknown", f"Unreadable posting date {posted!r}")
    if dt > now + FUTURE_TOLERANCE:
        return Freshness("Unknown", None, None, "unknown",
                         "Posting timestamp is in the future - unreliable")
    age = max(0.0, (now - dt).total_seconds() / 3600)
    return Freshness(_priority(age), round(age, 1), round(age, 1), _age_text(age))


def to_berlin(value: str | None, precision: str | None = "datetime") -> str:
    """Display form in Europe/Berlin."""
    if not value:
        return "unknown"
    if precision == "date":
        return f"{value} (date only)"
    try:
        return _as_utc(value).astimezone(BERLIN).strftime("%Y-%m-%d %H:%M %Z")
    except ValueError:
        return value


def sqlite_utc_to_iso(value: str | None) -> str | None:
    """SQLite datetime('now') values ('YYYY-MM-DD HH:MM:SS', UTC) to ISO UTC."""
    if not value:
        return None
    return value.replace(" ", "T") + ("Z" if not value.endswith("Z") else "")


def deadline_status(deadline: str | None, now: datetime | None = None) -> tuple[int | None, int]:
    """(days left, ranking bonus). Bonus rewards deadlines within the next 7 days."""
    if not deadline or not _DATE_ONLY.match(deadline):
        return None, 0
    now = now or utc_now()
    _, end = day_bounds_utc(deadline)
    days = (end - now).total_seconds() / 86400
    if days < 0:
        return int(days) - 1, 0
    return int(days), (5 if days <= 7 else 2 if days <= 14 else 0)
