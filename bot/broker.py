"""Minimal Alpaca trading client. Paper unless live trading is explicitly confirmed."""
import os

import requests

PAPER, LIVE = "https://paper-api.alpaca.markets", "https://api.alpaca.markets"

WORKING = {"new", "accepted", "held", "partially_filled", "pending_new", "accepted_for_bidding"}


class Alpaca:
    def __init__(self, live=False):
        if live and os.environ.get("TRADING_BOT_LIVE") != "I_ACCEPT_THE_RISK":
            raise SystemExit("Live trading needs --live AND TRADING_BOT_LIVE=I_ACCEPT_THE_RISK")
        self.base = LIVE if live else PAPER
        try:
            self.h = {"APCA-API-KEY-ID": os.environ["APCA_API_KEY_ID"],
                      "APCA-API-SECRET-KEY": os.environ["APCA_API_SECRET_KEY"]}
        except KeyError as e:
            raise SystemExit(f"Set {e.args[0]} (Alpaca API keys)")

    def _call(self, method, path, **kw):
        r = requests.request(method, self.base + path, headers=self.h, timeout=30, **kw)
        if not r.ok:
            raise RuntimeError(f"{method} {path}: {r.status_code} {r.text}")
        return r.json() if r.text else None

    def account(self): return self._call("GET", "/v2/account")
    def clock(self): return self._call("GET", "/v2/clock")
    def positions(self): return self._call("GET", "/v2/positions")
    def cancel(self, oid): return self._call("DELETE", f"/v2/orders/{oid}")

    def calendar(self, start, end):
        return self._call("GET", "/v2/calendar", params={"start": start, "end": end})

    def open_orders(self):
        """Working orders, bracket legs included. A filled parent is no longer "open"
        while its stop leg is still "held", so recent orders are searched as well."""
        found = {}
        for status in ("open", "all"):
            for o in self._call("GET", "/v2/orders",
                                params={"status": status, "limit": 500, "nested": "true"}):
                for x in (o, *(o.get("legs") or [])):
                    if x["status"] in WORKING:
                        found[x["id"]] = x
        return list(found.values())

    def last_exit(self, symbol):
        res = self._call("GET", "/v2/orders", params={"status": "closed", "symbols": symbol,
                                                      "side": "sell", "limit": 50})
        done = [o for o in res if o.get("filled_at")]
        return float(max(done, key=lambda o: o["filled_at"])["filled_avg_price"]) if done else None

    def entry_filled(self, client_id):
        try:
            o = self._call("GET", "/v2/orders:by_client_order_id", params={"client_order_id": client_id})
        except RuntimeError:
            return False
        return float(o.get("filled_qty") or 0) > 0

    def bracket_buy(self, plan, client_id):
        return self._call("POST", "/v2/orders", json={
            "symbol": plan.symbol, "qty": str(plan.qty), "side": "buy", "type": "limit",
            "limit_price": f"{plan.limit:.2f}", "time_in_force": "gtc", "order_class": "bracket",
            "take_profit": {"limit_price": f"{plan.target:.2f}"},
            "stop_loss": {"stop_price": f"{plan.stop:.2f}"}, "client_order_id": client_id})

    def stop_sell(self, symbol, qty, stop):
        return self._call("POST", "/v2/orders", json={
            "symbol": symbol, "qty": str(qty), "side": "sell", "type": "stop",
            "stop_price": f"{stop:.2f}", "time_in_force": "gtc"})

    def move_stop(self, oid, stop):
        return self._call("PATCH", f"/v2/orders/{oid}", json={"stop_price": f"{stop:.2f}"})

    def market_sell(self, symbol, qty):
        return self._call("POST", "/v2/orders", json={
            "symbol": symbol, "qty": str(qty), "side": "sell", "type": "market", "time_in_force": "day"})
