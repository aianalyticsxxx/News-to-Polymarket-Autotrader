from __future__ import annotations
"""RSS Feed provider implementation - FREE and UNLIMITED."""

import hashlib
from datetime import datetime
from email.utils import parsedate_to_datetime

import aiohttp
import structlog

from src.news.base import NewsItem, NewsProvider
from src.news.newsapi import extract_keywords

logger = structlog.get_logger()

# Curated list of high-quality breaking news RSS feeds
DEFAULT_FEEDS = {
    # === WIRE SERVICES (FASTEST - Breaking news in 1-2 minutes) ===
    "reuters_world": "https://www.reutersagency.com/feed/?best-regions=world&post_type=best",
    "ap_topnews": "https://rsshub.app/apnews/topics/apf-topnews",

    # === GEOPOLITICAL/MILITARY (Fast for conflicts/strikes) ===
    "bbc_world": "https://feeds.bbci.co.uk/news/world/rss.xml",
    "guardian_world": "https://www.theguardian.com/world/rss",
    "aljazeera": "https://www.aljazeera.com/xml/rss/all.xml",

    # === POLITICS (Elections, government actions) ===
    "politico": "https://www.politico.com/rss/politicopicks.xml",
    "thehill": "https://thehill.com/feed/",

    # === FINANCIAL/MARKETS ===
    "bloomberg_markets": "https://feeds.bloomberg.com/markets/news.rss",
    "yahoo_finance": "https://finance.yahoo.com/news/rssindex",
    "cnbc_topnews": "https://www.cnbc.com/id/100003114/device/rss/rss.html",

    # === CRYPTO (excellent for prediction markets) ===
    "coindesk": "https://www.coindesk.com/arc/outboundfeeds/rss/",
    "cointelegraph": "https://cointelegraph.com/rss",
    "theblock": "https://www.theblock.co/rss.xml",
    "decrypt": "https://decrypt.co/feed",

    # === TECH (for tech/AI markets) ===
    "techcrunch": "https://techcrunch.com/feed/",
    "theverge": "https://www.theverge.com/rss/index.xml",
}


