from __future__ import annotations
"""NewsAPI.org provider implementation."""

import hashlib
import re
from datetime import datetime

import aiohttp
import structlog

from src.news.base import NewsItem, NewsProvider

logger = structlog.get_logger()

# Common words to filter out when extracting keywords
STOP_WORDS = {
    "the", "a", "an", "and", "or", "but", "in", "on", "at", "to", "for", "of", "with",
    "by", "from", "as", "is", "was", "are", "were", "been", "be", "have", "has", "had",
    "do", "does", "did", "will", "would", "could", "should", "may", "might", "must",
    "shall", "can", "need", "dare", "ought", "used", "it", "its", "this", "that",
    "these", "those", "i", "you", "he", "she", "we", "they", "what", "which", "who",
    "whom", "whose", "where", "when", "why", "how", "all", "each", "every", "both",
    "few", "more", "most", "other", "some", "such", "no", "nor", "not", "only", "own",
    "same", "so", "than", "too", "very", "just", "also", "now", "new", "says", "said",
}


def extract_keywords(text: str, max_keywords: int = 10) -> list[str]:
    """Extract meaningful keywords from text."""
    if not text:
        return []

    # Convert to lowercase and extract words
    words = re.findall(r"\b[a-zA-Z]{3,}\b", text.lower())

    # Filter stop words and dedupe while preserving order
    seen = set()
    keywords = []
    for word in words:
        if word not in STOP_WORDS and word not in seen:
            seen.add(word)
            keywords.append(word)
            if len(keywords) >= max_keywords:
                break

    return keywords


class NewsAPIProvider(NewsProvider):
    """
    NewsAPI.org provider.

    See: https://newsapi.org/docs/endpoints/everything
    """

    BASE_URL = "https://newsapi.org/v2"

    def __init__(self, api_key: str):
        self.api_key = api_key
        self._session: aiohttp.ClientSession | None = None

    @property
    def source_name(self) -> str:
        return "newsapi"

    async def _get_session(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession(
                headers={"X-Api-Key": self.api_key}
            )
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
        Fetch latest news from NewsAPI.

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
                    logger.error("newsapi_search_error", query=query, error=str(e))
        else:
            # Fetch top headlines
            try:
                items = await self._top_headlines(session, limit)
                all_items.extend(items)
            except Exception as e:
                logger.error("newsapi_headlines_error", error=str(e))

        logger.info("newsapi_fetched", count=len(all_items), queries=queries)
        return all_items

    async def _search(
        self, session: aiohttp.ClientSession, query: str, limit: int
    ) -> list[NewsItem]:
        """Search for articles matching a query."""
        url = f"{self.BASE_URL}/everything"
        params = {
            "q": query,
            "language": "en",
            "sortBy": "publishedAt",
            "pageSize": min(limit, 100),  # API max is 100
        }

        async with session.get(url, params=params) as response:
            if response.status != 200:
                error_text = await response.text()
                logger.error("newsapi_error", status=response.status, body=error_text)
                return []

            data = await response.json()
            return self._parse_articles(data.get("articles", []))

    async def _top_headlines(
        self, session: aiohttp.ClientSession, limit: int
    ) -> list[NewsItem]:
        """Fetch top headlines."""
        url = f"{self.BASE_URL}/top-headlines"
        params = {
            "country": "us",
            "pageSize": min(limit, 100),
        }

        async with session.get(url, params=params) as response:
            if response.status != 200:
                error_text = await response.text()
                logger.error("newsapi_error", status=response.status, body=error_text)
                return []

            data = await response.json()
            return self._parse_articles(data.get("articles", []))

    def _parse_articles(self, articles: list[dict]) -> list[NewsItem]:
        """Parse NewsAPI articles into NewsItem objects."""
        items = []
        for article in articles:
            # Generate a stable ID from URL or title
            id_source = article.get("url") or article.get("title", "")
            external_id = hashlib.sha256(id_source.encode()).hexdigest()[:32]

            # Parse published date
            published_at = None
            if article.get("publishedAt"):
                try:
                    # NewsAPI format: 2024-01-15T10:30:00Z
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
