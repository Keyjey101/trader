"""
Backtest / Performance Analytics Skill
Ideas borrowed from mcpt (Monte Carlo Permutation Testing framework).

Reads reports/trades.csv + reports/pnl.csv and computes:
  - Profit Factor  (mcpt primary metric)
  - Sharpe Ratio   (mcpt secondary metric)
  - Win Rate, Avg Win/Loss
  - Max Drawdown   (from equity curve)
  - Walk-forward signal accuracy (predicted direction vs actual outcome)
  - Per-ticker attribution
  - Rolling monthly performance

Input:  no args — reads CSV paths from config
Output: JSON to stdout
"""
from __future__ import annotations

import csv
import json
import math
import os
import sys
from collections import defaultdict
from datetime import datetime, date
from typing import Any

try:
    import yaml
except ImportError:
    sys.exit("pip install pyyaml")


def load_config() -> dict:
    cfg = os.path.join(os.path.dirname(__file__), "../../config.yaml")
    with open(cfg) as f:
        return yaml.safe_load(f)


# ─── CSV helpers ──────────────────────────────────────────────────────────────

def read_csv(path: str) -> list[dict]:
    if not os.path.exists(path):
        return []
    with open(path, newline="") as f:
        return list(csv.DictReader(f))


def _f(val: Any, default: float | None = None) -> float | None:
    """Safe float parse."""
    try:
        v = float(val)
        return None if math.isnan(v) or math.isinf(v) else v
    except (TypeError, ValueError):
        return default


# ─── Core metrics (ported from mcpt pattern) ─────────────────────────────────

def profit_factor(returns: list[float]) -> float | None:
    """
    Profit Factor = sum(wins) / abs(sum(losses))
    mcpt uses this as the primary strategy quality metric.
    PF > 1.5 = good, PF > 2.0 = excellent, PF < 1.0 = losing
    """
    wins   = sum(r for r in returns if r > 0)
    losses = sum(r for r in returns if r < 0)
    if losses == 0:
        return None if wins == 0 else float("inf")
    return round(wins / abs(losses), 3)


def sharpe_ratio(returns: list[float], periods_per_year: int = 252) -> float | None:
    """
    Annualised Sharpe = (mean / std) * sqrt(periods_per_year)
    mcpt uses daily returns; we use per-trade returns.
    """
    if len(returns) < 3:
        return None
    n = len(returns)
    mean = sum(returns) / n
    variance = sum((r - mean) ** 2 for r in returns) / (n - 1)
    std = math.sqrt(variance)
    if std == 0:
        return None
    return round((mean / std) * math.sqrt(min(periods_per_year, n)), 3)


def max_drawdown(equity_curve: list[float]) -> float:
    """Max peak-to-trough drawdown as a positive percentage."""
    if not equity_curve:
        return 0.0
    peak = equity_curve[0]
    max_dd = 0.0
    for v in equity_curve:
        if v > peak:
            peak = v
        dd = (peak - v) / peak if peak > 0 else 0
        if dd > max_dd:
            max_dd = dd
    return round(max_dd * 100, 2)


def cagr(start_equity: float, end_equity: float, days: int) -> float | None:
    """Compound Annual Growth Rate."""
    if start_equity <= 0 or end_equity <= 0 or days <= 0:
        return None
    years = days / 365.25
    return round((end_equity / start_equity) ** (1 / years) - 1, 4)


# ─── Trade analytics ─────────────────────────────────────────────────────────

