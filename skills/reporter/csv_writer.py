"""
Reporter Skill
Input:  event dict (trade_executed | pnl_snapshot | signal_recorded)
Output: appends row to appropriate CSV in reports/

CSV schemas:
  trades.csv  — every executed order
  pnl.csv     — daily equity snapshots
  signals.csv — fundamental/news signals considered by agent
"""
import csv
import json
import os
import sys
from datetime import datetime, timezone


REPORTS_DIR = os.path.join(os.path.dirname(__file__), "../../reports")

TRADES_SCHEMA = [
    "date", "time", "ticker", "side", "qty", "fill_price", "commission",
    "trade_value", "stop_price", "reason", "session", "order_id",
    "realized_pnl", "realized_pnl_pct", "portfolio_equity_after",
]

PNL_SCHEMA = [
    "date", "session", "portfolio_equity", "cash", "invested",
    "day_pnl", "day_pnl_pct", "total_pnl", "total_pnl_pct",
    "spy_day_return", "alpha_day", "open_positions_count",
    "peak_equity", "drawdown_pct",
]

SIGNALS_SCHEMA = [
    "date", "time", "ticker", "signal_type", "direction",
    "quality_score", "catalyst", "source", "relevance_score",
    "action_taken", "entry_price", "target_price", "stop_price", "notes",
]


def ensure_csv(path: str, fieldnames: list[str]) -> None:
    if not os.path.exists(path):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=fieldnames)
            writer.writeheader()


def append_row(path: str, fieldnames: list[str], row: dict) -> None:
    ensure_csv(path, fieldnames)
    filled_row = {k: row.get(k, "") for k in fieldnames}
    with open(path, "a", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writerow(filled_row)


def record_trade(trade: dict) -> dict:
    """Record an executed trade to trades.csv."""
    path = os.path.join(REPORTS_DIR, "trades.csv")
    now = datetime.now(timezone.utc)
    row = {
        "date": now.strftime("%Y-%m-%d"),
        "time": now.strftime("%H:%M:%S"),
        **trade,
    }
    append_row(path, TRADES_SCHEMA, row)
    return {"recorded": "trade", "path": path}


def record_pnl_snapshot(snapshot: dict) -> dict:
    """Record daily P&L snapshot to pnl.csv."""
    path = os.path.join(REPORTS_DIR, "pnl.csv")
    now = datetime.now(timezone.utc)
    row = {
        "date": now.strftime("%Y-%m-%d"),
        "session": now.strftime("%H:%M"),
        **snapshot,
    }
    append_row(path, PNL_SCHEMA, row)
    return {"recorded": "pnl_snapshot", "path": path}


def record_signal(signal: dict) -> dict:
    """Record a signal (fundamental / news) to signals.csv."""
    path = os.path.join(REPORTS_DIR, "signals.csv")
    now = datetime.now(timezone.utc)
    row = {
        "date": now.strftime("%Y-%m-%d"),
        "time": now.strftime("%H:%M:%S"),
        **signal,
    }
    append_row(path, SIGNALS_SCHEMA, row)
    return {"recorded": "signal", "path": path}


if __name__ == "__main__":
    # Usage: echo '{"type": "trade", "data": {...}}' | python csv_writer.py
    data = json.load(sys.stdin)
    event_type = data.get("type")
    payload = data.get("data", {})

    if event_type == "trade":
        result = record_trade(payload)
    elif event_type == "pnl":
        result = record_pnl_snapshot(payload)
    elif event_type == "signal":
        result = record_signal(payload)
    else:
        result = {"error": f"Unknown event type: {event_type}"}

    print(json.dumps(result))
