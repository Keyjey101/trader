"""
Broker API Skill — Alpaca Integration
Input:  action JSON (place_order / cancel_order / get_positions / get_account)
Output: JSON with result or error

Paper → Live: controlled by config.yaml broker.mode
Retry logic: exponential backoff on 429 / 5xx, max 3 attempts
"""
import json
import os
import sys
import time
from typing import Optional

try:
    import requests
    import yaml
except ImportError:
    sys.exit("pip install requests pyyaml")


def load_config() -> dict:
    config_path = os.path.join(os.path.dirname(__file__), "../../config.yaml")
    with open(config_path) as f:
        return yaml.safe_load(f)


class AlpacaClient:
    def __init__(self):
        cfg = load_config()
        broker = cfg.get("broker", {})
        mode = broker.get("mode", "paper")

        self.api_key = os.environ.get("ALPACA_API_KEY", "")
        self.api_secret = os.environ.get("ALPACA_API_SECRET", "")

        if mode == "live":
            self.base_url = broker.get("alpaca_base_url_live", "https://api.alpaca.markets")
        else:
            self.base_url = broker.get("alpaca_base_url_paper", "https://paper-api.alpaca.markets")

        self.mode = mode
        self.session = requests.Session()
        self.session.headers.update({
            "APCA-API-KEY-ID": self.api_key,
            "APCA-API-SECRET-KEY": self.api_secret,
            "Content-Type": "application/json",
        })

    def _request(self, method: str, path: str, **kwargs) -> dict:
        """HTTP request with exponential backoff retry."""
        url = f"{self.base_url}{path}"
        for attempt in range(3):
            try:
                resp = self.session.request(method, url, timeout=15, **kwargs)
                if resp.status_code == 429:
                    wait = 2 ** (attempt + 1)
                    print(f"[alpaca] Rate limited, waiting {wait}s", file=sys.stderr)
                    time.sleep(wait)
                    continue
                if resp.status_code >= 500:
                    wait = 2 ** attempt
                    print(f"[alpaca] Server error {resp.status_code}, retry in {wait}s", file=sys.stderr)
                    time.sleep(wait)
                    continue
                if not resp.ok:
                    return {"error": f"HTTP {resp.status_code}: {resp.text[:200]}"}
                return resp.json() if resp.text else {}
            except requests.RequestException as e:
                if attempt == 2:
                    return {"error": str(e)}
                time.sleep(2 ** attempt)
        return {"error": "max retries exceeded"}

    # ── Account ──────────────────────────────────────────────────────────────

    def get_account(self) -> dict:
        result = self._request("GET", "/v2/account")
        if "error" in result:
            return result
        return {
            "equity": float(result.get("equity", 0)),
            "cash": float(result.get("cash", 0)),
            "buying_power": float(result.get("buying_power", 0)),
            "day_trade_count": result.get("daytrade_count", 0),
            "pattern_day_trader": result.get("pattern_day_trader", False),
            "account_blocked": result.get("account_blocked", False),
            "trading_blocked": result.get("trading_blocked", False),
            "status": result.get("status"),
            "mode": self.mode,
        }

    # ── Positions ────────────────────────────────────────────────────────────

    def get_positions(self) -> list[dict]:
        result = self._request("GET", "/v2/positions")
        if isinstance(result, dict) and "error" in result:
            return [result]
        return [
            {
                "ticker": p.get("symbol"),
                "qty": float(p.get("qty", 0)),
                "avg_entry_price": float(p.get("avg_entry_price", 0)),
                "current_price": float(p.get("current_price", 0)),
                "market_value": float(p.get("market_value", 0)),
                "unrealized_pl": float(p.get("unrealized_pl", 0)),
                "unrealized_plpc": float(p.get("unrealized_plpc", 0)),
                "side": p.get("side"),
            }
            for p in (result if isinstance(result, list) else [])
        ]

    # ── Orders ───────────────────────────────────────────────────────────────

    def place_order(
        self,
        ticker: str,
        qty: int,
        side: str,
        order_type: str = "limit",
        limit_price: Optional[float] = None,
        stop_price: Optional[float] = None,
        time_in_force: str = "day",
    ) -> dict:
        """
        Place an order. Returns order dict or error.
        For bracket orders (buy + stop), call place_order then place_stop separately.
        """
        if not self.api_key or not self.api_secret:
            return {"error": "ALPACA_API_KEY or ALPACA_API_SECRET not set"}

        payload: dict = {
            "symbol": ticker,
            "qty": str(qty),
            "side": side,
            "type": order_type,
            "time_in_force": time_in_force,
        }

        if order_type == "limit" and limit_price:
            payload["limit_price"] = str(round(limit_price, 2))
        if stop_price:
            payload["stop_price"] = str(round(stop_price, 2))

        result = self._request("POST", "/v2/orders", json=payload)

        if "error" in result:
            return result

        return {
            "order_id": result.get("id"),
            "client_order_id": result.get("client_order_id"),
            "ticker": ticker,
            "side": side,
            "qty": qty,
            "order_type": order_type,
            "limit_price": limit_price,
            "stop_price": stop_price,
            "status": result.get("status"),
            "created_at": result.get("created_at"),
        }

    def place_stop_loss(self, ticker: str, qty: int, stop_price: float) -> dict:
        """Place a stop-market order (trailing stop for risk management)."""
        return self.place_order(
            ticker=ticker,
            qty=qty,
            side="sell",
            order_type="stop",
            stop_price=stop_price,
            time_in_force="gtc",  # good till cancelled
        )

    def cancel_order(self, order_id: str) -> dict:
        result = self._request("DELETE", f"/v2/orders/{order_id}")
        if "error" in result:
            return result
        return {"cancelled": order_id, "status": "ok"}

    def cancel_all_orders(self) -> dict:
        result = self._request("DELETE", "/v2/orders")
        return result if "error" in result else {"cancelled_all": True}

    def get_orders(self, status: str = "open") -> list[dict]:
        result = self._request("GET", "/v2/orders", params={"status": status, "limit": 100})
        if isinstance(result, dict) and "error" in result:
            return [result]
        return [
            {
                "order_id": o.get("id"),
                "ticker": o.get("symbol"),
                "side": o.get("side"),
                "qty": o.get("qty"),
                "filled_qty": o.get("filled_qty"),
                "order_type": o.get("type"),
                "limit_price": o.get("limit_price"),
                "stop_price": o.get("stop_price"),
                "status": o.get("status"),
                "created_at": o.get("created_at"),
                "filled_at": o.get("filled_at"),
                "filled_avg_price": o.get("filled_avg_price"),
            }
            for o in (result if isinstance(result, list) else [])
        ]

    # ── Market Data ──────────────────────────────────────────────────────────

    def get_latest_quote(self, ticker: str) -> dict:
        result = self._request("GET", f"/v2/stocks/{ticker}/quotes/latest")
        if "error" in result:
            return result
        q = result.get("quote", {})
        return {
            "ticker": ticker,
            "bid": q.get("bp"),
            "ask": q.get("ap"),
            "mid": round((q.get("bp", 0) + q.get("ap", 0)) / 2, 4) if q.get("bp") and q.get("ap") else None,
        }


