from __future__ import annotations
"""Base interfaces for news providers."""

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import datetime


@dataclass
class NewsItem:
    """A normalized news article from any provider."""

    external_id: str
    source: str
    title: str
    description: str | None = None
    url: str | None = None
    published_at: datetime | None = None
    keywords: list[str] = field(default_factory=list)
    raw_json: dict | None = None


class NewsProvider(ABC):
    """Abstract base class for news API providers."""

    @property
    @abstractmethod
    def source_name(self) -> str:
        """Unique identifier for this provider (e.g., 'newsapi', 'gnews')."""
        pass

    @abstractmethod
    async def fetch_latest(
        self,
        queries: list[str] | None = None,
        limit: int = 20,
    ) -> list[NewsItem]:
        """
        Fetch latest news items from this provider.

        Args:
            queries: Optional list of search queries (e.g., ["bitcoin", "elections"])
            limit: Maximum number of articles to return per query

        Returns:
            List of normalized NewsItem objects
        """
        pass
