from __future__ import annotations
"""Polymarket data types."""

from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal


@dataclass
class Market:
    """A Polymarket prediction market."""

    id: str
    question: str
    category: str | None = None
    tags: list[str] = field(default_factory=list)
    close_time: datetime | None = None
    liquidity: Decimal = Decimal("0")
    volume: Decimal = Decimal("0")
    yes_price: Decimal = Decimal("0.5")
    no_price: Decimal = Decimal("0.5")
    outcome_count: int = 2
    is_active: bool = True
    condition_id: str | None = None  # For placing orders
    token_id_yes: str | None = None
    token_id_no: str | None = None


@dataclass
class OrderResult:
    """Result of placing an order."""

    order_id: str
    status: str  # 'filled', 'partial', 'pending', 'failed'
    filled_size: Decimal
    avg_price: Decimal
    tx_hash: str | None = None
    error: str | None = None
