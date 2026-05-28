# Architecture Documentation

## Overview

Autonomous trading agent that runs via Claude CLI + cron. No persistent server —
agent activates on schedule, reads state from Markdown files, makes decisions via LLM,
executes via Alpaca API, writes state back to files.

```
cron job
   │
   ▼
cron_runner.sh <phase>
   │
   ├── Python skills (data collection, risk checks, broker API)
   │     ├── fundamental_analysis/analyzer.py  → JSON metrics
   │     ├── news_reader/reader.py             → JSON news articles
   │     ├── risk_manager/checker.py           → JSON risk verdict
   │     ├── broker_api/alpaca_client.py       → JSON order results
   │     └── reporter/csv_writer.py            → writes reports/
   │
   ├── Markdown memory (state that persists between runs)
   │     ├── portfolio_state.md   ← read/write every phase
   │     ├── watchlist.md         ← read/write premarket
   │     ├── trading_log.md       ← append market_close
   │     ├── weekly_summary.md    ← append weekly
   │     └── strategy.md          ← read every phase, write weekly
   │
   ├── Claude CLI (brain — reads context, returns JSON decision)
   │     └── prompt = template + memory files + skill outputs
   │
   └── reports/ (CSV for frontend)
         ├── trades.csv
         ├── pnl.csv
         └── signals.csv
```

## Skill Interfaces

### fundamental_analysis/analyzer.py

**Trigger**: Premarket phase
**Input**: `python analyzer.py TICKER [TICKER2 ...]` via command line
**Output**: JSON array to stdout

Full pipeline ported from stock-llm `equity/data_agent + financial_agent + scanner`:

```json
[{
  "ticker": "AAPL", "company": "Apple Inc.", "sector": "Technology",
  "price": 185.50, "market_cap_bn": 2800.5, "beta": 1.2,
  "pe_trailing": 29.5, "pe_forward": 26.1, "ev_ebitda": 22.1, "fcf_yield": 0.038,
  "revenue_cagr_3y": 0.065, "revenue_cagr_5y": 0.055,
  "eps_cagr_3y": 0.08,  "eps_cagr_5y": 0.07,
  "revenue_trend": "stable", "margin_trend": "improving",
  "avg_operating_margin": 0.285, "avg_roic": 0.145, "avg_roe": 0.16,
  "avg_debt_ebitda": 0.8, "avg_interest_coverage": 28.5,
  "piotroski_f": 7,
  "altman_z": 4.21, "altman_zone": "Safe",
  "cyclicality_tag": null,
  "growth_score": 7.0, "profitability_score": 9.5, "efficiency_score": 8.0,
  "cashflow_score": 9.0, "financial_strength_score": 8.5,
  "wacc": 0.089,
  "roic_wacc_spread": 0.056,
  "epv_per_share": 192.0, "analyst_target": 210.0,
  "analyst_mos_pct": 13.2, "epv_mos_pct": 3.5, "combined_mos_pct": 8.4,
  "valuation_score": 5,
  "red_flags_critical": 0, "red_flags_warnings": 1,
  "red_flags_items": ["Modest interest coverage: 28.5x"],
  "verdict": "HOLD"
}]
```

**Metrics explained**:
| Field | Source |
|-------|--------|
| `revenue_cagr_3y/5y`, `eps_cagr_3y/5y` | `_cagr()` on 10-yr annual series |
| `piotroski_f` | 9-point score: ROA, OCF, leverage, margins, turnover |
| `altman_z` / `altman_zone` | Z = 1.2·X1 + 1.4·X2 + 3.3·X3 + 0.6·X4 + X5; Safe/Grey/Distress |
| `avg_roic` | NI / (Debt + Equity − Cash) |
| `wacc` | Ke=Rf+β·ERP, Kd=IE/TD, weighted by cap structure |
| `roic_wacc_spread` | avg_roic − wacc (positive = value creation) |
| `epv_per_share` | Normalised FCF / WACC / shares |
| `combined_mos_pct` | avg(analyst MoS, EPV MoS) |
| `financial_strength_score` | growth×0.25 + profit×0.30 + efficiency×0.25 + cashflow×0.20 |
| `red_flags_*` | 13 rule-based checks: FCF, debt, coverage, Piotroski, Altman, cyclicality |
| `verdict` | BUY / HOLD / WATCH / AVOID — based on valuation_score × financial_strength |

**Data source**: Yahoo Finance (yfinance), 10 years annual financials
**Rate limiting**: 0.5s delay between tickers; 3-attempt backoff on 429

---

### news_reader/reader.py

**Trigger**: Premarket + Midday phases
**Input**: `python reader.py TICKER [TICKER2 ...]`
**Output**: JSON to stdout with `formatted_for_claude` field ready for prompt injection

```json
{
  "timestamp": "...",
  "article_count": 12,
  "articles": [{
    "id": "abc123",
    "source": "reuters_markets",
    "title": "Apple reports record services revenue",
    "summary": "...",
    "age_hours": 3.5,
    "relevance_score": 0.86,
    "matched_tickers": ["AAPL"],
    "is_market_news": false
  }],
  "formatted_for_claude": "## Recent Market News\n..."
}
```

**Decay formula**: `relevance = 2^(-(age_hours / half_life_hours))`
— borrowed from stock-llm signal engine. Half-life = 48h by default.

**Sources**: Reuters RSS, Seeking Alpha RSS, MarketWatch RSS, Yahoo Finance RSS, NewsAPI

---

### risk_manager/checker.py

**Trigger**: Before every BUY order (market_open + midday phases)
**Input**: stdin JSON `{ "trade": {...}, "portfolio_md": "..." }`
**Output**: JSON verdict to stdout