class RSSProvider(NewsProvider):
    """
    RSS Feed aggregator provider.

    Advantages:
    - FREE - no API key needed
    - UNLIMITED - no rate limits
    - FAST - direct feed access
    - RELIABLE - established news sources

    Can be used with any RSS/Atom feed URL.
    """

    def __init__(
        self,
        feeds: dict[str, str] | None = None,
        timeout: int = 10,
    ):
        """
        Initialize RSS provider.

        Args:
            feeds: Dict of {name: url} for RSS feeds. Uses DEFAULT_FEEDS if None.
            timeout: Request timeout in seconds
        """
        self.feeds = feeds or DEFAULT_FEEDS
        self.timeout = timeout
        self._session: aiohttp.ClientSession | None = None

    @property
    def source_name(self) -> str:
        return "rss"

    async def _get_session(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession(
                timeout=aiohttp.ClientTimeout(total=self.timeout)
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
        Fetch latest news from all configured RSS feeds.

        Args:
            queries: Optional filter - only return items matching these keywords
            limit: Maximum items per feed
        """
        session = await self._get_session()
        all_items: list[NewsItem] = []
        seen_ids: set[str] = set()

        for feed_name, feed_url in self.feeds.items():
            try:
                items = await self._fetch_feed(session, feed_name, feed_url, limit)
                for item in items:
                    if item.external_id not in seen_ids:
                        # Filter by queries if provided
                        if queries:
                            text = f"{item.title} {item.description or ''}".lower()
                            if not any(q.lower() in text for q in queries):
                                continue
                        seen_ids.add(item.external_id)
                        all_items.append(item)
            except Exception as e:
                logger.warning("rss_feed_error", feed=feed_name, error=str(e))

        # Sort by published date (newest first)
        all_items.sort(
            key=lambda x: x.published_at or datetime.min.replace(tzinfo=None),
            reverse=True,
        )

        logger.info("rss_fetched", count=len(all_items), feeds=len(self.feeds))
        return all_items[:limit * 2]  # Return more since we're aggregating

    async def _fetch_feed(
        self,
        session: aiohttp.ClientSession,
        feed_name: str,
        feed_url: str,
        limit: int,
    ) -> list[NewsItem]:
        """Fetch and parse a single RSS feed."""
        try:
            async with session.get(feed_url) as response:
                if response.status != 200:
                    logger.warning("rss_feed_http_error", feed=feed_name, status=response.status)
                    return []

                content = await response.text()
                return self._parse_feed(feed_name, content, limit)
        except Exception as e:
            logger.warning("rss_fetch_error", feed=feed_name, error=str(e))
            return []

    def _parse_feed(self, feed_name: str, content: str, limit: int) -> list[NewsItem]:
        """Parse RSS/Atom feed content into NewsItem objects."""
        items = []

        # Simple XML parsing without external dependencies
        # Handle both RSS and Atom formats
        try:
            if "<feed" in content:
                items = self._parse_atom(feed_name, content, limit)
            else:
                items = self._parse_rss(feed_name, content, limit)
        except Exception as e:
            logger.warning("rss_parse_error", feed=feed_name, error=str(e))

        return items

    def _parse_rss(self, feed_name: str, content: str, limit: int) -> list[NewsItem]:
        """Parse RSS 2.0 format."""
        import re

        items = []
        # Extract items using regex (simple, no deps)
        item_pattern = re.compile(r"<item>(.*?)</item>", re.DOTALL)
        title_pattern = re.compile(r"<title>(?:<!\[CDATA\[)?(.*?)(?:\]\]>)?</title>", re.DOTALL)
        desc_pattern = re.compile(r"<description>(?:<!\[CDATA\[)?(.*?)(?:\]\]>)?</description>", re.DOTALL)
        link_pattern = re.compile(r"<link>(?:<!\[CDATA\[)?(.*?)(?:\]\]>)?</link>", re.DOTALL)
        date_pattern = re.compile(r"<pubDate>(.*?)</pubDate>", re.DOTALL)
        guid_pattern = re.compile(r"<guid[^>]*>(.*?)</guid>", re.DOTALL)

        for match in item_pattern.finditer(content):
            if len(items) >= limit:
                break

            item_xml = match.group(1)

            # Extract fields
            title_match = title_pattern.search(item_xml)
            desc_match = desc_pattern.search(item_xml)
            link_match = link_pattern.search(item_xml)
            date_match = date_pattern.search(item_xml)
            guid_match = guid_pattern.search(item_xml)

            title = title_match.group(1).strip() if title_match else ""
            description = desc_match.group(1).strip() if desc_match else None
            url = link_match.group(1).strip() if link_match else None
            guid = guid_match.group(1).strip() if guid_match else url or title

            # Clean HTML from description
            if description:
                description = re.sub(r"<[^>]+>", "", description)
                description = description[:500]  # Limit length

            # Parse date
            published_at = None
            if date_match:
                try:
                    published_at = parsedate_to_datetime(date_match.group(1).strip())
                except Exception:
                    pass

            # Generate stable ID
            external_id = hashlib.sha256(guid.encode()).hexdigest()[:32]

            # Extract keywords
            text = f"{title} {description or ''}"
            keywords = extract_keywords(text)

            if title:  # Only add if we have a title
                items.append(
                    NewsItem(
                        external_id=external_id,
                        source=f"rss:{feed_name}",
                        title=title,
                        description=description,
                        url=url,
                        published_at=published_at,
                        keywords=keywords,
                        raw_json={"feed": feed_name, "guid": guid},
                    )
                )

        return items

    def _parse_atom(self, feed_name: str, content: str, limit: int) -> list[NewsItem]:
        """Parse Atom format."""
        import re

        items = []
        entry_pattern = re.compile(r"<entry>(.*?)</entry>", re.DOTALL)
        title_pattern = re.compile(r"<title[^>]*>(.*?)</title>", re.DOTALL)
        summary_pattern = re.compile(r"<summary[^>]*>(.*?)</summary>", re.DOTALL)
        link_pattern = re.compile(r'<link[^>]*href="([^"]+)"', re.DOTALL)
        date_pattern = re.compile(r"<(?:published|updated)>(.*?)</(?:published|updated)>", re.DOTALL)
        id_pattern = re.compile(r"<id>(.*?)</id>", re.DOTALL)

        for match in entry_pattern.finditer(content):
            if len(items) >= limit:
                break

            entry_xml = match.group(1)

            title_match = title_pattern.search(entry_xml)
            summary_match = summary_pattern.search(entry_xml)
            link_match = link_pattern.search(entry_xml)
            date_match = date_pattern.search(entry_xml)
            id_match = id_pattern.search(entry_xml)

            title = title_match.group(1).strip() if title_match else ""
            description = summary_match.group(1).strip() if summary_match else None
            url = link_match.group(1).strip() if link_match else None
            atom_id = id_match.group(1).strip() if id_match else url or title

            # Clean HTML
            if description:
                description = re.sub(r"<[^>]+>", "", description)
                description = description[:500]

            # Parse date
            published_at = None
            if date_match:
                try:
                    date_str = date_match.group(1).strip()
                    published_at = datetime.fromisoformat(date_str.replace("Z", "+00:00"))
                except Exception:
                    pass

            external_id = hashlib.sha256(atom_id.encode()).hexdigest()[:32]
            text = f"{title} {description or ''}"
            keywords = extract_keywords(text)

            if title:
                items.append(
                    NewsItem(
                        external_id=external_id,
                        source=f"rss:{feed_name}",
                        title=title,
                        description=description,
                        url=url,
                        published_at=published_at,
                        keywords=keywords,
                        raw_json={"feed": feed_name, "id": atom_id},
                    )
                )

        return items
