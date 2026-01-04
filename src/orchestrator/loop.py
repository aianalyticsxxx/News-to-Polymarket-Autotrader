from __future__ import annotations
"""Main orchestration loop."""

import asyncio
from dataclasses import dataclass, field
from datetime import datetime, timezone

import structlog

from src.db.database import Database
from src.db.models import AIDecision, TradeAction
from src.decision.engine import DecisionEngine
from src.news.base import NewsItem
from src.news.ingestor import NewsIngestor
from src.polymarket.matcher import MarketMatcher
from src.trading.executor import TradeExecutor

logger = structlog.get_logger()


@dataclass
class CycleStats:
    """Statistics for one processing cycle."""

    started_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    news_ingested: int = 0
    news_processed: int = 0
    markets_matched: int = 0
    decisions_made: int = 0
    trades_executed: int = 0
    trades_skipped: int = 0
    errors: list[str] = field(default_factory=list)

    @property
    def duration_seconds(self) -> float:
        return (datetime.now(timezone.utc) - self.started_at).total_seconds()


class Orchestrator:
    """
    Main orchestration loop for the auto-trader.

    Coordinates:
    1. News ingestion
    2. Market matching
    3. AI decisions
    4. Trade execution
    """

    def __init__(
        self,
        news_ingestor: NewsIngestor,
        market_matcher: MarketMatcher,
        decision_engine: DecisionEngine,
        trade_executor: TradeExecutor,
        db: Database,
        search_queries: list[str] | None = None,
    ):
        self.news_ingestor = news_ingestor
        self.market_matcher = market_matcher
        self.decision_engine = decision_engine
        self.trade_executor = trade_executor
        self.db = db
        self.search_queries = search_queries or [
            "bitcoin", "ethereum", "crypto",
            "trump", "biden", "election",
        ]
        self._running = False

    async def run_cycle(self) -> CycleStats:
        """
        Run one full processing cycle.

        Steps:
        1. Ingest new news
        2. For each unprocessed news item:
           a. Find matching markets
           b. For top match, call AI decision
           c. If YES/NO and risk checks pass, execute trade
        3. Return stats
        """
        stats = CycleStats()

        try:
            # Step 1: Ingest news
            logger.info("cycle_starting", queries=self.search_queries)
            new_items = await self.news_ingestor.ingest(queries=self.search_queries)
            stats.news_ingested = len(new_items)

            # Step 2: Get unprocessed news (includes newly ingested + any previous failures)
            unprocessed = await self.news_ingestor.get_unprocessed(limit=50)

            for db_news in unprocessed:
                try:
                    stats.news_processed += 1

                    # Convert DB model to NewsItem for processing
                    news_item = NewsItem(
                        external_id=db_news.external_id,
                        source=db_news.source,
                        title=db_news.title,
                        description=db_news.description,
                        url=db_news.url,
                        published_at=db_news.published_at,
                        keywords=db_news.keywords,
                        raw_json=db_news.raw_json,
                    )

                    # Step 2a: Find matching markets
                    match_result = await self.market_matcher.find_matches(
                        news_item=news_item,
                        news_id=db_news.id,
                    )

                    if not match_result.best_match:
                        logger.debug("no_market_match", news_id=str(db_news.id))
                        await self.db.mark_news_processed(db_news.id)
                        continue

                    stats.markets_matched += 1

                    # Step 2b: Get AI decision
                    decision = await self.decision_engine.decide(
                        news=news_item,
                        market=match_result.best_match,
                    )

                    # Store decision
                    ai_decision = AIDecision(
                        news_id=db_news.id,
                        market_id=match_result.best_match.id,
                        action=TradeAction(decision.action),
                        confidence=decision.confidence,
                        rationale=decision.rationale,
                        raw_response=decision.raw_response,
                        model_used=decision.model_used,
                        prompt_tokens=decision.prompt_tokens,
                        completion_tokens=decision.completion_tokens,
                    )
                    decision_id = await self.db.insert_decision(ai_decision)
                    stats.decisions_made += 1

                    # Step 2c: Execute trade if YES/NO
                    if decision.action in ("YES", "NO"):
                        trade = await self.trade_executor.execute_trade(
                            market=match_result.best_match,
                            side=decision.action,
                            confidence=decision.confidence,
                            decision_id=decision_id,
                        )

                        if trade:
                            stats.trades_executed += 1
                        else:
                            stats.trades_skipped += 1
                    else:
                        stats.trades_skipped += 1

                    # Mark news as processed
                    await self.db.mark_news_processed(db_news.id)

                except Exception as e:
                    error_msg = f"Error processing news {db_news.id}: {e}"
                    logger.error("news_processing_error", news_id=str(db_news.id), error=str(e))
                    stats.errors.append(error_msg)

        except Exception as e:
            error_msg = f"Cycle error: {e}"
            logger.error("cycle_error", error=str(e))
            stats.errors.append(error_msg)

        logger.info(
            "cycle_complete",
            duration=stats.duration_seconds,
            news_ingested=stats.news_ingested,
            news_processed=stats.news_processed,
            markets_matched=stats.markets_matched,
            decisions_made=stats.decisions_made,
            trades_executed=stats.trades_executed,
            errors=len(stats.errors),
        )

        return stats

    async def run_loop(self, interval_seconds: int = 60) -> None:
        """
        Run the processing loop continuously.

        Args:
            interval_seconds: Seconds to wait between cycles
        """
        self._running = True
        logger.info("loop_starting", interval=interval_seconds)

        while self._running:
            try:
                await self.run_cycle()
            except Exception as e:
                logger.error("loop_cycle_error", error=str(e))

            if self._running:
                logger.info("loop_sleeping", seconds=interval_seconds)
                await asyncio.sleep(interval_seconds)

        logger.info("loop_stopped")

    def stop(self) -> None:
        """Signal the loop to stop."""
        self._running = False
        logger.info("loop_stop_requested")
