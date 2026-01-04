from __future__ import annotations
"""GNews API provider implementation."""

import hashlib
from datetime import datetime

import aiohttp
import structlog

from src.news.base import NewsItem, NewsProvider
from src.news.newsapi import extract_keywords

logger = structlog.get_logger()


class GNewsProvider(NewsProvider):
    """
    GNews API provider.

    Free tier: 100 requests/day
    See: https://gnews.io/docs/v4
    """

    BASE_URL = "https://gnews.io/api/v4"

    def __init__(self, api_key: str):
        self.api_key = api_key
        self._session: aiohttp.ClientSession | None = None

    @property
    def source_name(self) -> str:
        return "gnews"

    async def _get_session(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession()
        return self._session

    async def close(self) -> None:
        """Close the HTTP session."""
        if self._session and not self._session.closed:
            await self._session.close()

    async def fetch_latest(
        self,
        queries: list[str] | None = None,
        limit: int = 20,
    ) -> list[NewsItem]:
        """
        Fetch latest news from GNews.

        If queries are provided, searches for each query.
        Otherwise, fetches top headlines.
        """
        session = await self._get_session()
        all_items: list[NewsItem] = []
        seen_ids: set[str] = set()

        if queries:
            # Search for each query
            for query in queries:
                try:
                    items = await self._search(session, query, limit)
                    for item in items:
                        if item.external_id not in seen_ids:
                            seen_ids.add(item.external_id)
                            all_items.append(item)
                except Exception as e:
                    logger.error("gnews_search_error", query=query, error=str(e))
        else:
            # Fetch top headlines
            try:
                items = await self._top_headlines(session, limit)
                all_items.extend(items)
            except Exception as e:
                logger.error("gnews_headlines_error", error=str(e))

        logger.info("gnews_fetched", count=len(all_items), queries=queries)
        return all_items

    async def _search(
        self, session: aiohttp.ClientSession, query: str, limit: int
    ) -> list[NewsItem]:
        """Search for articles matching a query."""
        url = f"{self.BASE_URL}/search"
        params = {
            "q": query,
            "lang": "en",
            "max": min(limit, 100),
            "token": self.api_key,
        }

        async with session.get(url, params=params) as response:
            if response.status != 200:
                error_text = await response.text()
                logger.error("gnews_error", status=response.status, body=error_text)
                return []

            data = await response.json()
            return self._parse_articles(data.get("articles", []))

    async def _top_headlines(
        self, session: aiohttp.ClientSession, limit: int
    ) -> list[NewsItem]:
        """Fetch top headlines."""
        url = f"{self.BASE_URL}/top-headlines"
        params = {
            "lang": "en",
            "max": min(limit, 100),
            "token": self.api_key,
        }

        async with session.get(url, params=params) as response:
            if response.status != 200:
                error_text = await response.text()
                logger.error("gnews_error", status=response.status, body=error_text)
                return []

            data = await response.json()
            return self._parse_articles(data.get("articles", []))

    def _parse_articles(self, articles: list[dict]) -> list[NewsItem]:
        """Parse GNews articles into NewsItem objects."""
        items = []
        for article in articles:
            # Generate a stable ID from URL or title
            id_source = article.get("url") or article.get("title", "")
            external_id = hashlib.sha256(id_source.encode()).hexdigest()[:32]

            # Parse published date
            published_at = None
            if article.get("publishedAt"):
                try:
                    # GNews format: 2024-01-15T10:30:00Z
                    published_at = datetime.fromisoformat(
                        article["publishedAt"].replace("Z", "+00:00")
                    )
                except ValueError:
                    pass

            # Extract keywords from title + description
            text = f"{article.get('title', '')} {article.get('description', '')}"
            keywords = extract_keywords(text)

            items.append(
                NewsItem(
                    external_id=external_id,
                    source=self.source_name,
                    title=article.get("title", ""),
                    description=article.get("description"),
                    url=article.get("url"),
                    published_at=published_at,
                    keywords=keywords,
                    raw_json=article,
                )
            )

        return items
