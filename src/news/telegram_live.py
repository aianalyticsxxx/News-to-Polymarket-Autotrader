from __future__ import annotations
"""Live Telegram monitoring with real-time WebSocket updates via MTProto API."""

import asyncio
import hashlib
from datetime import datetime, timezone
from typing import Callable, Any
from collections import deque

import structlog
from telethon import TelegramClient, events
from telethon.tl.types import Channel, Message

from src.news.base import NewsItem, NewsProvider
from src.news.newsapi import extract_keywords

logger = structlog.get_logger()


class TelegramLiveProvider(NewsProvider):
    """
    Real-time Telegram channel monitoring using MTProto API.

    Provides INSTANT notifications when channels post new messages.
    Much faster than web scraping - typically < 1 second latency.

    Requirements:
    - Telegram API credentials from https://my.telegram.org/apps
    - TELEGRAM_API_ID and TELEGRAM_API_HASH environment variables

    Usage:
        provider = TelegramLiveProvider(api_id, api_hash, channels)
        await provider.start()  # Start listening

        # Messages arrive via callback or queue
        async for item in provider.stream():
            print(f"New: {item.title}")
    """

    def __init__(
        self,
        api_id: int,
        api_hash: str,
        channels: list[str] | None = None,
        session_name: str = "polytrader_telegram",
        on_news: Callable[[NewsItem], Any] | None = None,
        queue_size: int = 1000,
    ):
        """
        Initialize live Telegram provider.

        Args:
            api_id: Telegram API ID from my.telegram.org
            api_hash: Telegram API hash from my.telegram.org
            channels: List of channel usernames to monitor
            session_name: Telethon session file name
            on_news: Optional callback for new messages
            queue_size: Max items in internal queue
        """
        from src.news.telegram import DEFAULT_CHANNELS

        self.api_id = api_id
        self.api_hash = api_hash
        self.channels = channels or DEFAULT_CHANNELS
        self.session_name = session_name
        self.on_news = on_news

        self._client: TelegramClient | None = None
        self._running = False
        self._queue: deque[NewsItem] = deque(maxlen=queue_size)
        self._subscribed_channels: set[int] = set()
        self._channel_map: dict[int, str] = {}  # channel_id -> username

    @property
    def source_name(self) -> str:
        return "telegram_live"

    async def start(self, fetch_recent: bool = True, recent_limit: int = 3) -> None:
        """Start the live monitoring client.

        Args:
            fetch_recent: If True, fetch recent messages from channels on startup
            recent_limit: Number of recent messages to fetch per channel (default 3)
        """
        if self._running:
            return

        logger.info("telegram_live_starting", channels=len(self.channels))

        self._client = TelegramClient(
            self.session_name,
            self.api_id,
            self.api_hash,
        )

        await self._client.start()

        # Subscribe to channels
        await self._subscribe_to_channels()

        # Register message handler
        @self._client.on(events.NewMessage(chats=list(self._subscribed_channels)))
        async def handler(event: events.NewMessage.Event):
            await self._handle_message(event)

        self._running = True
        logger.info(
            "telegram_live_started",
            subscribed=len(self._subscribed_channels),
            total=len(self.channels),
        )

        # Fetch recent messages from channels to populate feed immediately
        if fetch_recent and recent_limit > 0:
            await self._fetch_recent_messages(recent_limit)

    async def stop(self) -> None:
        """Stop the live monitoring client."""
        self._running = False
        if self._client:
            await self._client.disconnect()
            self._client = None
        logger.info("telegram_live_stopped")

    async def close(self) -> None:
        """Alias for stop()."""
        await self.stop()

    async def _subscribe_to_channels(self) -> None:
        """Subscribe to all configured channels."""
        if not self._client:
            return

        for username in self.channels:
            try:
                # Get channel entity
                entity = await self._client.get_entity(username)
                if isinstance(entity, Channel):
                    self._subscribed_channels.add(entity.id)
                    self._channel_map[entity.id] = username
                    logger.debug("telegram_live_subscribed", channel=username)
            except Exception as e:
                logger.warning(
                    "telegram_live_subscribe_error",
                    channel=username,
                    error=str(e)[:50],
                )

    async def _fetch_recent_messages(self, limit_per_channel: int = 3) -> None:
        """Fetch recent messages from subscribed channels to populate the feed.

        This runs on startup to show recent content immediately instead of
        waiting for new messages to arrive.
        """
        if not self._client:
            logger.warning("telegram_live_fetch_skipped_no_client")
            return

        logger.info("telegram_live_fetching_recent", limit_per_channel=limit_per_channel, channel_map_size=len(self._channel_map))
        fetched_count = 0

        # Fetch from a subset of high-activity channels to avoid rate limits
        high_activity_channels = [
            "disclosetv", "BNONews", "InsiderPaper", "IntelSlava", "rybar",
            "whale_alert_io", "cointelegraph", "BBCBreaking", "CNNbrk",
            "gazaalanpa", "Ukraine", "RVvoenkor", "QudsN", "breaking911",
        ]

        for channel_id, username in self._channel_map.items():
            # Prioritize high-activity channels, but fetch from all if time permits
            if username not in high_activity_channels and fetched_count > 50:
                continue

            try:
                # Get recent messages from this channel
                async for message in self._client.iter_messages(channel_id, limit=limit_per_channel):
                    if not message.text or len(message.text) < 10:
                        continue

                    # Generate stable ID
                    external_id = hashlib.sha256(
                        f"{username}:{message.id}".encode()
                    ).hexdigest()[:32]

                    # Parse message
                    lines = message.text.split('\n')
                    title = lines[0][:200] if lines else message.text[:200]
                    description = '\n'.join(lines[1:])[:500] if len(lines) > 1 else None

                    # Extract keywords
                    keywords = extract_keywords(message.text)

                    # Create news item
                    news_item = NewsItem(
                        external_id=external_id,
                        source=f"telegram_live:{username}",
                        title=title,
                        description=description,
                        url=f"https://t.me/{username}/{message.id}",
                        published_at=message.date.replace(tzinfo=timezone.utc) if message.date else datetime.now(timezone.utc),
                        keywords=keywords,
                        raw_json={
                            "channel": username,
                            "channel_id": channel_id,
                            "message_id": message.id,
                            "views": message.views,
                            "forwards": message.forwards,
                            "fetched_on_startup": True,
                        },
                    )

                    # Add to queue (use append since these are older messages)
                    self._queue.append(news_item)

                    # Call callback if set
                    if self.on_news:
                        try:
                            result = self.on_news(news_item)
                            if asyncio.iscoroutine(result):
                                await result
                        except Exception as e:
                            logger.error("telegram_live_callback_error", error=str(e))

                    fetched_count += 1
                    if fetched_count <= 5:  # Log first 5 for debugging
                        logger.debug("telegram_live_fetched_message", channel=username, title=title[:50])

            except Exception as e:
                logger.debug("telegram_live_fetch_error", channel=username, error=str(e)[:30])

        logger.info("telegram_live_fetched_recent", count=fetched_count)

    async def _handle_message(self, event: events.NewMessage.Event) -> None:
        """Handle incoming message from subscribed channel."""
        message: Message = event.message

        # Get channel username
        channel_id = event.chat_id
        channel_name = self._channel_map.get(channel_id, str(channel_id))

        # Extract text
        text = message.text or message.raw_text or ""
        if not text or len(text) < 10:
            return

        # Generate stable ID
        external_id = hashlib.sha256(
            f"{channel_name}:{message.id}".encode()
        ).hexdigest()[:32]

        # Parse message
        lines = text.split('\n')
        title = lines[0][:200] if lines else text[:200]
        description = '\n'.join(lines[1:])[:500] if len(lines) > 1 else None

        # Extract keywords
        keywords = extract_keywords(text)

        # Create news item
        news_item = NewsItem(
            external_id=external_id,
            source=f"telegram_live:{channel_name}",
            title=title,
            description=description,
            url=f"https://t.me/{channel_name}/{message.id}",
            published_at=message.date.replace(tzinfo=timezone.utc) if message.date else datetime.now(timezone.utc),
            keywords=keywords,
            raw_json={
                "channel": channel_name,
                "channel_id": channel_id,
                "message_id": message.id,
                "views": message.views,
                "forwards": message.forwards,
            },
        )

        # Add to queue
        self._queue.append(news_item)

        # Call callback if set
        if self.on_news:
            try:
                result = self.on_news(news_item)
                if asyncio.iscoroutine(result):
                    await result
            except Exception as e:
                logger.error("telegram_live_callback_error", error=str(e))

        logger.info(
            "telegram_live_message",
            channel=channel_name,
            title=title[:50],
        )

    async def stream(self):
        """
        Async generator that yields news items as they arrive.

        Usage:
            async for item in provider.stream():
                process(item)
        """
        while self._running:
            if self._queue:
                yield self._queue.popleft()
            else:
                await asyncio.sleep(0.1)

    async def fetch_latest(
        self,
        queries: list[str] | None = None,
        limit: int = 20,
    ) -> list[NewsItem]:
        """
        Fetch latest items from the queue.

        For live provider, this returns buffered items.
        For real-time streaming, use stream() instead.
        """
        items = list(self._queue)

        # Filter by queries if provided
        if queries:
            filtered = []
            for item in items:
                text = f"{item.title} {item.description or ''}".lower()
                if any(q.lower() in text for q in queries):
                    filtered.append(item)
            items = filtered

        return items[:limit]

    async def run_forever(self) -> None:
        """Run the client forever (blocking)."""
        if not self._client:
            await self.start()

        logger.info("telegram_live_running_forever")
        await self._client.run_until_disconnected()


