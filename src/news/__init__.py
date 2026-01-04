from __future__ import annotations
"""News ingestion module."""

from src.news.base import NewsItem, NewsProvider
from src.news.ingestor import NewsIngestor
from src.news.newsapi import NewsAPIProvider

__all__ = ["NewsItem", "NewsProvider", "NewsIngestor", "NewsAPIProvider"]
