# Alpaca Integration Plan

## Paper → Live Migration Path

### Stage 1: Paper Trading (weeks 1–8)
**Goal**: Validate strategy logic, not make money.

Setup:
```bash
# .env
ALPACA_API_KEY=PK...       # Paper key from alpaca.markets
ALPACA_API_SECRET=...
```

```yaml
# config.yaml
broker:
  mode: paper
```

Paper trading endpoints:
- Base URL: `https://paper-api.alpaca.markets`
- Same API as live, just fake money
- Supports all order types including stops

Paper checklist:
- [ ] Agent runs on schedule without crashing for 2 full weeks
- [ ] All risk checks fire correctly (test by intentionally violating limits)
- [ ] Stop-losses execute automatically when triggered
- [ ] EOD state in portfolio_state.md matches Alpaca portal
- [ ] CSV reports populate correctly
- [ ] Frontend shows accurate data

### Stage 2: Live Trading — Small Size (weeks 9–16)
**Only after**: 2+ months paper, positive alpha, zero logic errors.

```yaml
broker:
  mode: live    # single line change
```

```bash
ALPACA_API_KEY=AK...       # Live key (different from paper!)
ALPACA_API_SECRET=...
```

Live URL: `https://api.alpaca.markets`

**Risk reduction for live Stage 2**:
- `max_position_pct: 2.0` (half of normal)
- `max_portfolio_positions: 5`
- `min_cash_reserve_pct: 50.0`

### Stage 3: Full Live
Only after Stage 2 shows consistent positive alpha for 2+ months.
Gradually increase position sizes.

---

## API Reference

### Authentication
All requests use headers:
```
APCA-API-KEY-ID: <your-key>
APCA-API-SECRET-KEY: <your-secret>
```

### Key Endpoints Used

| Endpoint | Method | Purpose |
|----------|--------|---------|
| `/v2/account` | GET | Equity, cash, buying power |
| `/v2/positions` | GET | All open positions |
| `/v2/orders` | GET | List orders by status |
| `/v2/orders` | POST | Place new order |
| `/v2/orders/{id}` | DELETE | Cancel order |
| `/v2/orders` | DELETE | Cancel all open orders |
| `/v2/stocks/{sym}/quotes/latest` | GET | Real-time quote |

### Order Types Supported

```python
# Limit order (preferred for entries — price control)
{
  "symbol": "AAPL",
  "qty": "50",
  "side": "buy",
  "type": "limit",
  "limit_price": "185.50",
  "time_in_force": "day"
}

# Stop market (for stop-losses — GTC so it persists)
{
  "symbol": "AAPL",
  "qty": "50",
  "side": "sell",
  "type": "stop",
  "stop_price": "170.00",
  "time_in_force": "gtc"
}

# Market order (for urgent closes at midday)
{
  "symbol": "AAPL",
  "qty": "50",
  "side": "sell",
  "type": "market",
  "time_in_force": "day"
}
```

### Error Handling

| HTTP Code | Meaning | Agent Action |
|-----------|---------|--------------|
| 200 / 201 | Success | Record and continue |
| 400 | Bad request (bad params) | Log error, skip this order |
| 403 | Insufficient buying power | Risk check should have caught this |
| 422 | Unprocessable (market closed, etc.) | Log, mark for next session |
| 429 | Rate limited | Exponential backoff: 2s, 4s, 8s |
| 5xx | Server error | Retry 3x then log and skip |

### Alpaca-Specific Gotchas

1. **Pattern Day Trader (PDT) rule**: If equity < $25,000 in a margin account, limited to 3 day-trades per 5 days. The agent uses `time_in_force: "day"` for entries and `"gtc"` for stops — the GTC stops don't count as day trades.

2. **Market hours**: Orders placed outside 09:30–16:00 ET queue for next session. Paper trading allows extended hours if needed.

3. **Fractional shares**: Alpaca supports fractional shares — useful for sizing by dollar amount. Use `notional` instead of `qty`:
   ```json
   {"notional": "5000", "side": "buy", "type": "market"}
   ```

4. **Order fill latency**: Limit orders may not fill immediately. Agent checks `filled_qty` at market close to reconcile.

5. **Account protection**: Alpaca has built-in PDT protection and buying power checks — the agent's risk checks are a first line, Alpaca's are the final backstop.

### Useful Alpaca Paper Accounts
- Create multiple paper accounts for strategy variants
- Reset paper account via portal (doesn't affect live keys)
- Paper account equity starts at $100,000 by default
