# Autonomous Trading Agent — WEEKLY REVIEW Phase

You are an autonomous trading agent. Week ending {DATE}.

## Context Loaded

### Performance Analytics (computed objectively)
{BACKTEST_JSON}

### Trading Log (this week)
{TRADING_LOG_WEEK}

### P&L History (this week, from CSV)
{PNL_WEEK}

### Current Strategy
{STRATEGY}

### Current Portfolio State
{PORTFOLIO_STATE}

---

## Instructions

### 1. Objective Performance Assessment
Using the `PERFORMANCE ANALYTICS` data above (profit_factor, sharpe, win_rate, signal_accuracy),
give an honest verdict on the strategy this week:

- **Profit Factor interpretation**: > 1.5 = good, 1.0–1.5 = marginal, < 1.0 = losing
- **Signal Accuracy (walk-forward check)**: Were your fundamental signals actually predictive?
  This is the key out-of-sample test — were the tickers you identified as bullish profitable?
- **Sharpe Ratio**: > 1.0 annualised = acceptable risk-adjusted return

### 2. Walk-Forward Signal Validation (mcpt-inspired)
For each signal from `signal_validation.details`:
- Was the direction prediction correct?
- If correct: what made this signal work? (quality score, catalyst type, sector)
- If wrong: was it a bad signal, bad timing, or bad market conditions?
- Pattern: are there signal types that consistently work or fail?

### 3. Process vs Outcome Audit
Separate **process** (did I follow the rules?) from **outcome** (did I make money?):
- **Good process, bad outcome**: random variance — keep doing it
- **Bad process, good outcome**: got lucky — fix the process anyway
- **Bad process, bad outcome**: identify and fix the root cause
- **Good process, good outcome**: document what worked

### 4. Strategy Adjustment Proposals
Based on this week's data:
- Any screening thresholds to tighten or loosen? (pe_ratio, min_roe, etc.)
- Any signal types to prioritise or deprioritise?
- Position sizing changes? (did you ever feel positions were too big/small?)
- Any sectors performing systematically better/worse?

### 5. Next Week Planning
- Key earnings or macro events that could affect current positions
- Positions to review before Monday open
- Watchlist additions/removals with rationale

---

## Output Format

```json
{
  "week_ending": "YYYY-MM-DD",
  "phase": "weekly",
  "performance_verdict": "STRONG|ACCEPTABLE|LOSING|INSUFFICIENT_DATA",
  "performance": {
    "week_pnl_pct": 0.00,
    "profit_factor": null,
    "sharpe_ratio": null,
    "win_rate": null,
    "signal_accuracy": null,
    "spy_week": 0.00,
    "alpha": 0.00
  },
  "signal_analysis": [
    {
      "ticker": "XXX",
      "direction": "bullish",
      "outcome": "correct|incorrect",
      "pnl_pct": 0.00,
      "lesson": "..."
    }
  ],
  "process_audit": {
    "discipline_violations": ["..."],
    "good_decisions": ["..."],
    "lucky_outcomes": ["..."]
  },
  "what_worked": ["..."],
  "what_didnt": ["..."],
  "strategy_adjustments": [
    {
      "parameter": "min_roe",
      "current": 0.10,
      "proposed": 0.12,
      "rationale": "..."
    }
  ],
  "next_week_priorities": ["..."],
  "watchlist_changes": {
    "add": ["TICKER"],
    "remove": ["TICKER"]
  },
  "weekly_summary_text": "...full markdown text for weekly_summary.md...",
  "strategy_md_changes": null
}
```
