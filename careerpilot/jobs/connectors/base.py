"""Interface every job source implements."""

from __future__ import annotations

from abc import ABC, abstractmethod

from careerpilot.jobs.models import RawJob


class ConnectorError(Exception):
    """A source could not be read (network, config, unexpected format)."""


class Connector(ABC):
    name: str = "base"
    #: how this source is accessed and why that is permitted - shown to the user
    access: str = ""

    def __init__(self, http, config: dict):
        self.http = http
        self.config = config or {}

    @abstractmethod
    def fetch(self) -> list[RawJob]:
        """Return job postings from this source (already parsed)."""
