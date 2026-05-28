"""
Fundamental Analysis Skill — rich edition
Ported from stock-llm equity pipeline (data_agent + financial_agent + scanner).

Input:  ticker symbols via CLI  (python analyzer.py AAPL MSFT ...)
Output: JSON array to stdout — one object per ticker

Metrics produced (пример из stock-llm):
  - Revenue / EPS / FCF CAGR (3yr, 5yr)
  - ROIC series + avg, WACC (from first principles), ROIC-WACC spread
  - Piotroski F-Score (9-point)
  - Altman Z-Score (3-zone bankruptcy risk)
  - Composite quality score: growth / profitability / efficiency / cashflow (0-10 each)
  - Red flags: critical / warnings / items
  - Margin of safety vs analyst mean target
  - Earnings Power Value (EPV) as rough fair value
  - Verdict: BUY / HOLD / SELL / AVOID
"""

from __future__ import annotations

import json
import sys
import time
from datetime import datetime, timezone
from typing import Any

try:
    import yfinance as yf
    import pandas as pd
    import numpy as np
except ImportError:
    sys.exit("pip install yfinance pandas numpy")


# ─── Helpers (ported from data_agent.py) ─────────────────────────────────────

def _safe(val: Any, default: float | None = None) -> float | None:
    if val is None:
        return default
    try:
        f = float(val)
        return None if (np.isnan(f) or np.isinf(f)) else f
    except (TypeError, ValueError):
        return default


def _series(df: pd.DataFrame, *keys: str, n: int = 10) -> list[float | None]:
    """Extract a row from a DataFrame by any of the given key names (case-insensitive)."""
    if df is None or df.empty:
        return [None] * n
    for key in keys:
        for idx in df.index:
            if str(idx).lower().replace(" ", "").replace("_", "") == key.lower().replace(" ", "").replace("_", ""):
                vals = df.loc[idx].iloc[:n].tolist()
                result: list[float | None] = [_safe(v) for v in vals]
                while len(result) < n:
                    result.append(None)
                return result
    return [None] * n


def _margins(num: list, den: list) -> list[float | None]:
    return [
        num[i] / den[i] if (num[i] is not None and den[i] and den[i] != 0) else None
        for i in range(min(len(num), len(den)))
    ]


def _cagr(values: list[float | None], years: int) -> float | None:
    """CAGR over `years`. values[0]=most recent."""
    clean = [v for v in values[:years + 1] if v is not None and v != 0]
    if len(clean) < 2:
        return None
    start, end = clean[-1], clean[0]
    if start <= 0 or end <= 0:
        return None
    try:
        return (end / start) ** (1 / (len(clean) - 1)) - 1
    except (ZeroDivisionError, ValueError):
        return None


def _avg(values: list[float | None]) -> float | None:
    clean = [v for v in values if v is not None]
    return sum(clean) / len(clean) if clean else None


def _trend(values: list[float | None]) -> str:
    """Linear regression slope → 'improving' / 'stable' / 'declining'."""
    clean = [v for v in values if v is not None]
    if len(clean) < 3:
        return "unknown"
    x = list(range(len(clean)))
    xm, ym = sum(x) / len(x), sum(clean) / len(clean)
    num = sum((xi - xm) * (yi - ym) for xi, yi in zip(x, clean))
    den = sum((xi - xm) ** 2 for xi in x)
    slope = num / den if den else 0
    rel = slope / abs(ym) if ym != 0 else 0
    if rel > 0.03:
        return "improving"
    if rel < -0.03:
        return "declining"
    return "stable"


def _count_positive(values: list[float | None]) -> int:
    return sum(1 for v in values if v is not None and v > 0)


# ─── Cyclicality (ported from financial_agent.py) ────────────────────────────

CYCLICAL_SECTORS = {"Energy", "Materials", "Industrials", "Consumer Discretionary", "Real Estate", "Financials"}
HIGHLY_CYCLICAL_SECTORS = {"Energy", "Materials"}
SHIPPING_KW = {"shipping", "maritime", "tanker", "container", "drybulk"}


# ─── Fetch raw data (ported from data_agent.py) ───────────────────────────────

