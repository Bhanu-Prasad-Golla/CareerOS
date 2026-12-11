"""Interface every job source implements."""

from __future__ import annotations

import time
from abc import ABC, abstractmethod

from careerpilot.jobs.models import RawJob


class ConnectorError(Exception):
    """A source could not be read (network, config, unexpected format)."""


class Connector(ABC):
    name: str = "base"
    #: how this source is accessed and why that is permitted - shown to the user
    access: str = ""
    #: host whose request spacing the source-specific `min_interval` setting controls
    rate_limit_host: str | None = None

    def __init__(self, http, config: dict):
        self.http = http
        self.config = config or {}
        #: human-readable remarks about an incomplete run (never silent)
        self.notes: list[str] = []
        #: counters shown in the performance log
        self.counters: dict[str, int] = {}
        max_seconds = self.config.get("max_seconds")
        self._deadline = time.monotonic() + float(max_seconds) if max_seconds else None

    def start_fetch(self) -> None:
        """Start the soft source budget when its worker actually begins fetching."""
        seconds = self.config.get("max_seconds")
        self._deadline = time.monotonic() + float(seconds) if seconds else None

    def over_budget(self) -> bool:
        """True once the configured `max_seconds` time budget of this source is used up."""
        return self._deadline is not None and time.monotonic() >= self._deadline

    def count(self, key: str, n: int = 1) -> None:
        self.counters[key] = self.counters.get(key, 0) + n

    @abstractmethod
    def fetch(self) -> list[RawJob]:
        """Return job postings from this source (already parsed)."""
