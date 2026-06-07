"""Macro adapter — fetches macro-economic indicators.

Free: uses Yahoo Finance (via yfinance) for indices, VIX, DXY, yields.
No API key required. All yfinance calls run in a thread pool to avoid
blocking the async event loop.
"""

import asyncio
from typing import Dict
import yfinance as yf


SCHEMA_VERSION = "1.0"

# Hard timeout for the entire macro fetch (seconds)
MACRO_TIMEOUT = 45.0

SYMBOLS = {
    "spx": "^GSPC",
    "vix": "^VIX",
    "dxy": "DX-Y.NYB",
    "gold": "GC=F",
    "oil": "CL=F",
    "us10y": "^TNX",
}


class SchemaError(Exception):
    """Raised when the adapter returns data that doesn't match the schema."""


def _fetch_sync() -> Dict[str, object]:
    """Blocking yfinance fetch — runs in a thread via asyncio.to_thread."""
    indicators: Dict[str, object] = {}
    tickers = yf.Tickers(" ".join(SYMBOLS.values()))
    for name, ticker_str in SYMBOLS.items():
        try:
            tkr = tickers.tickers.get(ticker_str)
            if tkr is not None:
                hist = tkr.history(period="5d")
                if not hist.empty:
                    indicators[name] = round(
                        float(hist["Close"].iloc[-1]), 2
                    )
                else:
                    indicators[name] = None
            else:
                indicators[name] = None
        except Exception:
            indicators[name] = None
    return indicators


async def fetch() -> Dict:
    """Fetch macro indicators (async-safe, with timeout).

    Returns
    -------
    dict with ``schema_version``, ``indicators`` mapping name → latest close.
    """
    try:
        indicators = await asyncio.wait_for(
            asyncio.to_thread(_fetch_sync),
            timeout=MACRO_TIMEOUT,
        )
    except Exception:
        # Fallback — return neutral placeholders if anything fails
        indicators = {k: None for k in SYMBOLS}

    result = {
        "schema_version": SCHEMA_VERSION,
        "indicators": indicators,
    }
    _validate(result)
    return result


def _validate(data: Dict) -> None:
    if data.get("schema_version") != SCHEMA_VERSION:
        raise SchemaError(
            f"Macro schema mismatch: expected {SCHEMA_VERSION}, "
            f"got {data.get('schema_version')}"
        )
