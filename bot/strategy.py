"""Signal, trade plan, sizing and exit rules. Shared by the backtest and the live runner."""
from dataclasses import dataclass

import numpy as np
import pandas as pd


def features(df, spy_close):
    """Technical state at each close. Uses only data up to and including that bar."""
    o, h, l, c, v = (df[k] for k in ("open", "high", "low", "close", "volume"))
    f = df.copy()
    pc = c.shift()
    tr = pd.concat([h - l, (h - pc).abs(), (l - pc).abs()], axis=1).max(axis=1)
    f["atr"] = tr.ewm(alpha=1 / 14, min_periods=14, adjust=False).mean()
    f["ema20"] = c.ewm(span=20, min_periods=20, adjust=False).mean()
    f["sma50"], f["sma200"] = c.rolling(50).mean(), c.rolling(200).mean()
    d = c.diff()
    up = d.clip(lower=0).ewm(alpha=0.5, adjust=False).mean()
    dn = (-d.clip(upper=0)).ewm(alpha=0.5, adjust=False).mean()
    f["rsi2"] = 100 * up / (up + dn).replace(0, np.nan)
    f["dollar_vol"] = (c * v).rolling(20).median()
    vol_ratio = v / v.rolling(20).mean().shift()
    rs = c.pct_change(63) - spy_close.reindex(c.index).ffill().pct_change(63)
    efficiency = (c - c.shift(20)).abs() / d.abs().rolling(20).sum()

    # Regime decides which setups are allowed at all.
    trend = (c > f["sma50"]) & (f["sma50"] > f["sma200"]) & (f["sma50"].diff(10) > 0)
    f["regime"] = np.select([f["sma200"].isna(), trend, c > f["sma200"], c > f["sma50"]],
                            ["none", "trend", "range", "recovery"], "down")

    close_pos = (c - l) / (h - l).replace(0, np.nan)
    breakout = ((c > h.rolling(20).max().shift()) & (vol_ratio > 1.2) & (close_pos > 0.6)
                & (c - f["ema20"] < 3 * f["atr"]) & f["regime"].isin(["trend", "recovery"]))
    dipped = f["rsi2"].shift().rolling(3).min() < 15
    pullback = dipped & (c > h.shift()) & f["regime"].isin(["trend", "range"])
    f["setup"] = np.select([breakout, pullback], ["breakout", "pullback"], "")
    # Structure under the trade: breakout bar's low, or the pullback's swing low.
    f["structure"] = np.where(breakout, l, l.rolling(4).min())

    high52 = c / h.rolling(252, min_periods=200).max()
    f["tech"] = pd.DataFrame({
        "regime": f["regime"].map({"trend": 1.0, "range": 0.5, "recovery": 0.4}).fillna(0.0),
        "rs": ((rs + 0.10) / 0.30).clip(0, 1),
        "near_high": ((high52 - 0.75) / 0.25).clip(0, 1),
        "volume": ((vol_ratio - 0.8) / 1.2).clip(0, 1),
        "efficiency": (efficiency / 0.5).clip(0, 1),
    }).fillna(0.0).mean(axis=1)
    return f


@dataclass
class Plan:
    symbol: str
    date: str
    setup: str
    regime: str
    limit: float
    stop: float
    target: float
    tech: float
    fund: float
    conviction: float
    qty: int = 0

    @property
    def rr(self):
        return (self.target - self.limit) / (self.limit - self.stop)


@dataclass
class Position:
    symbol: str
    qty: int
    entry: float
    stop: float
    target: float
    risk: float            # initial risk per share (1R)
    date: str
    setup: str = ""
    conviction: float = 0.0
    bars: int = 0
    high: float = 0.0      # highest close since entry


