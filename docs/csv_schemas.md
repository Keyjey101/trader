# CSV Report Schemas

## trades.csv — Every Executed Order

| Column | Type | Description | Example |
|--------|------|-------------|---------|
| date | date | Trade date | 2024-01-15 |
| time | time | Execution time UTC | 14:35:22 |
| ticker | string | Stock symbol | AAPL |
| side | enum | buy \| sell | buy |
| qty | integer | Shares traded | 50 |
| fill_price | decimal | Actual fill price | 185.50 |
| commission | decimal | Commission paid | 0.00 |
| trade_value | decimal | qty × fill_price | 9275.00 |
| stop_price | decimal | Companion stop level | 170.00 |
| reason | string | Thesis / exit reason | Strong FCF + iOS 18 catalyst |
| session | enum | premarket\|market_open\|midday\|market_close | market_open |
| order_id | string | Alpaca order ID | abc123-... |
| realized_pnl | decimal | P&L if closing trade | 450.00 |
| realized_pnl_pct | decimal | P&L as % of entry | 4.85 |
| portfolio_equity_after | decimal | Portfolio equity post-trade | 102500.00 |

---

## pnl.csv — Daily Equity Snapshots

| Column | Type | Description | Example |
|--------|------|-------------|---------|
| date | date | Snapshot date | 2024-01-15 |
| session | string | Time of snapshot | 16:05 |
| portfolio_equity | decimal | Total account value | 102500.00 |
| cash | decimal | Uninvested cash | 45000.00 |
| invested | decimal | In open positions | 57500.00 |
| day_pnl | decimal | Day P&L in $ | 1250.00 |
| day_pnl_pct | decimal | Day P&L % | 1.23 |
| total_pnl | decimal | Total P&L from inception $ | 2500.00 |
| total_pnl_pct | decimal | Total P&L % | 2.50 |
| spy_day_return | decimal | SPY return this day % | 0.85 |
| alpha_day | decimal | Agent − SPY this day % | 0.38 |
| open_positions_count | integer | Number of open positions | 5 |
| peak_equity | decimal | All-time equity high | 103200.00 |
| drawdown_pct | decimal | Current drawdown from peak % | 0.68 |

---

## signals.csv — Fundamental / News Signals Considered

| Column | Type | Description | Example |
|--------|------|-------------|---------|
| date | date | Signal date | 2024-01-15 |
| time | time | Signal time UTC | 07:15:00 |
| ticker | string | Related ticker (blank if macro) | AAPL |
| signal_type | enum | fundamental\|news\|earnings\|macro | news |
| direction | enum | bullish\|bearish\|neutral | bullish |
| quality_score | decimal | Fundamental quality 0–10 | 7.5 |
| catalyst | string | Specific catalyst description | Q1 earnings beat + guidance raise |
| source | string | Data source | newsapi / reuters_rss / yfinance |
| relevance_score | decimal | Decay-weighted relevance 0–1 | 0.86 |
| action_taken | enum | watchlist\|buy_planned\|buy_executed\|ignored | buy_planned |
| entry_price | decimal | Planned or actual entry price | 185.50 |
| target_price | decimal | Price target | 210.00 |
| stop_price | decimal | Stop-loss level | 170.00 |
| notes | string | Additional agent notes | Strong insider buying |

---

## Relationships Between CSVs

```
signals.csv          trades.csv           pnl.csv
    │                    │                   │
    │  signal leads to   │  trade captured   │  daily snapshot
    └──────────────────► └──────────────────►└─────────────────
    ticker + date        ticker + date        date
    (1 signal can        (1 trade per         (4 snapshots/day
     spawn 0-1 trades)    fill)                ideally just EOD)
```

**Frontend queries**:
- Portfolio performance → `pnl.csv` (time series)
- Trade history → `trades.csv` (filtered, sorted by date)
- Signal hit rate → JOIN `signals.csv.ticker` + `trades.csv.ticker` on date
- Alpha → `pnl.csv.alpha_day` cumulative sum
