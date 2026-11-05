"""Application ranking: eligibility/qualification first, freshness second.

Order (most important first):
    1. category  A > B > C   (D = unsuitable, never ranked; decided by eligibility rules)
    2. job type  thesis / internship / Werkstudent before full-time (future opportunities)
    3. rank value = match score + freshness bonus (P1 +10, P2 +6, P3 +3, P4 +1)
                    + deadline bonus (<= 7 days +5, <= 14 days +2)
A brand-new job can therefore never overtake a better-qualified category, and inside a
category freshness can move a job up by at most 15 points.
Freshness is computed at query time against the current UTC time.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime

from careerpilot.jobs.freshness import (
    FRESHNESS_BONUS,
    Freshness,
    deadline_status,
    freshness,
    utc_now,
)

CATEGORY_ORDER = {"A": 0, "B": 1, "C": 2, "D": 3}


@dataclass
class Ranked:
    row: object
    details: dict
    fresh: Freshness
    deadline_days: int | None
    rank_value: float

    @property
    def key(self):
        return (CATEGORY_ORDER.get(self.row["category"] or "C", 2),
                self.row["job_type"] == "full_time", -self.rank_value)


def rank_row(row, now: datetime | None = None) -> Ranked:
    now = now or utc_now()
    fresh = freshness(row["posted_at"], row["posted_precision"], now)
    days, d_bonus = deadline_status(row["deadline"], now)
    value = row["score"] + FRESHNESS_BONUS[fresh.priority] + d_bonus
    return Ranked(row, json.loads(row["details"]), fresh, days, value)


def rank_rows(rows, now: datetime | None = None) -> list[Ranked]:
    now = now or utc_now()
    return sorted((rank_row(r, now) for r in rows), key=lambda x: x.key)