def make_plan(symbol, date, r, cfg):
    """Trade plan from one feature row, or None."""
    s = cfg["strategy"]
    if not r["setup"] or not np.isfinite(r["atr"]) or r["dollar_vol"] < s["min_dollar_volume"]:
        return None
    if r["fund"] < s["min_fundamental"]:
        return None
    dte = r["dte"]
    if np.isfinite(dte) and dte <= s["earnings_entry_days"]:
        return None
    conviction = s["tech_weight"] * r["tech"] + (1 - s["tech_weight"]) * r["fund"]
    if conviction < s["min_conviction"]:
        return None
    c, atr = r["close"], r["atr"]
    dist = np.clip(c - r["structure"] + 0.1 * atr, s["stop_atr_min"] * atr, s["stop_atr_max"] * atr)
    plan = Plan(symbol, date, r["setup"], r["regime"], round(c + s["gap_atr"] * atr, 2),
                round(c - dist, 2), round(c + s[f"target_r_{r['setup']}"] * dist, 2),
                round(r["tech"], 3), round(r["fund"], 3), round(conviction, 3))
    return plan if plan.stop > 0 and plan.rr >= s["min_rr"] else None


def allocate(plans, positions, equity, peak, prices, cfg, other_exposure=0.0):
    """Turn plans into share counts, best conviction first, inside every risk cap."""
    k, uni = cfg["risk"], cfg["universe"]
    dd = 1 - equity / peak if peak > 0 else 0
    throttle = 0.25 if dd > 0.15 else 0.5 if dd > 0.08 else 1.0
    lev = lambda sym: uni[sym].get("leverage", 1)
    cluster_exp, cluster_n, gross, open_risk = {}, {}, other_exposure, 0.0
    for p in positions:
        x = p.qty * prices[p.symbol] * lev(p.symbol)
        cl = uni[p.symbol]["cluster"]
        gross += x
        cluster_exp[cl] = cluster_exp.get(cl, 0) + x
        cluster_n[cl] = cluster_n.get(cl, 0) + 1
        open_risk += p.qty * max(prices[p.symbol] - p.stop, 0) if p.stop < p.entry else 0
    held, out = {p.symbol for p in positions}, []
    for pl in sorted(plans, key=lambda x: -x.conviction):
        cl = uni[pl.symbol]["cluster"]
        if pl.symbol in held or cluster_n.get(cl, 0) >= k["max_per_cluster"]:
            continue
        per_share = pl.limit - pl.stop
        scale = np.clip(0.5 + (pl.conviction - 0.55) / 0.3 * 0.5, 0.5, 1.0) * throttle
        if pl.regime != "trend":
            scale *= 0.5
        want = equity * k["risk_per_trade"] * scale
        room = min(k["max_weight"] * equity, k["max_gross"] * equity - gross,
                   k["max_cluster_weight"] * equity - cluster_exp.get(cl, 0))
        qty = int(max(0, min(want / per_share, (k["max_open_risk"] * equity - open_risk) / per_share,
                             room / (pl.limit * lev(pl.symbol)))))
        if qty < 1 or qty * per_share < 0.25 * want:
            continue  # leftovers too small to matter
        pl.qty = qty
        x = qty * pl.limit * lev(pl.symbol)
        gross += x
        open_risk += qty * per_share
        cluster_exp[cl] = cluster_exp.get(cl, 0) + x
        cluster_n[cl] = cluster_n.get(cl, 0) + 1
        out.append(pl)
    return out


def manage(pos, r, cfg):
    """After each close: ratchet the stop, and return an exit reason or None."""
    s = cfg["strategy"]
    pos.bars += 1
    pos.high = max(pos.high, r["close"])
    now_r = (r["close"] - pos.entry) / pos.risk
    best_r = (pos.high - pos.entry) / pos.risk
    stop = pos.stop
    if best_r >= s["breakeven_r"]:
        stop = max(stop, pos.entry)
    if best_r >= s["trail_start_r"]:
        stop = max(stop, pos.high - s["trail_atr"] * r["atr"])
    pos.stop = round(stop, 2)
    if r["close"] <= pos.stop:
        return "stop"
    if r["close"] >= pos.target:
        return "target"
    if np.isfinite(r["dte"]) and r["dte"] <= s["earnings_exit_days"] and now_r < 2:
        return "earnings"
    if pos.bars >= s["time_stop_bars"] and best_r < 0.5:
        return "time"
    if pos.bars >= s["max_hold_bars"]:
        return "max_hold"
    return None
