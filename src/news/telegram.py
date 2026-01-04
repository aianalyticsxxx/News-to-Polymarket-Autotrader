from __future__ import annotations
"""Telegram channel provider for breaking news."""

import asyncio
import hashlib
import re
from datetime import datetime, timezone
from typing import Any

import aiohttp
import structlog

from src.news.base import NewsItem, NewsProvider
from src.news.newsapi import extract_keywords

logger = structlog.get_logger()

# Curated breaking news channels - ACTIVE (166 channels)
# Updated on 2026-01-04: Added channels from telegraminformer.com/c/news
# Add your own channels here (must be public channels)
DEFAULT_CHANNELS = [
    # === BREAKING NEWS AGGREGATORS (HIGH ACTIVITY) ===
    "disclosetv", "BNONews", "worldnews", "InsiderPaper",
    "TrueXAnewsUA", "worldalerts", "breakingheadlines", "WorldNews",
    "nexta_live", "GEORGENEWS", "insiderr_politic", "leaklive",
    "breakingnewstb", "pearfeed", "worldpravda",

    # === WIRE SERVICES / MAJOR OUTLETS ===
    "CNNNews", "guardian", "Euronews", "NHKWorld", "nytimes", "OANNTV",
    "EpochTimes", "NewsMax", "aljazeeraenglishnews", "ntdnews",
    "realdailywire", "westernjournal",

    # === INDIA / ASIA ===
    "HindustanTimes", "IndianExpress", "LivemintNews", "GMANews",
    "StraitsTimes", "indianexpress", "indian_news", "hindi_news",
    "ZeeNews", "cnalatest", "asianomics", "ThePrintIndia", "livemint",
    "TheFinancialExpressOnline", "bsindiaofficial", "ndtvprofitnews",
    "THnewsupdates", "aainfodesk", "livelawindia", "pushpendrasinghofficial",

    # === GEOPOLITICAL / MILITARY / OSINT ===
    "IntelSlava", "rybar", "boris_rozhin", "strelkovii", "OsintTv",
    "WarMonitors", "mariupolnow", "ukr_pics", "OSINTbees", "GeneralSVR",
    "legitimniy", "RVvoenkor", "Sladkov_plus", "wargonzo", "MedvedevVesti",
    "SolovievLive", "mod_russia", "UkraineNow", "WhiteHouse",
    "TommyRobinsonNews", "bellumactanews", "clashreport", "contlictobservers",
    "infodefengland", "intelrepublic", "liveukraine_media", "ourwarstoday",
    "patricklancasternewstoday", "rianovostiamerica", "rnintel",
    "rybar_in_english", "ukraine_watch", "war_noir",

    # === MIDDLE EAST / ISRAEL / IRAN ===
    "gazaalanpa", "ILtoday", "Calcalist", "QudsN",
    "presstv", "TasnimNews", "MehrNews", "RadioFarda", "BBCPersian",
    "ManotoTV", "AlArabiya", "AlHadath", "middle_east_spectator",
    "hnaftali", "idfofficial", "lebupdate", "qudsnen", "thecradlemedia",

    # === CRYPTO / BLOCKCHAIN ===
    "whale_alert_io", "cointelegraph", "CoinDeskGlobal", "Arbitrum",
    "www_Bitcoin_com", "binance_announcements", "coindesk",

    # === FINANCE / MARKETS ===
    "EnergyTodayEn", "brics_info",

    # === US POLITICS ===
    "real_DonaldJTrump", "TuckerCarlsonNetwork", "Energy", "RealClearPolitics",
    "andy_ngo", "bennyjohnson", "gatewaypunditofficial", "generalmcnews",
    "magarevolution", "pjwnews", "resistthemainstream", "usa_news_trump",
    "tuckercarlsonchannel", "amgnews2022", "intnewsagency",

    # === ALTERNATIVE / INDEPENDENT NEWS ===
    "fearlessreport", "jordansather", "nicholasveniamin", "officialredpillnews",
    "qnewsofficialtv", "qthestormrider777", "realrtmnews", "realx22report",
    "richardcitizenjournalists", "santasurfing", "sgtnewsnetwork",
    "tarotbyjaninechannel", "wethemedia", "zeeemedia", "fall_of_the_cabal",
    "greatawakeningworld", "gregreesevideoreports", "realhealthranger",
    "vadimmiami", "waterwatchtruth", "leviathan_news", "medmannews",
    "news_3dto5d", "emagzinewspars", "police_frequency",

    # === TECH / AI / SCIENCE ===
    "HuggingFace", "ScienceAlert", "Smithsonian", "TheTomorrowTechnology",
    "techleakszone",

    # === SPORTS ===
    "MotoGP", "Dota2",

    # === EUROPE ===
    "Tagesschau", "ElConfidencial",

    # === LATIN AMERICA ===
    "theriotimes",

    # === AFRICA / TURKEY ===
    "allafrica", "RTErdogan",

    # === DISASTERS / WEATHER ===
    "Disaster_News", "top_disasters",

    # === AUTOMOTIVE / EV ===
    "teslaev", "evehicleinfo",

    # === AEROSPACE / SPACE ===
    "Axiom",

    # === VENTURE CAPITAL / STARTUPS ===
    "venture_tg", "startupsi",
]


