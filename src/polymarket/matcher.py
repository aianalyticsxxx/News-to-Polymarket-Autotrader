from __future__ import annotations
"""Market matching logic."""

import asyncio
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import TYPE_CHECKING
from uuid import UUID

import structlog

from src.db.database import Database
from src.db.models import NewsMarketCandidate
from src.news.base import NewsItem
from src.polymarket.client import PolymarketClient
from src.polymarket.types import Market

if TYPE_CHECKING:
    from src.decision.engine import DecisionEngine

logger = structlog.get_logger()


@dataclass
class MatchResult:
    """Result of matching a news item to markets."""

    news_id: UUID
    candidates: list[tuple[Market, Decimal]]  # (market, relevance_score)
    best_match: Market | None
    best_score: Decimal


class MarketMatcher:
    """
    Matches news items to relevant Polymarket markets.

    Uses AI-powered search query generation for better market matching.
    """

    def __init__(
        self,
        polymarket_client: PolymarketClient,
        db: Database,
        decision_engine: "DecisionEngine | None" = None,
        min_liquidity: float = 1000.0,
        max_resolution_days: int = 30,
        min_relevance_score: float = 0.25,  # Stricter: require meaningful match
        use_ai_search: bool = True,
    ):
        self.client = polymarket_client
        self.db = db
        self.decision_engine = decision_engine
        self.min_liquidity = min_liquidity
        self.max_resolution_days = max_resolution_days
        self.min_relevance_score = min_relevance_score
        self.use_ai_search = use_ai_search and decision_engine is not None

    async def find_matches(
        self,
        news_item: NewsItem,
        news_id: UUID,
        limit: int = 5,
    ) -> MatchResult:
        """
        Find matching markets for a news item.

        Args:
            news_item: The news article to match
            news_id: Database ID of the news item
            limit: Maximum number of candidates to return

        Returns:
            MatchResult with scored candidates
        """
        # Generate search queries using AI or fall back to keywords
        if self.use_ai_search and self.decision_engine:
            search_queries = await self.decision_engine.generate_search_queries(
                news_item.title
            )
            logger.info(
                "matching_news_ai",
                news_id=str(news_id),
                queries=search_queries,
            )
        else:
            # Fallback: use keywords from news item
            keywords = news_item.keywords[:5]
            if not keywords:
                keywords = news_item.title.lower().split()[:5]
            search_queries = [" ".join(keywords)]
            logger.info("matching_news", news_id=str(news_id), keywords=keywords)

        # Flatten all AI-generated queries into individual keywords for better matching
        # e.g., ["Khamenei death", "Iran leader"] -> ["khamenei", "death", "iran", "leader"]
        all_keywords: set[str] = set()
        for query in search_queries:
            for word in query.lower().split():
                if len(word) >= 3:  # Skip short words
                    all_keywords.add(word)

        # Search with flattened keywords (single search for efficiency)
        markets = await self.client.search_markets(list(all_keywords), limit=20)

        # Score each market - pass the AI-generated keywords for better matching
        candidates: list[tuple[Market, Decimal]] = []
        for market in markets:
            score = self._calculate_relevance(news_item, market, ai_keywords=list(all_keywords))
            if score >= Decimal(str(self.min_relevance_score)):
                candidates.append((market, score))

        # Sort by score descending
        candidates.sort(key=lambda x: x[1], reverse=True)
        candidates = candidates[:limit]

        # Store candidates in database
        for market, score in candidates:
            await self._store_candidate(news_id, market, score, news_item.keywords, news_item.title)

        # Determine best match
        best_match = None
        best_score = Decimal("0")
        if candidates:
            best_match, best_score = candidates[0]

        logger.info(
            "matching_complete",
            news_id=str(news_id),
            candidates=len(candidates),
            best_score=float(best_score),
        )

        return MatchResult(
            news_id=news_id,
            candidates=candidates,
            best_match=best_match,
            best_score=best_score,
        )

    def _calculate_relevance(
        self, news: NewsItem, market: Market, ai_keywords: list[str] | None = None
    ) -> Decimal:
        """
        Calculate relevance score between news and market.

        STRICT scoring - requires meaningful keyword overlap.
        Returns 0 if no real connection exists.

        Scoring factors:
        - Keyword overlap (0.0-0.7) - MUST have at least 2 meaningful matches
        - Market liquidity bonus (0.0-0.15)
        - Time to resolution bonus (0.0-0.1)
        - Market activity bonus (0.05 if active)
        """
        # Skip common/stop words that match everything
        stop_words = {
            "will", "the", "and", "for", "that", "this", "with", "from",
            "have", "been", "were", "being", "what", "when", "where",
            "which", "there", "their", "about", "into", "more", "some",
            "could", "would", "should", "before", "after", "during",
            "between", "through", "against", "under", "over", "than",
            "best", "first", "last", "next", "year", "years", "day", "days",
            "make", "made", "making", "win", "won", "winning", "new", "news",
            "one", "two", "three", "million", "billion", "percent",
        }

        # 1. Keyword overlap - THE MOST IMPORTANT FACTOR
        # Strip punctuation from words for better matching
        import string
        def clean_word(w: str) -> str:
            return w.lower().strip(string.punctuation)

        news_keywords = set(clean_word(w) for w in news.keywords if len(clean_word(w)) >= 4)
        news_title_words = set(clean_word(w) for w in news.title.split() if len(clean_word(w)) >= 4)
        all_news_words = (news_keywords | news_title_words) - stop_words

        # Include AI-generated keywords for better matching (from search queries)
        if ai_keywords:
            ai_words = set(clean_word(w) for w in ai_keywords if len(clean_word(w)) >= 4) - stop_words
            all_news_words = all_news_words | ai_words

        market_text = f"{market.question} {' '.join(market.tags)}".lower()
        market_words = set(clean_word(w) for w in market_text.split() if len(clean_word(w)) >= 4) - stop_words

        # Calculate meaningful overlap
        overlap = all_news_words & market_words

        # STRICT REQUIREMENT: Must have at least 2 meaningful overlapping words
        # Single-word matches (even proper nouns) are too weak - they match unrelated topics
        # E.g., "Trump on Venezuela" would match "Trump Fed chair" - not useful
        if len(overlap) < 2:
            return Decimal("0")  # No meaningful connection

        # Calculate keyword score - need substantial match
        if not all_news_words:
            return Decimal("0")

        match_ratio = len(overlap) / len(all_news_words)
        # Scale: 2 matches = ~0.25, 3 matches = ~0.35, 4+ matches = 0.4-0.7
        if len(overlap) >= 4:
            keyword_score = min(Decimal(str(0.4 + match_ratio * 0.3)), Decimal("0.7"))
        elif len(overlap) >= 3:
            keyword_score = Decimal(str(0.3 + match_ratio * 0.1))
        else:  # 2 matches or proper noun
            keyword_score = Decimal(str(0.2 + match_ratio * 0.1))

        score = keyword_score

        # 2. Liquidity bonus (up to 0.15) - only if we have keyword match
        if market.liquidity >= Decimal(str(self.min_liquidity)):
            liq_factor = min(float(market.liquidity) / 100000, 1.0)
            score += Decimal(str(liq_factor * 0.15))

        # 3. Resolution time - REJECT if already closed
        if market.close_time:
            now = datetime.now(timezone.utc)
            days_to_close = (market.close_time - now).days

            if days_to_close < 0:
                # Already closed - return 0
                return Decimal("0")
            elif 1 <= days_to_close <= self.max_resolution_days:
                time_score = 1.0 - (days_to_close / self.max_resolution_days) * 0.5
                score += Decimal(str(time_score * 0.1))
            # No bonus for markets > max_resolution_days

        # 4. Activity bonus (0.05 if active)
        if market.is_active:
            score += Decimal("0.05")

        return score

    async def _store_candidate(
        self,
        news_id: UUID,
        market: Market,
        score: Decimal,
        keywords: list[str],
        news_title: str = "",
    ) -> None:
        """Store a candidate match in the database."""
        # First, ensure market is in DB
        from src.db.models import Market as DBMarket

        db_market = DBMarket(
            id=market.id,
            question=market.question,
            category=market.category,
            tags=market.tags,
            close_time=market.close_time,
            liquidity=market.liquidity,
            volume=market.volume,
            yes_price=market.yes_price,
            no_price=market.no_price,
            outcome_count=market.outcome_count,
            is_active=market.is_active,
        )
        await self.db.upsert_market(db_market)

        # Calculate meaningful overlap (same logic as _calculate_relevance)
        import string
        def clean_word(w: str) -> str:
            return w.lower().strip(string.punctuation)

        stop_words = {
            "will", "the", "and", "for", "that", "this", "with", "from",
            "have", "been", "were", "being", "what", "when", "where",
            "which", "there", "their", "about", "into", "more", "some",
            "one", "two", "three", "million", "billion", "percent",
        }
        market_text = f"{market.question} {' '.join(market.tags)}".lower()
        market_words = set(clean_word(w) for w in market_text.split() if len(clean_word(w)) >= 4) - stop_words

        # Get meaningful keywords from news
        news_words = set(clean_word(w) for w in keywords if len(clean_word(w)) >= 4) - stop_words
        title_words = set(clean_word(w) for w in news_title.split() if len(clean_word(w)) >= 4) - stop_words
        all_news_words = news_words | title_words

        overlap = list(all_news_words & market_words)

        candidate = NewsMarketCandidate(
            news_id=news_id,
            market_id=market.id,
            relevance_score=score,
            keyword_overlap=overlap,
        )
        await self.db.insert_candidate(candidate)
