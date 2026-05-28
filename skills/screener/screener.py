"""
Market Screener Skill — Phase 1 fast filter
Borrowed architecture from stock-llm scanner.py (Phase 1 prescreen).

Input:  universe.md (list of tickers to screen)
Output: JSON — top N candidates ranked by composite quick-score

Speed strategy (identical to stock-llm):
  Tier 1: yfinance fast_info  — market_cap, price, volume  (no cookies, fast)
  Tier 2: yfinance .info      — PE, ROE, growth, sector     (slower, only if Tier 1 passes)

This runs every premarket to produce a ranked shortlist for full analysis.
The screener does NOT make buy decisions — it narrows the universe so the
full analyzer + Claude can do proper fundamental work on a tractable set.
"""
from __future__ import annotations

import json
import os
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any

try:
    import yfinance as yf
    import yaml
except ImportError:
    sys.exit("pip install yfinance pyyaml")


# ─── Config ───────────────────────────────────────────────────────────────────

def load_config() -> dict:
    cfg = os.path.join(os.path.dirname(__file__), "../../config.yaml")
    with open(cfg) as f:
        return yaml.safe_load(f)


def load_universe() -> list[str]:
    """Parse tickers from memory/universe.md."""
    path = os.path.join(os.path.dirname(__file__), "../../memory/universe.md")
    if not os.path.exists(path):
        return []
    tickers = []
    with open(path) as f:
        for line in f:
            line = line.strip()
            if line.startswith("#") or line.startswith("<!--") or not line:
                continue
            # Extract all-caps words of 1–5 chars (stock tickers)
            found = re.findall(r'\b([A-Z]{1,5}(?:-[A-Z])?)\b', line)
            tickers.extend(t for t in found if len(t) >= 1)
    # Deduplicate preserving order
    seen: set[str] = set()
    unique = []
    for t in tickers:
        if t not in seen:
            seen.add(t)
            unique.append(t)
    return unique


def load_blacklist(cfg: dict) -> set[str]:
    return {t.upper() for t in (cfg.get("universe", {}).get("blacklist") or [])}


# ─── Safe float ───────────────────────────────────────────────────────────────

def _f(val: Any) -> float | None:
    try:
        import math
        v = float(val)
        return None if (math.isnan(v) or math.isinf(v)) else v
    except (TypeError, ValueError):
        return None


# ─── Phase 1: Quick fetch (ported from data_agent.fetch_quick) ───────────────

def quick_fetch(ticker: str) -> dict | None:
    """
    Two-tier fetch: fast_info first, then .info if passes basic gate.
    Returns None to skip the ticker (rate-limited, delisted, not equity).
    """
    try:
        stock = yf.Ticker(ticker)
        fi = stock.fast_info

        def _fi(attr):
            try:
                return getattr(fi, attr, None)
            except Exception:
                return None

        market_cap = _f(_fi("market_cap"))
        price      = _f(_fi("last_price"))
        volume     = _f(_fi("three_month_average_volume"))
        qt         = (_fi("quote_type") or "").upper()

        if qt and qt not in ("EQUITY", ""):
            return None
        if not market_cap and not price:
            return None

        info: dict = {}
        try:
            raw = stock.info or {}
            if raw.get("shortName") or raw.get("longName"):
                info = raw
        except Exception:
            pass

        return {
            "ticker":         ticker,
            "name":           info.get("longName") or info.get("shortName") or ticker,
            "sector":         info.get("sector"),
            "industry":       info.get("industry", ""),
            "market_cap":     market_cap or _f(info.get("marketCap")),
            "price":          price or _f(info.get("currentPrice") or info.get("regularMarketPrice")),
            "volume":         volume or _f(info.get("averageVolume")),
            "pe_trailing":    _f(info.get("trailingPE")),
            "pe_forward":     _f(info.get("forwardPE")),
            "pb":             _f(info.get("priceToBook")),
            "ev_ebitda":      _f(info.get("enterpriseToEbitda")),
            "roe":            _f(info.get("returnOnEquity")),
            "profit_margin":  _f(info.get("profitMargins")),
            "revenue_growth": _f(info.get("revenueGrowth")),
            "earnings_growth":_f(info.get("earningsGrowth")),
            "beta":           _f(info.get("beta")),
            "dividend_yield": _f(info.get("dividendYield")),
            "short_ratio":    _f(info.get("shortRatio")),
            "recommendation": info.get("recommendationKey", ""),
            "n_analysts":     info.get("numberOfAnalystOpinions"),
            "target_mean":    _f(info.get("targetMeanPrice")),
        }
    except Exception as e:
        if "429" in str(e) or "Too Many" in str(e):
            time.sleep(30)
        return None


# ─── Phase 1 filter: does ticker pass basic thresholds? ──────────────────────

