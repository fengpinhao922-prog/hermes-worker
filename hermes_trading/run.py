"""Entry-point for the Hermes Trading worker.

Usage:
    uv run python -m hermes_trading.run              # uses goal.yaml asset
    uv run python -m hermes_trading.run --asset ETH/USDT
"""

import argparse
import asyncio
import os
import time
import yaml
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
STATE_DIR = ROOT / "state"
DEFAULT_GOAL = {
    "asset": "BTC/USDT,ETH/USDT",
    "target_return_30d": 0.05,
    "max_drawdown": 0.08,
    "min_sharpe": 1.2,
    "failure_below": -0.04,
    "reflection_every": 5,
    "one_variable_only": True,
}
DEFAULT_STRATEGY = {
    "version": "01",
    "entry": {"indicator": "rsi", "threshold": 30, "direction": "long"},
    "stop_loss_pct": 2.0,
    "position_size_r": 0.5,
}


def _wait_for_volume(max_wait: int = 45) -> bool:
    """Detect Railway volume mount by watching for the image marker to
    disappear.

    The Dockerfile bakes ``/app/state/.image_marker`` into the image layer.
    When Railway bind-mounts the volume over /app/state, this file vanishes
    — confirming the overlay is active.  We poll until it disappears or we
    time out.
    """
    marker = STATE_DIR / ".image_marker"
    deadline = time.monotonic() + max_wait

    if not marker.exists():
        # Marker already gone — volume was mounted before we even started
        print("[init] Volume mount confirmed (marker absent at start)")
        return True

    print("[init] Image marker present — waiting for volume overlay...")
    while time.monotonic() < deadline:
        time.sleep(3)
        if not marker.exists():
            print(f"[init] Volume mount confirmed "
                  f"(marker disappeared after "
                  f"{max_wait - (deadline - time.monotonic()):.0f}s)")
            return True

    # Marker still present after timeout — volume never mounted
    print("[init] WARNING: Volume did NOT mount — "
          f"image marker still present after {max_wait}s")
    # Remove the marker so we don't confuse ourselves later
    try:
        marker.unlink()
    except Exception:
        pass
    return False


def _seed_state() -> None:
    """Create default state files on a fresh volume mount."""
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    goal_file = STATE_DIR / "goal.yaml"
    strategy_file = STATE_DIR / "strategy.yaml"
    if not goal_file.exists():
        with open(goal_file, "w") as f:
            yaml.dump(DEFAULT_GOAL, f, default_flow_style=False, sort_keys=False)
        print("[init] Seeded goal.yaml on volume")
    if not strategy_file.exists():
        with open(strategy_file, "w") as f:
            yaml.dump(DEFAULT_STRATEGY, f, default_flow_style=False, sort_keys=False)
        print("[init] Seeded strategy.yaml on volume")


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Hermes Trading — self-improving paper-trading worker"
    )
    parser.add_argument(
        "--asset",
        help="Trading pair, e.g. BTC/USDT (overrides goal.yaml)",
    )
    args = parser.parse_args()

    os.chdir(ROOT)

    # Wait for Railway volume to mount before touching state files.
    # If the volume overlay hid our probe, re-seed onto the volume.
    volume_ready = _wait_for_volume()
    _seed_state()
    if volume_ready:
        # Double-check: re-seed in case the volume overlay hid earlier writes
        _seed_state()

    # Diagnostic: show what the container actually sees
    print("[init] Container view of /app/state/:")
    for p in sorted(STATE_DIR.iterdir()):
        print(f"  {p.name}  ({p.stat().st_size} bytes)")

    mode = os.getenv("HERMES_TRADING_MODE", "paper")
    print("=" * 50)
    print(f"  Hermes Trading Worker")
    print(f"  Mode:   {mode}")
    print(f"  Root:   {ROOT}")
    print("=" * 50)

    if mode == "live":
        accepted = os.getenv("HERMES_TRADING_I_ACCEPT_RISK", "false")
        if accepted.lower() != "true":
            print(
                "\n⚠️  LIVE TRADING MODE requires "
                "HERMES_TRADING_I_ACCEPT_RISK=true in .env\n"
                "   Exiting for safety.\n"
            )
            return
        print("⚠️  LIVE MODE ACTIVE — real orders will be placed.\n")

    from hermes_trading.loop import run_loop

    try:
        asyncio.run(run_loop(asset=args.asset))
    except KeyboardInterrupt:
        print("\n[run] Worker stopped by user.")
    except Exception as exc:
        print(f"\n[run] Fatal error: {exc}")
        raise


if __name__ == "__main__":
    main()
