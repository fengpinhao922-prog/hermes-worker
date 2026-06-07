"""Main trading loop — runs 24/7 on Railway.

Every minute:
  1. Fetch data from all adapters (3 retries, exponential backoff).
  2. Evaluate the current strategy against incoming data.
  3. If entry conditions are met, execute a simulated trade.
  4. Check stop-loss / take-profit on open positions.
  5. Write results to state/trades.jsonl and heartbeat.
  6. Circuit-breaker: 5 consecutive adapter failures → halt loop.
"""

import asyncio
import json
import os
import random
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional

import yaml

from hermes_trading.adapters import price as price_adapter
from hermes_trading.adapters import onchain as onchain_adapter
from hermes_trading.adapters import news as news_adapter
from hermes_trading.adapters import macro as macro_adapter

ROOT = Path(__file__).resolve().parent.parent
STATE_DIR = ROOT / "state"
STRATEGY_FILE = STATE_DIR / "strategy.yaml"
TRADES_FILE = STATE_DIR / "trades.jsonl"
HEARTBEAT_FILE = STATE_DIR / "heartbeat.json"
GOAL_FILE = STATE_DIR / "goal.yaml"

MAX_CONSECUTIVE_FAILURES = 5
RETRY_BACKOFF_BASE = 2.0  # seconds
MAX_RETRIES = 2             # 2 retries (3 total attempts) strikes balance
PER_ATTEMPT_TIMEOUT = 25.0  # seconds — adapters have own shorter timeouts


class CircuitBreaker(Exception):
    """Raised when adapter failures exceed MAX_CONSECUTIVE_FAILURES."""


# ── Persistence helpers ─────────────────────────────────────────────────


def _load_goal() -> Dict:
    with open(GOAL_FILE) as f:
        return yaml.safe_load(f)


def _load_strategy() -> Dict:
    with open(STRATEGY_FILE) as f:
        return yaml.safe_load(f)


def _write_trade(trade: Dict) -> None:
    trade["ts"] = datetime.now(timezone.utc).isoformat()
    TRADES_FILE.parent.mkdir(parents=True, exist_ok=True)
    with open(TRADES_FILE, "a") as f:
        f.write(json.dumps(trade) + "\n")
    print(f"[loop] Trade written to disk: {trade['symbol']} "
          f"{trade['action']} @ {trade.get('price', 'N/A')}")


def _write_heartbeat(data: Dict) -> None:
    now = datetime.now(timezone.utc)
    data["ts"] = now.isoformat()
    HEARTBEAT_FILE.parent.mkdir(parents=True, exist_ok=True)
    with open(HEARTBEAT_FILE, "w") as f:
        json.dump(data, f, indent=2)
    # Heartbeat log every ~10 minutes to confirm liveness
    if now.minute % 10 == 0:
        print(f"[loop] Heartbeat {now.isoformat()} | "
              f"open: {data['open_positions']}")


# ── Adapter fetch with retry ─────────────────────────────────────────────


async def _fetch_with_retry(adapter_name: str, fetch_fn, *args, **kwargs):
    """Call *fetch_fn* with exponential backoff retries and a hard timeout."""
    last_exc = None
    for attempt in range(MAX_RETRIES):
        try:
            result = await asyncio.wait_for(
                fetch_fn(*args, **kwargs),
                timeout=PER_ATTEMPT_TIMEOUT,
            )
            return result
        except asyncio.TimeoutError:
            last_exc = TimeoutError(
                f"{adapter_name} timed out after {PER_ATTEMPT_TIMEOUT}s"
            )
            wait = RETRY_BACKOFF_BASE ** (attempt + 1)
            print(f"[{adapter_name}] attempt {attempt + 1} timed out "
                  f"({PER_ATTEMPT_TIMEOUT}s). Retrying in {wait:.1f}s...")
            await asyncio.sleep(wait)
        except Exception as exc:
            last_exc = exc
            wait = RETRY_BACKOFF_BASE ** (attempt + 1)
            print(f"[{adapter_name}] attempt {attempt + 1} failed: {exc}. "
                  f"Retrying in {wait:.1f}s...")
            await asyncio.sleep(wait)
    raise last_exc  # type: ignore[misc]


# ── Strategy evaluation ──────────────────────────────────────────────────