def analyse_trades(trades: list[dict]) -> dict:
    """Per-trade stats from trades.csv."""
    closed = [t for t in trades if t.get("side", "").lower() in ("sell", "stop_loss") and t.get("realized_pnl")]
    if not closed:
        return {"trade_count": 0, "note": "no closed trades yet"}

    pnl_pcts = [_f(t.get("realized_pnl_pct")) for t in closed]
    pnl_pcts = [p for p in pnl_pcts if p is not None]

    pnl_abs = [_f(t.get("realized_pnl")) for t in closed]
    pnl_abs = [p for p in pnl_abs if p is not None]

    if not pnl_pcts:
        return {"trade_count": len(closed), "note": "no realized_pnl_pct data"}

    wins   = [p for p in pnl_pcts if p > 0]
    losses = [p for p in pnl_pcts if p < 0]

    win_rate = len(wins) / len(pnl_pcts) if pnl_pcts else 0

    # Profit Factor (mcpt primary metric)
    pf = profit_factor(pnl_pcts)

    # Sharpe on per-trade returns
    sr = sharpe_ratio(pnl_pcts)

    # Per-ticker attribution
    ticker_pnl: dict[str, list[float]] = defaultdict(list)
    for t in closed:
        tk = t.get("ticker", "?")
        v = _f(t.get("realized_pnl"))
        if v is not None:
            ticker_pnl[tk].append(v)

    ticker_summary = {
        tk: {
            "trades": len(vals),
            "total_pnl": round(sum(vals), 2),
            "avg_pnl": round(sum(vals) / len(vals), 2),
        }
        for tk, vals in sorted(ticker_pnl.items(), key=lambda x: -sum(x[1]))
    }

    # Best / worst
    best = max(closed, key=lambda t: _f(t.get("realized_pnl_pct")) or -999)
    worst = min(closed, key=lambda t: _f(t.get("realized_pnl_pct")) or 999)

    # Hold time (if entry date available)
    hold_days_list = []
    buy_date: dict[str, str] = {}
    for t in trades:
        tk = t.get("ticker", "")
        if t.get("side", "").lower() == "buy":
            buy_date[tk] = t.get("date", "")
        elif t.get("side", "").lower() in ("sell", "stop_loss") and tk in buy_date:
            try:
                entry = date.fromisoformat(buy_date[tk])
                exit_ = date.fromisoformat(t.get("date", ""))
                hold_days_list.append((exit_ - entry).days)
            except ValueError:
                pass

    avg_hold = round(sum(hold_days_list) / len(hold_days_list)) if hold_days_list else None

    return {
        "trade_count": len(closed),
        "win_count": len(wins),
        "loss_count": len(losses),
        "win_rate": round(win_rate, 3),
        "profit_factor": pf,
        "sharpe_ratio": sr,
        "avg_win_pct": round(sum(wins) / len(wins), 2) if wins else None,
        "avg_loss_pct": round(sum(losses) / len(losses), 2) if losses else None,
        "total_pnl": round(sum(pnl_abs), 2),
        "best_trade": {
            "ticker": best.get("ticker"),
            "pnl_pct": _f(best.get("realized_pnl_pct")),
            "date": best.get("date"),
            "reason": best.get("reason", "")[:60],
        },
        "worst_trade": {
            "ticker": worst.get("ticker"),
            "pnl_pct": _f(worst.get("realized_pnl_pct")),
            "date": worst.get("date"),
            "reason": worst.get("reason", "")[:60],
        },
        "avg_hold_days": avg_hold,
        "ticker_attribution": ticker_summary,
    }


# ─── Equity curve analytics ───────────────────────────────────────────────────

def analyse_equity(pnl_rows: list[dict]) -> dict:
    """Portfolio-level stats from pnl.csv."""
    if not pnl_rows:
        return {"note": "no pnl data yet"}

    equity_curve = [_f(r.get("portfolio_equity")) for r in pnl_rows]
    equity_curve = [v for v in equity_curve if v is not None]

    day_returns = [_f(r.get("day_pnl_pct")) for r in pnl_rows]
    day_returns = [v for v in day_returns if v is not None]

    spy_returns = [_f(r.get("spy_day_return")) for r in pnl_rows]
    spy_returns = [v for v in spy_returns if v is not None]

    alpha_days = [_f(r.get("alpha_day")) for r in pnl_rows]
    alpha_days = [v for v in alpha_days if v is not None]

    max_dd = max_drawdown(equity_curve) if equity_curve else None

    # Overall CAGR
    start_eq = equity_curve[0] if equity_curve else None
    end_eq   = equity_curve[-1] if equity_curve else None
    try:
        start_date = date.fromisoformat(pnl_rows[0]["date"])
        end_date   = date.fromisoformat(pnl_rows[-1]["date"])
        days_total = (end_date - start_date).days
    except (ValueError, KeyError):
        days_total = 0

    cagr_val = cagr(start_eq, end_eq, days_total) if (start_eq and end_eq and days_total > 30) else None

    # Daily Sharpe (annualised) — mcpt pattern
    daily_sharpe = sharpe_ratio(day_returns, periods_per_year=252)

    # Cumulative alpha
    cum_alpha = round(sum(alpha_days), 2) if alpha_days else None

    # Positive days ratio
    pos_days = sum(1 for r in day_returns if r > 0)
    pos_ratio = round(pos_days / len(day_returns), 3) if day_returns else None

    # Monthly P&L buckets
    monthly: dict[str, list[float]] = defaultdict(list)
    for row in pnl_rows:
        try:
            month = row["date"][:7]  # YYYY-MM
            v = _f(row.get("day_pnl_pct"))
            if v is not None:
                monthly[month].append(v)
        except (KeyError, IndexError):
            pass
    monthly_summary = {
        m: {
            "total_pct": round(sum(vs), 2),
            "trading_days": len(vs),
        }
        for m, vs in sorted(monthly.items())
    }

    return {
        "start_equity": start_eq,
        "end_equity": end_eq,
        "total_return_pct": round((end_eq / start_eq - 1) * 100, 2) if (start_eq and end_eq) else None,
        "cagr": cagr_val,
        "max_drawdown_pct": max_dd,
        "daily_sharpe": daily_sharpe,
        "positive_days_ratio": pos_ratio,
        "cumulative_alpha_pct": cum_alpha,
        "trading_days": len(day_returns),
        "monthly": monthly_summary,
    }