def fetch(ticker: str) -> dict | None:
    """Fetch and normalise 10 years of yfinance data for a single ticker."""
    T = ticker.upper()
    stock = yf.Ticker(T)

    info: dict = {}
    for attempt in range(3):
        try:
            info = stock.info or {}
            if info:
                break
        except Exception as e:
            if "429" in str(e) or "Too Many" in str(e):
                time.sleep(60)
            elif attempt < 2:
                time.sleep(2 ** attempt)
            else:
                return None

    if not info.get("shortName") and not info.get("longName"):
        return None

    try:
        inc = stock.financials         # annual income stmt, newest col first
        bal = stock.balance_sheet
        cf  = stock.cashflow
    except Exception:
        inc = bal = cf = pd.DataFrame()

    # Annual series helpers
    revenue          = _series(inc, "TotalRevenue", "Total Revenue", "Revenue")
    gross_profit     = _series(inc, "GrossProfit", "Gross Profit")
    operating_income = _series(inc, "OperatingIncome", "Operating Income", "EBIT")
    net_income       = _series(inc, "NetIncome", "Net Income")
    ebitda           = _series(inc, "EBITDA")
    interest_exp     = _series(inc, "InterestExpense", "Interest Expense")

    total_assets     = _series(bal, "TotalAssets", "Total Assets")
    total_equity     = _series(bal, "StockholdersEquity", "Total Stockholder Equity", "TotalEquity")
    total_debt       = _series(bal, "TotalDebt", "Long Term Debt And Capital Lease Obligation", "LongTermDebt")
    current_debt     = _series(bal, "CurrentDebt", "Short Term Debt", "ShortTermDebt")
    cash_eq          = _series(bal, "CashAndCashEquivalents", "Cash", "CashCashEquivalentsAndShortTermInvestments")
    retained_earn    = _series(bal, "RetainedEarnings", "Retained Earnings")

    op_cf   = _series(cf, "OperatingCashFlow", "Total Cash From Operating Activities")
    capex   = _series(cf, "CapitalExpenditure", "Capital Expenditures", "CapitalExpenditures")

    fcf = [
        op_cf[i] + (capex[i] or 0) if op_cf[i] is not None else None
        for i in range(10)
    ]

    gross_margin    = _margins(gross_profit, revenue)
    operating_margin = _margins(operating_income, revenue)
    net_margin      = _margins(net_income, revenue)

    # ROIC ≈ NI / (Debt + Equity − Cash)
    roic = []
    for ni, d, e, c in zip(net_income, total_debt, total_equity, cash_eq):
        ic = (d or 0) + (e or 0) - (c or 0)
        roic.append(ni / ic if ni is not None and ic > 0 else None)

    roe = _margins(net_income, total_equity)

    net_debt = [
        ((total_debt[i] or 0) - (cash_eq[i] or 0)) if (total_debt[i] is not None or cash_eq[i] is not None) else None
        for i in range(10)
    ]

    debt_ebitda = [
        net_debt[i] / ebitda[i] if (net_debt[i] is not None and ebitda[i] and ebitda[i] != 0) else None
        for i in range(10)
    ]

    interest_coverage = [
        operating_income[i] / abs(interest_exp[i])
        if (operating_income[i] is not None and interest_exp[i] and interest_exp[i] != 0) else None
        for i in range(10)
    ]

    fcf_conversion = [
        fcf[i] / net_income[i]
        if (fcf[i] is not None and net_income[i] and net_income[i] != 0) else None
        for i in range(10)
    ]

    price = _safe(info.get("currentPrice") or info.get("regularMarketPrice") or info.get("previousClose"))
    mkt_cap = _safe(info.get("marketCap"))
    ev = _safe(info.get("enterpriseValue"))

    return {
        "ticker": T,
        "meta": {
            "name": info.get("longName") or info.get("shortName") or T,
            "sector": info.get("sector", ""),
            "industry": (info.get("industry") or "").lower(),
            "country": info.get("country", ""),
            "price": price,
            "market_cap": mkt_cap,
            "enterprise_value": ev,
            "shares": _safe(info.get("sharesOutstanding")),
            "beta": _safe(info.get("beta"), 1.0),
            "52w_high": _safe(info.get("fiftyTwoWeekHigh")),
            "52w_low":  _safe(info.get("fiftyTwoWeekLow")),
        },
        "multiples": {
            "pe_trailing":  _safe(info.get("trailingPE")),
            "pe_forward":   _safe(info.get("forwardPE")),
            "pb":           _safe(info.get("priceToBook")),
            "ps":           _safe(info.get("priceToSalesTrailing12Months")),
            "peg":          _safe(info.get("pegRatio")),
            "ev_ebitda":    _safe(info.get("enterpriseToEbitda")),
            "ev_revenue":   _safe(info.get("enterpriseToRevenue")),
            "fcf_yield":    fcf[0] / mkt_cap if (fcf[0] and mkt_cap and mkt_cap > 0) else None,
        },
        "series": {
            "revenue": revenue, "gross_profit": gross_profit,
            "operating_income": operating_income, "net_income": net_income,
            "ebitda": ebitda, "interest_exp": interest_exp,
            "total_assets": total_assets, "total_equity": total_equity,
            "total_debt": total_debt, "current_debt": current_debt,
            "cash_eq": cash_eq, "retained_earn": retained_earn,
            "op_cf": op_cf, "capex": capex, "fcf": fcf,
            "gross_margin": gross_margin, "operating_margin": operating_margin,
            "net_margin": net_margin, "roic": roic, "roe": roe,
            "net_debt": net_debt, "debt_ebitda": debt_ebitda,
            "interest_coverage": interest_coverage, "fcf_conversion": fcf_conversion,
        },
        "analyst": {
            "target_mean":  _safe(info.get("targetMeanPrice")),
            "target_high":  _safe(info.get("targetHighPrice")),
            "target_low":   _safe(info.get("targetLowPrice")),
            "recommendation": info.get("recommendationKey"),
            "n_analysts":   info.get("numberOfAnalystOpinions"),
        },
        "eps": {
            "trailing": _safe(info.get("trailingEps")),
            "forward":  _safe(info.get("forwardEps")),
        },
        "dividend": {
            "yield":        _safe(info.get("dividendYield")),
            "payout_ratio": _safe(info.get("payoutRatio")),
            "annual_dps":   _safe(info.get("dividendRate")),
        },
    }