class SimPosition:
    """A simulated (paper) position."""

    def __init__(self, symbol: str, entry_price: float,
                 stop_loss_pct: float, size_r: float, direction: str):
        self.symbol = symbol
        self.entry_price = entry_price
        self.stop_loss_pct = stop_loss_pct
        self.size_r = size_r
        self.direction = direction  # "long" or "short"
        self.opened_at = datetime.now(timezone.utc)
        self.closed = False
        self.pnl_pct = 0.0


def _evaluate_entry(strategy: Dict, candle: Dict) -> bool:
    """Check if the current candle triggers an entry signal."""
    entry = strategy.get("entry", {})
    indicator = entry.get("indicator", "rsi")

    if indicator == "rsi":
        close_prices = [candle["close"]]  # Single candle — simplified
        rsi_val = _compute_rsi_single(candle)
        threshold = entry.get("threshold", 30)
        direction = entry.get("direction", "long")
        if direction == "long":
            return rsi_val < threshold
        else:
            return rsi_val > (100 - threshold)

    return False


def _compute_rsi_single(candle: Dict) -> float:
    """Simple RSI estimate from a single candle.

    In production you'd use a window. This uses the candle's body
    position relative to its range as a crude momentum proxy.
    """
    o, h, l, c = (candle["open"], candle["high"],
                  candle["low"], candle["close"])
    if h == l:
        return 50.0
    body_pos = (c - l) / (h - l) if (h - l) > 0 else 0.5
    return body_pos * 100


def _check_exit(position: SimPosition, candle: Dict) -> bool:
    """Check if the position should exit (stop-loss or take-profit)."""
    current = candle["close"]
    entry = position.entry_price
    sl_pct = position.stop_loss_pct / 100.0

    if position.direction == "long":
        pnl = (current - entry) / entry
        # Stop-loss
        if pnl <= -sl_pct:
            position.pnl_pct = round(pnl * 100, 4)
            return True
        # Take-profit: 2x stop-loss distance
        if pnl >= sl_pct * 2:
            position.pnl_pct = round(pnl * 100, 4)
            return True
    else:  # short
        pnl = (entry - current) / entry
        if pnl <= -sl_pct:
            position.pnl_pct = round(pnl * 100, 4)
            return True
        if pnl >= sl_pct * 2:
            position.pnl_pct = round(pnl * 100, 4)
            return True

    return False


# ── Main loop ────────────────────────────────────────────────────────────