# ─── Walk-forward signal accuracy (mcpt insight) ─────────────────────────────

def analyse_signal_accuracy(signals: list[dict], trades: list[dict]) -> dict:
    """
    Walk-forward out-of-sample check:
    For each signal with action_taken='buy_planned' or 'buy_executed',
    check if a trade was actually placed and if it was profitable.

    This validates whether the agent's fundamental signals have predictive power
    — the key insight from mcpt walk-forward testing.
    """
    signal_tickers = {
        s["ticker"]: s
        for s in signals
        if s.get("action_taken") in ("buy_planned", "buy_executed") and s.get("ticker")
    }
    if not signal_tickers:
        return {"note": "no actionable signals to validate"}

    trade_outcomes: dict[str, float] = {}
    for t in trades:
        tk = t.get("ticker")
        pnl = _f(t.get("realized_pnl_pct"))
        if tk and pnl is not None:
            trade_outcomes[tk] = pnl

    validated = 0; correct = 0; total_pnl = 0.0
    details = []
    for ticker, sig in signal_tickers.items():
        pnl = trade_outcomes.get(ticker)
        if pnl is None:
            continue
        validated += 1
        correct += 1 if (sig.get("direction") == "bullish" and pnl > 0) or \
                        (sig.get("direction") == "bearish" and pnl < 0) else 0
        total_pnl += pnl
        details.append({
            "ticker": ticker,
            "signal_direction": sig.get("direction"),
            "signal_catalyst": (sig.get("catalyst") or "")[:50],
            "trade_pnl_pct": pnl,
            "correct": pnl > 0 if sig.get("direction") == "bullish" else pnl < 0,
        })

    accuracy = round(correct / validated, 3) if validated else None

    return {
        "signals_generated": len(signal_tickers),
        "signals_validated": validated,
        "signal_accuracy": accuracy,
        "avg_pnl_when_signalled": round(total_pnl / validated, 2) if validated else None,
        "details": details[:10],
    }


# ─── Entry point ──────────────────────────────────────────────────────────────

def run(since_date: str | None = None) -> dict:
    cfg = load_config()
    reports_dir = os.path.join(os.path.dirname(__file__), "../../reports")

    trades  = read_csv(os.path.join(reports_dir, "trades.csv"))
    pnl     = read_csv(os.path.join(reports_dir, "pnl.csv"))
    signals = read_csv(os.path.join(reports_dir, "signals.csv"))

    # Optional date filter (e.g. since_date="2024-01-08" for weekly review)
    if since_date:
        trades  = [r for r in trades  if r.get("date", "") >= since_date]
        pnl     = [r for r in pnl     if r.get("date", "") >= since_date]
        signals = [r for r in signals if r.get("date", "") >= since_date]

    trade_stats  = analyse_trades(trades)
    equity_stats = analyse_equity(pnl)
    signal_stats = analyse_signal_accuracy(signals, trades)

    # Composite strategy rating (mcpt-inspired)
    pf  = trade_stats.get("profit_factor")
    sr  = equity_stats.get("daily_sharpe")
    acc = signal_stats.get("signal_accuracy")

    if pf and pf > 1.5 and (sr is None or sr > 0.5):
        rating = "STRONG"
    elif pf and pf > 1.0:
        rating = "ACCEPTABLE"
    elif pf and pf < 1.0:
        rating = "LOSING"
    else:
        rating = "INSUFFICIENT_DATA"

    return {
        "generated_at": datetime.utcnow().isoformat() + "Z",
        "period_since": since_date,
        "strategy_rating": rating,
        "trades": trade_stats,
        "equity": equity_stats,
        "signal_validation": signal_stats,
    }


if __name__ == "__main__":
    since = sys.argv[1] if len(sys.argv) > 1 else None
    result = run(since_date=since)
    print(json.dumps(result, indent=2, default=str))
