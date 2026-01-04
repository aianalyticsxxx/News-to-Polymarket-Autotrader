from __future__ import annotations
"""Polymarket integration module."""

from src.polymarket.client import PolymarketClient
from src.polymarket.matcher import MarketMatcher
from src.polymarket.types import Market, OrderResult

__all__ = ["PolymarketClient", "MarketMatcher", "Market", "OrderResult"]