# ─── Financial metrics (ported from financial_agent.py) ──────────────────────

def compute_financial_metrics(d: dict) -> dict:
    s = d["series"]
    meta = d["meta"]

    revenue = s["revenue"]; net_income = s["net_income"]
    gross_margin = s["gross_margin"]; operating_margin = s["operating_margin"]
    fcf = s["fcf"]; roic = s["roic"]; roe = s["roe"]
    fcf_conversion = s["fcf_conversion"]; debt_ebitda = s["debt_ebitda"]
    interest_coverage = s["interest_coverage"]
    total_assets = s["total_assets"]; total_debt = s["total_debt"]

    rev_cagr_3y = _cagr(revenue, 3)
    rev_cagr_5y = _cagr(revenue, 5)
    eps_cagr_3y = _cagr(net_income, 3)
    eps_cagr_5y = _cagr(net_income, 5)
    fcf_cagr_5y = _cagr(fcf, 5)
    rev_trend    = _trend(revenue[:7])
    margin_trend = _trend(operating_margin[:7])

    avg_gross_margin  = _avg(gross_margin[:5])
    avg_op_margin     = _avg(operating_margin[:5])
    avg_net_margin    = _avg(s["net_margin"][:5])
    avg_roic          = _avg(roic[:5])
    avg_roe           = _avg(roe[:5])
    roic_trend        = _trend(roic[:7])
    avg_debt_ebitda   = _avg([v for v in debt_ebitda[:3] if v is not None])
    avg_int_coverage  = _avg([v for v in interest_coverage[:3] if v is not None])
    avg_fcf_conv      = _avg([v for v in fcf_conversion[:5] if v is not None and 0 < v < 3])
    fcf_positive_yrs  = _count_positive(fcf[:10])

    # ── Growth score ─────────────────────────────────────────────────────────
    if rev_cagr_3y is None:  growth_score = 5.0
    elif rev_cagr_3y >= 0.15: growth_score = 9.5
    elif rev_cagr_3y >= 0.10: growth_score = 8.0
    elif rev_cagr_3y >= 0.05: growth_score = 6.5
    elif rev_cagr_3y >= 0.02: growth_score = 5.0
    elif rev_cagr_3y >= 0:   growth_score = 3.5
    else:                     growth_score = 1.5
    if rev_trend == "declining": growth_score = max(1.0, growth_score - 1.5)
    elif rev_trend == "improving": growth_score = min(10.0, growth_score + 0.5)

    # ── Profitability score ───────────────────────────────────────────────────
    if avg_op_margin is None:   profitability_score = 5.0
    elif avg_op_margin >= 0.25: profitability_score = 9.5
    elif avg_op_margin >= 0.15: profitability_score = 8.0
    elif avg_op_margin >= 0.08: profitability_score = 6.5
    elif avg_op_margin >= 0.03: profitability_score = 4.5
    elif avg_op_margin >= 0:    profitability_score = 3.0
    else:                       profitability_score = 1.0
    if margin_trend == "improving": profitability_score = min(10.0, profitability_score + 0.5)
    elif margin_trend == "declining": profitability_score = max(1.0, profitability_score - 1.0)

    # ── Efficiency score ─────────────────────────────────────────────────────
    if avg_roic is None:   efficiency_score = 5.0
    elif avg_roic >= 0.20: efficiency_score = 9.5
    elif avg_roic >= 0.15: efficiency_score = 8.0
    elif avg_roic >= 0.10: efficiency_score = 6.5
    elif avg_roic >= 0.05: efficiency_score = 4.5
    else:                  efficiency_score = 2.5
    if roic_trend == "improving": efficiency_score = min(10.0, efficiency_score + 0.5)
    elif roic_trend == "declining": efficiency_score = max(1.0, efficiency_score - 1.0)

    # ── Cashflow score ───────────────────────────────────────────────────────
    if fcf_positive_yrs >= 8:   cashflow_score = 9.0
    elif fcf_positive_yrs >= 6: cashflow_score = 7.5
    elif fcf_positive_yrs >= 4: cashflow_score = 6.0
    elif fcf_positive_yrs >= 2: cashflow_score = 4.0
    else:                       cashflow_score = 2.0
    if avg_fcf_conv is not None:
        if avg_fcf_conv >= 1.0: cashflow_score = min(10.0, cashflow_score + 1.0)
        elif avg_fcf_conv < 0.5: cashflow_score = max(1.0, cashflow_score - 1.0)
    if avg_debt_ebitda is not None and avg_debt_ebitda > 4.0:
        cashflow_score = max(1.0, cashflow_score - 1.5)

    # ── Piotroski F-Score (9-point, from financial_agent.py) ─────────────────
    piotroski = 0
    roa  = net_income[0] / total_assets[0] if (net_income[0] is not None and total_assets[0]) else None
    roa1 = net_income[1] / total_assets[1] if (len(net_income) > 1 and net_income[1] is not None and total_assets[1]) else None
    if roa is not None and roa > 0: piotroski += 1                             # 1. Positive ROA
    if s["op_cf"][0] is not None and s["op_cf"][0] > 0: piotroski += 1        # 2. Positive OCF
    if roa is not None and roa1 is not None and roa > roa1: piotroski += 1     # 3. Increasing ROA
    if s["op_cf"][0] is not None and net_income[0] is not None and s["op_cf"][0] > net_income[0]:
        piotroski += 1                                                          # 4. OCF > NI (accruals)
    da_c = total_debt[0] / total_assets[0] if (total_debt[0] is not None and total_assets[0]) else None
    da_p = total_debt[1] / total_assets[1] if (len(total_debt) > 1 and total_debt[1] is not None and total_assets[1]) else None
    if da_c is not None and da_p is not None and da_c < da_p: piotroski += 1   # 5. Decreasing leverage
    piotroski += 1                                                              # 6. Current ratio (simplified)
    if len(gross_margin) > 1 and gross_margin[0] is not None and gross_margin[1] is not None:
        if gross_margin[0] > gross_margin[1]: piotroski += 1                   # 8. Improving gross margin
    at_c = revenue[0] / total_assets[0] if (revenue[0] and total_assets[0]) else None
    at_p = revenue[1] / total_assets[1] if (len(revenue) > 1 and revenue[1] and total_assets[1]) else None
    if at_c is not None and at_p is not None and at_c > at_p: piotroski += 1  # 9. Improving asset turnover

    # ── Altman Z-Score (original 1968 formula for public companies) ────────
    # Z = 1.2*X1 + 1.4*X2 + 3.3*X3 + 0.6*X4 + 1.0*X5
    altman_z = None
    altman_zone = "N/A"
    try:
        ta = total_assets[0]
        if ta and ta > 0:
            wc = (s["cash_eq"][0] or 0) - (s.get("current_debt") and s["current_debt"][0] or 0)
            re = s["retained_earn"][0] or 0
            ebit_val = s["operating_income"][0] or 0
            mc = meta.get("market_cap") or 0
            total_liab = ta - (s["total_equity"][0] or 0)
            rev_val = s["revenue"][0] or 0

            x1 = wc / ta
            x2 = re / ta
            x3 = ebit_val / ta
            x4 = mc / total_liab if total_liab > 0 else 0
            x5 = rev_val / ta

            altman_z = round(1.2*x1 + 1.4*x2 + 3.3*x3 + 0.6*x4 + 1.0*x5, 2)
            if altman_z > 2.99:   altman_zone = "Safe"
            elif altman_z > 1.81: altman_zone = "Grey"
            else:                 altman_zone = "Distress"
    except Exception:
        pass

    # ── Cyclicality ──────────────────────────────────────────────────────────
    sector = meta.get("sector") or ""
    industry = meta.get("industry") or ""
    if any(kw in industry for kw in SHIPPING_KW): cyclicality_tag = "Shipping (Highly Cyclical)"
    elif sector in HIGHLY_CYCLICAL_SECTORS:       cyclicality_tag = "Highly Cyclical"
    elif sector in CYCLICAL_SECTORS:              cyclicality_tag = "Cyclical"
    else:                                         cyclicality_tag = None

    # ── Composite score ──────────────────────────────────────────────────────
    financial_strength = (
        growth_score * 0.25
        + profitability_score * 0.30
        + efficiency_score * 0.25
        + cashflow_score * 0.20
    )

    return {
        # CAGRs
        "revenue_cagr_3y": rev_cagr_3y,
        "revenue_cagr_5y": rev_cagr_5y,
        "eps_cagr_3y": eps_cagr_3y,
        "eps_cagr_5y": eps_cagr_5y,
        "fcf_cagr_5y": fcf_cagr_5y,
        "revenue_trend": rev_trend,
        "margin_trend": margin_trend,
        # Averages
        "avg_gross_margin": avg_gross_margin,
        "avg_operating_margin": avg_op_margin,
        "avg_net_margin": avg_net_margin,
        "avg_roic": avg_roic,
        "avg_roe": avg_roe,
        "roic_trend": roic_trend,
        "avg_debt_ebitda": avg_debt_ebitda,
        "avg_interest_coverage": avg_int_coverage,
        "avg_fcf_conversion": avg_fcf_conv,
        "fcf_positive_years": fcf_positive_yrs,
        # Quality signals
        "piotroski_f": piotroski,
        "altman_z": altman_z,
        "altman_zone": altman_zone,
        # Cyclicality
        "cyclicality_tag": cyclicality_tag,
        "is_cyclical": sector in CYCLICAL_SECTORS,
        "is_highly_cyclical": sector in HIGHLY_CYCLICAL_SECTORS,
        # Component scores 0–10
        "growth_score": round(growth_score, 1),
        "profitability_score": round(profitability_score, 1),
        "efficiency_score": round(efficiency_score, 1),
        "cashflow_score": round(cashflow_score, 1),
        "financial_strength_score": round(financial_strength, 1),
    }