class TelegramProvider(NewsProvider):
    """
    Telegram channel news provider.

    Uses the public Telegram web preview to fetch recent messages.
    No API key required - reads public channels only.

    Advantages:
    - FREE - no API key needed
    - FAST - channels often post before traditional media
    - Good for geopolitical/breaking news

    Limitations:
    - Only works with public channels
    - May have rate limits on web preview
    - Messages are unstructured text
    """

    def __init__(
        self,
        channels: list[str] | None = None,
        timeout: int = 10,
    ):
        """
        Initialize Telegram provider.

        Args:
            channels: List of channel usernames (without @). Uses DEFAULT_CHANNELS if None.
            timeout: Request timeout in seconds
        """
        self.channels = channels or DEFAULT_CHANNELS
        self.timeout = timeout
        self._session: aiohttp.ClientSession | None = None

    @property
    def source_name(self) -> str:
        return "telegram"

    async def _get_session(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession(
                timeout=aiohttp.ClientTimeout(total=self.timeout),
                headers={
                    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"
                }
            )
        return self._session

    async def close(self) -> None:
        """Close the HTTP session."""
        if self._session and not self._session.closed:
            await self._session.close()

    async def fetch_latest(
        self,
        queries: list[str] | None = None,
        limit: int = 20,
    ) -> list[NewsItem]:
        """
        Fetch latest messages from configured Telegram channels.

        Args:
            queries: Optional filter - only return items matching these keywords
            limit: Maximum items per channel
        """
        session = await self._get_session()
        all_items: list[NewsItem] = []
        seen_ids: set[str] = set()

        # Fetch from all channels concurrently
        tasks = [
            self._fetch_channel(session, channel, limit)
            for channel in self.channels
        ]
        results = await asyncio.gather(*tasks, return_exceptions=True)

        for channel, result in zip(self.channels, results):
            if isinstance(result, Exception):
                logger.warning("telegram_channel_error", channel=channel, error=str(result))
                continue

            for item in result:
                if item.external_id not in seen_ids:
                    # Filter by queries if provided
                    if queries:
                        text = f"{item.title} {item.description or ''}".lower()
                        if not any(q.lower() in text for q in queries):
                            continue
                    seen_ids.add(item.external_id)
                    all_items.append(item)

        # Sort by published date (newest first)
        all_items.sort(
            key=lambda x: x.published_at or datetime.min.replace(tzinfo=timezone.utc),
            reverse=True,
        )

        logger.info("telegram_fetched", count=len(all_items), channels=len(self.channels))
        return all_items[:limit * 2]

    async def _fetch_channel(
        self,
        session: aiohttp.ClientSession,
        channel: str,
        limit: int,
    ) -> list[NewsItem]:
        """Fetch messages from a single Telegram channel using web preview."""
        items = []

        try:
            # Use Telegram's web preview (t.me/s/ for public view)
            url = f"https://t.me/s/{channel}"
            async with session.get(url) as response:
                if response.status != 200:
                    logger.warning("telegram_http_error", channel=channel, status=response.status)
                    return []

                html = await response.text()
                items = self._parse_channel_html(channel, html, limit)

        except Exception as e:
            logger.warning("telegram_fetch_error", channel=channel, error=str(e))

        return items

    def _parse_channel_html(self, channel: str, html: str, limit: int) -> list[NewsItem]:
        """Parse Telegram channel HTML to extract messages."""
        items = []

        # Extract message blocks using regex
        # Telegram web preview has specific HTML structure
        message_pattern = re.compile(
            r'<div class="tgme_widget_message_wrap[^"]*"[^>]*data-post="([^"]+)"[^>]*>.*?'
            r'<div class="tgme_widget_message_text[^"]*"[^>]*>(.*?)</div>.*?'
            r'<time[^>]*datetime="([^"]+)"',
            re.DOTALL
        )

        # Simpler fallback pattern for message text
        simple_pattern = re.compile(
            r'data-post="([^"]+)".*?'
            r'class="tgme_widget_message_text[^"]*"[^>]*>(.*?)</div>',
            re.DOTALL
        )

        # Try to find messages
        matches = message_pattern.findall(html)

        if not matches:
            # Try simpler pattern
            matches = simple_pattern.findall(html)
            # Add empty datetime for simple matches
            matches = [(m[0], m[1], "") for m in matches]

        for match in matches[-limit:]:  # Get most recent (they're in chronological order)
            post_id = match[0]
            text_html = match[1]
            datetime_str = match[2] if len(match) > 2 else ""

            # Clean HTML tags from text
            text = re.sub(r'<[^>]+>', ' ', text_html)
            text = re.sub(r'\s+', ' ', text).strip()

            if not text or len(text) < 10:
                continue

            # Parse datetime
            published_at = None
            if datetime_str:
                try:
                    published_at = datetime.fromisoformat(datetime_str.replace("Z", "+00:00"))
                except Exception:
                    published_at = datetime.now(timezone.utc)
            else:
                published_at = datetime.now(timezone.utc)

            # Generate stable ID
            external_id = hashlib.sha256(f"{channel}:{post_id}".encode()).hexdigest()[:32]

            # Use first line as title, rest as description
            lines = text.split('\n')
            title = lines[0][:200] if lines else text[:200]
            description = '\n'.join(lines[1:])[:500] if len(lines) > 1 else None

            # Extract keywords
            keywords = extract_keywords(text)

            items.append(
                NewsItem(
                    external_id=external_id,
                    source=f"telegram:{channel}",
                    title=title,
                    description=description,
                    url=f"https://t.me/{post_id}",
                    published_at=published_at,
                    keywords=keywords,
                    raw_json={"channel": channel, "post_id": post_id},
                )
            )

        return items
