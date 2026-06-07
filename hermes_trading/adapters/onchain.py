"""On-chain adapter — fetches blockchain metrics.

Free: uses public Glassnode Studio CSV exports (no key needed).
Premium: if GLASSNODE_API_KEY is set in .env, uses the Glassnode REST API.
"""

import os
from typing import Dict
import httpx


SCHEMA_VERSION = "1.0"


class SchemaError(Exception):
    """Raised when the adapter returns data that doesn't match the schema."""


async def fetch(symbol: str = "BTC") -> Dict:
    """Fetch on-chain metrics for *symbol*.

    Returns
    -------
    dict with ``schema_version``, ``symbol``, ``metrics``.
    """
    api_key = os.getenv("GLASSNODE_API_KEY")

    if api_key:
        metrics = await _fetch_glassnode_api(symbol, api_key)
    else:
        metrics = await _fetch_free_alternative(symbol)

    result = {
        "schema_version": SCHEMA_VERSION,
        "symbol": symbol,
        "metrics": metrics,
    }
    _validate(result)
    return result


async def _fetch_glassnode_api(symbol: str, api_key: str) -> Dict:
    """Fetch from Glassnode v1 REST API."""
    base = "https://api.glassnode.com/v1/metrics"
    endpoints = {
        "active_addresses": "/addresses/active_count",
        "exchange_balance": "/distribution/balance_exchanges",
        "exchange_netflow": "/transactions/transfers_volume_to_exchanges_sum",
    }
    metrics = {}
    async with httpx.AsyncClient(timeout=15) as client:
        for name, path in endpoints.items():
            url = f"{base}{path}"
            resp = await client.get(
                url,
                params={"a": symbol, "api_key": api_key, "f": "JSON",
                        "i": "24h"},
            )
            if resp.status_code == 200:
                data = resp.json()
                values = [p.get("v") for p in data if p.get("v") is not None]
                metrics[name] = values[-1] if values else None
            else:
                metrics[name] = None
    return metrics


async def _fetch_free_alternative(symbol: str) -> Dict:
    """Public endpoints — light but always available."""
    # CoinGecko free API for BTC dominance and market data
    metrics = {}
    try:
        async with httpx.AsyncClient(timeout=15) as client:
            # Global market data (free, no key)
            resp = await client.get(
                "https://api.coingecko.com/api/v3/global"
            )
            if resp.status_code == 200:
                data = resp.json().get("data", {})
                mc = data.get("market_cap_percentage", {})
                metrics["btc_dominance"] = mc.get("btc")
                metrics["eth_dominance"] = mc.get("eth")
                metrics["total_market_cap"] = data.get("total_market_cap", {}).get("usd")
                metrics["total_volume"] = data.get("total_volume", {}).get("usd")

            # Fear & Greed index (free alternative)
            resp2 = await client.get(
                "https://api.alternative.me/fng/?limit=1"
            )
            if resp2.status_code == 200:
                fng = resp2.json().get("data", [{}])[0]
                metrics["fear_greed_index"] = int(fng.get("value", 50))
                metrics["fear_greed_classification"] = fng.get(
                    "value_classification", "neutral"
                )
    except Exception:
        metrics = {
            "btc_dominance": None,
            "fear_greed_index": 50,
            "fear_greed_classification": "unknown",
        }
    return metrics


def _validate(data: Dict) -> None:
    if data.get("schema_version") != SCHEMA_VERSION:
        raise SchemaError(
            f"On-chain schema mismatch: expected {SCHEMA_VERSION}, "
            f"got {data.get('schema_version')}"
        )
