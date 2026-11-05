"""Jobs you found yourself (LinkedIn, Indeed, StepStone, anywhere) and saved as text files.

LinkedIn, Indeed and StepStone do not offer job-search APIs to individuals and
forbid scraping, so the system never visits them. Instead, save a posting as a
.txt file in private/job_inbox/ like this:

    Title: Embedded Software Intern (m/w/d)
    Company: Example GmbH
    Location: Munich, Germany
    URL: https://www.linkedin.com/jobs/view/123
    Source: linkedin
    Posted: 2026-10-30
    Deadline: 2026-11-30
    Type: internship

    <paste the full job description here>

Only Title and Company are required. Re-importing the same file is harmless
(duplicates are detected).
"""

from __future__ import annotations

import re
from pathlib import Path

from careerpilot.jobs.connectors.base import Connector, ConnectorError
from careerpilot.jobs.models import JOB_TYPES, RawJob

_HEADER = re.compile(r"^\s*([A-Za-z ]+?)\s*:\s*(.*?)\s*$")
_FIELDS = {"title": "title", "company": "company", "location": "location", "url": "url",
           "source": "source", "posted": "posted_at", "deadline": "deadline",
           "type": "job_type", "apply url": "apply_url", "employment type": "employment_type"}


def parse_manual(text: str, filename: str = "") -> RawJob:
    lines = text.replace("﻿", "").splitlines()
    fields: dict[str, str] = {}
    i = 0
    while i < len(lines) and lines[i].strip():
        m = _HEADER.match(lines[i])
        if not m or m.group(1).lower() not in _FIELDS:
            break
        fields[_FIELDS[m.group(1).lower()]] = m.group(2)
        i += 1
    description = "\n".join(lines[i:]).strip()
    missing = [f for f in ("title", "company") if not fields.get(f)]
    if missing:
        raise ConnectorError(f"{filename}: missing {', '.join(missing)} header line(s)")
    job_type = fields.pop("job_type", None)
    if job_type and job_type not in JOB_TYPES:
        raise ConnectorError(f"{filename}: Type must be one of {', '.join(JOB_TYPES)}")
    source = fields.pop("source", None) or "manual"
    return RawJob(source=f"manual:{source.lower()}", description=description,
                  job_type=job_type,
                  date_source="manual: 'Posted' line" if fields.get("posted_at") else None,
                  **fields)


class ManualConnector(Connector):
    name = "manual"
    access = "Files you saved yourself in private/job_inbox (no website is contacted)"

    def __init__(self, http, config: dict, base_dir: Path):
        super().__init__(http, config)
        self.inbox = base_dir / (self.config.get("inbox") or "private/job_inbox")

    def fetch(self) -> list[RawJob]:
        if not self.inbox.is_dir():
            return []
        return [parse_manual(p.read_text(encoding="utf-8"), p.name)
                for p in sorted(self.inbox.glob("*.txt"))
                if p.name.lower() != "links.txt"]