```json
{
  "allowed": true,
  "adjusted_size": 45,
  "violations": [],
  "warnings": ["STOP_WIDE: stop 12% below entry"],
  "checks_passed": ["CASH_SUFFICIENT", "POSITION_SIZE_OK: 4.2% <= 5.0%", ...]
}
```

**Checks performed** (in order):
1. `TRADING_HALTED` — daily loss limit already breached
2. `SELL_ALWAYS_ALLOWED` — sells skip remaining checks
3. `BLACKLIST` — ticker in blacklist
4. `MARGIN_PROHIBITED` — trade value > cash balance
5. `POSITION_SIZE` — new + existing position > max_position_pct; auto-reduces size
6. `MAX_POSITIONS` — already at max open positions count
7. `CASH_RESERVE` — post-trade cash < min_cash_reserve_pct
8. `DAILY_LOSS` — today's P&L already at daily loss limit
9. `STOP_LOSS` — warns if stop not provided or too wide

---

### broker_api/alpaca_client.py

**Trigger**: market_open (place orders) + midday (closes) + market_close (state sync)
**Input**: stdin JSON `{ "action": "...", ...params }`
**Output**: JSON result to stdout

| Action | Required params | Returns |
|--------|-----------------|---------|
| `get_account` | — | equity, cash, buying_power, mode |
| `get_positions` | — | list of position objects |
| `get_orders` | `status` (open/filled) | list of order objects |
| `place_order` | ticker, qty, side, order_type, limit_price | order_id, status |
| `place_stop` | ticker, qty, stop_price | order_id |
| `cancel_order` | order_id | cancelled: true |
| `cancel_all` | — | cancelled_all: true |

**Paper vs Live**: controlled by `config.yaml broker.mode`. NEVER changes mid-session.
**Retry**: exponential backoff (1s, 2s, 4s) on 429 and 5xx errors.

---

### reporter/csv_writer.py

**Trigger**: After each trade + EOD snapshot + signal recording
**Input**: stdin JSON `{ "type": "trade|pnl|signal", "data": {...} }`
**Output**: appends row to reports/ CSV; returns JSON confirmation

---

### reporter/backtest.py

**Trigger**: Weekly phase (before Claude call)
**Input**: `python backtest.py [since_date]`  e.g. `backtest.py 2024-01-08`
**Output**: JSON performance report to stdout

Ideas ported from **mcpt** (Monte Carlo Permutation Testing framework):

| Metric | mcpt origin | Interpretation |
|--------|-------------|----------------|
| `profit_factor` | primary metric in all mcpt strategies | > 1.5 good, < 1.0 losing |
| `sharpe_ratio` | secondary metric | > 1.0 annualised = acceptable |
| `signal_accuracy` | walk-forward out-of-sample test | were bullish signals profitable? |
| `strategy_rating` | composite verdict | STRONG / ACCEPTABLE / LOSING |

```json
{
  "strategy_rating": "ACCEPTABLE",
  "trades": {
    "trade_count": 12,
    "win_rate": 0.583,
    "profit_factor": 1.42,
    "sharpe_ratio": 0.87,
    "avg_win_pct": 6.2,
    "avg_loss_pct": -3.8,
    "avg_hold_days": 14,
    "best_trade":  {"ticker": "MSFT", "pnl_pct": 18.5},
    "worst_trade": {"ticker": "NFLX", "pnl_pct": -7.2},
    "ticker_attribution": {"MSFT": {"trades": 2, "total_pnl": 850}}
  },
  "equity": {
    "total_return_pct": 4.2,
    "cagr": 0.18,
    "max_drawdown_pct": 6.8,
    "daily_sharpe": 0.87,
    "cumulative_alpha_pct": 1.9,
    "monthly": {"2024-01": {"total_pct": 2.1, "trading_days": 15}}
  },
  "signal_validation": {
    "signals_generated": 8,
    "signals_validated": 6,
    "signal_accuracy": 0.667,
    "details": [{"ticker": "AAPL", "direction": "bullish", "trade_pnl_pct": 8.2, "correct": true}]
  }
}
```

## Data Flow by Phase

### Premarket (07:00 ET)
```
1. read watchlist.md → get tickers
2. analyzer.py → fundamental metrics JSON
3. reader.py   → news JSON
4. alpaca_client.py get_account → current cash
5. Build prompt from template + all context
6. Claude CLI → trading plan JSON
7. reporter.py → record signals to signals.csv
8. Update portfolio_state.md session notes
```

### Market Open (09:30 ET)
```
1. Load premarket plan from logs/
2. alpaca_client.py get_positions → live state
3. risk_manager/checker.py → risk verdict per planned trade
4. Build prompt with live quotes + risk results
5. Claude CLI → execution decisions JSON
6. alpaca_client.py place_order → buy limit + companion stop
7. reporter.py → record trades to trades.csv
```

### Midday (12:00 ET)
```
1. alpaca_client.py get_positions → current P&L
2. reader.py → fresh news
3. Claude CLI → hold/trim/exit decisions
4. Execute any closes via alpaca_client.py
```

### Market Close (16:00 ET)
```
1. alpaca_client.py get_account → EOD equity
2. yfinance SPY → benchmark return
3. Claude CLI → EOD summary + log entries
4. reporter.py → record pnl snapshot to pnl.csv
5. Write trading_log.md entries
6. Update portfolio_state.md
```

### Weekly (Friday 16:30 ET)
```
1. Read week's CSV data
2. Claude CLI → weekly review + lessons
3. Append weekly_summary.md
4. Suggest strategy adjustments (manual review required)
```
