"""Configuration management via environment variables."""

from enum import Enum
from functools import lru_cache
from typing import List, Optional

from pydantic_settings import BaseSettings, SettingsConfigDict


class TradingMode(str, Enum):
    """Trading mode options."""

    OFF = "OFF"
    PAPER = "PAPER"
    LIVE = "LIVE"


class Settings(BaseSettings):
    """Application settings loaded from environment variables."""

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    # Database
    database_url: str

    # News APIs
    newsapi_key: Optional[str] = None
    gnews_api_key: Optional[str] = None
    use_rss_feeds: bool = True  # RSS feeds are free and unlimited
    use_telegram: bool = True  # Telegram channels - fast breaking news, free

    # Telegram Live (real-time via MTProto API) - get credentials from https://my.telegram.org/apps
    telegram_api_id: Optional[int] = None
    telegram_api_hash: Optional[str] = None
    telegram_session_string: Optional[str] = None  # StringSession to avoid SQLite locking issues
    use_telegram_live: bool = False  # Enable real-time Telegram monitoring (requires API credentials)

    # Polymarket
    polymarket_private_key: Optional[str] = None

    # LLM
    openai_api_key: Optional[str] = None
    groq_api_key: Optional[str] = None
    llm_model: str = "gpt-4o-mini"  # OpenAI: gpt-4o, gpt-4o-mini | Groq: llama-3.3-70b-versatile, llama-3.1-8b-instant

    # Dual-model mode: run fast (8b) and smart (70b) in parallel for best speed + accuracy
    dual_model_enabled: bool = False  # Set to True to enable parallel dual-model decisions
    dual_model_fast: str = "llama-3.1-8b-instant"  # Fast model for quick assessment
    dual_model_smart: str = "llama-3.3-70b-versatile"  # Smart model for nuanced decisions

    # Trading
    trading_mode: TradingMode = TradingMode.PAPER

    # Logging
    log_level: str = "INFO"

    # Risk defaults (can be overridden in DB settings table)
    default_max_daily_loss_usd: float = 100.0
    default_max_trades_per_day: int = 20
    default_max_position_per_market_usd: float = 50.0
    default_min_market_liquidity_usd: float = 1000.0
    default_max_resolution_days: int = 30
    default_min_ai_confidence: float = 0.7
    default_trade_size_usd: float = 10.0
    news_poll_interval_seconds: int = 60

    def validate_for_trading(self) -> List[str]:
        """Check if all required settings are present for trading. Returns list of errors."""
        errors: List[str] = []

        if not self.database_url:
            errors.append("DATABASE_URL is required")

        if not self.newsapi_key and not self.gnews_api_key and not self.use_rss_feeds and not self.use_telegram:
            errors.append("At least one news source required (NEWSAPI_KEY, GNEWS_API_KEY, USE_RSS_FEEDS=true, or USE_TELEGRAM=true)")

        if not self.openai_api_key and not self.groq_api_key:
            errors.append("OPENAI_API_KEY or GROQ_API_KEY is required for AI decisions")

        if self.trading_mode == TradingMode.LIVE and not self.polymarket_private_key:
            errors.append("POLYMARKET_PRIVATE_KEY is required for LIVE trading")

        return errors


@lru_cache
def get_settings() -> Settings:
    """Get cached settings instance."""
    return Settings()
