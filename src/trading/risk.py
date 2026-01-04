from __future__ import annotations
"""Risk management for trade execution."""

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import structlog

from src.db.database import Database
from src.polymarket.types import Market

logger = structlog.get_logger()


@dataclass
class RiskCheckResult:
    """Result of a risk check."""

    allowed: bool
    reason: str | None = None
    adjusted_size: Decimal | None = None  # May reduce size to fit limits


class RiskManager:
    """
    Manages trading risk with configurable limits.

    Checks:
    - Daily loss limit
    - Max trades per day
    - Per-market position cap
    - Market liquidity requirements
    - Resolution time requirements
    - Minimum AI confidence threshold
    """

    def __init__(
        self,
        db: Database,
        max_daily_loss_usd: float = 100.0,
        max_trades_per_day: int = 20,
        max_position_per_market_usd: float = 50.0,
        min_market_liquidity_usd: float = 1000.0,
        max_resolution_days: int = 30,
        min_ai_confidence: float = 0.7,
        default_trade_size_usd: float = 10.0,
    ):
        self.db = db
        self.max_daily_loss_usd = max_daily_loss_usd
        self.max_trades_per_day = max_trades_per_day
        self.max_position_per_market_usd = max_position_per_market_usd
        self.min_market_liquidity_usd = min_market_liquidity_usd
        self.max_resolution_days = max_resolution_days
        self.min_ai_confidence = min_ai_confidence
        self.default_trade_size_usd = default_trade_size_usd

    async def check_trade(
        self,
        market: Market,
        side: str,
        size_usd: float,
        confidence: float,
    ) -> RiskCheckResult:
        """
        Check if a trade is allowed given current risk limits.

        Args:
            market: The market to trade
            side: "YES" or "NO"
            size_usd: Proposed trade size in USD
            confidence: AI confidence level (0.0-1.0)

        Returns:
            RiskCheckResult indicating if trade is allowed
        """
        # 1. Check AI confidence
        if confidence < self.min_ai_confidence:
            return RiskCheckResult(
                allowed=False,
                reason=f"Confidence {confidence:.2f} below minimum {self.min_ai_confidence}",
            )

        # 2. Check market is active
        if not market.is_active:
            return RiskCheckResult(
                allowed=False,
                reason="Market is not active",
            )

        # 3. Check market liquidity
        if float(market.liquidity) < self.min_market_liquidity_usd:
            return RiskCheckResult(
                allowed=False,
                reason=f"Liquidity ${float(market.liquidity):.0f} below minimum ${self.min_market_liquidity_usd:.0f}",
            )

        # 4. Check resolution time
        if market.close_time:
            now = datetime.now(timezone.utc)
            days_to_close = (market.close_time - now).days

            if days_to_close < 0:
                return RiskCheckResult(
                    allowed=False,
                    reason="Market already closed",
                )

            if days_to_close > self.max_resolution_days:
                return RiskCheckResult(
                    allowed=False,
                    reason=f"Resolution in {days_to_close} days, max is {self.max_resolution_days}",
                )

        # 5. Check daily trade count
        today_trades = await self.db.get_today_trades()
        if len(today_trades) >= self.max_trades_per_day:
            return RiskCheckResult(
                allowed=False,
                reason=f"Daily trade limit reached ({self.max_trades_per_day})",
            )

        # 6. Check daily loss limit
        daily_pnl = sum(
            float(t.pnl) for t in today_trades if t.pnl is not None
        )
        if daily_pnl <= -self.max_daily_loss_usd:
            return RiskCheckResult(
                allowed=False,
                reason=f"Daily loss limit reached (${self.max_daily_loss_usd})",
            )

        # 7. Check per-market position cap
        current_position = await self.db.get_position_for_market(market.id)
        remaining_capacity = Decimal(str(self.max_position_per_market_usd)) - current_position

        if remaining_capacity <= 0:
            return RiskCheckResult(
                allowed=False,
                reason=f"Position limit for this market reached (${self.max_position_per_market_usd})",
            )

        # 8. Adjust size if needed
        proposed_size = Decimal(str(size_usd))
        adjusted_size = min(proposed_size, remaining_capacity)

        if adjusted_size < proposed_size:
            logger.info(
                "trade_size_adjusted",
                original=float(proposed_size),
                adjusted=float(adjusted_size),
                reason="position_limit",
            )

        return RiskCheckResult(
            allowed=True,
            reason=None,
            adjusted_size=adjusted_size,
        )

    async def get_trade_size(self, confidence: float) -> Decimal:
        """
        Calculate trade size based on confidence.

        Uses a simple linear scaling: higher confidence = larger size.
        """
        # Scale from 50% to 100% of default size based on confidence
        scale = 0.5 + (confidence * 0.5)
        return Decimal(str(self.default_trade_size_usd * scale))

    async def reload_settings_from_db(self) -> None:
        """Reload risk parameters from database settings."""
        self.max_daily_loss_usd = await self.db.get_setting(
            "max_daily_loss_usd", self.max_daily_loss_usd
        )
        self.max_trades_per_day = await self.db.get_setting(
            "max_trades_per_day", self.max_trades_per_day
        )
        self.max_position_per_market_usd = await self.db.get_setting(
            "max_position_per_market_usd", self.max_position_per_market_usd
        )
        self.min_market_liquidity_usd = await self.db.get_setting(
            "min_market_liquidity_usd", self.min_market_liquidity_usd
        )
        self.max_resolution_days = await self.db.get_setting(
            "max_resolution_days", self.max_resolution_days
        )
        self.min_ai_confidence = await self.db.get_setting(
            "min_ai_confidence", self.min_ai_confidence
        )
        self.default_trade_size_usd = await self.db.get_setting(
            "default_trade_size_usd", self.default_trade_size_usd
        )
        logger.info("risk_settings_reloaded")