def passes_filter(t: dict, cfg: dict) -> bool:
    screen = cfg.get("screening", {})
    risk   = cfg.get("risk", {})

    min_cap = screen.get("min_market_cap_bn", 2.0) * 1e9
    max_pe  = screen.get("max_pe_ratio", 60)
    min_roe = screen.get("min_roe", 0.10)
    max_d2e = screen.get("max_debt_to_equity", 3.0)
    min_rev_growth = screen.get("min_revenue_growth_yoy", 0.0)

    # Hard gates
    if t["market_cap"] and t["market_cap"] < min_cap:
        return False
    if t["pe_trailing"] and t["pe_trailing"] > max_pe:
        return False
    if t["roe"] is not None and t["roe"] < min_roe * 0.5:  # allow 50% slack at screen stage
        return False
    if t["revenue_growth"] is not None and t["revenue_growth"] < min_rev_growth - 0.05:
        return False
    if t.get("recommendation") in ("strongsell", "sell"):
        return False
    if t["price"] and t["price"] < 5.0:  # avoid micro-cap noise
        return False

    return True


# ─── Composite quick score ────────────────────────────────────────────────────

def quick_score(t: dict) -> float:
    """
    Fast 0–100 score from available .info fields.
    Decides which tickers go to the expensive full analysis phase.
    """
    score = 50.0

    # Growth
    rg = t.get("revenue_growth")
    if rg is not None:
        if rg >= 0.15:   score += 15
        elif rg >= 0.08: score += 8
        elif rg >= 0:    score += 3
        else:            score -= 10

    eg = t.get("earnings_growth")
    if eg is not None:
        if eg >= 0.15:   score += 8
        elif eg >= 0:    score += 3
        else:            score -= 5

    # Profitability
    roe = t.get("roe")
    if roe is not None:
        if roe >= 0.20:  score += 10
        elif roe >= 0.12: score += 5
        elif roe < 0:    score -= 12

    pm = t.get("profit_margin")
    if pm is not None:
        if pm >= 0.15:   score += 8
        elif pm >= 0.05: score += 3
        elif pm < 0:     score -= 8

    # Valuation (upside to analyst target)
    price = t.get("price")
    target = t.get("target_mean")
    if price and target and price > 0:
        upside = (target / price - 1)
        if upside >= 0.20:   score += 12
        elif upside >= 0.10: score += 6
        elif upside < -0.10: score -= 8

    # PE — prefer moderate growth at reasonable price
    pe = t.get("pe_forward") or t.get("pe_trailing")
    if pe is not None and pe > 0:
        if pe <= 20:     score += 5
        elif pe <= 30:   score += 2
        elif pe >= 50:   score -= 5

    # Short interest (high short = risk)
    sr = t.get("short_ratio")
    if sr is not None and sr > 5:
        score -= 5

    # Analyst buy signal
    rec = (t.get("recommendation") or "").lower()
    if rec in ("buy", "strongbuy"):  score += 8
    elif rec == "hold":              score += 0
    elif rec in ("sell",):           score -= 10

    return round(max(0, min(100, score)), 1)


# ─── Main screener ────────────────────────────────────────────────────────────

def screen(top_n: int = 25, workers: int = 8) -> dict:
    """
    Screen the full universe and return top_n candidates for deep analysis.

    Uses thread pool for concurrent yfinance calls (same approach as stock-llm scanner).
    """
    cfg = load_config()
    blacklist = load_blacklist(cfg)
    universe = [t for t in load_universe() if t not in blacklist]

    if not universe:
        return {"error": "universe.md is empty", "candidates": []}

    print(f"[screener] Screening {len(universe)} tickers (top_n={top_n})...", file=sys.stderr)

    results: list[dict] = []
    skipped = 0

    # Concurrent fetch — identical pattern to stock-llm scanner Phase 1
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = {pool.submit(quick_fetch, t): t for t in universe}
        for i, future in enumerate(as_completed(futures)):
            ticker = futures[future]
            try:
                data = future.result(timeout=15)
            except Exception:
                data = None

            if data is None:
                skipped += 1
                continue

            if not passes_filter(data, cfg):
                skipped += 1
                continue

            data["quick_score"] = quick_score(data)
            results.append(data)

            if (i + 1) % 20 == 0:
                print(f"[screener] {i+1}/{len(universe)} done, {len(results)} passed so far...", file=sys.stderr)

    # Sort by quick score, take top N
    results.sort(key=lambda x: x["quick_score"], reverse=True)
    top = results[:top_n]

    # Format for Claude and full analyzer
    top_tickers = [r["ticker"] for r in top]

    return {
        "universe_size": len(universe),
        "passed_filter": len(results),
        "skipped": skipped,
        "top_n": len(top),
        "top_tickers": top_tickers,
        "candidates": [
            {
                "ticker":          r["ticker"],
                "name":            r["name"],
                "sector":          r["sector"],
                "quick_score":     r["quick_score"],
                "market_cap_bn":   round(r["market_cap"] / 1e9, 1) if r["market_cap"] else None,
                "price":           r["price"],
                "pe_forward":      r["pe_forward"],
                "roe":             r["roe"],
                "revenue_growth":  r["revenue_growth"],
                "profit_margin":   r["profit_margin"],
                "upside_to_target": round(r["target_mean"] / r["price"] - 1, 3)
                                    if (r.get("target_mean") and r.get("price") and r["price"] > 0) else None,
                "recommendation":  r["recommendation"],
            }
            for r in top
        ],
    }


if __name__ == "__main__":
    top_n = int(sys.argv[1]) if len(sys.argv) > 1 else 25
    result = screen(top_n=top_n)
    print(json.dumps(result, indent=2, default=str))
