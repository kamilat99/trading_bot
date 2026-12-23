import argparse
import copy
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import pandas as pd

from . import backtest as B, live, pipeline
from .strategy import allocate, make_plan


def fmt(d):
    pct = {"total", "cagr", "max_dd", "win_rate"}
    return "  ".join(f"{k} {v:.1%}" if k in pct else f"{k} {v:.2f}" if isinstance(v, float) else f"{k} {v}"
                     for k, v in d.items())


def cmd_backtest(cfg, a):
    feats = pipeline.build(cfg)
    curve, t = B.run(feats, cfg, a.start, a.end)
    print("BOT       ", fmt(B.curve_stats(curve.equity)), f" avg_exposure {curve.exposure.mean():.0%}")
    print("SPY hold  ", fmt(B.curve_stats(B.buy_hold(feats["SPY"], curve.index))))
    print("Trades    ", fmt(B.trade_stats(t)))
    if t.empty:
        return
    t["year"] = pd.to_datetime(t.exit_date).dt.year
    for key in ("year", "symbol", "setup", "why"):
        g = t.groupby(key).agg(trades=("r", "size"), win=("r", lambda x: (x > 0).mean()),
                               avg_r=("r", "mean"), sum_r=("r", "sum"), pnl=("pnl", "sum"))
        print(f"\n{g.round(2).to_string()}")
    out = Path("reports")
    out.mkdir(exist_ok=True)
    t.to_csv(out / "trades.csv", index=False)
    curve.to_csv(out / "equity.csv")
    print("\nWrote reports/trades.csv and reports/equity.csv")


def _variant(job):
    name, feats, cfg, start, end = job
    curve, t = B.run(feats, cfg, start, end)
    s, x = B.curve_stats(curve.equity), B.trade_stats(t)
    return {"variant": name, **{k: s[k] for k in ("cagr", "sharpe", "max_dd")},
            **{k: x.get(k) for k in ("trades", "win_rate", "payoff", "expectancy_r")}}


def cmd_robust(cfg, a):
    """Does the result survive other settings, fewer symbols, and a random-entry control?"""
    feats = pipeline.build(cfg)
    etfs = {s: f for s, f in feats.items() if cfg["universe"][s]["kind"] == "etf"}
    jobs = [("base", feats, cfg), ("ETFs only", etfs, cfg),
            ("neutral fundamentals", {s: f.assign(fund=0.5) for s, f in feats.items()}, cfg)]
    for stop in (0.8, 1.25, 1.75, 2.5):
        for trail in (2.0, 3.0, 4.0):
            c = copy.deepcopy(cfg)
            c["strategy"].update(stop_atr_max=stop, trail_atr=trail)
            jobs.append((f"stop {stop} trail {trail}", feats, c))
    c = copy.deepcopy(cfg)
    c["risk"]["slippage_bps"] = 10
    jobs.append(("slippage 10bps", feats, c))
    jobs += [(f"RANDOM entries #{i}", B.randomize_entries(feats, i), cfg) for i in range(8)]
    with ProcessPoolExecutor() as ex:
        rows = list(ex.map(_variant, [(*j, a.start, a.end) for j in jobs]))
    print(pd.DataFrame(rows).round(3).to_string(index=False))


def cmd_research(cfg, a):
    from . import research as R
    t = R.load(cfg, R.FRESH if a.fresh else R.STOCKS)
    if a.fresh:
        t = t[~t.symbol.isin(R.ETFS)]
    for label, period in (("DEV", R.DEV), ("HOLDOUT", R.HOLDOUT)):
        d, mean = R.study(t, period)
        print(f"\n{label} {period[0]}..{period[1]}: every eligible day averages {mean:+.3f}R")
        print(d.round(3).to_string(index=False))


def cmd_scan(cfg, a):
    feats = pipeline.build(cfg, fresh=True)
    day = feats["SPY"].index[-1]
    print(f"Signals at close of {day.date()}\n")
    now = pd.DataFrame({s: f.iloc[-1][["close", "regime", "setup", "tech", "fund", "dte"]]
                        for s, f in feats.items() if f.index[-1] == day}).T
    now["atr%"] = [100 * feats[s].iloc[-1]["atr"] / feats[s].iloc[-1]["close"] for s in now.index]
    now["$vol_M"] = [feats[s].iloc[-1]["dollar_vol"] / 1e6 for s in now.index]
    print(now.infer_objects().round(2).to_string(), "\n")
    plans = [p for s in now.index if (p := make_plan(s, str(day.date()), feats[s].iloc[-1], cfg))]
    eq = cfg["risk"]["equity"]
    sized = allocate(plans, [], eq, eq, {}, cfg)
    print("\n".join(live.describe(p) for p in sized) or "No trade today.")


def cmd_run(cfg, a):
    from .broker import Alpaca
    api = Alpaca(a.live)
    live.cycle(api, pipeline.build(cfg, fresh=True), cfg, Path("state/live" if a.live else "state/paper"))
    if live.ALERTS:
        raise SystemExit(f"{len(live.ALERTS)} alert(s) need attention")


def cmd_check(cfg, a):
    from . import data
    from .broker import Alpaca
    api = Alpaca()  # always paper
    start = str((pd.Timestamp.now() - pd.Timedelta(days=30)).date())
    px = data.prices("SPY", start, cfg["data"]["source"], fresh=True)["close"].iloc[-1]
    print(f"Price data OK: SPY {px:.2f}")
    live.check(api, px)


def main():
    p = argparse.ArgumentParser(prog="bot")
    p.add_argument("--config", default="config.toml")
    p.add_argument("--source", choices=["yahoo", "alpaca"], help="override [data] source")
    sub = p.add_subparsers(dest="cmd", required=True)
    for name in ("backtest", "robust"):
        q = sub.add_parser(name)
        q.add_argument("--start", default="2015-06-01")
        q.add_argument("--end")
    sub.add_parser("research", help="do entry signals beat a matched control?"
                   ).add_argument("--fresh", action="store_true", help="use the second stock list")
    sub.add_parser("scan", help="today's signals, no orders")
    sub.add_parser("check", help="test the Alpaca paper connection with an order that cannot fill")
    sub.add_parser("run", help="after-close trading cycle (paper by default)"
                   ).add_argument("--live", action="store_true")
    a = p.parse_args()
    cfg = pipeline.load_config(a.config)
    cfg["data"]["source"] = a.source or cfg["data"]["source"]
    globals()[f"cmd_{a.cmd}"](cfg, a)


if __name__ == "__main__":
    main()