# ─── WACC (ported from valuation_agent.py, no DB dependency) ─────────────────

def compute_wacc(d: dict) -> float:
    """WACC = (E/V)×Ke + (D/V)×Kd×(1−T).  Ke = Rf + β×ERP."""
    meta = d["meta"]
    s = d["series"]

    rf  = 0.043          # 10-yr Treasury approx (hardcoded; use FRED API for live)
    erp = 0.055          # equity risk premium
    beta = meta.get("beta") or 1.0
    ke   = rf + beta * erp

    ie = s["interest_exp"][0]; td = s["total_debt"][0]
    kd = abs(ie) / abs(td) if (ie and td and td != 0) else 0.06

    ni = s["net_income"][0]; oi = s["operating_income"][0]; ie_v = s["interest_exp"][0]
    pre_tax = oi - abs(ie_v) if (oi is not None and ie_v is not None) else oi
    tax_rate = 0.21
    if ni is not None and pre_tax is not None and pre_tax > 0 and ni < pre_tax:
        tax_rate = max(0.10, min(0.40, 1 - ni / pre_tax))

    mc = meta.get("market_cap") or 0
    ev = meta.get("enterprise_value") or 0
    dv = ev - mc if (ev and mc) else (s["total_debt"][0] or 0)
    tv = mc + (dv or 0)
    if tv <= 0:
        return round(ke, 4)
    wacc = (mc / tv) * ke + ((dv or 0) / tv) * kd * (1 - tax_rate)
    return round(max(0.03, min(0.20, wacc)), 4)


