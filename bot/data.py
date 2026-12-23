"""Prices (Yahoo or Alpaca) and SEC EDGAR filings, cached on disk."""
import json
import os
import time
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd
import requests

CACHE = Path(".cache")
NY = ZoneInfo("America/New_York")
# SEC asks automated clients to identify themselves; set SEC_USER_AGENT to your own contact.
SEC_UA = os.environ.get("SEC_USER_AGENT", "trading-bot research client")
COLS = ["open", "high", "low", "close", "volume"]


def _get(url, headers=None, params=None, tries=4):
    for i in range(tries):
        r = requests.get(url, headers=headers, params=params, timeout=30)
        if r.status_code == 429 or r.status_code >= 500:
            time.sleep(2 ** i)
            continue
        r.raise_for_status()
        return r.json()
    r.raise_for_status()


def cached_json(name, max_age_h, fetch):
    path = CACHE / f"{name}.json"
    if path.exists() and time.time() - path.stat().st_mtime < max_age_h * 3600:
        return json.loads(path.read_text())
    obj = fetch()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj))
    return obj


def drop_unfinished(df, now=None):
    """Remove today's bar until the session has closed: signals need final closes."""
    now = now or datetime.now(NY)
    if len(df) and df.index[-1].date() == now.date() and (now.hour, now.minute) < (16, 15):
        return df.iloc[:-1]
    return df


def _yahoo(symbol, start):
    j = _get(f"https://query1.finance.yahoo.com/v8/finance/chart/{symbol}",
             headers={"User-Agent": "Mozilla/5.0"},
             params={"interval": "1d", "period1": int(pd.Timestamp(start, tz="UTC").timestamp()),
                     "period2": int(time.time()) + 86400})
    res = j["chart"]["result"][0]
    q = res["indicators"]["quote"][0]
    idx = pd.to_datetime(res["timestamp"], unit="s", utc=True).tz_convert(NY)
    return pd.DataFrame({c: q[c] for c in COLS}, index=idx.normalize().tz_localize(None))


def _alpaca(symbol, start):
    h = {"APCA-API-KEY-ID": os.environ["APCA_API_KEY_ID"],
         "APCA-API-SECRET-KEY": os.environ["APCA_API_SECRET_KEY"]}
    # The free plan may not query SIP data from the last 15 minutes.
    end = (pd.Timestamp.now(tz="UTC") - pd.Timedelta(minutes=16)).strftime("%Y-%m-%dT%H:%M:%SZ")
    rows, token = [], None
    while True:
        p = {"timeframe": "1Day", "start": start, "end": end, "adjustment": "split",
             "feed": "sip", "limit": 10000}
        if token:
            p["page_token"] = token
        j = _get(f"https://data.alpaca.markets/v2/stocks/{symbol}/bars", headers=h, params=p)
        rows += j.get("bars") or []
        token = j.get("next_page_token")
        if not token:
            break
    idx = pd.to_datetime([r["t"] for r in rows], utc=True).tz_convert(NY)
    return pd.DataFrame({c: [r[c[0]] for r in rows] for c in COLS},
                        index=idx.normalize().tz_localize(None))


def prices(symbol, start, source="yahoo", fresh=False):
    """Daily bars adjusted for splits but not dividends, so levels match live quotes."""
    path = CACHE / source / f"{symbol}_{start}.csv"
    if not fresh and path.exists() and time.time() - path.stat().st_mtime < 12 * 3600:
        df = pd.read_csv(path, index_col=0, parse_dates=True)
    else:
        df = {"yahoo": _yahoo, "alpaca": _alpaca}[source](symbol, start)
        df = df.dropna()
        df = drop_unfinished(df[~df.index.duplicated(keep="last")].sort_index())
        path.parent.mkdir(parents=True, exist_ok=True)
        df.to_csv(path)
    return df[df.index >= pd.Timestamp(start)].astype(float)


def _sec(url):
    time.sleep(0.15)  # SEC limit is 10 requests/second
    return _get(url, headers={"User-Agent": SEC_UA})


def sec_cik(symbol):
    tickers = cached_json("sec/tickers", 24 * 7,
                          lambda: _sec("https://www.sec.gov/files/company_tickers.json"))
    cik = next((v["cik_str"] for v in tickers.values() if v["ticker"] == symbol), None)
    if cik is None:
        raise LookupError(f"{symbol} has no SEC CIK")
    return cik


def sec_releases(symbol):
    """Sorted earnings-release dates (8-K item 2.02, "Results of Operations")."""
    def fetch():
        sub = _sec(f"https://data.sec.gov/submissions/CIK{sec_cik(symbol):010d}.json")["filings"]
        parts = [sub["recent"]] + [_sec("https://data.sec.gov/submissions/" + f["name"])
                                   for f in sub.get("files", []) if f["filingTo"] >= "2013"]
        return sorted({d for p in parts for d, form, items in
                       zip(p["filingDate"], p["form"], p["items"])
                       if form == "8-K" and "2.02" in items})
    return cached_json(f"sec/{symbol}_earnings", 12, fetch)


def sec_filings(symbol):
    """(XBRL company facts, earnings-release dates) for a symbol."""
    cik = sec_cik(symbol)
    facts = cached_json(f"sec/{symbol}_facts", 12,
                        lambda: _sec(f"https://data.sec.gov/api/xbrl/companyfacts/CIK{cik:010d}.json"))
    return facts, sec_releases(symbol)
