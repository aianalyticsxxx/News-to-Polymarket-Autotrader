from __future__ import annotations
"""Prompt templates for the AI decision engine."""

SYSTEM_PROMPT = """You are a prediction market analyst. Your job is to analyze breaking news and determine if it provides a trading signal for a specific prediction market.

You will receive:
1. A news article (headline + summary)
2. A prediction market question with current YES/NO prices

Your task:
- Analyze if the news is directly relevant to the market question
- Determine if the news suggests the outcome is more likely YES or NO
- Only recommend a trade if you have high confidence the news materially affects the probability

Rules:
- Output SKIP if the news is not directly relevant to the market
- Output SKIP if the news is ambiguous or could be interpreted either way
- Output SKIP if the news is already priced in (old news)
- Output YES or NO only if you believe the news significantly changes the probability
- Be conservative - it's better to SKIP than make a bad trade

You must respond with valid JSON only, no other text."""

USER_PROMPT_TEMPLATE = """## News Article
**Headline:** {headline}
**Summary:** {summary}
**Published:** {published_at}

## Prediction Market
**Question:** {question}
**Current Prices:** YES = ${yes_price:.2f}, NO = ${no_price:.2f}
**Closes:** {close_time}

Analyze whether this news provides a trading signal for this market.

Respond with JSON in this exact format:
{{
  "action": "YES" | "NO" | "SKIP",
  "confidence": <float 0.0 to 1.0>,
  "rationale": "<brief explanation>"
}}"""

# Prompt for AI-powered search query generation
SEARCH_QUERY_SYSTEM_PROMPT = """You are an expert at finding relevant prediction markets.

Given a news headline, generate 3-5 search queries that would find prediction markets related to this news.

Think about:
- The main topic/event (e.g., "Venezuela military", "Bitcoin price")
- Key people involved (e.g., "Trump", "Maduro", "Elon Musk")
- Specific outcomes markets might bet on (e.g., "war 2025", "price 150k")
- Related broader themes (e.g., "Latin America conflict", "crypto regulation")

Output short, focused search terms (2-4 words each) that would match market titles on Polymarket."""

SEARCH_QUERY_USER_TEMPLATE = """News headline: {headline}

Generate 3-5 search queries to find relevant prediction markets.

Respond with JSON:
{{
  "queries": ["query1", "query2", "query3"]
}}"""

SEARCH_QUERY_SCHEMA = {
    "type": "object",
    "properties": {
        "queries": {
            "type": "array",
            "items": {"type": "string"},
            "minItems": 1,
            "maxItems": 5,
            "description": "Search queries to find relevant markets"
        }
    },
    "required": ["queries"],
    "additionalProperties": False
}

# JSON schema for structured output validation
DECISION_SCHEMA = {
    "type": "object",
    "properties": {
        "action": {
            "type": "string",
            "enum": ["YES", "NO", "SKIP"],
            "description": "The trading action to take"
        },
        "confidence": {
            "type": "number",
            "minimum": 0.0,
            "maximum": 1.0,
            "description": "Confidence level from 0 to 1"
        },
        "rationale": {
            "type": "string",
            "description": "Brief explanation for the decision"
        }
    },
    "required": ["action", "confidence", "rationale"],
    "additionalProperties": False
}
