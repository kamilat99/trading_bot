"""Point-in-time fundamental score (0..1, 0.5 = neutral/unknown) from SEC XBRL facts.

Every number is keyed by the date it was FILED, so a backtest never sees a
quarter before the market did.
"""
import bisect

import numpy as np
import pandas as pd

REVENUE = ["RevenueFromContractWithCustomerExcludingAssessedTax", "Revenues", "SalesRevenueNet",
           "RevenueFromContractWithCustomerIncludingAssessedTax", "Revenue"]
OP_INCOME = ["OperatingIncomeLoss", "ProfitLossFromOperatingActivities"]
NET_INCOME = ["NetIncomeLoss", "ProfitLoss"]
OP_CASH = ["NetCashProvidedByUsedInOperatingActivities",
           "NetCashProvidedByUsedInOperatingActivitiesContinuingOperations"]
SHARES = ["WeightedAverageNumberOfDilutedSharesOutstanding"]


def _durations(facts, tags, unit):
    """{(start, end): (value, first filed date)}; earlier tags win on conflict."""
    out = {}
    for tag in tags:
        got = {}
        for taxonomy in ("us-gaap", "ifrs-full"):
            node = facts.get("facts", {}).get(taxonomy, {}).get(tag)
            for f in (node or {}).get("units", {}).get(unit, []):
                k = (f.get("start"), f["end"])
                if k[0] and (k not in got or f["filed"] < got[k][1]):
                    got[k] = (float(f["val"]), f["filed"])
        for k, v in got.items():
            out.setdefault(k, v)
    return out


def quarters(facts, tags, unit="USD"):
    """Quarterly values by period end. Q4 and cash-flow quarters are only reported
    year-to-date, so difference consecutive periods that share a start date."""
    by_start = {}
    for (s, e), (v, filed) in _durations(facts, tags, unit).items():
        by_start.setdefault(s, []).append((e, v, filed))
    q = {}
    for s, items in by_start.items():
        prev_end, prev_val, prev_filed = s, 0.0, ""
        for e, v, filed in sorted(items):
            if 75 <= (pd.Timestamp(e) - pd.Timestamp(prev_end)).days <= 105:
                known = max(filed, prev_filed)
                if e not in q or known < q[e][1]:
                    q[e] = (v - prev_val, known)
            prev_end, prev_val, prev_filed = e, v, filed
    return q


def _ramp(x, lo, hi):
    return float(np.clip((x - lo) / (hi - lo), 0, 1))


def score_asof(q, date):
    """q = dict of quarterly series; only entries filed strictly before `date` are used."""
    def known(name):
        return pd.Series({pd.Timestamp(e): v for e, (v, f) in q[name].items() if f < date},
                         dtype=float).sort_index()

    def yoy(s, k=1):
        """Growth of the k-th latest quarter versus the same quarter a year earlier."""
        if len(s) < k:
            return None
        end = s.index[-k]
        base = s[abs((s.index - (end - pd.Timedelta(days=365))).days) <= 20]
        return s.iloc[-k] / base.iloc[-1] - 1 if len(base) and base.iloc[-1] > 0 else None

    rev, op, ni, cash, sh = (known(n) for n in ("rev", "op", "ni", "cash", "shares"))
    if rev.empty or (pd.Timestamp(date) - rev.index[-1]).days > 270:
        return 0.5  # nothing usable, or stale
    parts = []
    g1, g2 = yoy(rev, 1), yoy(rev, 2)
    if g1 is not None:
        parts += [_ramp(g1, -0.10, 0.30)] * 2                    # growth, double weight
        if g2 is not None:
            parts.append(_ramp(g1 - g2, -0.10, 0.10))            # acceleration
    m = (op / rev).dropna()
    if len(m):
        parts.append(_ramp(m.iloc[-1], -0.10, 0.25))             # operating margin
    if len(m) >= 5:
        parts.append(_ramp(m.iloc[-1] - m.iloc[-5], -0.05, 0.05))  # margin trend
    if len(ni):
        parts.append(1.0 if ni.iloc[-4:].sum() > 0 else 0.0)
    if len(cash):
        parts.append(1.0 if cash.iloc[-4:].sum() > 0 else 0.0)
    ds = yoy(sh)
    # A >40% jump is almost always an unadjusted split, not dilution.
    if ds is not None and abs(ds) < 0.4:
        parts.append(1 - _ramp(ds, 0.0, 0.10))
    # Few data points -> pull toward neutral.
    conf = min(len(parts) / 6, 1.0)
    return 0.5 + conf * (float(np.mean(parts)) - 0.5) if parts else 0.5


def score_series(facts, index):
    q = {"rev": quarters(facts, REVENUE), "op": quarters(facts, OP_INCOME),
         "ni": quarters(facts, NET_INCOME), "cash": quarters(facts, OP_CASH),
         "shares": {e: (v, f) for (s, e), (v, f) in _durations(facts, SHARES, "shares").items()
                    if 75 <= (pd.Timestamp(e) - pd.Timestamp(s)).days <= 105}}
    filed = sorted({f for d in q.values() for _, f in d.values()})
    memo, out = {}, []
    for d in index:
        ds = d.strftime("%Y-%m-%d")
        # Refresh on each new filing, and monthly so that stale data expires.
        key = (bisect.bisect_left(filed, ds), ds[:7])
        if key not in memo:
            memo[key] = score_asof(q, ds)
        out.append(memo[key])
    return pd.Series(out, index=index, dtype=float)


def days_to_earnings(index, releases, manual=()):
    """Calendar days to the next ESTIMATED release (NaN if unknown).

    Estimate = last year's release + 364 days, which is all that was knowable at
    the time. Dates in `manual` are taken as announced."""
    est = sorted([pd.Timestamp(d) + pd.Timedelta(days=364) for d in releases]
                 + [pd.Timestamp(d) for d in manual])
    out = []
    for d in index:
        i = bisect.bisect_left(est, d)
        out.append((est[i] - d).days if i < len(est) else np.nan)
    return pd.Series(out, index=index, dtype=float)


def macro_score(spy, hyg, ief):
    """Risk appetite from liquid ETFs: index trend, credit versus Treasuries, volatility."""
    c = spy["close"]
    credit = (hyg["close"] / ief["close"]).reindex(c.index).ffill()
    vol = c.pct_change().rolling(20).std()
    parts = pd.DataFrame({
        "trend": (c > c.rolling(200).mean()).astype(float),
        "slope": (c.rolling(50).mean().diff(10) > 0).astype(float),
        "credit": (credit > credit.rolling(50).mean()).astype(float),
        "calm": 1 - vol.rolling(252, min_periods=60).rank(pct=True),
    })
    return parts.mean(axis=1).where(c.rolling(200).mean().notna(), 0.5)
