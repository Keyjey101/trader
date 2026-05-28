"""
Risk Manager Skill
Input:  proposed trade dict + current portfolio state
Output: JSON with { allowed: bool, violations: [...], adjusted_size: float }

All hard limits come from config.yaml.
This module is the LAST gate before any order reaches the broker.
"""
import json
import os
import re
import sys
from dataclasses import dataclass, field
from typing import Optional

try:
    import yaml
except ImportError:
    sys.exit("pip install pyyaml")


def load_config() -> dict:
    config_path = os.path.join(os.path.dirname(__file__), "../../config.yaml")
    with open(config_path) as f:
        return yaml.safe_load(f)


@dataclass
class ProposedTrade:
    ticker: str
    side: str            # "buy" | "sell"
    quantity: int
    limit_price: float   # use current market price if market order
    order_type: str      # "market" | "limit"
    stop_price: Optional[float] = None
    notes: str = ""


@dataclass
class PortfolioState:
    total_equity: float
    cash: float
    day_pnl: float
    day_pnl_pct: float
    trading_halted: bool
    open_positions: list[dict] = field(default_factory=list)
    pending_orders: list[dict] = field(default_factory=list)


@dataclass
class RiskCheckResult:
    allowed: bool
    violations: list[str]
    warnings: list[str]
    adjusted_size: Optional[int]   # suggested safe quantity (may be < proposed)
    checks_passed: list[str]


def parse_portfolio_state(md_text: str) -> PortfolioState:
    """
    Parse portfolio_state.md into a PortfolioState object.
    Extracts numeric values from the Markdown table using regex.
    """
    def extract_value(pattern: str, text: str, default=0.0) -> float:
        m = re.search(pattern, text)
        if m:
            val = m.group(1).replace("$", "").replace(",", "").replace("%", "").strip()
            try:
                return float(val)
            except ValueError:
                return default
        return default

    equity = extract_value(r"Total Equity\s*\|\s*([\$\d,\.]+)", md_text)
    cash = extract_value(r"Cash\s*\|\s*([\$\d,\.]+)", md_text, equity)
    day_pnl = extract_value(r"Day P&L\s*\|\s*([\$\d,\.\-]+)", md_text)
    day_pnl_pct = extract_value(r"Day P&L %\s*\|\s*([\d,\.\-]+)", md_text)
    halted = "trading_halted: true" in md_text.lower()

    # Parse open positions from table (simplified)
    positions = []
    pos_section = re.search(r"## Open Positions(.*?)##", md_text, re.DOTALL)
    if pos_section:
        rows = re.findall(r"\|\s*([A-Z]{1,5})\s*\|.*?\|.*?\|.*?\|([\d,\.]+)\s*\|", pos_section.group(1))
        for ticker, mkt_val in rows:
            if ticker not in ("Ticker", "none"):
                positions.append({"ticker": ticker, "market_value": float(mkt_val.replace(",", ""))})

    return PortfolioState(
        total_equity=equity,
        cash=cash,
        day_pnl=day_pnl,
        day_pnl_pct=day_pnl_pct,
        trading_halted=halted,
        open_positions=positions,
    )


