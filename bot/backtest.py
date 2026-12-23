"""Event-driven daily backtest. Signal at the close, order works the next session only."""
import numpy as np
import pandas as pd

from .strategy import Position, allocate, make_plan, manage


def run(feats, cfg, start=None, end=None):
    slip = cfg["risk"]["slippage_bps"] / 1e4
    rows = {s: f.to_dict("index") for s, f in feats.items()}
    dates = [d for d in feats["SPY"].index
             if (start is None or d >= pd.Timestamp(start)) and (end is None or d <= pd.Timestamp(end))]
    cash = peak = float(cfg["risk"]["equity"])
    pos, orders, exits, last = {}, [], {}, {}
    trades, curve = [], []

    def close(p, price, d, why):
        nonlocal cash
        price *= 1 - slip
        cash += p.qty * price
        del pos[p.symbol]
        trades.append({"symbol": p.symbol, "setup": p.setup, "entry_date": p.date, "exit_date": d,
                       "entry": p.entry, "exit": price, "qty": p.qty, "risk": p.risk,
                       "r": (price - p.entry) / p.risk, "pnl": p.qty * (price - p.entry),
                       "why": why, "conviction": p.conviction})

    for d in dates:
        bars = {s: r[d] for s, r in rows.items() if d in r}
        for s in list(exits):
            if s in bars and s in pos:
                close(pos[s], bars[s]["open"], d, exits[s])
                del exits[s]
        filled_at_limit = set()
        for pl in orders:
            b = bars.get(pl.symbol)
            if b is None or b["low"] > pl.limit:
                continue  # gapped away: no chase
            raw = min(b["open"], pl.limit)
            if b["open"] > pl.limit:
                filled_at_limit.add(pl.symbol)
            px = raw * (1 + slip)
            cash -= pl.qty * px
            # If it opens at/below the stop the real order still fills, then stops at once.
            risk = max(px - pl.stop, 0.25 * (pl.limit - pl.stop))
            pos[pl.symbol] = Position(pl.symbol, pl.qty, px, pl.stop, pl.target, risk, d, pl.setup,
                                      pl.conviction, 0, px)
        orders = []
        for s, p in list(pos.items()):
            b = bars.get(s)
            if b is None:
                continue
            # Stop first whenever a bar touches both levels; gaps fill at the open.
            if b["low"] <= p.stop:
                close(p, min(b["open"], p.stop), d, "stop")
            elif b["high"] >= p.target and s not in filled_at_limit:
                close(p, max(b["open"], p.target), d, "target")
        last.update({s: b["close"] for s, b in bars.items()})
        for s, p in pos.items():
            if s in bars:
                why = manage(p, bars[s], cfg)
                if why:
                    exits[s] = why
        gross = sum(p.qty * last[s] for s, p in pos.items())
        equity = cash + gross
        peak = max(peak, equity)
        curve.append((d, equity, gross / equity))
        plans = [pl for s, b in bars.items() if s not in pos and (pl := make_plan(s, d, b, cfg))]
        orders = allocate(plans, list(pos.values()), equity, peak, last, cfg)
    for p in list(pos.values()):
        close(p, last[p.symbol], dates[-1], "end")
    curve = pd.DataFrame(curve, columns=["date", "equity", "exposure"]).set_index("date")
    curve.iloc[-1, 0] = cash
    return curve, pd.DataFrame(trades)


def curve_stats(eq):
    ret = eq.pct_change().dropna()
    years = max((eq.index[-1] - eq.index[0]).days / 365.25, 1e-9)
    sd = ret.std()
    return {"total": eq.iloc[-1] / eq.iloc[0] - 1, "cagr": (eq.iloc[-1] / eq.iloc[0]) ** (1 / years) - 1,
            "sharpe": ret.mean() / sd * np.sqrt(252) if sd > 0 else 0.0,
            "max_dd": (eq / eq.cummax() - 1).min()}


def trade_stats(t):
    if t.empty:
        return {"trades": 0}
    w, l = t[t.pnl > 0], t[t.pnl <= 0]
    aw, al = w.r.mean() if len(w) else 0.0, -l.r.mean() if len(l) else 0.0
    return {"trades": len(t), "win_rate": len(w) / len(t), "avg_win_r": aw, "avg_loss_r": al,
            "payoff": aw / al if al else float("nan"), "expectancy_r": t.r.mean(),
            "profit_factor": w.pnl.sum() / -l.pnl.sum() if len(l) and l.pnl.sum() else float("nan"),
            "worst_r": t.r.min(), "best_r": t.r.max()}


def buy_hold(f, index):
    return f["close"].reindex(index).ffill().dropna()


def randomize_entries(feats, seed):
    """Control group: same number of entries per symbol on random trend/range days,
    with identical stops, exits and sizing. A useful signal must beat this."""
    g, out = np.random.default_rng(seed), {}
    for s, f in feats.items():
        ok = np.flatnonzero(f["regime"].isin(["trend", "range"]))
        pick = g.choice(ok, min(int((f["setup"] != "").sum()), len(ok)), replace=False)
        setup = np.full(len(f), "", dtype=object)
        setup[pick] = "pullback"
        out[s] = f.assign(setup=setup, structure=f["low"].rolling(4).min())
    return out
