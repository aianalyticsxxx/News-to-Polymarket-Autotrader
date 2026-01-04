from __future__ import annotations
"""Polymarket API client."""

import hashlib
import hmac
import secrets
import time
import uuid
from datetime import datetime, timezone
from decimal import Decimal

import httpx
import structlog

from src.polymarket.types import Market, OrderResult

logger = structlog.get_logger()

# Polymarket CLOB API base URL
CLOB_API_URL = "https://clob.polymarket.com"
GAMMA_API_URL = "https://gamma-api.polymarket.com"

# Polygon chain ID
POLYGON_CHAIN_ID = 137

# Try to import eth-account for signing (optional for paper mode)
try:
    from eth_account import Account
    from eth_account.messages import encode_typed_data
    HAS_ETH_ACCOUNT = True
except ImportError:
    HAS_ETH_ACCOUNT = False
    Account = None


class PolymarketClient:
    """
    Client for interacting with Polymarket.

    Uses the public CLOB API for market data and order placement.
    In paper mode, simulates order execution without real transactions.
    In live mode, uses the CLOB REST API with EIP-712 signatures.
    """

    def __init__(
        self,
        private_key: str | None = None,
        paper_mode: bool = True,
        events_cache_ttl: int = 300,  # Cache events for 5 minutes
        min_volume_usd: float = 1000.0,  # Only cache markets with volume >= $1k
    ):
        """
        Initialize the Polymarket client.

        Args:
            private_key: Wallet private key for signing transactions (required for live trading)
            paper_mode: If True, simulate trades without real execution
            events_cache_ttl: How long to cache events list (seconds)
            min_volume_usd: Minimum volume to include in cache
        """
        self.private_key = private_key
        self.paper_mode = paper_mode
        self.min_volume_usd = min_volume_usd
        self._http_client: httpx.AsyncClient | None = None
        self._events_cache: list[dict] | None = None
        self._events_cache_time: datetime | None = None
        self._events_cache_ttl = events_cache_ttl

        # Keyword index for instant lookups: keyword -> list of (market, score)
        self._keyword_index: dict[str, list[tuple[Market, int]]] = {}
        self._indexed_markets: dict[str, Market] = {}  # market_id -> Market

        # API credentials for live trading (derived from private key)
        self._api_key: str | None = None
        self._api_secret: str | None = None
        self._api_passphrase: str | None = None
        self._wallet_address: str | None = None

        # Initialize wallet if private key provided
        if private_key and HAS_ETH_ACCOUNT:
            try:
                if not private_key.startswith("0x"):
                    private_key = "0x" + private_key
                self._account = Account.from_key(private_key)
                self._wallet_address = self._account.address
                logger.info("polymarket_wallet_initialized", address=self._wallet_address)
            except Exception as e:
                logger.error("polymarket_wallet_init_error", error=str(e))
                self._account = None
        else:
            self._account = None

    async def _get_client(self) -> httpx.AsyncClient:
        """Get or create HTTP client."""
        if self._http_client is None or self._http_client.is_closed:
            self._http_client = httpx.AsyncClient(timeout=30.0)
        return self._http_client

    async def close(self) -> None:
        """Close the HTTP client."""
        if self._http_client and not self._http_client.is_closed:
            await self._http_client.aclose()

    async def _get_cached_events(self) -> list[dict]:
        """Get events from cache or fetch fresh."""
        now = datetime.now(timezone.utc)

        # Check if cache is valid
        if (
            self._events_cache is not None
            and self._events_cache_time is not None
            and (now - self._events_cache_time).total_seconds() < self._events_cache_ttl
        ):
            return self._events_cache

        # Fetch fresh events
        client = await self._get_client()
        try:
            response = await client.get(
                f"{GAMMA_API_URL}/events",
                params={
                    "closed": "false",
                    "limit": 500,  # Get more events
                },
            )
            response.raise_for_status()
            self._events_cache = response.json()
            self._events_cache_time = now

            # Build keyword index
            await self._build_keyword_index()

            return self._events_cache
        except httpx.HTTPError as e:
            logger.error("polymarket_events_fetch_error", error=str(e))
            return self._events_cache or []

    async def _build_keyword_index(self) -> None:
        """Build keyword index from cached events for instant lookups."""
        if not self._events_cache:
            return

        self._keyword_index.clear()
        self._indexed_markets.clear()

        indexed_count = 0

        for event in self._events_cache:
            event_title = (event.get("title") or "").lower()
            event_desc = (event.get("description") or "").lower()

            for market_data in event.get("markets", []):
                # Filter by volume
                volume = float(market_data.get("volume", 0) or 0)
                if volume < self.min_volume_usd:
                    continue

                market = self._parse_gamma_market(market_data)
                if not market:
                    continue

                self._indexed_markets[market.id] = market
                indexed_count += 1

                # Extract keywords from question, event title, tags
                question = (market_data.get("question") or "").lower()
                slug = (market_data.get("slug") or "").lower()
                text = f"{event_title} {question} {slug}"

                # Extract words (simple tokenization)
                words = set()
                for word in text.replace("-", " ").replace("_", " ").split():
                    word = word.strip(".,?!'\"()[]{}:;")
                    if len(word) >= 3:  # Skip short words
                        words.add(word)

                # Add to index
                for word in words:
                    if word not in self._keyword_index:
                        self._keyword_index[word] = []
                    # Score by volume (higher volume = higher relevance)
                    score = min(int(volume / 1000), 100)  # Cap at 100
                    self._keyword_index[word].append((market, score))

        # Sort each keyword's markets by score
        for word in self._keyword_index:
            self._keyword_index[word].sort(key=lambda x: x[1], reverse=True)

        logger.info(
            "polymarket_index_built",
            markets=indexed_count,
            keywords=len(self._keyword_index),
        )

    async def precache_markets(self) -> int:
        """
        Pre-cache all markets for instant lookups.

        Call this at startup to warm the cache.
        Returns number of indexed markets.
        """
        await self._get_cached_events()
        return len(self._indexed_markets)

    async def search_markets(
        self,
        keywords: list[str],
        limit: int = 10,
        active_only: bool = True,
    ) -> list[Market]:
        """
        Search for markets matching keywords.

        Uses pre-built keyword index for instant lookups (~1ms).
        Falls back to full scan if index not ready.
        """
        markets: list[Market] = []

        # Build search terms (lowercase for matching)
        search_terms = [kw.lower() for kw in keywords if kw]
        if not search_terms:
            return markets

        try:
            # Ensure cache is warm
            await self._get_cached_events()

            # Use keyword index for instant lookup
            if self._keyword_index:
                market_scores: dict[str, int] = {}

                for term in search_terms:
                    # Exact match
                    if term in self._keyword_index:
                        for market, score in self._keyword_index[term]:
                            market_scores[market.id] = market_scores.get(market.id, 0) + score + 10

                    # Partial match (term is substring of keyword)
                    for keyword in self._keyword_index:
                        if term in keyword and term != keyword:
                            for market, score in self._keyword_index[keyword][:5]:  # Limit partial matches
                                market_scores[market.id] = market_scores.get(market.id, 0) + score

                # Get top markets by score
                sorted_ids = sorted(market_scores.keys(), key=lambda x: market_scores[x], reverse=True)
                markets = [self._indexed_markets[mid] for mid in sorted_ids[:limit] if mid in self._indexed_markets]

        except Exception as e:
            logger.error("polymarket_search_error", error=str(e), keywords=keywords)

        logger.info("polymarket_search", keywords=keywords, found=len(markets))
        return markets

    async def get_market(self, market_id: str) -> Market | None:
        """Get detailed market info by condition ID."""
        client = await self._get_client()

        try:
            # Try CLOB API first for order book / price data
            response = await client.get(f"{CLOB_API_URL}/markets/{market_id}")
            if response.status_code == 200:
                data = response.json()
                return self._parse_clob_market(data)

            # Fallback to Gamma API
            response = await client.get(f"{GAMMA_API_URL}/markets/{market_id}")
            if response.status_code == 200:
                data = response.json()
                return self._parse_gamma_market(data)

        except httpx.HTTPError as e:
            logger.error("polymarket_get_market_error", market_id=market_id, error=str(e))

        return None

    async def get_order_book(self, token_id: str) -> dict:
        """Get the order book for a token (YES or NO outcome)."""
        client = await self._get_client()

        try:
            response = await client.get(f"{CLOB_API_URL}/book", params={"token_id": token_id})
            response.raise_for_status()
            return response.json()
        except httpx.HTTPError as e:
            logger.error("polymarket_orderbook_error", token_id=token_id, error=str(e))
            return {"bids": [], "asks": []}

    async def place_order(
        self,
        market_id: str,
        side: str,  # "YES" or "NO"
        size_usd: float,
    ) -> OrderResult:
        """
        Place a market order.

        In paper mode, simulates the order with current market prices.
        In live mode, uses py-clob-client to place a real order.
        """
        if self.paper_mode:
            return await self._simulate_order(market_id, side, size_usd)
        else:
            return await self._execute_real_order(market_id, side, size_usd)

    async def _simulate_order(
        self,
        market_id: str,
        side: str,
        size_usd: float,
    ) -> OrderResult:
        """Simulate order execution in paper trading mode."""
        # Get current market prices
        market = await self.get_market(market_id)
        if not market:
            return OrderResult(
                order_id=f"paper-{uuid.uuid4().hex[:8]}",
                status="failed",
                filled_size=Decimal("0"),
                avg_price=Decimal("0"),
                error="Market not found",
            )

        # Use current price as fill price
        price = market.yes_price if side == "YES" else market.no_price

        # Calculate fill size (shares = USD / price)
        if price > 0:
            filled_shares = Decimal(str(size_usd)) / price
        else:
            filled_shares = Decimal("0")

        logger.info(
            "paper_trade_executed",
            market_id=market_id,
            side=side,
            size_usd=size_usd,
            price=float(price),
            shares=float(filled_shares),
        )

        return OrderResult(
            order_id=f"paper-{uuid.uuid4().hex[:8]}",
            status="filled",
            filled_size=Decimal(str(size_usd)),
            avg_price=price,
            tx_hash=None,
            error=None,
        )

    async def _execute_real_order(
        self,
        market_id: str,
        side: str,
        size_usd: float,
    ) -> OrderResult:
        """Execute a real order via the CLOB API."""
        if not self.private_key or not self._account:
            return OrderResult(
                order_id="",
                status="failed",
                filled_size=Decimal("0"),
                avg_price=Decimal("0"),
                error="No private key configured for live trading",
            )

        if not HAS_ETH_ACCOUNT:
            return OrderResult(
                order_id="",
                status="failed",
                filled_size=Decimal("0"),
                avg_price=Decimal("0"),
                error="eth-account package not installed. Run: pip install eth-account",
            )

        try:
            # Get market details to find token ID
            market = await self.get_market(market_id)
            if not market:
                return OrderResult(
                    order_id="",
                    status="failed",
                    filled_size=Decimal("0"),
                    avg_price=Decimal("0"),
                    error=f"Market {market_id} not found",
                )

            # Get the token ID for the side we want to buy
            token_id = market.token_id_yes if side == "YES" else market.token_id_no
            if not token_id:
                # Try to get token ID from CLOB API
                client = await self._get_client()
                response = await client.get(f"{CLOB_API_URL}/markets/{market_id}")
                if response.status_code == 200:
                    data = response.json()
                    for token in data.get("tokens", []):
                        if token.get("outcome", "").upper() == side:
                            token_id = token.get("token_id")
                            break

            if not token_id:
                return OrderResult(
                    order_id="",
                    status="failed",
                    filled_size=Decimal("0"),
                    avg_price=Decimal("0"),
                    error=f"Could not find token ID for {side} outcome",
                )

            # Get current price from order book
            order_book = await self.get_order_book(token_id)
            asks = order_book.get("asks", [])

            if not asks:
                return OrderResult(
                    order_id="",
                    status="failed",
                    filled_size=Decimal("0"),
                    avg_price=Decimal("0"),
                    error="No asks in order book - market may be illiquid",
                )

            # Use best ask price for market buy
            best_ask = float(asks[0].get("price", 0.5))
            price = Decimal(str(best_ask))

            # Ensure API credentials are set up
            if not self._api_key:
                await self._derive_api_credentials()

            # Build and sign the order
            order_result = await self._submit_clob_order(
                token_id=token_id,
                side="BUY",  # We're buying YES or NO shares
                size_usd=size_usd,
                price=float(price),
            )

            return order_result

        except Exception as e:
            logger.error("live_order_error", error=str(e), market_id=market_id, side=side)
            return OrderResult(
                order_id="",
                status="failed",
                filled_size=Decimal("0"),
                avg_price=Decimal("0"),
                error=f"Live order failed: {str(e)}",
            )

    async def _derive_api_credentials(self) -> None:
        """Derive API credentials from the private key."""
        if not self._account:
            raise ValueError("No account initialized")

        client = await self._get_client()

        # Create a nonce
        nonce = secrets.randbelow(10**18)
        timestamp = int(time.time())

        # Create the message to sign for API key derivation
        message = f"I am signing my API key derivation on Polymarket with nonce: {nonce}"

        # Sign the message
        signed = self._account.sign_message(
            encode_typed_data(
                domain_data={
                    "name": "ClobAuthDomain",
                    "version": "1",
                    "chainId": POLYGON_CHAIN_ID,
                },
                message_types={
                    "ClobAuth": [
                        {"name": "address", "type": "address"},
                        {"name": "timestamp", "type": "string"},
                        {"name": "nonce", "type": "uint256"},
                        {"name": "message", "type": "string"},
                    ]
                },
                message_data={
                    "address": self._wallet_address,
                    "timestamp": str(timestamp),
                    "nonce": nonce,
                    "message": "This message attests that I control the given wallet",
                },
            )
        )

        # Call the derive API
        response = await client.post(
            f"{CLOB_API_URL}/auth/derive-api-key",
            json={
                "message": "This message attests that I control the given wallet",
                "timestamp": str(timestamp),
                "nonce": nonce,
                "signature": signed.signature.hex(),
            },
            headers={
                "POLY_ADDRESS": self._wallet_address,
                "POLY_SIGNATURE": signed.signature.hex(),
                "POLY_TIMESTAMP": str(timestamp),
                "POLY_NONCE": str(nonce),
            },
        )

        if response.status_code != 200:
            # Try to create new API key
            response = await client.post(
                f"{CLOB_API_URL}/auth/api-key",
                json={
                    "message": "This message attests that I control the given wallet",
                    "timestamp": str(timestamp),
                    "nonce": nonce,
                    "signature": signed.signature.hex(),
                },
                headers={
                    "POLY_ADDRESS": self._wallet_address,
                    "POLY_SIGNATURE": signed.signature.hex(),
                    "POLY_TIMESTAMP": str(timestamp),
                    "POLY_NONCE": str(nonce),
                },
            )

        if response.status_code == 200:
            data = response.json()
            self._api_key = data.get("apiKey")
            self._api_secret = data.get("secret")
            self._api_passphrase = data.get("passphrase")
            logger.info("polymarket_api_credentials_derived", api_key=self._api_key[:8] + "...")
        else:
            raise Exception(f"Failed to derive API credentials: {response.text}")

    async def _submit_clob_order(
        self,
        token_id: str,
        side: str,
        size_usd: float,
        price: float,
    ) -> OrderResult:
        """Submit an order to the CLOB API."""
        if not self._api_key or not self._api_secret:
            raise ValueError("API credentials not set")

        client = await self._get_client()

        # Calculate amounts
        # makerAmount = amount of USDC willing to spend
        # takerAmount = minimum shares to receive
        maker_amount = int(size_usd * 10**6)  # USDC has 6 decimals
        shares = size_usd / price
        taker_amount = int(shares * 10**6)

        # Build order
        nonce = secrets.randbelow(10**10)
        salt = secrets.randbelow(10**10)
        expiration = int(time.time()) + 3600  # 1 hour expiry

        order_data = {
            "salt": salt,
            "maker": self._wallet_address,
            "signer": self._wallet_address,
            "taker": "0x0000000000000000000000000000000000000000",
            "tokenId": token_id,
            "makerAmount": str(maker_amount),
            "takerAmount": str(taker_amount),
            "expiration": str(expiration),
            "nonce": str(nonce),
            "feeRateBps": "0",
            "side": "BUY" if side == "BUY" else "SELL",
            "signatureType": 0,  # EOA signature
        }

        # Sign the order using EIP-712
        typed_data = {
            "types": {
                "EIP712Domain": [
                    {"name": "name", "type": "string"},
                    {"name": "version", "type": "string"},
                    {"name": "chainId", "type": "uint256"},
                    {"name": "verifyingContract", "type": "address"},
                ],
                "Order": [
                    {"name": "salt", "type": "uint256"},
                    {"name": "maker", "type": "address"},
                    {"name": "signer", "type": "address"},
                    {"name": "taker", "type": "address"},
                    {"name": "tokenId", "type": "uint256"},
                    {"name": "makerAmount", "type": "uint256"},
                    {"name": "takerAmount", "type": "uint256"},
                    {"name": "expiration", "type": "uint256"},
                    {"name": "nonce", "type": "uint256"},
                    {"name": "feeRateBps", "type": "uint256"},
                    {"name": "side", "type": "uint8"},
                    {"name": "signatureType", "type": "uint8"},
                ],
            },
            "primaryType": "Order",
            "domain": {
                "name": "Polymarket CTF Exchange",
                "version": "1",
                "chainId": POLYGON_CHAIN_ID,
                "verifyingContract": "0x4bFb41d5B3570DeFd03C39a9A4D8dE6Bd8B8982E",  # Exchange contract
            },
            "message": {
                "salt": salt,
                "maker": self._wallet_address,
                "signer": self._wallet_address,
                "taker": "0x0000000000000000000000000000000000000000",
                "tokenId": int(token_id),
                "makerAmount": maker_amount,
                "takerAmount": taker_amount,
                "expiration": expiration,
                "nonce": nonce,
                "feeRateBps": 0,
                "side": 0 if side == "BUY" else 1,
                "signatureType": 0,
            },
        }

        signed = self._account.sign_typed_data(
            typed_data["domain"],
            typed_data["types"],
            typed_data["message"],
        )
        order_data["signature"] = signed.signature.hex()

        # Create HMAC signature for API auth
        timestamp = str(int(time.time() * 1000))
        path = "/order"
        body_str = str(order_data)
        signature_payload = f"{timestamp}POST{path}{body_str}"
        hmac_signature = hmac.new(
            self._api_secret.encode(),
            signature_payload.encode(),
            hashlib.sha256,
        ).hexdigest()

        # Submit order
        response = await client.post(
            f"{CLOB_API_URL}/order",
            json={
                "order": order_data,
                "owner": self._api_key,
                "orderType": "FOK",  # Fill-or-Kill for market orders
            },
            headers={
                "POLY_ADDRESS": self._wallet_address,
                "POLY_SIGNATURE": hmac_signature,
                "POLY_TIMESTAMP": timestamp,
                "POLY_API_KEY": self._api_key,
                "POLY_PASSPHRASE": self._api_passphrase,
            },
        )

        if response.status_code == 200:
            data = response.json()
            if data.get("success"):
                logger.info(
                    "live_order_placed",
                    order_id=data.get("orderId"),
                    size_usd=size_usd,
                    price=price,
                )
                return OrderResult(
                    order_id=data.get("orderId", ""),
                    status="filled",
                    filled_size=Decimal(str(size_usd)),
                    avg_price=Decimal(str(price)),
                    tx_hash=data.get("transactionHash"),
                    error=None,
                )
            else:
                return OrderResult(
                    order_id="",
                    status="failed",
                    filled_size=Decimal("0"),
                    avg_price=Decimal("0"),
                    error=data.get("errorMsg", "Order rejected"),
                )
        else:
            return OrderResult(
                order_id="",
                status="failed",
                filled_size=Decimal("0"),
                avg_price=Decimal("0"),
                error=f"API error: {response.status_code} - {response.text}",
            )

    def _parse_gamma_market(self, data: dict) -> Market | None:
        """Parse a market from Gamma API response."""
        try:
            # Parse close time
            close_time = None
            if data.get("endDate"):
                try:
                    close_time = datetime.fromisoformat(
                        data["endDate"].replace("Z", "+00:00")
                    )
                except ValueError:
                    pass

            # Get prices from outcomes if available
            yes_price = Decimal("0.5")
            no_price = Decimal("0.5")
            outcomes = data.get("outcomes", [])
            if len(outcomes) >= 2:
                # Outcomes are typically ["Yes", "No"]
                for i, outcome in enumerate(outcomes):
                    price = data.get("outcomePrices", [])[i] if i < len(data.get("outcomePrices", [])) else None
                    if price:
                        if outcome.lower() == "yes":
                            yes_price = Decimal(str(price))
                        elif outcome.lower() == "no":
                            no_price = Decimal(str(price))

            return Market(
                id=data.get("conditionId") or data.get("id", ""),
                question=data.get("question", ""),
                category=data.get("category"),
                tags=data.get("tags", []),
                close_time=close_time,
                liquidity=Decimal(str(data.get("liquidity", 0))),
                volume=Decimal(str(data.get("volume", 0))),
                yes_price=yes_price,
                no_price=no_price,
                outcome_count=len(outcomes) if outcomes else 2,
                is_active=not data.get("closed", False),
            )
        except Exception as e:
            logger.error("parse_gamma_market_error", error=str(e), data=data)
            return None

    def _parse_clob_market(self, data: dict) -> Market | None:
        """Parse a market from CLOB API response."""
        try:
            # Parse close time
            close_time = None
            if data.get("end_date_iso"):
                try:
                    close_time = datetime.fromisoformat(
                        data["end_date_iso"].replace("Z", "+00:00")
                    )
                except ValueError:
                    pass

            # Get tokens for order placement
            tokens = data.get("tokens", [])
            token_id_yes = None
            token_id_no = None
            for token in tokens:
                if token.get("outcome", "").lower() == "yes":
                    token_id_yes = token.get("token_id")
                elif token.get("outcome", "").lower() == "no":
                    token_id_no = token.get("token_id")

            return Market(
                id=data.get("condition_id", ""),
                question=data.get("question", ""),
                category=data.get("market_slug", "").split("-")[0] if data.get("market_slug") else None,
                tags=[],
                close_time=close_time,
                liquidity=Decimal("0"),  # CLOB doesn't provide this directly
                volume=Decimal("0"),
                yes_price=Decimal("0.5"),  # Need to fetch from order book
                no_price=Decimal("0.5"),
                outcome_count=len(tokens) if tokens else 2,
                is_active=data.get("active", True),
                condition_id=data.get("condition_id"),
                token_id_yes=token_id_yes,
                token_id_no=token_id_no,
            )
        except Exception as e:
            logger.error("parse_clob_market_error", error=str(e), data=data)
            return None
