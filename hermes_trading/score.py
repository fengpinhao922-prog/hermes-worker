"""Score trades against the goal defined in state/goal.yaml.

Returns a float in [-1, +1] combining:
  - realised return vs target return
  - max drawdown vs max drawdown limit
  - Sharpe ratio vs minimum Sharpe ratio
"""

import numpy as np
import yaml
from pathlib import Path
from typing import List, Dict, Optional


def _sharpe(returns: List[float]) -> float:
    """Annualised Sharpe from a list of trade-level returns (fractional)."""
    if len(returns) < 2:
        return 0.0
    arr = np.array(returns, dtype=np.float64)
    mean = float(np.mean(arr))
    std = float(np.std(arr, ddof=1))
    if std == 0:
        return 0.0
    # Assume trades represent ~2 weeks each → ~26 periods / year
    return float((mean / std) * np.sqrt(26))


def _score_component(value: float, target: float, worst: float,
                     weight: float) -> float:
    """Map a metric onto [-1, +1] linearly between target (+1) and worst (-1).

    value >= target       →  +1
    value <= worst        →  -1
    otherwise             →  linear interpolation
    """
    if target == worst:
        return 0.0
    raw = (value - worst) / (target - worst) * 2 - 1
    return float(max(-1.0, min(1.0, raw)))


def score(trades: List[Dict], goal: Dict) -> Dict:
    """Compute composite score and per-component breakdown.

    Parameters
    ----------
    trades : list of dict
        Each trade must have at least ``pnl_pct`` (float).
        Optional ``timestamp`` is ignored by the scorer.
    goal : dict
        Keys: ``target_return_30d``, ``max_drawdown``, ``min_sharpe``,
        ``failure_below``.

    Returns
    -------
    dict with keys ``composite``, ``return_score``, ``drawdown_score``,
    ``sharpe_score``, ``num_trades``.
    """
    if not trades:
        return {
            "composite": 0.0,
            "return_score": 0.0,
            "drawdown_score": 0.0,
            "sharpe_score": 0.0,
            "num_trades": 0,
        }

    pnl_series = [float(t["pnl_pct"]) for t in trades]
    cumulative = 0.0
    peak = 0.0

    # Helper: compute rolling return and drawdown
    realised_return = sum(pnl_series)

    cumulative_pnl = []
    for p in pnl_series:
        cumulative += p
        cumulative_pnl.append(cumulative)

    peak = float(np.maximum.accumulate(np.array(cumulative_pnl)))
    drawdowns = (peak - np.array(cumulative_pnl)) / np.maximum(peak, 1e-12)
    max_drawdown = float(np.max(drawdowns)) if len(drawdowns) else 0.0

    shp = _sharpe(pnl_series)

    target_return = float(goal["target_return_30d"])
    max_dd_limit = float(goal["max_drawdown"])
    min_sharpe = float(goal["min_sharpe"])
    failure_below = float(goal.get("failure_below", -0.04))

    return_score = _score_component(realised_return, target_return,
                                    failure_below, 0.40)
    # For drawdown: target = 0%, worst = max_dd_limit → lower is better
    # Flipsign: drawdown_score is high when drawdown is low
    drawdown_value = -max_drawdown  # negative drawdown is better
    drawdown_score = _score_component(drawdown_value, 0.0, -max_dd_limit, 0.35)
    sharpe_score = _score_component(shp, min_sharpe, 0.0, 0.25)

    composite = (0.40 * return_score + 0.35 * drawdown_score +
                 0.25 * sharpe_score)

    return {
        "composite": round(float(composite), 4),
        "return_score": round(float(return_score), 4),
        "drawdown_score": round(float(drawdown_score), 4),
        "sharpe_score": round(float(sharpe_score), 4),
        "num_trades": len(trades),
        "realised_return": round(float(realised_return), 4),
        "max_drawdown": round(float(max_drawdown), 4),
        "sharpe": round(float(shp), 4),
    }