# ─── Red flags (ported from scanner.py) ─────────────────────────────────────

def compute_red_flags(d: dict, fm: dict) -> dict:
    s = d["series"]
    critical = 0; warnings = 0; items: list[str] = []

    # 1–2. FCF
    fcf_0 = s["fcf"][0]
    if fcf_0 is not None and fcf_0 < 0:
        critical += 1; items.append("Negative FCF (most recent year)")
    fcf_recent = [v for v in s["fcf"][:3] if v is not None]
    if len(fcf_recent) >= 2 and sum(1 for v in fcf_recent if v < 0) >= 2:
        if "Negative FCF" not in " ".join(items):
            critical += 1; items.append("Persistently negative FCF (2 of 3 years)")

    # 3. Revenue trend
    if fm["revenue_trend"] == "declining":
        warnings += 1; items.append("Revenue trend declining")

    # 4. Margin trend
    if fm["margin_trend"] == "declining":
        warnings += 1; items.append("Operating margin trend declining")

    # 5. Debt/EBITDA
    de = fm.get("avg_debt_ebitda")
    if de is not None:
        if de > 4.0:   critical += 1; items.append(f"High Net Debt/EBITDA: {de:.1f}x")
        elif de > 3.0: warnings += 1; items.append(f"Elevated Net Debt/EBITDA: {de:.1f}x")

    # 6. Interest coverage
    ic = fm.get("avg_interest_coverage")
    if ic is not None:
        if ic < 2.0:   critical += 1; items.append(f"Low interest coverage: {ic:.1f}x")
        elif ic < 3.0: warnings += 1; items.append(f"Modest interest coverage: {ic:.1f}x")

    # 7. Piotroski
    pf = fm.get("piotroski_f")
    if pf is not None:
        if pf <= 3:  critical += 1; items.append(f"Weak Piotroski F-Score: {pf}/9")
        elif pf <= 5: warnings += 1; items.append(f"Below-average Piotroski F-Score: {pf}/9")

    # 8. ROE
    ar = fm.get("avg_roe")
    if ar is not None:
        if ar < 0:     critical += 1; items.append("Negative average ROE")
        elif ar < 0.05: warnings += 1; items.append("Low average ROE (<5%)")

    # 9. ROIC
    aroic = fm.get("avg_roic")
    if aroic is not None and aroic < 0:
        warnings += 1; items.append("Negative average ROIC")

    # 10. Payout ratio
    pr = d["dividend"].get("payout_ratio")
    if pr is not None and pr > 0.9:
        warnings += 1; items.append(f"High payout ratio: {pr*100:.0f}%")

    # 11. Low growth
    if fm.get("growth_score", 5) <= 2.0:
        warnings += 1; items.append("Very low growth score")

    # 12. Cyclical value trap
    if fm.get("is_highly_cyclical") and fm["margin_trend"] == "declining":
        warnings += 1; items.append("Highly cyclical + declining margins — value trap risk")

    # 13. Altman distress
    if fm.get("altman_zone") == "Distress":
        critical += 1; items.append(f"Altman Z in Distress zone ({fm.get('altman_z')})")
    elif fm.get("altman_zone") == "Grey":
        warnings += 1; items.append(f"Altman Z in Grey zone ({fm.get('altman_z')})")

    return {"critical": critical, "warnings": warnings, "items": items[:15]}


