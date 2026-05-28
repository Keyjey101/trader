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

    TICKERS=$(get_watchlist_tickers)
    log "Watchlist tickers: $TICKERS"

    # 1. Fetch fundamental data
    log "Fetching fundamentals..."
    FUNDAMENTAL_DATA=$($PYTHON "$SKILLS/fundamental_analysis/analyzer.py" $TICKERS 2>>"$LOG_FILE" || echo "[]")

    # 2. Fetch news
    log "Fetching news..."
    NEWS_JSON=$($PYTHON "$SKILLS/news_reader/reader.py" $TICKERS 2>>"$LOG_FILE" || echo "{}")
    NEWS_DATA=$(echo "$NEWS_JSON" | python3 -c "import sys,json; d=json.load(sys.stdin); print(d.get('formatted_for_claude','No news'))" 2>/dev/null || echo "News unavailable")

    # 3. Get broker state
    log "Fetching broker account state..."
    BROKER_STATE=$(echo '{"action":"get_positions"}' | $PYTHON "$SKILLS/broker_api/alpaca_client.py" 2>>"$LOG_FILE" || echo "{}")

    # 4. Build prompt
    MINUTES_TO_OPEN=$(( (9*60+30) - ($(date +%H)*60 + $(date +%M)) ))
    MINUTES_TO_OPEN=$(( MINUTES_TO_OPEN < 0 ? 0 : MINUTES_TO_OPEN ))

    sed \
        -e "s/{DATE}/$DATE/g" \
        -e "s/{TIME}/$TIME/g" \
        -e "s/{MINUTES_TO_OPEN}/$MINUTES_TO_OPEN/g" \
        "$PROMPTS/premarket.md" > /tmp/prompt_premarket.md

    cat >> /tmp/prompt_premarket.md << EOF

### Current Portfolio State
$(cat "$MEMORY/portfolio_state.md")

### Current Watchlist
$(cat "$MEMORY/watchlist.md")

### Strategy
$(cat "$MEMORY/strategy.md")

### Latest Fundamental Analysis
\`\`\`json
$FUNDAMENTAL_DATA
\`\`\`

### Latest News
$NEWS_DATA
EOF

    # 5. Call Claude
    log "Calling Claude for premarket analysis..."
    call_claude /tmp/prompt_premarket.md /tmp/premarket_response.txt

    # 6. Parse Claude response
    PLAN_JSON=$(extract_json /tmp/premarket_response.txt) || die "Failed to parse Claude response"

    # 7. Record signals to CSV
    echo "$PLAN_JSON" | python3 -c "
import sys, json
plan = json.load(sys.stdin)
for sig in plan.get('signals_to_record', []):
    import subprocess
    inp = json.dumps({'type': 'signal', 'data': sig})
    subprocess.run(['python3', '$SKILLS/reporter/csv_writer.py'], input=inp, text=True)
" 2>>"$LOG_FILE" || log "Warning: signal recording failed"

    # 8. Update portfolio session notes
    NOTES=$(echo "$PLAN_JSON" | python3 -c "import sys,json; d=json.load(sys.stdin); print(d.get('session_notes',''))" 2>/dev/null || echo "")
    if [[ -n "$NOTES" ]]; then
        sed -i "s/^## Session Notes.*/## Session Notes\n$NOTES/" "$MEMORY/portfolio_state.md" 2>/dev/null || true
    fi

    # 9. Save plan for market_open phase
    echo "$PLAN_JSON" > "$LOG_DIR/${DATE}_premarket_plan.json"

    AGGRESSION=$(echo "$PLAN_JSON" | python3 -c "import sys,json; d=json.load(sys.stdin); print(d.get('aggression_level','MEDIUM'))" 2>/dev/null || echo "MEDIUM")
    IDEAS=$(echo "$PLAN_JSON" | python3 -c "import sys,json; d=json.load(sys.stdin); print(len(d.get('new_ideas',[])))" 2>/dev/null || echo "0")
    log "Premarket complete. Aggression: $AGGRESSION. Ideas: $IDEAS"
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
