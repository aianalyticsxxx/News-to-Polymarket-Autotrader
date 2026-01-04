from __future__ import annotations
"""AI decision engine using OpenAI or Groq."""

import asyncio
import json
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Literal

import structlog
from openai import AsyncOpenAI
from groq import AsyncGroq

from src.decision.prompts import (
    DECISION_SCHEMA,
    SEARCH_QUERY_SCHEMA,
    SEARCH_QUERY_SYSTEM_PROMPT,
    SEARCH_QUERY_USER_TEMPLATE,
    SYSTEM_PROMPT,
    USER_PROMPT_TEMPLATE,
)
from src.news.base import NewsItem
from src.polymarket.types import Market

logger = structlog.get_logger()

# Known Groq models
GROQ_MODELS = {
    "llama-3.3-70b-versatile",
    "llama-3.1-70b-versatile",
    "llama-3.1-8b-instant",
    "llama3-70b-8192",
    "llama3-8b-8192",
    "mixtral-8x7b-32768",
    "gemma2-9b-it",
}


@dataclass
class Decision:
    """Result of an AI trading decision."""

    action: str  # YES, NO, SKIP
    confidence: float
    rationale: str
    raw_response: dict
    model_used: str
    prompt_tokens: int
    completion_tokens: int


class DecisionEngine:
    """
    AI-powered decision engine for trading signals.

    Supports OpenAI (gpt-4o, gpt-4o-mini) and Groq (llama-3.3-70b-versatile, llama-3.1-8b-instant).
    Auto-detects provider based on model name.
    """

    def __init__(
        self,
        api_key: str,
        model: str = "gpt-4o",
        groq_api_key: str | None = None,
    ):
        self.model = model
        self.provider: Literal["openai", "groq"] = "groq" if model in GROQ_MODELS else "openai"

        if self.provider == "groq":
            if not groq_api_key:
                raise ValueError(f"Groq API key required for model {model}")
            self.client = AsyncGroq(api_key=groq_api_key)
            logger.info("decision_engine_init", provider="groq", model=model)
        else:
            self.client = AsyncOpenAI(api_key=api_key)
            logger.info("decision_engine_init", provider="openai", model=model)

    async def decide(self, news: NewsItem, market: Market) -> Decision:
        """
        Analyze news + market and return a trading decision.

        Args:
            news: The news article to analyze
            market: The candidate prediction market

        Returns:
            Decision with action (YES/NO/SKIP), confidence, and rationale
        """
        # Build the prompt
        user_prompt = USER_PROMPT_TEMPLATE.format(
            headline=news.title,
            summary=news.description or "(no summary available)",
            published_at=news.published_at.isoformat() if news.published_at else "unknown",
            question=market.question,
            yes_price=float(market.yes_price),
            no_price=float(market.no_price),
            close_time=market.close_time.isoformat() if market.close_time else "unknown",
        )

        try:
            # Build request parameters
            messages = [
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": user_prompt},
            ]

            if self.provider == "openai":
                # OpenAI supports structured JSON output
                response = await self.client.chat.completions.create(
                    model=self.model,
                    messages=messages,
                    response_format={
                        "type": "json_schema",
                        "json_schema": {
                            "name": "trading_decision",
                            "strict": True,
                            "schema": DECISION_SCHEMA,
                        },
                    },
                    temperature=0.3,
                    max_tokens=500,
                )
            else:
                # Groq uses JSON mode (less strict but faster)
                response = await self.client.chat.completions.create(
                    model=self.model,
                    messages=messages,
                    response_format={"type": "json_object"},
                    temperature=0.3,
                    max_tokens=500,
                )

            # Parse the response
            content = response.choices[0].message.content
            parsed = json.loads(content)

            # Validate and normalize
            action = parsed.get("action", "SKIP").upper()
            if action not in ("YES", "NO", "SKIP"):
                action = "SKIP"

            confidence = float(parsed.get("confidence", 0.0))
            confidence = max(0.0, min(1.0, confidence))

            rationale = parsed.get("rationale", "")

            decision = Decision(
                action=action,
                confidence=confidence,
                rationale=rationale,
                raw_response=parsed,
                model_used=self.model,
                prompt_tokens=response.usage.prompt_tokens,
                completion_tokens=response.usage.completion_tokens,
            )

            logger.info(
                "ai_decision",
                action=action,
                confidence=confidence,
                market_question=market.question[:50],
                news_title=news.title[:50],
            )

            return decision

        except json.JSONDecodeError as e:
            logger.error("ai_json_parse_error", error=str(e))
            return self._skip_decision(f"JSON parse error: {e}")

        except Exception as e:
            logger.error("ai_decision_error", error=str(e))
            return self._skip_decision(f"API error: {e}")

    def _skip_decision(self, reason: str) -> Decision:
        """Return a SKIP decision with an error reason."""
        return Decision(
            action="SKIP",
            confidence=0.0,
            rationale=reason,
            raw_response={"error": reason},
            model_used=self.model,
            prompt_tokens=0,
            completion_tokens=0,
        )

    async def decide_dual_model(
        self,
        news: NewsItem,
        market: Market,
        fast_model: str = "llama-3.1-8b-instant",
        smart_model: str = "llama-3.3-70b-versatile",
    ) -> Decision:
        """
        Run both fast (8b) and smart (70b) models in parallel for optimal speed + accuracy.

        Strategy:
        - If both agree on YES/NO → high confidence, use that decision
        - If fast says trade and smart says SKIP → use smart (it catches nuances)
        - If fast says SKIP and smart says trade → use smart (it sees opportunities fast missed)
        - If they disagree on YES vs NO → use smart (it understands inverse relationships)

        This gives us:
        - Speed: Both run in parallel, total time = max(8b, 70b) ≈ 300ms
        - Accuracy: Smart model's judgment on disagreements
        - Coverage: Fast model can catch obvious trades while smart is thinking

        Returns the final decision with metadata about both models' outputs.
        """
        # Create temporary engines for both models
        fast_engine = DecisionEngine(
            api_key="",
            model=fast_model,
            groq_api_key=self.client.api_key if self.provider == "groq" else None,
        )
        smart_engine = DecisionEngine(
            api_key="",
            model=smart_model,
            groq_api_key=self.client.api_key if self.provider == "groq" else None,
        )

        # Run both in parallel
        fast_task = asyncio.create_task(fast_engine.decide(news, market))
        smart_task = asyncio.create_task(smart_engine.decide(news, market))

        fast_decision, smart_decision = await asyncio.gather(fast_task, smart_task)

        # Decision logic
        if fast_decision.action == smart_decision.action:
            # Both agree - use smart's rationale but boost confidence
            final = smart_decision
            final.confidence = min(1.0, smart_decision.confidence + 0.1)
            final.rationale = f"[CONSENSUS] {smart_decision.rationale}"
            logger.info(
                "dual_model_consensus",
                action=final.action,
                fast_confidence=fast_decision.confidence,
                smart_confidence=smart_decision.confidence,
            )
        else:
            # Disagreement - trust smart model (better at inverse relationships)
            final = smart_decision
            final.rationale = f"[SMART OVERRIDE] Fast said {fast_decision.action}, smart chose {smart_decision.action}. {smart_decision.rationale}"
            logger.info(
                "dual_model_override",
                fast_action=fast_decision.action,
                smart_action=smart_decision.action,
                final_action=final.action,
            )

        # Add metadata about both models
        final.raw_response = {
            "fast_model": {
                "model": fast_model,
                "action": fast_decision.action,
                "confidence": fast_decision.confidence,
                "rationale": fast_decision.rationale,
            },
            "smart_model": {
                "model": smart_model,
                "action": smart_decision.action,
                "confidence": smart_decision.confidence,
                "rationale": smart_decision.rationale,
            },
            "strategy": "dual_model_parallel",
            "consensus": fast_decision.action == smart_decision.action,
        }

        return final

    async def generate_search_queries(self, headline: str) -> list[str]:
        """
        Generate smart search queries for finding relevant markets.

        Uses AI to analyze the news headline and generate 3-5 search
        queries that would find relevant prediction markets.

        Args:
            headline: The news headline to analyze

        Returns:
            List of search query strings
        """
        user_prompt = SEARCH_QUERY_USER_TEMPLATE.format(headline=headline)

        try:
            messages = [
                {"role": "system", "content": SEARCH_QUERY_SYSTEM_PROMPT},
                {"role": "user", "content": user_prompt},
            ]

            if self.provider == "openai":
                response = await self.client.chat.completions.create(
                    model=self.model,
                    messages=messages,
                    response_format={
                        "type": "json_schema",
                        "json_schema": {
                            "name": "search_queries",
                            "strict": True,
                            "schema": SEARCH_QUERY_SCHEMA,
                        },
                    },
                    temperature=0.5,
                    max_tokens=200,
                )
            else:
                response = await self.client.chat.completions.create(
                    model=self.model,
                    messages=messages,
                    response_format={"type": "json_object"},
                    temperature=0.5,
                    max_tokens=200,
                )

            content = response.choices[0].message.content
            parsed = json.loads(content)
            queries = parsed.get("queries", [])

            logger.info(
                "ai_search_queries_generated",
                headline=headline[:50],
                queries=queries,
            )

            return queries

        except Exception as e:
            logger.error("ai_search_query_error", error=str(e))
            # Fallback: return simple keywords from headline
            words = headline.lower().split()[:5]
            return [" ".join(words)]
