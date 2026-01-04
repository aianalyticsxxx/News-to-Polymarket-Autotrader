from __future__ import annotations
"""Trade execution logic."""

from decimal import Decimal
from uuid import UUID

import structlog

from src.config import TradingMode
from src.db.database import Database
from src.db.models import Trade, TradeStatus
from src.db.models import TradingMode as DBTradingMode
from src.polymarket.client import PolymarketClient
from src.polymarket.types import Market
from src.trading.risk import RiskManager

logger = structlog.get_logger()


class TradeExecutor:
    """
    Executes trades on Polymarket.

    Supports both paper trading (simulation) and live trading.
    Integrates with RiskManager for pre-trade checks.
    """

    def __init__(
        self,
        polymarket_client: PolymarketClient,
        risk_manager: RiskManager,
        db: Database,
        trading_mode: TradingMode = TradingMode.PAPER,
    ):
        self.client = polymarket_client
        self.risk_manager = risk_manager
        self.db = db
        self.trading_mode = trading_mode

    async def execute_trade(
        self,
        market: Market,
        side: str,  # "YES" or "NO"
        confidence: float,
        decision_id: UUID | None = None,
    ) -> Trade | None:
        """
        Execute a trade with risk checks.

        Args:
            market: The market to trade on
            side: "YES" or "NO"
            confidence: AI confidence level
            decision_id: Optional link to the AI decision

        Returns:
            Trade record if executed, None if blocked
        """
        if self.trading_mode == TradingMode.OFF:
            logger.info("trading_disabled", market_id=market.id, side=side)
            return None

        # Calculate trade size based on confidence
        size_usd = await self.risk_manager.get_trade_size(confidence)

        # Run risk checks
        risk_check = await self.risk_manager.check_trade(
            market=market,
            side=side,
            size_usd=float(size_usd),
            confidence=confidence,
        )

        if not risk_check.allowed:
            logger.warning(
                "trade_blocked_by_risk",
                market_id=market.id,
                side=side,
                reason=risk_check.reason,
            )
            return None

        # Use adjusted size if risk manager modified it
        final_size = risk_check.adjusted_size or size_usd

        # Create trade record
        trade = Trade(
            decision_id=decision_id,
            market_id=market.id,
            side=side,
            size=final_size,
            status=TradeStatus.PENDING,
            mode=DBTradingMode.PAPER if self.trading_mode == TradingMode.PAPER else DBTradingMode.LIVE,
        )

        # Execute the order
        try:
            order_result = await self.client.place_order(
                market_id=market.id,
                side=side,
                size_usd=float(final_size),
            )

            # Update trade with result
            trade.order_id = order_result.order_id
            trade.price = order_result.avg_price
            trade.tx_hash = order_result.tx_hash

            if order_result.status == "filled":
                trade.status = TradeStatus.FILLED
            elif order_result.status == "partial":
                trade.status = TradeStatus.PARTIAL
            elif order_result.status == "failed":
                trade.status = TradeStatus.FAILED
                trade.error_message = order_result.error

            logger.info(
                "trade_executed",
                market_id=market.id,
                side=side,
                size=float(final_size),
                price=float(order_result.avg_price),
                status=trade.status.value,
                mode=self.trading_mode.value,
            )

        except Exception as e:
            trade.status = TradeStatus.FAILED
            trade.error_message = str(e)
            logger.error(
                "trade_execution_error",
                market_id=market.id,
                side=side,
                error=str(e),
            )

        # Save to database
        trade.id = await self.db.insert_trade(trade)

        return trade

    async def get_open_positions(self) -> list[dict]:
        """Get summary of open positions."""
        trades = await self.db.get_recent_trades(limit=100)

        # Group by market
        positions: dict[str, dict] = {}
        for trade in trades:
            if trade.status != TradeStatus.FILLED:
                continue

            if trade.market_id not in positions:
                positions[trade.market_id] = {
                    "market_id": trade.market_id,
                    "yes_size": Decimal("0"),
                    "no_size": Decimal("0"),
                    "total_cost": Decimal("0"),
                }

            if trade.side.value == "YES":
                positions[trade.market_id]["yes_size"] += trade.size
            else:
                positions[trade.market_id]["no_size"] += trade.size

            if trade.price:
                positions[trade.market_id]["total_cost"] += trade.size

        return list(positions.values())
