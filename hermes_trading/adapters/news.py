"""News adapter — fetches crypto news sentiment.

Free: uses CryptoPanic free RSS (no key).
Premium: if NEWS_API_KEY is set, uses NewsAPI or CryptoPanic API.
"""

import os
import re
from typing import Dict, List
import httpx


SCHEMA_VERSION = "1.0"


class SchemaError(Exception):
    """Raised when the adapter returns data that doesn't match the schema."""


# Simple word-count sentiment lexicon
POSITIVE_WORDS = {
    "bullish", "rally", "surge", "pump", "breakout", "accumulate",
    "adoption", "partnership", "listing", "upgrade", "halving", "etf",
    "institutional", "green", "buy", "long", "support", "bounce",
    "recovery", "gain", "soar", "moon", "ath", "all-time",
}
NEGATIVE_WORDS = {
    "bearish", "crash", "dump", "ban", "regulation", "hack", "exploit",
    "scam", "rug", "liquidate", "delist", "downgrade", "fud",
    "lawsuit", "sec", "crackdown", "ban", "sell", "short", "resistance",
    "rejection", "correction", "fear", "panic", "capitulation",
}


async def fetch(symbol: str = "BTC") -> Dict:
    """Fetch news sentiment for *symbol*.

    Returns
    -------
    dict with ``schema_version``, ``symbol``, ``sentiment_score``,
    ``headlines``.
    """
    api_key = os.getenv("NEWS_API_KEY")
    headlines: List[str] = []

    if api_key:
        headlines = await _fetch_cryptopanic_api(symbol, api_key)
    else:
        headlines = await _fetch_cryptopanic_free(symbol)

    sentiment = _compute_sentiment(headlines)

    result = {
        "schema_version": SCHEMA_VERSION,
        "symbol": symbol,
        "sentiment_score": sentiment,
        "headline_count": len(headlines),
    }
    _validate(result)
    return result


async def _fetch_cryptopanic_api(symbol: str, api_key: str) -> List[str]:
    """CryptoPanic API with key."""
    base = "https://cryptopanic.com/api/v1/posts/"
    headlines = []
    try:
        async with httpx.AsyncClient(timeout=15) as client:
            resp = await client.get(
                base,
                params={
                    "auth_token": api_key,
                    "currencies": symbol,
                    "kind": "news",
                    "public": "true",
                },
            )
            if resp.status_code == 200:
                results = resp.json().get("results", [])
                headlines = [r.get("title", "") for r in results[:20]]
    except Exception:
        pass
    return headlines


async def _fetch_cryptopanic_free(symbol: str) -> List[str]:
    """CryptoPanic RSS feed — no API key required."""
    headlines = []
    try:
        async with httpx.AsyncClient(timeout=15) as client:
            resp = await client.get(
                "https://cryptopanic.com/api/v1/posts/",
                params={
                    "auth_token": "public",
                    "currencies": symbol,
                    "kind": "news",
                    "public": "true",
                },
            )
            if resp.status_code == 200:
                results = resp.json().get("results", [])
                headlines = [r.get("title", "") for r in results[:20]]
    except Exception:
        headlines = [
            f"{symbol} market update — no breaking news at this time"
        ]
    return headlines


def _compute_sentiment(headlines: List[str]) -> float:
    """Crude word-count sentiment. Returns float in [-1, +1]."""
    if not headlines:
        return 0.0
    pos, neg = 0, 0
    text = " ".join(headlines).lower()
    words = set(re.findall(r"[a-z]+", text))
    for w in words:
        if w in POSITIVE_WORDS:
            pos += 1
        if w in NEGATIVE_WORDS:
            neg += 1
    total = pos + neg
    if total == 0:
        return 0.0
    return round((pos - neg) / total, 3)


def _validate(data: Dict) -> None:
    if data.get("schema_version") != SCHEMA_VERSION:
        raise SchemaError(
            f"News schema mismatch: expected {SCHEMA_VERSION}, "
            f"got {data.get('schema_version')}"
        )