class TelegramLiveOrchestrator:
    """
    Orchestrates live Telegram monitoring with the trading pipeline.

    Integrates real-time news into the existing system.
    """

    def __init__(
        self,
        provider: TelegramLiveProvider,
        news_callback: Callable[[NewsItem], Any],
    ):
        self.provider = provider
        self.news_callback = news_callback
        self._running = False

    async def start(self) -> None:
        """Start live monitoring."""
        self._running = True

        # Set callback
        self.provider.on_news = self.news_callback

        await self.provider.start()
        logger.info("telegram_live_orchestrator_started")

    async def stop(self) -> None:
        """Stop live monitoring."""
        self._running = False
        await self.provider.stop()
        logger.info("telegram_live_orchestrator_stopped")


async def create_live_provider(
    api_id: int | None = None,
    api_hash: str | None = None,
    channels: list[str] | None = None,
) -> TelegramLiveProvider | None:
    """
    Factory function to create live provider from environment.

    Returns None if credentials not configured.
    """
    import os

    api_id = api_id or os.environ.get("TELEGRAM_API_ID")
    api_hash = api_hash or os.environ.get("TELEGRAM_API_HASH")

    if not api_id or not api_hash:
        logger.warning(
            "telegram_live_not_configured",
            hint="Set TELEGRAM_API_ID and TELEGRAM_API_HASH for real-time monitoring",
        )
        return None

    return TelegramLiveProvider(
        api_id=int(api_id),
        api_hash=api_hash,
        channels=channels,
    )
