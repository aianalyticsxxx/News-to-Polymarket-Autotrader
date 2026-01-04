from __future__ import annotations
"""Database connection and query management."""

import json
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any
from uuid import UUID

import asyncpg
import structlog

from src.config import get_settings
from src.db.models import (
    AIDecision,
    Market,
    NewsItem,
    NewsMarketCandidate,
    Trade,
    TradeAction,
    TradingMode,
)

logger = structlog.get_logger()


class Database:
    """Async PostgreSQL database connection manager."""

    def __init__(self, database_url: str):
        self.database_url = database_url
        self._pool: asyncpg.Pool | None = None

    async def connect(self) -> None:
        """Create connection pool."""
        self._pool = await asyncpg.create_pool(
            self.database_url,
            min_size=2,
            max_size=10,
        )
        logger.info("database_connected")

    async def disconnect(self) -> None:
        """Close connection pool."""
        if self._pool:
            await self._pool.close()
            logger.info("database_disconnected")

    async def close(self) -> None:
        """Alias for disconnect()."""
        await self.disconnect()

    @asynccontextmanager
    async def connection(self):
        """Get a connection from the pool."""
        if not self._pool:
            raise RuntimeError("Database not connected. Call connect() first.")
        async with self._pool.acquire() as conn:
            yield conn

    # ─────────────────────────────────────────────────────────────────
    # News Items
    # ─────────────────────────────────────────────────────────────────

    async def insert_news_item(self, item: NewsItem) -> UUID:
        """Insert a news item, returning its ID. Skips if duplicate."""
        async with self.connection() as conn:
            row = await conn.fetchrow(
                """
                INSERT INTO news_items (external_id, source, title, description, url, published_at, keywords, raw_json)
                VALUES ($1, $2, $3, $4, $5, $6, $7, $8)
                ON CONFLICT (source, external_id) DO NOTHING
                RETURNING id
                """,
                item.external_id,
                item.source,
                item.title,
                item.description,
                item.url,
                item.published_at,
                item.keywords,
                json.dumps(item.raw_json) if item.raw_json else None,
            )
            if row:
                return row["id"]
            # Already exists, fetch existing ID
            existing = await conn.fetchrow(
                "SELECT id FROM news_items WHERE source = $1 AND external_id = $2",
                item.source,
                item.external_id,
            )
            return existing["id"]

    async def get_unprocessed_news(self, limit: int = 50) -> list[NewsItem]:
        """Get news items that haven't been processed yet."""
        async with self.connection() as conn:
            rows = await conn.fetch(
                """
                SELECT id, external_id, source, title, description, url, published_at, keywords, raw_json, processed_at, created_at
                FROM news_items
                WHERE processed_at IS NULL
                ORDER BY published_at DESC NULLS LAST
                LIMIT $1
                """,
                limit,
            )
            return [self._row_to_news_item(row) for row in rows]

    async def mark_news_processed(self, news_id: UUID) -> None:
        """Mark a news item as processed."""
        async with self.connection() as conn:
            await conn.execute(
                "UPDATE news_items SET processed_at = $1 WHERE id = $2",
                datetime.now(timezone.utc),
                news_id,
            )

    async def get_news_by_id(self, news_id: UUID) -> NewsItem | None:
        """Get a news item by ID."""
        async with self.connection() as conn:
            row = await conn.fetchrow(
                """
                SELECT id, external_id, source, title, description, url, published_at, keywords, raw_json, processed_at, created_at
                FROM news_items
                WHERE id = $1
                """,
                news_id,
            )
            return self._row_to_news_item(row) if row else None

    def _row_to_news_item(self, row: asyncpg.Record) -> NewsItem:
        """Convert a database row to NewsItem."""
        return NewsItem(
            id=row["id"],
            external_id=row["external_id"],
            source=row["source"],
            title=row["title"],
            description=row["description"],
            url=row["url"],
            published_at=row["published_at"],
            keywords=row["keywords"] or [],
            raw_json=json.loads(row["raw_json"]) if row["raw_json"] else None,
            processed_at=row["processed_at"],
            created_at=row["created_at"],
        )

    # ─────────────────────────────────────────────────────────────────
    # Markets
    # ─────────────────────────────────────────────────────────────────

    async def upsert_market(self, market: Market) -> None:
        """Insert or update a market."""
        async with self.connection() as conn:
            await conn.execute(
                """
                INSERT INTO markets (id, question, category, tags, close_time, liquidity, volume, prices_json, outcome_count, is_active, last_fetched_at)
                VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)
                ON CONFLICT (id) DO UPDATE SET
                    question = EXCLUDED.question,
                    category = EXCLUDED.category,
                    tags = EXCLUDED.tags,
                    close_time = EXCLUDED.close_time,
                    liquidity = EXCLUDED.liquidity,
                    volume = EXCLUDED.volume,
                    prices_json = EXCLUDED.prices_json,
                    outcome_count = EXCLUDED.outcome_count,
                    is_active = EXCLUDED.is_active,
                    last_fetched_at = EXCLUDED.last_fetched_at
                """,
                market.id,
                market.question,
                market.category,
                market.tags,
                market.close_time,
                market.liquidity,
                market.volume,
                json.dumps({"yes": float(market.yes_price), "no": float(market.no_price)}),
                market.outcome_count,
                market.is_active,
                datetime.now(timezone.utc),
            )

    async def get_market(self, market_id: str) -> Market | None:
        """Get a market by ID."""
        async with self.connection() as conn:
            row = await conn.fetchrow("SELECT * FROM markets WHERE id = $1", market_id)
            return self._row_to_market(row) if row else None

    def _row_to_market(self, row: asyncpg.Record) -> Market:
        """Convert a database row to Market."""
        prices = json.loads(row["prices_json"]) if row["prices_json"] else {}
        return Market(
            id=row["id"],
            question=row["question"],
            category=row["category"],
            tags=row["tags"] or [],
            close_time=row["close_time"],
            liquidity=Decimal(str(row["liquidity"])) if row["liquidity"] else Decimal("0"),
            volume=Decimal(str(row["volume"])) if row["volume"] else Decimal("0"),
            yes_price=Decimal(str(prices.get("yes", 0.5))),
            no_price=Decimal(str(prices.get("no", 0.5))),
            outcome_count=row["outcome_count"],
            is_active=row["is_active"],
            last_fetched_at=row["last_fetched_at"],
            created_at=row["created_at"],
        )

    # ─────────────────────────────────────────────────────────────────
    # News-Market Candidates
    # ─────────────────────────────────────────────────────────────────

    async def insert_candidate(self, candidate: NewsMarketCandidate) -> UUID:
        """Insert a news-market candidate match."""
        async with self.connection() as conn:
            row = await conn.fetchrow(
                """
                INSERT INTO news_market_candidates (news_id, market_id, relevance_score, keyword_overlap)
                VALUES ($1, $2, $3, $4)
                ON CONFLICT (news_id, market_id) DO UPDATE SET
                    relevance_score = EXCLUDED.relevance_score,
                    keyword_overlap = EXCLUDED.keyword_overlap
                RETURNING id
                """,
                candidate.news_id,
                candidate.market_id,
                candidate.relevance_score,
                candidate.keyword_overlap,
            )
            return row["id"]

    async def get_top_candidate_for_news(self, news_id: UUID) -> NewsMarketCandidate | None:
        """Get the highest-scoring candidate market for a news item."""
        async with self.connection() as conn:
            row = await conn.fetchrow(
                """
                SELECT nmc.*, m.is_active, m.close_time, m.liquidity
                FROM news_market_candidates nmc
                JOIN markets m ON nmc.market_id = m.id
                WHERE nmc.news_id = $1
                  AND m.is_active = true
                ORDER BY nmc.relevance_score DESC
                LIMIT 1
                """,
                news_id,
            )
            if not row:
                return None
            return NewsMarketCandidate(
                id=row["id"],
                news_id=row["news_id"],
                market_id=row["market_id"],
                relevance_score=Decimal(str(row["relevance_score"])),
                keyword_overlap=row["keyword_overlap"] or [],
                created_at=row["created_at"],
            )

    # ─────────────────────────────────────────────────────────────────
    # AI Decisions
    # ─────────────────────────────────────────────────────────────────

    async def insert_decision(self, decision: AIDecision) -> UUID:
        """Insert an AI decision."""
        async with self.connection() as conn:
            row = await conn.fetchrow(
                """
                INSERT INTO ai_decisions (news_id, market_id, action, confidence, rationale, raw_response, model_used, prompt_tokens, completion_tokens)
                VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9)
                RETURNING id
                """,
                decision.news_id,
                decision.market_id,
                decision.action.value,
                decision.confidence,
                decision.rationale,
                json.dumps(decision.raw_response) if decision.raw_response else None,
                decision.model_used,
                decision.prompt_tokens,
                decision.completion_tokens,
            )
            return row["id"]

    async def get_recent_decisions(self, limit: int = 20) -> list[AIDecision]:
        """Get recent AI decisions."""
        async with self.connection() as conn:
            rows = await conn.fetch(
                """
                SELECT * FROM ai_decisions
                ORDER BY created_at DESC
                LIMIT $1
                """,
                limit,
            )
            return [self._row_to_decision(row) for row in rows]

    def _row_to_decision(self, row: asyncpg.Record) -> AIDecision:
        """Convert a database row to AIDecision."""
        return AIDecision(
            id=row["id"],
            news_id=row["news_id"],
            market_id=row["market_id"],
            action=TradeAction(row["action"]),
            confidence=Decimal(str(row["confidence"])),
            rationale=row["rationale"],
            raw_response=json.loads(row["raw_response"]) if row["raw_response"] else None,
            model_used=row["model_used"],
            prompt_tokens=row["prompt_tokens"],
            completion_tokens=row["completion_tokens"],
            created_at=row["created_at"],
        )

    # ─────────────────────────────────────────────────────────────────
    # Trades
    # ─────────────────────────────────────────────────────────────────

    async def insert_trade(self, trade: Trade) -> UUID:
        """Insert a trade record."""
        async with self.connection() as conn:
            row = await conn.fetchrow(
                """
                INSERT INTO trades (decision_id, market_id, side, size, price, order_id, tx_hash, status, mode, error_message)
                VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10)
                RETURNING id
                """,
                trade.decision_id,
                trade.market_id,
                trade.side.value,
                trade.size,
                trade.price,
                trade.order_id,
                trade.tx_hash,
                trade.status.value,
                trade.mode.value,
                trade.error_message,
            )
            return row["id"]

    async def update_trade_status(
        self,
        trade_id: UUID,
        status: str,
        price: Decimal | None = None,
        order_id: str | None = None,
        tx_hash: str | None = None,
        error_message: str | None = None,
    ) -> None:
        """Update a trade's status and fill details."""
        async with self.connection() as conn:
            await conn.execute(
                """
                UPDATE trades SET
                    status = $2,
                    price = COALESCE($3, price),
                    order_id = COALESCE($4, order_id),
                    tx_hash = COALESCE($5, tx_hash),
                    error_message = COALESCE($6, error_message),
                    updated_at = NOW()
                WHERE id = $1
                """,
                trade_id,
                status,
                price,
                order_id,
                tx_hash,
                error_message,
            )

    async def get_recent_trades(self, limit: int = 20) -> list[Trade]:
        """Get recent trades."""
        async with self.connection() as conn:
            rows = await conn.fetch(
                "SELECT * FROM trades ORDER BY created_at DESC LIMIT $1",
                limit,
            )
            return [self._row_to_trade(row) for row in rows]

    async def get_today_trades(self) -> list[Trade]:
        """Get all trades from today (UTC)."""
        async with self.connection() as conn:
            rows = await conn.fetch(
                """
                SELECT * FROM trades
                WHERE created_at >= CURRENT_DATE
                ORDER BY created_at DESC
                """
            )
            return [self._row_to_trade(row) for row in rows]

    async def get_position_for_market(self, market_id: str) -> Decimal:
        """Get total position size for a market (sum of filled trade sizes)."""
        async with self.connection() as conn:
            row = await conn.fetchrow(
                """
                SELECT COALESCE(SUM(size), 0) as total
                FROM trades
                WHERE market_id = $1 AND status = 'filled'
                """,
                market_id,
            )
            return Decimal(str(row["total"]))

    def _row_to_trade(self, row: asyncpg.Record) -> Trade:
        """Convert a database row to Trade."""
        return Trade(
            id=row["id"],
            decision_id=row["decision_id"],
            market_id=row["market_id"],
            side=TradeAction(row["side"]),
            size=Decimal(str(row["size"])),
            price=Decimal(str(row["price"])) if row["price"] else None,
            order_id=row["order_id"],
            tx_hash=row["tx_hash"],
            status=row["status"],
            mode=TradingMode(row["mode"]),
            error_message=row["error_message"],
            pnl=Decimal(str(row["pnl"])) if row["pnl"] else None,
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )

    # ─────────────────────────────────────────────────────────────────
    # Settings
    # ─────────────────────────────────────────────────────────────────

    async def get_setting(self, key: str, default: Any = None) -> Any:
        """Get a setting value by key."""
        async with self.connection() as conn:
            row = await conn.fetchrow(
                "SELECT value_json FROM settings WHERE key = $1",
                key,
            )
            if row:
                return json.loads(row["value_json"])
            return default

    async def set_setting(self, key: str, value: Any) -> None:
        """Set a setting value."""
        async with self.connection() as conn:
            await conn.execute(
                """
                INSERT INTO settings (key, value_json, updated_at)
                VALUES ($1, $2, NOW())
                ON CONFLICT (key) DO UPDATE SET
                    value_json = EXCLUDED.value_json,
                    updated_at = NOW()
                """,
                key,
                json.dumps(value),
            )


# Global database instance
_db: Database | None = None


async def get_database() -> Database:
    """Get or create the database instance."""
    global _db
    if _db is None:
        settings = get_settings()
        _db = Database(settings.database_url)
        await _db.connect()
    return _db
