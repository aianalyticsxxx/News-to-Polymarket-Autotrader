"""Tests for news ingestion."""

import pytest
from datetime import datetime, timezone

from src.news.base import NewsItem
from src.news.newsapi import NewsAPIProvider, extract_keywords


class TestExtractKeywords:
    """Test keyword extraction."""

    def test_extracts_keywords_from_text(self):
        text = "Bitcoin price surges after Federal Reserve announcement"
        keywords = extract_keywords(text)
        assert "bitcoin" in keywords
        assert "price" in keywords
        assert "surges" in keywords
        # Stop words should be filtered
        assert "after" not in keywords

    def test_limits_keyword_count(self):
        text = "one two three four five six seven eight nine ten eleven twelve"
        keywords = extract_keywords(text, max_keywords=5)
        assert len(keywords) <= 5

    def test_handles_empty_text(self):
        assert extract_keywords("") == []
        assert extract_keywords(None) == []


class TestNewsAPIProvider:
    """Test NewsAPI provider."""

    @pytest.fixture
    def provider(self):
        return NewsAPIProvider(api_key="test_key")

    def test_source_name(self, provider):
        assert provider.source_name == "newsapi"

    def test_parse_articles(self, provider):
        articles = [
            {
                "title": "Bitcoin Hits New High",
                "description": "Cryptocurrency markets surge",
                "url": "https://example.com/article",
                "publishedAt": "2024-01-15T10:30:00Z",
            }
        ]
        items = provider._parse_articles(articles)

        assert len(items) == 1
        assert items[0].title == "Bitcoin Hits New High"
        assert items[0].source == "newsapi"
        assert len(items[0].keywords) > 0

    def test_generates_stable_id(self, provider):
        articles = [{"url": "https://example.com/same", "title": "Same Title"}]
        items1 = provider._parse_articles(articles)
        items2 = provider._parse_articles(articles)

        assert items1[0].external_id == items2[0].external_id
