"""Pydantic models for database entities."""

from datetime import datetime
from decimal import Decimal
from enum import Enum
from typing import Any, Dict, List, Optional, Union
from uuid import UUID

from pydantic import BaseModel, Field


class TradeAction(str, Enum):
    """AI decision actions."""

    YES = "YES"
    NO = "NO"
    SKIP = "SKIP"


class TradeStatus(str, Enum):
    """Trade execution status."""

    PENDING = "pending"
    FILLED = "filled"
    PARTIAL = "partial"
    CANCELLED = "cancelled"
    FAILED = "failed"


class TradingMode(str, Enum):
    """Trading mode."""

    LIVE = "LIVE"
    PAPER = "PAPER"


class NewsItem(BaseModel):
    """A news article from any provider."""

    id: Optional[UUID] = None
    external_id: str
    source: str
    title: str
    description: Optional[str] = None
    url: Optional[str] = None
    published_at: Optional[datetime] = None
    keywords: List[str] = Field(default_factory=list)
    raw_json: Optional[Dict[str, Any]] = None
    processed_at: Optional[datetime] = None
    created_at: Optional[datetime] = None


class Market(BaseModel):
    """A Polymarket prediction market."""

    id: str  # Polymarket market ID
    question: str
    category: Optional[str] = None
    tags: List[str] = Field(default_factory=list)
    close_time: Optional[datetime] = None
    liquidity: Decimal = Decimal("0")
    volume: Decimal = Decimal("0")
    yes_price: Decimal = Decimal("0.5")
    no_price: Decimal = Decimal("0.5")
    outcome_count: int = 2
    is_active: bool = True
    last_fetched_at: Optional[datetime] = None
    created_at: Optional[datetime] = None


class NewsMarketCandidate(BaseModel):
    """A candidate match between a news item and a market."""

    id: Optional[UUID] = None
    news_id: UUID
    market_id: str
    relevance_score: Decimal
    keyword_overlap: List[str] = Field(default_factory=list)
    created_at: Optional[datetime] = None


class AIDecision(BaseModel):
    """An AI decision for a news-market pair."""

    id: Optional[UUID] = None
    news_id: UUID
    market_id: str
    action: TradeAction
    confidence: Decimal
    rationale: Optional[str] = None
    raw_response: Optional[Dict[str, Any]] = None
    model_used: Optional[str] = None
    prompt_tokens: Optional[int] = None
    completion_tokens: Optional[int] = None
    created_at: Optional[datetime] = None


class Trade(BaseModel):
    """An executed or pending trade."""

    id: Optional[UUID] = None
    decision_id: Optional[UUID] = None
    market_id: str
    side: TradeAction  # YES or NO
    size: Decimal
    price: Optional[Decimal] = None
    order_id: Optional[str] = None
    tx_hash: Optional[str] = None
    status: TradeStatus = TradeStatus.PENDING
    mode: TradingMode = TradingMode.PAPER
    error_message: Optional[str] = None
    pnl: Optional[Decimal] = None
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None


class SettingValue(BaseModel):
    """A setting value from the settings table."""

    key: str
    value: Union[str, int, float, bool, list, dict]
    updated_at: Optional[datetime] = None
