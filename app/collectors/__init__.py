from app.collectors.api import APICollector
from app.collectors.html import HTMLCollector
from app.collectors.rss import RSSCollector
from app.database.models import SourceType

COLLECTORS = {SourceType.rss: RSSCollector, SourceType.api: APICollector, SourceType.html: HTMLCollector}

__all__ = ["COLLECTORS", "APICollector", "HTMLCollector", "RSSCollector"]

