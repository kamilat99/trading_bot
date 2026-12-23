"""Load data and assemble one feature table per symbol."""
import sys
import tomllib

import pandas as pd

from . import data, fundamentals as F, strategy


def load_config(path="config.toml"):
    with open(path, "rb") as fh:
        return tomllib.load(fh)


def build(cfg, fresh=False, warn=lambda m: print("WARN", m, file=sys.stderr)):
    src, start, uni = cfg["data"]["source"], cfg["data"]["start"], cfg["universe"]
    px = {}
    for s in dict.fromkeys(["SPY", "HYG", "IEF", *uni]):
        try:
            px[s] = data.prices(s, uni.get(s, {}).get("start", start), src, fresh)
        except Exception as e:
            if s in ("SPY", "HYG", "IEF"):
                raise
            warn(f"{s}: no prices, skipped ({e})")
    sec = {}
    companies = {s for s, m in uni.items() if m["kind"] == "stock"}
    companies |= {b for m in uni.values() for b in m.get("basket", [])}
    for s in sorted(companies):
        try:
            sec[s] = data.sec_filings(s)
        except Exception as e:
            warn(f"{s}: no SEC data, fundamentals neutral ({e})")
    return assemble(px, sec, cfg)


def assemble(px, sec, cfg):
    spy = px["SPY"]
    macro = F.macro_score(spy, px["HYG"], px["IEF"])
    company = {s: F.score_series(facts, spy.index) for s, (facts, _) in sec.items()}
    out = {}
    for s, meta in cfg["universe"].items():
        if s not in px:
            continue
        f = strategy.features(px[s], spy["close"])
        m = macro.reindex(f.index).ffill().fillna(0.5)
        names = [s] if meta["kind"] == "stock" else meta.get("basket", [])
        have = [company[n] for n in names if n in company]
        w = 0.7 if meta["kind"] == "stock" else 0.5
        if have:
            own = pd.concat(have, axis=1).mean(axis=1).reindex(f.index).ffill().fillna(0.5)
            f["fund"] = w * own + (1 - w) * m
        else:
            f["fund"] = m if meta["kind"] == "etf" else w * 0.5 + (1 - w) * m
        releases = sec[s][1] if s in sec and meta["kind"] == "stock" else []
        f["dte"] = F.days_to_earnings(f.index, releases, meta.get("earnings", []))
        out[s] = f
    return out
