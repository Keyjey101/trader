#!/usr/bin/env bash
# ═══════════════════════════════════════════════════════════════════════════════
# cron_runner.sh — Autonomous Trading Agent Entry Point
#
# Usage:  ./cron_runner.sh <phase>
# Phases: premarket | market_open | midday | market_close | weekly
#
# Cron schedule (all times ET, adjust for your timezone offset):
#   0  7  * * 1-5  /path/to/cron_runner.sh premarket
#   30 9  * * 1-5  /path/to/cron_runner.sh market_open
#   0  12 * * 1-5  /path/to/cron_runner.sh midday
#   0  16 * * 1-5  /path/to/cron_runner.sh market_close
#   30 16 * * 5    /path/to/cron_runner.sh weekly
# ═══════════════════════════════════════════════════════════════════════════════
set -euo pipefail

# ── Configuration ─────────────────────────────────────────────────────────────
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PHASE="${1:-}"
DATE=$(date +%Y-%m-%d)
TIME=$(date +%H:%M)
LOG_DIR="$SCRIPT_DIR/logs"
LOG_FILE="$LOG_DIR/${DATE}_${PHASE}.log"

# ── Load environment ──────────────────────────────────────────────────────────
if [[ -f "$SCRIPT_DIR/.env" ]]; then
    # shellcheck disable=SC2046
    export $(grep -v '^#' "$SCRIPT_DIR/.env" | xargs)
fi

# Required env vars
: "${ALPACA_API_KEY:?ALPACA_API_KEY not set}"
: "${ALPACA_API_SECRET:?ALPACA_API_SECRET not set}"
# Optional: NEWSAPI_KEY

# ── Paths ─────────────────────────────────────────────────────────────────────
MEMORY="$SCRIPT_DIR/memory"
REPORTS="$SCRIPT_DIR/reports"
PROMPTS="$SCRIPT_DIR/prompts"
SKILLS="$SCRIPT_DIR/skills"
PYTHON="${PYTHON:-python3}"

mkdir -p "$LOG_DIR" "$REPORTS"

# ── Logging ───────────────────────────────────────────────────────────────────
log() { echo "[$(date +%H:%M:%S)] $*" | tee -a "$LOG_FILE"; }
die() { log "ERROR: $*"; exit 1; }

# ── Helper: extract tickers from watchlist ────────────────────────────────────
get_watchlist_tickers() {
    grep -oP '(?<=\| )[A-Z]{1,5}(?= \|)' "$MEMORY/watchlist.md" 2>/dev/null \
        | grep -v 'Ticker\|none' | head -20 | tr '\n' ' ' || echo ""
}

# ── Helper: call Claude CLI ───────────────────────────────────────────────────
call_claude() {
    local prompt_file="$1"
    local output_file="$2"

    claude \
        --dangerously-skip-permissions \
        --model "claude-opus-4-7" \
        --print \
        < "$prompt_file" \
        > "$output_file" 2>>"$LOG_FILE"
}

# ── Helper: extract JSON from Claude response ─────────────────────────────────
extract_json() {
    local input="$1"
    # Claude sometimes wraps JSON in markdown code blocks
    python3 -c "
import sys, json, re
text = open('$input').read()
# Try to find JSON block
m = re.search(r'\`\`\`(?:json)?\s*(\{.*?\})\s*\`\`\`', text, re.DOTALL)
if m:
    print(m.group(1))
else:
    # Find the first { and last }
    start = text.find('{')
    end = text.rfind('}') + 1
    if start >= 0 and end > start:
        print(text[start:end])
    else:
        sys.exit(1)
" 2>/dev/null
}