# ─── Valuation & verdict ─────────────────────────────────────────────────────

def compute_valuation(d: dict, fm: dict, wacc: float) -> dict:
    """
    Earnings Power Value (EPV) as a rough fair-value cross-check.
    EPV = normalized_FCF / WACC
    Margin of Safety = (EPV − price) / price
    Also uses analyst consensus target as secondary measure.
    """
    meta = d["meta"]
    price = meta.get("price")

    # EPV = normalised FCF / WACC
    fcf_series = d["series"]["fcf"]
    clean_fcf = [v for v in fcf_series[:5] if v is not None and v > 0]
    norm_fcf = sum(clean_fcf) / len(clean_fcf) if clean_fcf else None
    shares = meta.get("shares") or 1
    epv_per_share = (norm_fcf / wacc / shares) if (norm_fcf and wacc and shares) else None

    # Analyst target MoS
    target_mean = d["analyst"].get("target_mean")
    analyst_mos = (target_mean / price - 1) if (target_mean and price and price > 0) else None

    # EPV MoS
    epv_mos = (epv_per_share / price - 1) if (epv_per_share and price and price > 0) else None

    # Combined MoS: average of available measures
    mos_values = [v for v in [analyst_mos, epv_mos] if v is not None]
    combined_mos = sum(mos_values) / len(mos_values) * 100 if mos_values else None

    # Valuation score 0–10
    if combined_mos is None:   val_score = 5
    elif combined_mos > 30:    val_score = 9
    elif combined_mos > 15:    val_score = 7
    elif combined_mos > -10:   val_score = 5
    elif combined_mos > -25:   val_score = 3
    else:                      val_score = 1

    # Verdict
    fs = fm["financial_strength_score"]
    red_crit = 0  # computed separately, passed in aggregate
    if val_score >= 7 and fs >= 6.5:   verdict = "BUY"
    elif val_score <= 2 or fs <= 2.5:  verdict = "AVOID"
    elif val_score >= 5 and fs >= 5.0: verdict = "HOLD"
    else:                              verdict = "WATCH"

    return {
        "wacc": wacc,
        "epv_per_share": round(epv_per_share, 2) if epv_per_share else None,
        "analyst_target": target_mean,
        "analyst_mos_pct": round(analyst_mos * 100, 1) if analyst_mos is not None else None,
        "epv_mos_pct": round(epv_mos * 100, 1) if epv_mos is not None else None,
        "combined_mos_pct": round(combined_mos, 1) if combined_mos is not None else None,
        "valuation_score": val_score,
        "verdict": verdict,
    }


