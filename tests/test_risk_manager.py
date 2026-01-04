"""Tests for risk management."""

import pytest
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock

from src.polymarket.types import Market
from src.trading.risk import RiskManager, RiskCheckResult


class TestRiskManager:
    """Test risk manager checks."""

    @pytest.fixture
    def db(self):
        """Mock database."""
        db = MagicMock()
        db.get_today_trades = AsyncMock(return_value=[])
        db.get_position_for_market = AsyncMock(return_value=Decimal("0"))
        return db

    @pytest.fixture
    def risk_manager(self, db):
        return RiskManager(
            db=db,
            max_daily_loss_usd=100.0,
            max_trades_per_day=10,
            max_position_per_market_usd=50.0,
            min_market_liquidity_usd=1000.0,
            max_resolution_days=30,
            min_ai_confidence=0.7,
        )

    @pytest.fixture
    def valid_market(self):
        return Market(
            id="test-market",
            question="Will X happen?",
            liquidity=Decimal("5000"),
            close_time=datetime.now(timezone.utc) + timedelta(days=10),
            is_active=True,
        )

    @pytest.mark.asyncio
    async def test_allows_valid_trade(self, risk_manager, valid_market):
        result = await risk_manager.check_trade(
            market=valid_market,
            side="YES",
            size_usd=10.0,
            confidence=0.8,
        )
        assert result.allowed is True

    @pytest.mark.asyncio
    async def test_rejects_low_confidence(self, risk_manager, valid_market):
        result = await risk_manager.check_trade(
            market=valid_market,
            side="YES",
            size_usd=10.0,
            confidence=0.5,  # Below 0.7 threshold
        )
        assert result.allowed is False
        assert "Confidence" in result.reason

    @pytest.mark.asyncio
    async def test_rejects_inactive_market(self, risk_manager, valid_market):
        valid_market.is_active = False
        result = await risk_manager.check_trade(
            market=valid_market,
            side="YES",
            size_usd=10.0,
            confidence=0.8,
        )
        assert result.allowed is False
        assert "not active" in result.reason

    @pytest.mark.asyncio
    async def test_rejects_low_liquidity(self, risk_manager, valid_market):
        valid_market.liquidity = Decimal("500")  # Below 1000 threshold
        result = await risk_manager.check_trade(
            market=valid_market,
            side="YES",
            size_usd=10.0,
            confidence=0.8,
        )
        assert result.allowed is False
        assert "Liquidity" in result.reason

    @pytest.mark.asyncio
    async def test_rejects_distant_resolution(self, risk_manager, valid_market):
        valid_market.close_time = datetime.now(timezone.utc) + timedelta(days=60)
        result = await risk_manager.check_trade(
            market=valid_market,
            side="YES",
            size_usd=10.0,
            confidence=0.8,
        )
        assert result.allowed is False
        assert "Resolution" in result.reason

    @pytest.mark.asyncio
    async def test_adjusts_size_for_position_limit(self, risk_manager, valid_market, db):
        # Already have $40 position, max is $50
        db.get_position_for_market.return_value = Decimal("40")

        result = await risk_manager.check_trade(
            market=valid_market,
            side="YES",
            size_usd=20.0,  # Would exceed limit
            confidence=0.8,
        )

        assert result.allowed is True
        assert result.adjusted_size == Decimal("10")  # Reduced to fit
