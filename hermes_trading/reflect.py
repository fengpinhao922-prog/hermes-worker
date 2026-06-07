"""Reflection loop — analyses recent trades and proposes one-variable edits.

Two modes:
  --fallback   Deterministic rules (used before Hermes is installed).
  --hermes     Production mode: shells out to the ``hermes`` CLI.
"""

import argparse
import json
import os
import subprocess
import sys
import yaml
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional

ROOT = Path(__file__).resolve().parent.parent
STATE = ROOT / "state"
STRATEGY_FILE = STATE / "strategy.yaml"
TRADES_FILE = STATE / "trades.jsonl"
HYPOTHESES_FILE = STATE / "hypotheses.jsonl"
HISTORY_DIR = STATE / "history"
GOAL_FILE = STATE / "goal.yaml"


def _load_strategy() -> Dict:
    with open(STRATEGY_FILE) as f:
        return yaml.safe_load(f)


def _save_strategy(strategy: Dict) -> None:
    with open(STRATEGY_FILE, "w") as f:
        yaml.dump(strategy, f, default_flow_style=False, sort_keys=False)


def _load_trades(n: int = 25) -> List[Dict]:
    if not TRADES_FILE.exists():
        return []
    trades = []
    with open(TRADES_FILE) as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                trades.append(json.loads(line))
            except json.JSONDecodeError:
                continue
    return trades[-n:]


def _load_goal() -> Dict:
    with open(GOAL_FILE) as f:
        return yaml.safe_load(f)


def _bump_version(s: Dict) -> Dict:
    old = int(s.get("version", "0"))
    new_ver = f"{old + 1:02d}"
    s["version"] = new_ver
    return s


def _archive_old(s: Dict, version: str) -> None:
    HISTORY_DIR.mkdir(parents=True, exist_ok=True)
    archive_path = HISTORY_DIR / f"v{version}.yaml"
    with open(archive_path, "w") as f:
        yaml.dump(s, f, default_flow_style=False, sort_keys=False)


def _append_hypothesis(h: Dict) -> None:
    h["timestamp"] = datetime.now(timezone.utc).isoformat()
    with open(HYPOTHESES_FILE, "a") as f:
        f.write(json.dumps(h) + "\n")


# ──Deterministic fallback ────────────────────────────────────────────────


def fallback_reflect() -> Dict:
    """Apply deterministic one-variable edits based on goal.yaml thresholds."""
    strategy = _load_strategy()
    goal = _load_goal()
    trades = _load_trades(50)  # look at up to 50 trades

    if not trades:
        print("[reflect:fallback] No trades to reflect on — strategy unchanged.")
        return strategy

    # Summarise performance (only closed trades have pnl_pct)
    closed = [t for t in trades if t.get("pnl_pct") is not None]
    if not closed:
        print("[reflect:fallback] No closed trades to reflect on.")
        return strategy
    pnl_total = sum(float(t["pnl_pct"]) for t in closed)
    cumulative = 0.0
    peak = 0.0
    drawdowns = []
    for t in closed:
        cumulative += float(t["pnl_pct"])
        peak = max(peak, cumulative)
        dd = (peak - cumulative) / max(peak, 1e-12)
        drawdowns.append(dd)
    max_dd = max(drawdowns) if drawdowns else 0.0

    target_return = float(goal.get("target_return_30d", 0.05))
    max_dd_limit = float(goal.get("max_drawdown", 0.08))

    old_strategy = dict(strategy)
    variable_changed = "none"
    reason = "performance within thresholds; no change applied"

    # One-variable-only rule: pick the most urgent fix
    # Priority: drawdown > failure (safety first), then return < target
    if max_dd > max_dd_limit:
        old_sl = strategy.get("stop_loss_pct", 2.0)
        strategy["stop_loss_pct"] = round(old_sl - 0.2, 1)
        variable_changed = "stop_loss_pct"
        reason = (
            f"max drawdown ({max_dd:.4f}) > limit ({max_dd_limit}); "
            f"stop_loss_pct {old_sl} → {strategy['stop_loss_pct']}"
        )
    elif pnl_total < target_return:
        old_threshold = strategy.get("entry", {}).get("threshold", 30)
        strategy["entry"]["threshold"] = old_threshold + 2
        variable_changed = "entry.threshold"
        reason = (
            f"realised return ({pnl_total:.4f}) < target ({target_return}); "
            f"entry.threshold {old_threshold} → {strategy['entry']['threshold']}"
        )

    # Archive old version
    _archive_old(old_strategy, old_strategy.get("version", "01"))

    # Bump version
    strategy = _bump_version(strategy)

    _save_strategy(strategy)

    hypothesis_entry = {
        "hypothesis_id": f"fallback-{strategy['version']}",
        "mode": "fallback",
        "variable_changed": variable_changed,
        "reason": reason,
        "old_version": old_strategy.get("version", "01"),
        "new_version": strategy["version"],
    }
    _append_hypothesis(hypothesis_entry)

    print(f"[reflect:fallback] Strategy {old_strategy.get('version', '01')} "
          f"→ {strategy['version']} | {reason}")
    return strategy


