from __future__ import annotations
"""News ingestion orchestrator."""

from uuid import UUID

import structlog

from src.db.database import Database
from src.db.models import NewsItem as DBNewsItem
from src.news.base import NewsItem, NewsProvider

logger = structlog.get_logger()


class NewsIngestor:
    """
    Orchestrates news ingestion from multiple providers.

    Polls all configured providers, deduplicates articles,
    and stores new items in the database.
    """

    def __init__(self, providers: list[NewsProvider], db: Database):
        self.providers = providers
        self.db = db

    async def ingest(self, queries: list[str] | None = None) -> list[tuple[UUID, NewsItem]]:
        """
        Poll all providers and ingest new news items.

        Args:
            queries: Optional list of search queries to use

        Returns:
            List of (db_id, NewsItem) tuples for newly ingested items
        """
        all_items: list[NewsItem] = []

        # Fetch from all providers
        for provider in self.providers:
            try:
                items = await provider.fetch_latest(queries=queries)
                all_items.extend(items)
                logger.info(
                    "provider_fetched",
                    provider=provider.source_name,
                    count=len(items),
                )
            except Exception as e:
                logger.error(
                    "provider_error",
                    provider=provider.source_name,
                    error=str(e),
                )

        # Deduplicate by external_id + source
        seen: set[tuple[str, str]] = set()
        unique_items: list[NewsItem] = []
        for item in all_items:
            key = (item.source, item.external_id)
            if key not in seen:
                seen.add(key)
                unique_items.append(item)

        # Store in database
        new_items: list[tuple[UUID, NewsItem]] = []
        for item in unique_items:
            try:
                db_item = DBNewsItem(
                    external_id=item.external_id,
                    source=item.source,
                    title=item.title,
                    description=item.description,
                    url=item.url,
                    published_at=item.published_at,
                    keywords=item.keywords,
                    raw_json=item.raw_json,
                )
                news_id = await self.db.insert_news_item(db_item)
                new_items.append((news_id, item))
            except Exception as e:
                logger.error(
                    "news_insert_error",
                    external_id=item.external_id,
                    error=str(e),
                )

        logger.info(
            "ingestion_complete",
            total_fetched=len(all_items),
            unique=len(unique_items),
            new_stored=len(new_items),
        )

        return new_items

    async def get_unprocessed(self, limit: int = 50) -> list[DBNewsItem]:
        """Get news items that haven't been processed yet."""
        return await self.db.get_unprocessed_news(limit)
