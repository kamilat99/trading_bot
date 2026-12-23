"""Do entry signals beat entering the same symbol on any other eligible day?

Every eligible day is simulated as a trade with the bot's real stop and exit rules.
A signal's edge is its mean R minus the mean R of its control group:
  timing signals     -> same symbol, same year
  selection signals  -> same date, other symbols
t-stats use monthly totals, because trades in the same month are not independent.
Signals are chosen on DEV and then scored once on HOLDOUT.
"""
import sys
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor

import numpy as np
import pandas as pd

from . import data, fundamentals as F
from .strategy import Position, features, manage

DEV = ("2015-06-01", "2020-12-31")
HOLDOUT = ("2021-01-01", "2026-12-31")
# Largest US names by market value around the START of the test (2015), winners and losers alike,
# plus index and sector ETFs. Companies since acquired or delisted are missing.
STOCKS = """AAPL XOM MSFT GOOGL JNJ WFC GE JPM PG PFE CVX VZ META ORCL KO MRK T BAC DIS INTC IBM PM C
CSCO AMZN HD PEP GILD CMCSA V UNH MO QCOM CVS AMGN MCD ABBV MMM BA MDT UNP SLB HON LLY BMY AXP
USB NKE COP SBUX LOW CAT GS MS TXN NFLX F GM AMD NVDA MU TSLA""".split()
# A second, untouched list (next-largest 2015 names) for confirming a locked rule.
FRESH = """ADBE CRM NOW INTU ADP ACN AVGO AMAT LRCX KLAC ADI MCHP HPQ CTSH FI EBAY EA BKNG TJX TGT
COST WMT DG DLTR ROST ORLY AZO YUM CMG MAR HLT CCL RCL DAL UAL LUV AAL FDX UPS NSC CSX DE CMI EMR
ETN ITW PH ROK GD LMT NOC RTX LHX WM ECL SHW APD PPG FCX NEM NUE DOW EOG OXY VLO PSX MPC HAL WMB KMI
DUK SO NEE D AEP EXC SRE AIG MET PRU TRV ALL PGR CB MMC AON BLK SCHW BK STT COF ICE CME SPGI MCO PNC
TFC MA PYPL TMO DHR ABT SYK BSX BDX ISRG ZTS REGN VRTX BIIB CI HUM ELV MCK CAH HCA EW ILMN KMB CL GIS
MDLZ KHC STZ EL PSA SPG AMT CCI EQIX PLD""".split()
ETFS = "SPY QQQ IWM DIA XLF XLK XLE XLV XLI XLY XLP XLU SMH XBI SOXL".split()
SELECTION = {"rs_12_1", "tech_score"}


def add_signals(f, spy, releases):
    """Candidate entries, each knowable at that day's close. Thresholds fixed in advance."""
    c, h, l, v, atr = f["close"], f["high"], f["low"], f["volume"], f["atr"]
    ibs = (c - l) / (h - l).replace(0, np.nan)
    ok = f["regime"].isin(["trend", "range"])
    spy_c = spy["close"].reindex(c.index).ffill()
    spy_rsi = spy["rsi2"].reindex(c.index).ffill()
    react = c.pct_change(2) - spy_c.pct_change(2)
    after = pd.Series(False, index=c.index)     # first close with a full session after the release
    for d in releases:
        i = c.index.searchsorted(pd.Timestamp(d), side="right")
        if i < len(c):
            after.iloc[i] = True
    move = react / (atr.shift(2) / c.shift(2))
    contraction = (h - l).rolling(5).mean() / atr.shift(5)
    s = {
        "breakout (current)": f["setup"] == "breakout",
        "pullback (current)": f["setup"] == "pullback",
        "deep_dip_rsi2<5": ok & (f["rsi2"] < 5),
        "weak_close_ibs<.15": ok & (ibs < 0.15),
        "dip_3_down_closes": ok & (c.diff() < 0).rolling(3).sum().eq(3),
        "market_dip": ok & (spy_rsi < 10),
        "stock_and_market_dip": ok & (f["rsi2"] < 10) & (spy_rsi < 10),
        "near_52w_high": ok & (c > 0.98 * h.rolling(252, min_periods=200).max()),
        "squeeze_breakout": ok & (contraction.shift() < 0.75) & (c > h.rolling(10).max().shift()),
        "volume_thrust": ok & (v > 2 * v.rolling(20).mean().shift()) & (ibs > 0.7) & (c > c.shift()),
        "earnings_drift": ok & after & (move > 1.5) & (ibs > 0.5),
        "rs_12_1": ok & (f["mom_rank"] > 0.8),
        "tech_score": ok & (f["tech_rank"] > 0.8),
    }
    return pd.DataFrame(s).fillna(False).astype(bool)


