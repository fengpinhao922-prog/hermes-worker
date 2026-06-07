"""Price adapter — fetches OHLCV data from free public endpoints.

Uses ccxt (exchange aggregator) with asyncio.to_thread to avoid blocking
the event loop. Includes hard 30 s timeout per exchange call.
"""

import asyncio
import os
import ccxt
from typing import Dict


SCHEMA_VERSION = "1.0"

# Hard timeout for each exchange call (seconds)
EXCHANGE_TIMEOUT = 30.0


class SchemaError(Exception):
    """Raised when the adapter returns data that doesn't match the schema."""


async def _call_exchange(exchange, symbol: str, timeframe: str, limit: int):
    """Run a blocking ccxt call in a thread to keep the event loop free."""
    return await asyncio.to_thread(
        exchange.fetch_ohlcv, symbol, timeframe=timeframe, limit=limit
    )


async def fetch(symbol: str = "BTC/USDT", timeframe: str = "15m",
                limit: int = 50) -> Dict:
    """Fetch recent OHLCV candles for *symbol*.

    Parameters
    ----------
    symbol : str
        ccxt-style trading pair, e.g. ``BTC/USDT``.
    timeframe : str
        Candle timeframe string.
    limit : int
        Number of candles to return.

    Returns
    -------
    dict with keys ``schema_version``, ``symbol``, ``timeframe``, ``candles``.
    """
    api_key = os.getenv("EXCHANGE_API_KEY")
    api_secret = os.getenv("EXCHANGE_API_SECRET")

    exchange = ccxt.binance({
        "enableRateLimit": True,
        "apiKey": api_key or "",
        "secret": api_secret or "",
        "timeout": int(EXCHANGE_TIMEOUT * 1000),  # ms
    })

    try:
        ohlcv = await asyncio.wait_for(
            _call_exchange(exchange, symbol, timeframe, limit),
            timeout=EXCHANGE_TIMEOUT + 10,
        )
    except Exception:
        # Fallback — try kraken if binance fails
        exchange = ccxt.kraken({
            "enableRateLimit": True,
            "timeout": int(EXCHANGE_TIMEOUT * 1000),
        })
        ohlcv = await asyncio.wait_for(
            _call_exchange(exchange, symbol, timeframe, limit),
            timeout=EXCHANGE_TIMEOUT + 10,
        )

    candles = []
    for row in ohlcv:
        candles.append({
            "timestamp": int(row[0]),
            "open": float(row[1]),
            "high": float(row[2]),
            "low": float(row[3]),
            "close": float(row[4]),
            "volume": float(row[5]),
        })

    result = {
        "schema_version": SCHEMA_VERSION,
        "symbol": symbol,
        "timeframe": timeframe,
        "candles": candles,
    }
    _validate(result)
    return result


def _validate(data: Dict) -> None:
    if data.get("schema_version") != SCHEMA_VERSION:
        raise SchemaError(
            f"Price schema mismatch: expected {SCHEMA_VERSION}, "
            f"got {data.get('schema_version')}"
        )