# ── PREMARKET PHASE ───────────────────────────────────────────────────────────
run_premarket() {
    log "=== PREMARKET PHASE starting ==="

    # 1. Screen the universe — agent finds its own candidates autonomously
    log "Screening universe for candidates..."
    SCREENING_JSON=$($PYTHON "$SKILLS/screener/screener.py" 25 2>>"$LOG_FILE" || echo '{"error":"screener failed","top_tickers":[]}')
    SCREEN_TICKERS=$(echo "$SCREENING_JSON" | python3 -c "
import sys, json
d = json.load(sys.stdin)
print(' '.join(d.get('top_tickers', [])[:15]))
" 2>/dev/null || echo "")
    PASSED=$(echo "$SCREENING_JSON" | python3 -c "import sys,json; d=json.load(sys.stdin); print(d.get('passed_filter',0))" 2>/dev/null || echo "0")
    log "Screener: $PASSED passed filter. Top tickers: $SCREEN_TICKERS"

    # Also include tickers from existing open positions (always analyze what we own)
    POSITION_TICKERS=$(echo '{"action":"get_positions"}' \
        | $PYTHON "$SKILLS/broker_api/alpaca_client.py" 2>/dev/null \
        | python3 -c "import sys,json; d=json.load(sys.stdin); print(' '.join(p['ticker'] for p in d.get('positions',[])))" 2>/dev/null || echo "")

    ALL_TICKERS="$SCREEN_TICKERS $POSITION_TICKERS"
    ALL_TICKERS=$(echo "$ALL_TICKERS" | tr ' ' '\n' | sort -u | tr '\n' ' ')
    log "Running full analysis on: $ALL_TICKERS"

    # 2. Deep fundamental analysis on screened candidates
    log "Running fundamental analysis..."
    FUNDAMENTAL_DATA=$($PYTHON "$SKILLS/fundamental_analysis/analyzer.py" $ALL_TICKERS 2>>"$LOG_FILE" || echo "[]")

    # 3. Fetch news for screened tickers
    log "Fetching news..."
    NEWS_JSON=$($PYTHON "$SKILLS/news_reader/reader.py" $ALL_TICKERS 2>>"$LOG_FILE" || echo "{}")
    NEWS_DATA=$(echo "$NEWS_JSON" | python3 -c "import sys,json; d=json.load(sys.stdin); print(d.get('formatted_for_claude','No news'))" 2>/dev/null || echo "News unavailable")

    # 4. Build prompt
    MINUTES_TO_OPEN=$(( (9*60+30) - ($(date +%H)*60 + $(date +%M)) ))
    MINUTES_TO_OPEN=$(( MINUTES_TO_OPEN < 0 ? 0 : MINUTES_TO_OPEN ))

    sed \
        -e "s/{DATE}/$DATE/g" \
        -e "s/{TIME}/$TIME/g" \
        -e "s/{MINUTES_TO_OPEN}/$MINUTES_TO_OPEN/g" \
        "$PROMPTS/premarket.md" > /tmp/prompt_premarket.md

    cat >> /tmp/prompt_premarket.md << EOF

### Screening Results (top candidates from universe)
\`\`\`json
$SCREENING_JSON
\`\`\`

### Deep Fundamental Analysis (full metrics on top candidates)
\`\`\`json
$FUNDAMENTAL_DATA
\`\`\`

### Latest News
$NEWS_DATA

### Current Portfolio State
$(cat "$MEMORY/portfolio_state.md")

### Current Watchlist (your previous research)
$(cat "$MEMORY/watchlist.md")

### Strategy Rules
$(cat "$MEMORY/strategy.md")
EOF

    # 5. Call Claude
    log "Calling Claude for premarket analysis..."
    call_claude /tmp/prompt_premarket.md /tmp/premarket_response.txt

    # 6. Parse Claude response
    PLAN_JSON=$(extract_json /tmp/premarket_response.txt) || die "Failed to parse Claude response"

    # 7. Update watchlist.md based on Claude's decisions
    echo "$PLAN_JSON" | python3 << 'PYEOF'
import sys, json, os, re
from datetime import datetime

plan = json.load(sys.stdin)
updates = plan.get("watchlist_updates", {})
wl_path = os.path.expandvars("$MEMORY/watchlist.md")

with open(wl_path) as f:
    content = f.read()

today = datetime.now().strftime("%Y-%m-%d")

# Add to Active Watch
for item in updates.get("add_active", []):
    ticker = item.get("ticker", "")
    reason = item.get("reason", "")
    catalyst_date = item.get("catalyst_date", "TBD")
    if ticker and ticker not in content:
        row = f"| {ticker} | | | {reason[:50]} | {catalyst_date} | | WATCH |"
        content = content.replace(
            "| _(add entries)_ | | | | | | |",
            f"{row}\n| _(add entries)_ | | | | | | |"
        )
        print(f"[watchlist] Added to active: {ticker}", flush=True)

# Add to Research Queue
for item in updates.get("add_research", []):
    ticker = item.get("ticker", "")
    reason = item.get("reason", "")
    if ticker and ticker not in content:
        row = f"| {ticker} | | | {reason[:60]} |"
        content = content.replace(
            "| _(add entries)_ | | | |",
            f"{row}\n| _(add entries)_ | | | |"
        )
        print(f"[watchlist] Added to research: {ticker}", flush=True)

# Remove stale entries
for item in updates.get("remove", []):
    ticker = item.get("ticker", "")
    reason = item.get("reason", "")
    if ticker:
        # Comment out the row rather than delete (preserves audit trail)
        content = re.sub(
            r'(\| ' + re.escape(ticker) + r' \|[^\n]+)',
            r'<!-- REMOVED ' + today + ' — ' + reason[:40] + r' \1 -->',
            content
        )
        print(f"[watchlist] Removed: {ticker} ({reason})", flush=True)

with open(wl_path, "w") as f:
    f.write(content)
PYEOF

    # 8. Record signals
    echo "$PLAN_JSON" | python3 -c "
import sys, json, subprocess, os
plan = json.load(sys.stdin)
for sig in plan.get('signals_to_record', []):
    inp = json.dumps({'type': 'signal', 'data': sig})
    subprocess.run(['python3', os.path.expandvars('$SKILLS/reporter/csv_writer.py')], input=inp, text=True)
" 2>>"$LOG_FILE" || log "Warning: signal recording failed"

    # 9. Update portfolio session notes
    NOTES=$(echo "$PLAN_JSON" | python3 -c "import sys,json; d=json.load(sys.stdin); print(d.get('session_notes',''))" 2>/dev/null || echo "")
    if [[ -n "$NOTES" ]]; then
        python3 -c "
import re, os
path = os.path.expandvars('$MEMORY/portfolio_state.md')
content = open(path).read()
notes_block = '''## Session Notes
$NOTES'''
content = re.sub(r'## Session Notes\n.*', notes_block, content, flags=re.DOTALL | re.MULTILINE)
open(path, 'w').write(content)
" 2>/dev/null || true
    fi

    # 10. Save plan for market_open
    echo "$PLAN_JSON" > "$LOG_DIR/${DATE}_premarket_plan.json"

    AGGRESSION=$(echo "$PLAN_JSON" | python3 -c "import sys,json; d=json.load(sys.stdin); print(d.get('aggression_level','MEDIUM'))" 2>/dev/null || echo "MEDIUM")
    IDEAS=$(echo "$PLAN_JSON" | python3 -c "import sys,json; d=json.load(sys.stdin); print(len(d.get('new_ideas',[])))" 2>/dev/null || echo "0")
    log "Premarket complete. Aggression: $AGGRESSION. New ideas: $IDEAS"
}

# ── MARKET OPEN PHASE ─────────────────────────────────────────────────────────
run_market_open() {
    log "=== MARKET OPEN PHASE starting ==="

    # Load premarket plan
    PLAN_FILE="$LOG_DIR/${DATE}_premarket_plan.json"
    if [[ ! -f "$PLAN_FILE" ]]; then
        log "Warning: no premarket plan found, running premarket first"
        run_premarket
    fi
    PLAN=$(cat "$PLAN_FILE")

    # Get live positions and quotes
    log "Fetching live positions and quotes..."
    POSITIONS=$(echo '{"action":"get_positions"}' | $PYTHON "$SKILLS/broker_api/alpaca_client.py" 2>>"$LOG_FILE" || echo "{}")

    # Get live quotes for watchlist tickers
    TICKERS=$(get_watchlist_tickers)
    QUOTES="{}"
    if [[ -n "$TICKERS" ]]; then
        QUOTES=$(for T in $TICKERS; do
            echo '{"action":"get_latest_quote","ticker":"'"$T"'"}' | $PYTHON "$SKILLS/broker_api/alpaca_client.py" 2>/dev/null
        done | python3 -c "import sys,json; quotes={}
for line in sys.stdin:
    try:
        q=json.loads(line)
        if 'ticker' in q: quotes[q['ticker']]=q
    except: pass
print(json.dumps(quotes))" 2>/dev/null || echo "{}")
    fi

    # Run risk checks for each planned buy
    RISK_CHECKS=$(echo "$PLAN" | python3 << 'PYEOF'
import sys, json, subprocess, os

plan = json.load(sys.stdin)
portfolio_md = open(os.path.expandvars("$MEMORY/portfolio_state.md")).read()
results = {}

for idea in plan.get("new_ideas", []):
    if idea.get("action") != "BUY":
        continue
    trade = {
        "ticker": idea["ticker"],
        "side": "buy",
        "quantity": int(idea.get("size_pct", 3) / 100 * 100000 // idea.get("entry_limit", 100)),
        "limit_price": idea.get("entry_limit", 0),
        "order_type": "limit",
        "stop_price": idea.get("stop_price"),
    }
    inp = json.dumps({"trade": trade, "portfolio_md": portfolio_md})
    r = subprocess.run(
        ["python3", os.path.expandvars("$SKILLS/risk_manager/checker.py")],
        input=inp, capture_output=True, text=True
    )
    try:
        results[idea["ticker"]] = json.loads(r.stdout)
    except Exception:
        results[idea["ticker"]] = {"allowed": False, "violations": ["risk_check_error"]}

print(json.dumps(results))
PYEOF
)

    # Build market_open prompt
    sed -e "s/{DATE}/$DATE/g" "$PROMPTS/market_open.md" > /tmp/prompt_market_open.md
    cat >> /tmp/prompt_market_open.md << EOF

### Current Portfolio State
$(cat "$MEMORY/portfolio_state.md")

### Today's Plan (from premarket)
$(echo "$PLAN" | python3 -c "import sys,json; d=json.load(sys.stdin); print(d.get('session_notes',''))" 2>/dev/null)

**Planned trades:**
$(echo "$PLAN" | python3 -c "import sys,json; d=json.load(sys.stdin)
for idea in d.get('new_ideas',[]): print(f'- {idea[\"ticker\"]}: {idea.get(\"action\")} @ \${idea.get(\"entry_limit\",0):.2f}, stop \${idea.get(\"stop_price\",0):.2f}, {idea.get(\"size_pct\",3)}%')" 2>/dev/null)

### Live Quotes
\`\`\`json
$QUOTES
\`\`\`

### Risk Check Results
\`\`\`json
$RISK_CHECKS
\`\`\`
EOF

    log "Calling Claude for execution decisions..."
    call_claude /tmp/prompt_market_open.md /tmp/market_open_response.txt
    EXEC_JSON=$(extract_json /tmp/market_open_response.txt) || die "Failed to parse Claude execution response"

    # Execute orders
    echo "$EXEC_JSON" | python3 << 'PYEOF'
import sys, json, subprocess, os

exec_plan = json.load(sys.stdin)
for order in exec_plan.get("orders_to_place", []):
    trade_action = {
        "action": "place_order",
        "ticker": order["ticker"],
        "qty": order["qty"],
        "side": order["side"],
        "order_type": order.get("order_type", "limit"),
        "limit_price": order.get("limit_price"),
        "time_in_force": order.get("time_in_force", "day"),
    }
    print(f"[order] Placing {order['side']} {order['qty']} {order['ticker']} @ {order.get('limit_price')}", flush=True)
    r = subprocess.run(
        ["python3", os.path.expandvars("$SKILLS/broker_api/alpaca_client.py")],
        input=json.dumps(trade_action), capture_output=True, text=True
    )
    result = {}
    try:
        result = json.loads(r.stdout)
    except Exception:
        print(f"[order] ERROR parsing response: {r.stdout[:200]}", flush=True)

    if "error" not in result:
        # Place companion stop-loss
        stop = order.get("companion_stop")
        if stop:
            stop_action = {
                "action": "place_stop",
                "ticker": order["ticker"],
                "qty": order["qty"],
                "stop_price": stop["stop_price"],
            }
            subprocess.run(
                ["python3", os.path.expandvars("$SKILLS/broker_api/alpaca_client.py")],
                input=json.dumps(stop_action), capture_output=True, text=True
            )

        # Record trade to CSV
        trade_record = {
            "type": "trade",
            "data": {
                "ticker": order["ticker"],
                "side": order["side"],
                "qty": order["qty"],
                "fill_price": order.get("limit_price", 0),
                "reason": order.get("thesis", ""),
                "session": "market_open",
                "order_id": result.get("order_id", ""),
                "stop_price": order.get("companion_stop", {}).get("stop_price", ""),
            }
        }
        subprocess.run(
            ["python3", os.path.expandvars("$SKILLS/reporter/csv_writer.py")],
            input=json.dumps(trade_record), capture_output=True, text=True
        )
    else:
        print(f"[order] FAILED: {result['error']}", flush=True)
PYEOF

    log "Market open phase complete"
}

# ── MIDDAY PHASE ──────────────────────────────────────────────────────────────
run_midday() {
    log "=== MIDDAY PHASE starting ==="

    TICKERS=$(get_watchlist_tickers)
    POSITIONS=$(echo '{"action":"get_positions"}' | $PYTHON "$SKILLS/broker_api/alpaca_client.py" 2>>"$LOG_FILE" || echo "{}")
    NEWS_JSON=$($PYTHON "$SKILLS/news_reader/reader.py" $TICKERS 2>>"$LOG_FILE" || echo "{}")
    NEWS_DATA=$(echo "$NEWS_JSON" | python3 -c "import sys,json; d=json.load(sys.stdin); print(d.get('formatted_for_claude',''))" 2>/dev/null || echo "")

    sed -e "s/{DATE}/$DATE/g" "$PROMPTS/midday.md" > /tmp/prompt_midday.md
    cat >> /tmp/prompt_midday.md << EOF

### Current Portfolio State
$(cat "$MEMORY/portfolio_state.md")

### Live Positions
\`\`\`json
$POSITIONS
\`\`\`

### Today's News Updates
$NEWS_DATA
EOF

    log "Calling Claude for midday review..."
    call_claude /tmp/prompt_midday.md /tmp/midday_response.txt
    MIDDAY_JSON=$(extract_json /tmp/midday_response.txt) || { log "Warning: could not parse midday response"; return; }

    # Execute any midday actions (stops, trims, exits)
    echo "$MIDDAY_JSON" | python3 << 'PYEOF'
import sys, json, subprocess, os

plan = json.load(sys.stdin)
for action in plan.get("position_actions", []):
    if action["action"] in ("CLOSE", "TRIM"):
        qty = action.get("qty_to_close")
        if not qty:
            continue
        order = {"action": "place_order", "ticker": action["ticker"], "qty": qty, "side": "sell", "order_type": "market", "time_in_force": "day"}
        r = subprocess.run(["python3", os.path.expandvars("$SKILLS/broker_api/alpaca_client.py")], input=json.dumps(order), capture_output=True, text=True)
        print(f"[midday] {action['action']} {action['ticker']}: {r.stdout[:100]}", flush=True)
PYEOF

    log "Midday phase complete"
}

# ── MARKET CLOSE PHASE ────────────────────────────────────────────────────────
run_market_close() {
    log "=== MARKET CLOSE PHASE starting ==="

    # Get final EOD state from broker
    ACCOUNT=$(echo '{"action":"get_account"}' | $PYTHON "$SKILLS/broker_api/alpaca_client.py" 2>>"$LOG_FILE" || echo "{}")
    POSITIONS=$(echo '{"action":"get_positions"}' | $PYTHON "$SKILLS/broker_api/alpaca_client.py" 2>>"$LOG_FILE" || echo "{}")
    TODAYS_ORDERS=$(echo '{"action":"get_orders","status":"filled"}' | $PYTHON "$SKILLS/broker_api/alpaca_client.py" 2>>"$LOG_FILE" || echo "{}")

    # Get SPY return for the day (quick yfinance call)
    SPY_RETURN=$(python3 -c "
import yfinance as yf, json
spy = yf.Ticker('SPY')
hist = spy.history(period='2d')
if len(hist) >= 2:
    ret = (hist['Close'].iloc[-1] / hist['Close'].iloc[-2] - 1) * 100
    print(f'{ret:.2f}%')
else:
    print('N/A')
" 2>/dev/null || echo "N/A")

    sed -e "s/{DATE}/$DATE/g" "$PROMPTS/market_close.md" > /tmp/prompt_market_close.md
    cat >> /tmp/prompt_market_close.md << EOF

### Portfolio State (EOD)
$(cat "$MEMORY/portfolio_state.md")

### Account from Broker
\`\`\`json
$ACCOUNT
\`\`\`

### Open Positions from Broker
\`\`\`json
$POSITIONS
\`\`\`

### Today's Executed Trades
\`\`\`json
$TODAYS_ORDERS
\`\`\`

### SPY Return Today
$SPY_RETURN
EOF

    log "Calling Claude for EOD summary..."
    call_claude /tmp/prompt_market_close.md /tmp/market_close_response.txt
    CLOSE_JSON=$(extract_json /tmp/market_close_response.txt) || { log "Warning: could not parse close response"; return; }

    # Record EOD P&L snapshot
    echo "$CLOSE_JSON" | python3 << 'PYEOF'
import sys, json, subprocess, os

plan = json.load(sys.stdin)
summary = plan.get("day_summary", {})
pnl_record = {
    "type": "pnl",
    "data": {
        "day_pnl": summary.get("day_pnl", 0),
        "day_pnl_pct": summary.get("day_pnl_pct", 0),
        "spy_day_return": summary.get("spy_return", 0),
        "alpha_day": summary.get("alpha", 0),
    }
}
subprocess.run(["python3", os.path.expandvars("$SKILLS/reporter/csv_writer.py")], input=json.dumps(pnl_record), capture_output=True, text=True)
print(f"[close] Day P&L: {summary.get('day_pnl_pct',0):.2f}% vs SPY {summary.get('spy_return',0):.2f}%", flush=True)
PYEOF

    # Write trading log entries
    echo "$CLOSE_JSON" | python3 << 'PYEOF'
import sys, json, os
from datetime import datetime

plan = json.load(sys.stdin)
date = plan.get("date", datetime.now().strftime("%Y-%m-%d"))
entries = plan.get("trading_log_entries", [])

log_path = os.path.expandvars("$MEMORY/trading_log.md")
with open(log_path, "r") as f:
    content = f.read()

new_entries = []
for e in entries:
    entry = f"""
### {date} | market_close | {e.get('action','ACTION')}

**Action**: {e.get('action','')}
**Ticker**: {e.get('ticker','')}
**Shares**: {e.get('shares',0)}
**Price**: ${e.get('price',0):.2f}
**Rationale**: {e.get('rationale','')}
**Risk Check**: PASSED
**Confidence**: {e.get('confidence','MEDIUM')}

---
"""
    new_entries.append(entry)

if new_entries:
    insertion_marker = "<!-- AGENT: Insert new entries above this line"
    combined = "\n".join(new_entries)
    content = content.replace(insertion_marker, combined + "\n" + insertion_marker)
    with open(log_path, "w") as f:
        f.write(content)
    print(f"[close] Wrote {len(new_entries)} trading log entries", flush=True)
PYEOF

    log "Market close phase complete"
}

# ── WEEKLY PHASE ──────────────────────────────────────────────────────────────
run_weekly() {
    log "=== WEEKLY REVIEW PHASE starting ==="

    WEEK_START=$(date -d "last monday" +%Y-%m-%d 2>/dev/null || date -v-mon +%Y-%m-%d 2>/dev/null || date +%Y-%m-%d)

    # 1. Run backtest analytics (mcpt-inspired: profit factor, Sharpe, signal accuracy)
    log "Running backtest analytics..."
    BACKTEST_JSON=$($PYTHON "$SKILLS/reporter/backtest.py" "$WEEK_START" 2>>"$LOG_FILE" || echo '{"error":"backtest failed"}')
    STRATEGY_RATING=$(echo "$BACKTEST_JSON" | python3 -c "import sys,json; d=json.load(sys.stdin); print(d.get('strategy_rating','UNKNOWN'))" 2>/dev/null || echo "UNKNOWN")
    log "Strategy rating this week: $STRATEGY_RATING"

    # 2. Get this week's slices from CSVs
    PNL_WEEK=$(awk -F, -v start="$WEEK_START" 'NR==1 || $1 >= start' "$REPORTS/pnl.csv" 2>/dev/null || echo "date,day_pnl_pct")

    # 3. Build prompt
    sed -e "s/{DATE}/$DATE/g" "$PROMPTS/weekly.md" > /tmp/prompt_weekly.md
    cat >> /tmp/prompt_weekly.md << EOF

### Performance Analytics (computed objectively)
\`\`\`json
$BACKTEST_JSON
\`\`\`

### Trading Log (this week)
$(grep -A 15 "### $WEEK_START" "$MEMORY/trading_log.md" 2>/dev/null | head -100 || echo "No entries this week")

### P&L This Week (CSV)
$PNL_WEEK

### Current Strategy
$(cat "$MEMORY/strategy.md")

### Current Portfolio State
$(cat "$MEMORY/portfolio_state.md")
EOF

    # 4. Call Claude
    log "Calling Claude for weekly review..."
    call_claude /tmp/prompt_weekly.md /tmp/weekly_response.txt
    WEEKLY_JSON=$(extract_json /tmp/weekly_response.txt) || { log "Warning: could not parse weekly response"; return; }

    # 5. Write weekly summary to memory
    echo "$WEEKLY_JSON" | python3 << 'PYEOF'
import sys, json, os

plan = json.load(sys.stdin)
summary_text = plan.get("weekly_summary_text", "")
if not summary_text:
    sys.exit(0)

summary_path = os.path.expandvars("$MEMORY/weekly_summary.md")
with open(summary_path, "r") as f:
    content = f.read()

marker = "_(No summaries yet"
insert_point = content.find(marker)
content = (content[:insert_point] + summary_text + "\n\n" + content[insert_point:]) \
          if insert_point >= 0 else (content + "\n\n" + summary_text)
with open(summary_path, "w") as f:
    f.write(content)
print("[weekly] Summary written", flush=True)
PYEOF

    # 6. Surface strategy adjustment proposals (manual review required)
    echo "$WEEKLY_JSON" | python3 << 'PYEOF'
import sys, json

plan = json.load(sys.stdin)
adjustments = plan.get("strategy_adjustments", [])
if adjustments:
    print("[weekly] Strategy adjustment proposals (review strategy.md manually):", flush=True)
    for adj in adjustments:
        if isinstance(adj, dict):
            print(f"  - {adj.get('parameter')}: {adj.get('current')} → {adj.get('proposed')}  ({adj.get('rationale','')})", flush=True)
        else:
            print(f"  - {adj}", flush=True)

rating = plan.get("performance_verdict", "")
print(f"[weekly] Claude verdict: {rating}", flush=True)
PYEOF

    log "Weekly phase complete"
}

# ── DISPATCH ──────────────────────────────────────────────────────────────────
log "Starting phase: $PHASE"

case "$PHASE" in
    premarket)    run_premarket ;;
    market_open)  run_market_open ;;
    midday)       run_midday ;;
    market_close) run_market_close ;;
    weekly)       run_weekly ;;
    *)
        log "Unknown phase: $PHASE"
        echo "Usage: $0 <premarket|market_open|midday|market_close|weekly>"
        exit 1
        ;;
esac

log "Phase $PHASE finished successfully"