def check_trade(trade: ProposedTrade, portfolio: PortfolioState) -> RiskCheckResult:
    """
    Run all risk checks against a proposed trade.
    Returns RiskCheckResult with allowed=True only if ALL hard limits pass.
    """
    cfg = load_config()
    risk = cfg.get("risk", {})
    universe = cfg.get("universe", {})
    screening = cfg.get("screening", {})

    violations: list[str] = []
    warnings: list[str] = []
    passed: list[str] = []

    # ── 1. TRADING HALT ────────────────────────────────────────────────────
    if portfolio.trading_halted:
        violations.append("TRADING_HALTED: daily loss limit breached — no new orders until next session")
        return RiskCheckResult(False, violations, warnings, None, passed)

    # ── 2. ONLY BUY ORDERS NEED FULL CHECKS ───────────────────────────────
    # Sells (closing positions) always allowed unless other hard limits hit
    if trade.side == "sell":
        passed.append("SELL_ALWAYS_ALLOWED")
        return RiskCheckResult(True, violations, warnings, trade.quantity, passed)

    # ── 3. BLACKLIST ───────────────────────────────────────────────────────
    blacklist = [t.upper() for t in (universe.get("blacklist") or [])]
    if trade.ticker.upper() in blacklist:
        violations.append(f"BLACKLIST: {trade.ticker} is on the blacklist")

    # ── 4. NO MARGIN / CASH ONLY ───────────────────────────────────────────
    if not risk.get("use_margin", False):
        trade_value = trade.quantity * trade.limit_price
        if trade_value > portfolio.cash:
            violations.append(
                f"MARGIN_PROHIBITED: trade value ${trade_value:,.0f} > available cash ${portfolio.cash:,.0f}"
            )
        else:
            passed.append("CASH_SUFFICIENT")

    # ── 5. POSITION SIZE LIMIT ─────────────────────────────────────────────
    max_pos_pct = risk.get("max_position_pct", 5.0) / 100
    trade_value = trade.quantity * trade.limit_price
    trade_pct = trade_value / portfolio.total_equity if portfolio.total_equity else 1.0

    # Check including existing position in this ticker
    existing = next((p for p in portfolio.open_positions if p["ticker"] == trade.ticker), None)
    existing_value = existing["market_value"] if existing else 0.0
    total_pos_pct = (existing_value + trade_value) / portfolio.total_equity if portfolio.total_equity else 1.0

    if total_pos_pct > max_pos_pct:
        max_additional = max(0, max_pos_pct * portfolio.total_equity - existing_value)
        adjusted_qty = int(max_additional // trade.limit_price) if trade.limit_price > 0 else 0
        if adjusted_qty > 0:
            warnings.append(
                f"POSITION_SIZE_CAPPED: reduced from {trade.quantity} to {adjusted_qty} shares "
                f"(max {max_pos_pct*100:.1f}% of portfolio = ${max_pos_pct*portfolio.total_equity:,.0f})"
            )
            trade = ProposedTrade(**{**trade.__dict__, "quantity": adjusted_qty})
        else:
            violations.append(
                f"POSITION_SIZE_EXCEEDED: {trade.ticker} already at max {max_pos_pct*100:.1f}% allocation"
            )
    else:
        passed.append(f"POSITION_SIZE_OK: {total_pos_pct*100:.1f}% <= {max_pos_pct*100:.1f}%")

    # ── 6. MAX POSITIONS COUNT ─────────────────────────────────────────────
    max_positions = risk.get("max_portfolio_positions", 15)
    current_positions = len([p for p in portfolio.open_positions if p["ticker"] != trade.ticker])
    if current_positions >= max_positions:
        violations.append(
            f"MAX_POSITIONS: already have {current_positions} open positions (limit: {max_positions})"
        )
    else:
        passed.append(f"POSITIONS_COUNT_OK: {current_positions + 1}/{max_positions}")

    # ── 7. CASH RESERVE ────────────────────────────────────────────────────
    min_cash_pct = risk.get("min_cash_reserve_pct", 10.0) / 100
    post_trade_cash = portfolio.cash - (trade.quantity * trade.limit_price)
    post_trade_cash_pct = post_trade_cash / portfolio.total_equity if portfolio.total_equity else 0
    if post_trade_cash_pct < min_cash_pct:
        violations.append(
            f"CASH_RESERVE: post-trade cash {post_trade_cash_pct*100:.1f}% < required {min_cash_pct*100:.1f}%"
        )
    else:
        passed.append(f"CASH_RESERVE_OK: {post_trade_cash_pct*100:.1f}% >= {min_cash_pct*100:.1f}%")

    # ── 8. DAILY LOSS LIMIT ────────────────────────────────────────────────
    max_daily_loss_pct = risk.get("max_daily_loss_pct", 2.0)
    if portfolio.day_pnl_pct <= -max_daily_loss_pct:
        violations.append(
            f"DAILY_LOSS_LIMIT: today's loss {portfolio.day_pnl_pct:.2f}% exceeds limit -{max_daily_loss_pct}%"
        )
    else:
        passed.append(f"DAILY_LOSS_OK: {portfolio.day_pnl_pct:.2f}% vs limit -{max_daily_loss_pct}%")

    # ── 9. STOP-LOSS REQUIRED FOR BUYS ────────────────────────────────────
    if trade.side == "buy" and trade.stop_price is None:
        max_loss_pct = risk.get("max_per_trade_loss_pct", 1.5) / 100
        implied_stop = trade.limit_price * (1 - max_loss_pct * portfolio.total_equity / (trade.quantity * trade.limit_price))
        warnings.append(
            f"STOP_NOT_SET: no stop-loss provided. Suggested stop: ${implied_stop:.2f} "
            f"(max per-trade loss: {risk.get('max_per_trade_loss_pct', 1.5)}% of portfolio)"
        )
    elif trade.stop_price:
        stop_pct = (trade.limit_price - trade.stop_price) / trade.limit_price
        max_loss_pct = risk.get("max_per_trade_loss_pct", 1.5) / 100 * portfolio.total_equity / (trade.quantity * trade.limit_price)
        if stop_pct > max_loss_pct:
            warnings.append(
                f"STOP_WIDE: stop at ${trade.stop_price} is {stop_pct*100:.1f}% below entry "
                f"(exceeds per-trade loss tolerance)"
            )
        else:
            passed.append(f"STOP_LOSS_OK: ${trade.stop_price} ({stop_pct*100:.1f}% risk)")

    allowed = len(violations) == 0
    return RiskCheckResult(
        allowed=allowed,
        violations=violations,
        warnings=warnings,
        adjusted_size=trade.quantity if allowed else None,
        checks_passed=passed,
    )


def check_from_json(trade_json: dict, portfolio_md: str) -> dict:
    """Entry point: accepts raw dicts, returns result dict for JSON output."""
    trade = ProposedTrade(**trade_json)
    portfolio = parse_portfolio_state(portfolio_md)
    result = check_trade(trade, portfolio)
    return {
        "allowed": result.allowed,
        "adjusted_size": result.adjusted_size,
        "violations": result.violations,
        "warnings": result.warnings,
        "checks_passed": result.checks_passed,
    }


if __name__ == "__main__":
    # Usage: echo '{"trade": {...}, "portfolio_md": "..."}' | python checker.py
    # Or:    python checker.py < input.json
    data = json.load(sys.stdin)
    trade_data = data.get("trade", {})
    portfolio_md = data.get("portfolio_md", "")

    if not portfolio_md:
        md_path = os.path.join(os.path.dirname(__file__), "../../memory/portfolio_state.md")
        with open(md_path) as f:
            portfolio_md = f.read()

    result = check_from_json(trade_data, portfolio_md)
    print(json.dumps(result, indent=2))