# ─── Final scoring & verdict refinement ─────────────────────────────────────

def refine_verdict(verdict: str, red_flags: dict) -> str:
    """Downgrade verdict if critical red flags exist."""
    crit = red_flags["critical"]
    if crit >= 3:   return "AVOID"
    if crit >= 1 and verdict == "BUY": return "HOLD"
    return verdict


# ─── Full analysis pipeline ──────────────────────────────────────────────────

def analyze(ticker: str) -> dict:
    raw = fetch(ticker)
    if raw is None:
        return {"ticker": ticker, "error": "Could not fetch data"}

    fm   = compute_financial_metrics(raw)
    wacc = compute_wacc(raw)
    rf   = compute_red_flags(raw, fm)
    val  = compute_valuation(raw, fm, wacc)

    # Refine verdict with red flags
    val["verdict"] = refine_verdict(val["verdict"], rf)

    return {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "ticker": raw["ticker"],
        "company": raw["meta"]["name"],
        "sector": raw["meta"]["sector"],
        "industry": raw["meta"]["industry"],
        # ── Price & multiples ──────────────────────────────────────────────
        "price": raw["meta"]["price"],
        "market_cap_bn": round(raw["meta"]["market_cap"] / 1e9, 2) if raw["meta"]["market_cap"] else None,
        "beta": raw["meta"]["beta"],
        "52w_high": raw["meta"]["52w_high"],
        "52w_low":  raw["meta"]["52w_low"],
        "pe_trailing":  raw["multiples"]["pe_trailing"],
        "pe_forward":   raw["multiples"]["pe_forward"],
        "pb":           raw["multiples"]["pb"],
        "ev_ebitda":    raw["multiples"]["ev_ebitda"],
        "fcf_yield":    raw["multiples"]["fcf_yield"],
        "peg":          raw["multiples"]["peg"],
        # ── CAGRs ──────────────────────────────────────────────────────────
        "revenue_cagr_3y": fm["revenue_cagr_3y"],
        "revenue_cagr_5y": fm["revenue_cagr_5y"],
        "eps_cagr_3y":     fm["eps_cagr_3y"],
        "eps_cagr_5y":     fm["eps_cagr_5y"],
        "fcf_cagr_5y":     fm["fcf_cagr_5y"],
        "revenue_trend":   fm["revenue_trend"],
        "margin_trend":    fm["margin_trend"],
        # ── Profitability ──────────────────────────────────────────────────
        "avg_gross_margin":     fm["avg_gross_margin"],
        "avg_operating_margin": fm["avg_operating_margin"],
        "avg_net_margin":       fm["avg_net_margin"],
        "avg_roic":             fm["avg_roic"],
        "avg_roe":              fm["avg_roe"],
        # ── Balance sheet / debt ──────────────────────────────────────────
        "avg_debt_ebitda":     fm["avg_debt_ebitda"],
        "avg_interest_coverage": fm["avg_interest_coverage"],
        # ── Quality signals ───────────────────────────────────────────────
        "piotroski_f":          fm["piotroski_f"],
        "altman_z":             fm["altman_z"],
        "altman_zone":          fm["altman_zone"],
        "cyclicality_tag":      fm["cyclicality_tag"],
        # ── Component scores (0–10) ───────────────────────────────────────
        "growth_score":         fm["growth_score"],
        "profitability_score":  fm["profitability_score"],
        "efficiency_score":     fm["efficiency_score"],
        "cashflow_score":       fm["cashflow_score"],
        "financial_strength_score": fm["financial_strength_score"],
        # ── Valuation ─────────────────────────────────────────────────────
        "wacc":              val["wacc"],
        "roic_wacc_spread":  round(fm["avg_roic"] - val["wacc"], 4) if fm["avg_roic"] else None,
        "epv_per_share":     val["epv_per_share"],
        "analyst_target":    val["analyst_target"],
        "analyst_mos_pct":   val["analyst_mos_pct"],
        "epv_mos_pct":       val["epv_mos_pct"],
        "combined_mos_pct":  val["combined_mos_pct"],
        "valuation_score":   val["valuation_score"],
        # ── Red flags ─────────────────────────────────────────────────────
        "red_flags_critical": rf["critical"],
        "red_flags_warnings": rf["warnings"],
        "red_flags_items":    rf["items"],
        # ── Analyst consensus ─────────────────────────────────────────────
        "analyst_recommendation": raw["analyst"]["recommendation"],
        "n_analysts":             raw["analyst"]["n_analysts"],
        # ── Dividend ──────────────────────────────────────────────────────
        "dividend_yield":   raw["dividend"]["yield"],
        "payout_ratio":     raw["dividend"]["payout_ratio"],
        # ── Verdict ───────────────────────────────────────────────────────
        "verdict": val["verdict"],
    }


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print("Usage: python analyzer.py TICKER [TICKER2 ...]")
        sys.exit(1)

    results = []
    for ticker in sys.argv[1:]:
        print(f"Analyzing {ticker}...", file=sys.stderr)
        result = analyze(ticker)
        results.append(result)
        time.sleep(0.5)

    print(json.dumps(results, indent=2, default=str))