async def run_loop(asset: Optional[str] = None) -> None:
    """Run the main trading loop indefinitely.

    Parameters
    ----------
    asset : str or None
        Trading pair (e.g. ``BTC/USDT``). Defaults to goal.yaml value.
    """
    # Initial load — may read built-in defaults before volume mounts
    goal = _load_goal()
    assets_str = asset or goal.get("asset", "BTC/USDT")
    assets = [a.strip() for a in assets_str.split(",")]
    assets_version = 0  # track when assets change

    print(f"[loop] Starting hermes-trading worker — assets: {assets}")
    print(f"[loop] Mode: {os.getenv('HERMES_TRADING_MODE', 'paper')}")

    # Give volume a moment to mount, then reload goal
    await asyncio.sleep(5)
    goal = _load_goal()
    new_assets_str = asset or goal.get("asset", "BTC/USDT")
    new_assets = [a.strip() for a in new_assets_str.split(",")]
    if new_assets != assets:
        print(f"[loop] Assets updated after volume mount: {assets} -> {new_assets}")
        assets = new_assets

    consecutive_failures = 0
    loop_count = 0
    open_positions: Dict[str, Optional[SimPosition]] = {
        a: None for a in assets
    }

    while True:
        loop_start = time.monotonic()
        loop_count += 1

        # Reload goal every 10 loops to pick up volume changes
        if loop_count % 10 == 0:
            goal = _load_goal()
            new_assets_str = asset or goal.get("asset", "BTC/USDT")
            new_assets = [a.strip() for a in new_assets_str.split(",")]
            if new_assets != assets:
                print(f"[loop] Assets changed: {assets} -> {new_assets}")
                for a in new_assets:
                    if a not in open_positions:
                        open_positions[a] = None
                assets = new_assets

        data_snapshot: Dict[str, Dict] = {}
        adapter_ok = False
        price_data: Dict[str, Dict] = {}

        # ── Fetch ALL adapters in PARALLEL ──────────────────────────
        # Every adapter call runs concurrently.  A single slow / hung
        # adapter no longer blocks the others — the loop is bounded by
        # the *slowest* adapter, not the *sum* of all adapters.

        async def _fetch_price(symbol: str):
            """Fetch price for one symbol → (symbol, data, error_or_None)."""
            try:
                data = await _fetch_with_retry(
                    "price", price_adapter.fetch, symbol=symbol
                )
                return symbol, data, None
            except Exception as exc:
                print(f"[loop] Price adapter failed for {symbol}: {exc}")
                return symbol, {"error": str(exc)}, exc

        async def _fetch_other(name: str, fn, **kw):
            """Fetch a shared adapter → (name, data, error_or_None)."""
            try:
                data = await _fetch_with_retry(name, fn, **kw)
                return name, data, None
            except Exception as exc:
                print(f"[loop] Adapter '{name}' failed after "
                      f"{MAX_RETRIES} retries: {exc}")
                return name, {"error": str(exc)}, exc

        base_asset = assets[0].split("/")[0]
        tasks = [
            *(_fetch_price(s) for s in assets),
            _fetch_other("onchain", onchain_adapter.fetch, symbol=base_asset),
            _fetch_other("news", news_adapter.fetch, symbol=base_asset),
            _fetch_other("macro", macro_adapter.fetch),
        ]
        results = await asyncio.gather(*tasks)

        # Unpack parallel results
        for name_or_symbol, data, exc in results:
            if name_or_symbol in assets:
                price_data[name_or_symbol] = data
                if exc is None:
                    adapter_ok = True
                else:
                    consecutive_failures += 1
            else:
                data_snapshot[name_or_symbol] = data
                if exc is not None:
                    consecutive_failures += 1

        if not adapter_ok:
            print(f"[loop] All price adapters failed. "
                  f"Consecutive failures: {consecutive_failures}")
        else:
            consecutive_failures = 0

        if consecutive_failures >= MAX_CONSECUTIVE_FAILURES:
            print("[loop] CIRCUIT BREAKER TRIPPED — halting loop.")
            raise CircuitBreaker(
                f"{MAX_CONSECUTIVE_FAILURES} consecutive adapter failures"
            )

        # ── Evaluate strategy per asset ─────────────────────────────
        strategy = _load_strategy()

        for symbol in assets:
            asset_price = price_data.get(symbol, {})
            candles = asset_price.get("candles", [])
            if not candles:
                continue
            latest = candles[-1]

            pos = open_positions.get(symbol)

            if pos is None:
                # No open position — check entry
                if _evaluate_entry(strategy, latest):
                    pos = SimPosition(
                        symbol=symbol,
                        entry_price=latest["close"],
                        stop_loss_pct=strategy.get("stop_loss_pct", 2.0),
                        size_r=strategy.get("position_size_r", 0.5),
                        direction=strategy.get("entry", {}).get(
                            "direction", "long"
                        ),
                    )
                    open_positions[symbol] = pos
                    _write_trade({
                        "symbol": symbol,
                        "action": "open",
                        "price": latest["close"],
                        "strategy_version": strategy.get("version", "01"),
                        "direction": pos.direction,
                        "pnl_pct": None,
                    })
                    print(f"[loop] OPENED {pos.direction} {symbol} "
                          f"@ {latest['close']:.4f}")
            else:
                # Position open — check exit
                if _check_exit(pos, latest):
                    _write_trade({
                        "symbol": symbol,
                        "action": "close",
                        "price": latest["close"],
                        "entry_price": pos.entry_price,
                        "direction": pos.direction,
                        "pnl_pct": pos.pnl_pct,
                        "strategy_version": strategy.get("version", "01"),
                    })
                    print(f"[loop] CLOSED {pos.direction} {symbol} "
                          f"@ {latest['close']:.4f} | "
                          f"PnL: {pos.pnl_pct:.2f}%")
                    open_positions[symbol] = None

        # ── Heartbeat ───────────────────────────────────────────────
        _write_heartbeat({
            "consecutive_failures": consecutive_failures,
            "open_positions": list(
                k for k, v in open_positions.items() if v is not None
            ),
        })

        # Periodic liveness confirmation (every 5 loops ~ 5 minutes)
        if loop_count % 5 == 0:
            print(f"[loop] Alive — iteration {loop_count} | "
                  f"open positions: {[k for k, v in open_positions.items() if v is not None]}")

        # ── Sleep until next minute ─────────────────────────────────
        elapsed = time.monotonic() - loop_start
        sleep_time = max(0, 60 - elapsed)
        await asyncio.sleep(sleep_time)