def execute_action(action: dict) -> dict:
    """
    Dispatch table for action-based calls from Claude CLI / cron_runner.sh.

    Action format:
    {
      "action": "place_order" | "cancel_order" | "get_account" | "get_positions" | "get_orders",
      ... action-specific params ...
    }
    """
    client = AlpacaClient()
    act = action.get("action")

    if act == "get_account":
        return client.get_account()
    elif act == "get_positions":
        return {"positions": client.get_positions()}
    elif act == "get_orders":
        return {"orders": client.get_orders(action.get("status", "open"))}
    elif act == "place_order":
        return client.place_order(
            ticker=action["ticker"],
            qty=action["qty"],
            side=action["side"],
            order_type=action.get("order_type", "limit"),
            limit_price=action.get("limit_price"),
            stop_price=action.get("stop_price"),
            time_in_force=action.get("time_in_force", "day"),
        )
    elif act == "place_stop":
        return client.place_stop_loss(
            ticker=action["ticker"],
            qty=action["qty"],
            stop_price=action["stop_price"],
        )
    elif act == "cancel_order":
        return client.cancel_order(action["order_id"])
    elif act == "cancel_all":
        return client.cancel_all_orders()
    else:
        return {"error": f"Unknown action: {act}"}


if __name__ == "__main__":
    # Usage: echo '{"action": "get_account"}' | python alpaca_client.py
    data = json.load(sys.stdin)
    result = execute_action(data)
    print(json.dumps(result, indent=2, default=str))
