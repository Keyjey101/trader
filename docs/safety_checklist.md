# Safety Checklist — Don't Blow Up in Week 1

## Pre-Launch (MUST complete before first live trade)

### Config Verification
- [ ] `config.yaml broker.mode = paper` confirmed before ANY live testing
- [ ] `max_position_pct` set to ≤ 5%
- [ ] `max_daily_loss_pct` set to ≤ 2%
- [ ] `min_cash_reserve_pct` set to ≥ 10%
- [ ] Blacklist populated with obviously bad tickers
- [ ] `use_margin: false` — double-check this

### Environment
- [ ] API keys in `.env`, never in code or `config.yaml`
- [ ] `.env` added to `.gitignore` — NEVER commit API keys
- [ ] Paper API keys used (prefix `PK` for Alpaca paper, `AK` for live)
- [ ] Test `get_account` call returns paper account balance

### Risk System Test
Run each check manually before trusting it:
```bash
# Test: should ALLOW this trade
echo '{"trade":{"ticker":"AAPL","side":"buy","quantity":10,"limit_price":180,"order_type":"limit","stop_price":165},"portfolio_md":""}' \
  | python3 skills/risk_manager/checker.py

# Test: should BLOCK — exceeds position size
echo '{"trade":{"ticker":"AAPL","side":"buy","quantity":1000,"limit_price":180,"order_type":"limit"},"portfolio_md":""}' \
  | python3 skills/risk_manager/checker.py

# Test: should BLOCK — ticker on blacklist
echo '{"trade":{"ticker":"TSLA","side":"buy","quantity":10,"limit_price":200,"order_type":"limit"},"portfolio_md":""}' \
  | python3 skills/risk_manager/checker.py
```
- [ ] All three tests return expected results

### Dry Run (paper mode, no real orders)
- [ ] Run `./cron_runner.sh premarket` manually, check log output
- [ ] Verify Claude CLI is invoked and returns valid JSON
- [ ] Verify signals.csv gets written
- [ ] Run `./cron_runner.sh market_open` — verify orders show in Alpaca paper portal
- [ ] Run `./cron_runner.sh market_close` — verify pnl.csv written + trading_log updated
- [ ] Frontend shows data at `http://localhost:8080/frontend/`

---

## Week 1 Operating Rules

### Hard Rules (NO exceptions)
1. **Paper only** — `mode: paper` for all of week 1, no exceptions
2. **Never override risk checks** — if risk says no, it means no
3. **One position at a time** initially — set `max_portfolio_positions: 3`
4. **Small sizes** — use `max_position_pct: 2.0` until system is proven
5. **Check logs every day** — look for crashes, unexpected behavior, API errors
6. **No weekend positions** — close everything Friday (add a rule in strategy.md)
7. **Stop-loss required** — every buy order MUST have a companion stop order

### Monitoring Checklist (daily, first 2 weeks)
- [ ] Check log files: `ls logs/ | tail -5`, look for ERRORs
- [ ] Verify Alpaca portal matches `portfolio_state.md`
- [ ] Verify today's orders in `reports/trades.csv`
- [ ] Check stop orders are in place in Alpaca portal
- [ ] Verify daily loss hasn't exceeded limit

### Emergency Procedures

**If agent places unexpected order:**
1. Immediately cancel: log into Alpaca portal → Orders → Cancel All
2. `echo '{"action":"cancel_all"}' | python3 skills/broker_api/alpaca_client.py`
3. Review the log to understand why
4. Fix the issue before the next cron run

**If daily loss limit hit but agent keeps trading:**
1. Check that `trading_halted: true` is in `portfolio_state.md`
2. If not: manually add it and kill all open orders
3. Do NOT restart agent until next market session

**If Claude CLI fails or returns bad JSON:**
- The agent logs the error and exits — no trades placed
- Check `logs/DATE_PHASE.log` for details
- Retry manually once issue is understood

**Nuclear option — disable all cron jobs:**
```bash
crontab -l | grep -v cron_runner > /tmp/no_trader_cron.txt
crontab /tmp/no_trader_cron.txt
```

---

## Deposit Protection Rules

### Position Risk
```
Max loss per trade = max_position_pct × max_per_trade_loss_pct
                   = 5% × 30% stop = 1.5% of portfolio
```
Example: $100k portfolio → max $1,500 loss per trade if stop at -30% of position value.

### Portfolio Risk
- Max simultaneous positions: 15 × 1.5% max loss = 22.5% theoretical max loss
- But daily loss limit (2%) stops trading long before that
- Cash reserve (10%) means never fully invested

### Catastrophic Scenario Protection
Worst case: 10 positions each hit stop simultaneously = 15% portfolio loss.
This is prevented by:
1. Position correlation limits (don't be 50% in one sector)
2. Daily loss limit halts new trades at -2%
3. Positions in different sectors as per strategy.md

### "Set and forget" dangers to avoid
- Don't assume stop orders are working — check in portal weekly
- GTC stops can be cancelled by broker on ex-dividend dates
- Alpaca can reject stop orders if market is closed when placed
- Always verify fill status in trading_close phase reconciliation

---

## Go-Live Criteria (paper → live transition)

Don't go live until ALL are true:
- [ ] 8+ weeks of paper trading without logic errors
- [ ] Positive alpha vs SPY (not just positive returns)
- [ ] Zero instances of agent bypassing risk checks
- [ ] Stop-losses executing correctly in paper (check portfolio_state.md drawdowns)
- [ ] CSV data accurate (verified against Alpaca portal)
- [ ] You understand every line of `cron_runner.sh`
- [ ] You can manually execute the "nuclear option" in < 60 seconds
- [ ] You have a separate emergency fund — never trade money you can't afford to lose