def outcomes(f, cfg, slip):
    """R multiple of a trade planned at each eligible close (NaN if not eligible or not filled)."""
    s = cfg["strategy"]
    rows = f[["open", "high", "low", "close", "atr", "dte"]].to_dict("records")
    eligible = (f["regime"].isin(["trend", "range", "recovery"])
                & ~(f["dte"] <= s["earnings_entry_days"]) & f["atr"].notna()).to_numpy()
    low4 = f["low"].rolling(4).min().to_numpy()
    out = np.full(len(rows), np.nan)
    for i in np.flatnonzero(eligible[:-1]):
        c, atr = rows[i]["close"], rows[i]["atr"]
        dist = min(max(c - low4[i] + 0.1 * atr, s["stop_atr_min"] * atr), s["stop_atr_max"] * atr)
        limit, stop = c + s["gap_atr"] * atr, c - dist
        b = rows[i + 1]
        if b["low"] > limit:
            continue
        px = min(b["open"], limit) * (1 + slip)
        risk = max(px - stop, 0.25 * (limit - stop))
        p = Position("", 1, px, stop, c + s["target_r_pullback"] * dist, risk, "", high=px)
        x = None
        for j in range(i + 1, len(rows)):
            b = rows[j]
            if x is not None:
                x = b["open"]
            elif b["low"] <= p.stop:
                x = min(b["open"], p.stop)
            elif b["high"] >= p.target and not (j == i + 1 and b["open"] > limit):
                x = max(b["open"], p.target)
            else:
                if manage(p, b, cfg):
                    x = b["close"]  # placeholder: exit happens at the next open
                continue
            out[i] = (x * (1 - slip) - px) / risk
            break
    return out


def _symbol(job):
    sym, f, spy, releases, cfg = job
    sig = add_signals(f, spy, releases)
    sig.insert(0, "r", outcomes(f, cfg, cfg["risk"]["slippage_bps"] / 1e4))
    sig.insert(0, "symbol", sym)
    return sig.rename_axis("date").reset_index().dropna(subset=["r"])


def load(cfg, stocks=STOCKS):
    """One row per possible trade: symbol, date, R, and which signals were on."""
    src, start = cfg["data"]["source"], cfg["data"]["start"]
    names = ETFS + stocks
    with ThreadPoolExecutor(3) as ex:
        def price(s):
            try:
                return data.prices(s, start, src)
            except Exception as e:
                print(f"WARN {s}: no prices ({e})", file=sys.stderr)

        px = {s: p for s, p in zip(names, ex.map(price, names)) if p is not None}
        names, stocks = [s for s in names if s in px], [s for s in stocks if s in px]

        def rel(s):
            try:
                return data.sec_releases(s)
            except Exception as e:
                print(f"WARN {s}: no earnings dates ({e})", file=sys.stderr)
                return []
        data.sec_cik("AAPL")  # warm the ticker cache once before threads share it
        releases = dict(zip(stocks, ex.map(rel, stocks)))
    spy = features(px["SPY"], px["SPY"]["close"])
    feats = {s: features(px[s], px["SPY"]["close"]) for s in names}
    mom = pd.DataFrame({s: px[s]["close"].shift(21) / px[s]["close"].shift(252) - 1 for s in stocks})
    mom, tech = mom.rank(axis=1, pct=True), pd.DataFrame({s: f["tech"] for s, f in feats.items()}).rank(axis=1, pct=True)
    for s, f in feats.items():
        f["mom_rank"] = mom[s] if s in mom else np.nan
        f["tech_rank"] = tech[s]
        f["dte"] = F.days_to_earnings(f.index, releases.get(s, []))
    with ProcessPoolExecutor() as ex:
        return pd.concat(ex.map(_symbol, [(s, f, spy, releases.get(s, []), cfg)
                                          for s, f in feats.items()]), ignore_index=True)


def edge(t, on, by):
    """Mean excess R of rows where `on`, versus their control group, with a monthly t-stat."""
    base = t.groupby(by)["r"].transform("mean")
    x = (t["r"] - base)[on]
    if len(x) < 30:
        return {"n": len(x)}
    m = x.groupby(t["date"][on].dt.to_period("M")).sum()
    return {"n": len(x), "r": t["r"][on].mean(), "edge": x.mean(),
            "t": m.sum() / np.sqrt((m ** 2).sum()), "win": (t["r"][on] > 0).mean()}


def study(t, period, signals=None):
    t = t[(t.date >= period[0]) & (t.date <= period[1])].copy()
    t["year"] = t.date.dt.year
    rows = []
    for s in signals or [c for c in t.columns if c not in ("symbol", "date", "r", "year")]:
        by = ["date"] if s in SELECTION else ["symbol", "year"]
        rows.append({"signal": s, **edge(t, t[s], by)})
    return pd.DataFrame(rows), t["r"].mean()
