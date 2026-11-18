from careerpilot.jobs.connectors.adzuna import AdzunaConnector
from careerpilot.jobs.connectors.alerts import AlertEmailConnector, LinkListConnector
from careerpilot.jobs.connectors.base import Connector, ConnectorError
from careerpilot.jobs.connectors.bundesagentur import BundesagenturConnector
from careerpilot.jobs.connectors.company_boards import (
    GreenhouseConnector,
    LeverConnector,
    PersonioConnector,
    SmartRecruitersConnector,
)
from careerpilot.jobs.connectors.feeds import FeedConnector
from careerpilot.jobs.connectors.jsonld import JsonLdConnector
from careerpilot.jobs.connectors.manual import ManualConnector
from careerpilot.jobs.connectors.workday import WorkdayConnector

CONNECTORS: dict[str, type[Connector]] = {
    c.name: c for c in (ManualConnector, AlertEmailConnector, LinkListConnector, BundesagenturConnector, AdzunaConnector,
                        GreenhouseConnector, LeverConnector, SmartRecruitersConnector,
                        PersonioConnector, FeedConnector, WorkdayConnector, JsonLdConnector)
}

__all__ = ["CONNECTORS", "Connector", "ConnectorError"]