# ── Hermes mode ──────────────────────────────────────────────────────────


def _format_hermes_prompt(trades: List[Dict], strategy: Dict,
                          goal: Dict) -> str:
    """Build a structured prompt for the hermes CLI."""
    trades_json = json.dumps(trades, indent=2)
    strategy_yaml = yaml.dump(strategy, default_flow_style=False)
    goal_yaml = yaml.dump(goal, default_flow_style=False)

    return f"""You are a self-improving trading agent. Your task: analyse recent
trades and propose exactly ONE variable change to the strategy.

## Goal (locked by operator)
```yaml
{goal_yaml}
```

## Current Strategy
```yaml
{strategy_yaml}
```

## Recent Trades (most recent first)
```json
{trades_json}
```

## Instructions
1. Score each trade against the goal.
2. Generate 1-3 hypotheses, each changing only ONE variable in strategy.yaml.
3. Pick the highest-confidence hypothesis.
4. Output ONLY valid JSON with this structure:
```json
{{
  "variable": "stop_loss_pct",
  "old_value": 2.0,
  "new_value": 1.8,
  "direction": "decrease",
  "confidence": 0.85,
  "reasoning": "...",
  "expected_score_change": "+0.12"
}}
```
Do NOT include any other text. Only the JSON object.
"""


def hermes_reflect() -> Dict:
    """Run reflection via the hermes CLI binary."""
    strategy = _load_strategy()
    goal = _load_goal()
    trades = _load_trades(25)

    if not trades:
        print("[reflect:hermes] No trades to reflect on.")
        return strategy

    prompt = _format_hermes_prompt(trades, strategy, goal)

    try:
        result = subprocess.run(
            ["hermes", "--mode", "json", prompt],
            capture_output=True,
            text=True,
            timeout=120,
        )
        raw = result.stdout.strip()
        # Try to parse JSON from stdout
        proposal = json.loads(raw)
    except (subprocess.TimeoutExpired, json.JSONDecodeError,
            FileNotFoundError) as e:
        print(f"[reflect:hermes] Hermes call failed: {e}. Falling back to "
              f"deterministic rules.")
        return fallback_reflect()

    # Apply the proposed change
    variable_path = proposal.get("variable", "")
    new_value = proposal.get("new_value")
    old_value = proposal.get("old_value")

    old_strategy = dict(strategy)

    # Navigate dotted path
    parts = variable_path.split(".")
    target = strategy
    for part in parts[:-1]:
        target = target.setdefault(part, {})
    target[parts[-1]] = new_value

    # Archive
    _archive_old(old_strategy, old_strategy.get("version", "01"))
    strategy = _bump_version(strategy)
    _save_strategy(strategy)

    hypothesis_entry = {
        "hypothesis_id": f"hermes-{strategy['version']}",
        "mode": "hermes",
        "variable_changed": variable_path,
        "old_value": old_value,
        "new_value": new_value,
        "confidence": proposal.get("confidence"),
        "expected_score_change": proposal.get("expected_score_change"),
        "reason": proposal.get("reasoning", ""),
        "old_version": old_strategy.get("version", "01"),
        "new_version": strategy["version"],
    }
    _append_hypothesis(hypothesis_entry)

    print(f"[reflect:hermes] Strategy {old_strategy.get('version', '01')} "
          f"→ {strategy['version']} | {variable_path}: "
          f"{old_value} → {new_value}")
    return strategy


# ── CLI ──────────────────────────────────────────────────────────────────


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Reflection loop for Hermes Trading"
    )
    parser.add_argument(
        "--fallback", action="store_true",
        help="Use deterministic fallback rules"
    )
    parser.add_argument(
        "--hermes", action="store_true",
        help="Use Hermes CLI for reflection"
    )
    args = parser.parse_args()

    os.chdir(ROOT)

    if args.hermes:
        hermes_reflect()
    else:
        fallback_reflect()


if __name__ == "__main__":
    main()
