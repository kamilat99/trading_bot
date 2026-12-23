import copy
from datetime import datetime

import numpy as np
import pandas as pd
import pytest

from bot import backtest as B, fundamentals as F, live, pipeline
from bot.data import NY, drop_unfinished
from bot.strategy import Plan, Position, allocate, manage

CFG = pipeline.load_config()


def fake(seed, n=1200, drift=0.0008, vol=0.018):
    g = np.random.default_rng(seed)
    c = 100 * np.exp(np.cumsum(g.normal(drift, vol, n)))
    o = np.r_[100, c[:-1]] * np.exp(g.normal(0, vol / 3, n))
    hi = np.maximum(o, c) * (1 + abs(g.normal(0, vol / 3, n)))
    lo = np.minimum(o, c) * (1 - abs(g.normal(0, vol / 3, n)))
    return pd.DataFrame({"open": o, "high": hi, "low": lo, "close": c,
                         "volume": 2e7 * np.exp(g.normal(0, .4, n))}, index=pd.bdate_range("2019-01-01", periods=n))


def market(cut=None):
    px = {s: fake(i).iloc[:cut] for i, s in enumerate(["HYG", "IEF", *CFG["universe"]])}
    return pipeline.assemble(px, {}, CFG)


@pytest.fixture(scope="module")
def feats():
    return market()


def test_features_have_no_lookahead(feats):
    for s, f in market(900).items():
        pd.testing.assert_frame_equal(f, feats[s].iloc[:900])


def test_backtest_is_long_only_unlevered_and_adds_up(feats):
    curve, t = B.run(feats, CFG)
    assert len(t) > 20 and (t.qty > 0).all()
    assert curve.exposure.min() >= 0 and curve.exposure.max() < 1.1
    assert curve.equity.iloc[-1] == pytest.approx(CFG["risk"]["equity"] + t.pnl.sum())
    assert (pd.to_datetime(t.exit_date) >= pd.to_datetime(t.entry_date)).all()


def bars(rows):
    """SPY with hand-made bars after a signal bar."""
    base = dict(volume=1e8, atr=2.0, dollar_vol=1e10, regime="trend", setup="", structure=98.0,
                tech=1.0, fund=1.0, dte=np.nan)
    data = [dict(base, open=100, high=101, low=98, close=100, setup="breakout")]
    data += [dict(base, open=o, high=h, low=l, close=c) for o, h, l, c in rows]
    return {"SPY": pd.DataFrame(data, index=pd.bdate_range("2024-01-01", periods=len(data)))}


def test_gap_through_stop_fills_at_open_not_at_stop():
    _, t = B.run(bars([(100, 101, 99.5, 100), (90, 91, 89, 90)]), CFG)
    assert t.exit[0] == pytest.approx(90 * (1 - 3e-4)) and t.r[0] < -3


def test_gap_up_is_not_chased():
    _, t = B.run(bars([(105, 107, 104, 106)]), CFG)
    assert t.empty


def test_stop_wins_when_bar_touches_both():
    _, t = B.run(bars([(100, 200, 90, 150)]), CFG)
    assert t.why[0] == "stop" and t.r[0] < 0


def test_manage_only_raises_stop():
    p = Position("SPY", 10, 100, 98, 120, 2, "x", high=100)
    row = lambda c: {"close": c, "atr": 1.0, "dte": np.nan}
    stops = []
    for c in (101, 103.5, 106, 104, 110, 108):
        manage(p, row(c), CFG)
        stops.append(p.stop)
    assert stops == sorted(stops) and stops[1] == 100 and stops[-1] == 107


def test_earnings_exit():
    p = Position("AMD", 10, 100, 98, 120, 2, "x", high=100)
    assert manage(p, {"close": 101, "atr": 1.0, "dte": 2.0}, CFG) == "earnings"


def plan(sym, limit=100.0, stop=98.0, conv=.9):
    return Plan(sym, "2024-01-01", "breakout", "trend", limit, stop, 120, .9, .9, conv)


def test_allocation_respects_caps():
    eq, k = 100_000, CFG["risk"]
    got = allocate([plan(s) for s in CFG["universe"]], [], eq, eq, {}, CFG)
    lev = lambda p: CFG["universe"][p.symbol].get("leverage", 1)
    x = [p.qty * p.limit * lev(p) for p in got]
    assert got and sum(x) <= eq * k["max_gross"] and max(x) <= eq * k["max_weight"]
    assert sum(p.qty * (p.limit - p.stop) for p in got) <= eq * k["max_open_risk"]
    names = [CFG["universe"][p.symbol]["cluster"] for p in got]
    assert max(map(names.count, names)) <= k["max_per_cluster"]
    # Drawdown cuts size.
    a = allocate([plan("SPY", stop=90)], [], eq, eq, {}, CFG)[0].qty
    b = allocate([plan("SPY", stop=90)], [], eq, eq / .9, {}, CFG)[0].qty
    assert b == pytest.approx(a / 2, abs=1)


def facts():
    def f(s, e, v, filed): return {"start": s, "end": e, "val": v, "filed": filed}
    rows = [f("2023-01-01", "2023-03-31", 100, "2023-05-01"), f("2023-04-01", "2023-06-30", 110, "2023-08-01"),
            f("2023-01-01", "2023-06-30", 210, "2023-08-01"), f("2023-01-01", "2023-09-30", 330, "2023-11-01"),
            f("2023-01-01", "2023-12-31", 460, "2024-02-15"), f("2024-01-01", "2024-03-31", 150, "2024-05-01"),
            f("2023-01-01", "2023-03-31", 999, "2024-05-01")]  # later restatement
    return {"facts": {"us-gaap": {"Revenues": {"units": {"USD": rows}}}}}


def test_quarters_derive_q4_and_keep_first_print():
    q = F.quarters(facts(), F.REVENUE)
    assert q["2023-12-31"] == (130, "2024-02-15")
    assert q["2023-09-30"][0] == 120 and q["2023-03-31"][0] == 100


def test_fundamentals_change_only_after_filing():
    s = F.score_series(facts(), pd.DatetimeIndex(["2024-04-30", "2024-05-01", "2024-05-02"]))
    assert s.iloc[0] == s.iloc[1] == 0.5 and s.iloc[2] > 0.5  # +50% growth known only after 1 May


def test_unfinished_bar_dropped():
    df = pd.DataFrame({"close": [1, 2]}, index=pd.to_datetime(["2024-01-02", "2024-01-03"]))
    assert len(drop_unfinished(df, datetime(2024, 1, 3, 12, 0, tzinfo=NY))) == 1
    assert len(drop_unfinished(df, datetime(2024, 1, 3, 16, 30, tzinfo=NY))) == 2


class FakeBroker:
    def __init__(self, day): self.day, self.pos, self.orders, self.log, self.is_open = day, [], [], [], False
    def clock(self): return {"is_open": self.is_open}
    def calendar(self, a, b): return [{"date": self.day, "close": "16:00"}]
    def positions(self): return self.pos
    def open_orders(self): return list(self.orders)
    def account(self): return {"equity": "100000"}
    def last_exit(self, s): return 95.0
    def entry_filled(self, c): return False
    def cancel(self, i): self.log.append(("cancel", i))
    def move_stop(self, i, p): self.log.append(("move", i, p))
    def stop_sell(self, s, q, p): self.log.append(("stop", s, q, p))
    def market_sell(self, s, q): self.log.append(("sell", s, q))
    def bracket_buy(self, pl, cid):
        self.log.append(("buy", pl.symbol))
        self.orders.append({"id": "e", "symbol": pl.symbol, "side": "buy", "type": "limit", "client_order_id": cid})


def go(api, f, tmp):
    now = datetime.fromisoformat(api.day + "T17:00").replace(tzinfo=NY)
    return live.cycle(api, f, CFG, tmp, now, sleep=lambda s: None)


def test_live_cycle(tmp_path):
    f = bars([(100, 101, 99.5, 100), (103, 105, 102, 104.5)])
    d = [str(x.date()) for x in f["SPY"].index]
    at = lambda i: {"SPY": f["SPY"].iloc[:i + 1]}
    api = FakeBroker(d[0])
    assert len(go(api, at(0), tmp_path)) == 1
    assert go(api, at(0), tmp_path) == []          # rerun is idempotent
    assert [x[0] for x in api.log] == ["buy"]
    # Filled, but the broker holds no stop -> protection is restored.
    qty = live.load_state(tmp_path / "state.json")["pending"]["SPY"]["qty"]
    mine = {"symbol": "SPY", "qty": str(qty), "avg_entry_price": "100", "current_price": "100", "market_value": "1"}
    other = {**mine, "symbol": "AMD"}
    api.day, api.orders, api.pos, api.log = d[1], [], [mine, other], []
    go(api, at(1), tmp_path)
    assert api.log == [("stop", "SPY", qty, 97.8)]  # the user's own AMD is untouched
    # +2R close -> stop raised to breakeven.
    api.day, api.log = d[2], []
    api.orders = [{"id": "s1", "symbol": "SPY", "side": "sell", "type": "stop", "stop_price": "97.8"}]
    go(api, at(2), tmp_path)
    assert api.log == [("move", "s1", 100)]


def test_live_refuses_stale_data_and_open_market(tmp_path):
    f = bars([])
    api = FakeBroker("2024-01-05")
    assert go(api, f, tmp_path) == [] and api.log == []
    api.is_open = True
    with pytest.raises(SystemExit):
        go(api, f, tmp_path)


def test_research_edge_is_measured_against_control():
    from bot import research as R
    g = np.random.default_rng(1)
    n = 6000
    t = pd.DataFrame({"symbol": g.choice(["A", "B"], n), "date": g.choice(pd.bdate_range("2016-01-01", periods=1000), n),
                      "good": g.random(n) < .2, "noise": g.random(n) < .2})
    t["year"] = t.date.dt.year
    # A is simply a better stock; only "good" days add anything beyond that.
    t["r"] = g.normal(0, 1, n) + (t.symbol == "A") * 1.0 + t.good * 0.5
    t["is_a"] = t.symbol == "A"
    e = {k: R.edge(t, t[k], ["symbol", "year"]) for k in ("good", "noise", "is_a")}
    assert e["good"]["edge"] == pytest.approx(0.4, abs=0.08) and e["good"]["t"] > 5
    assert abs(e["noise"]["t"]) < 3 and abs(e["is_a"]["edge"]) < 1e-9


@pytest.mark.parametrize("leg_visible", [True, False])
def test_connection_check_always_cancels_its_order(leg_visible):
    class Api(FakeBroker):
        def account(self): return {"status": "ACTIVE", "equity": "100000"}
        def bracket_buy(self, pl, cid):
            assert pl.stop < pl.limit < pl.target < 500 and pl.qty == 1
            legs = [{"id": "s", "side": "sell", "type": "stop", "status": "held"}] if leg_visible else []
            self.orders = [{"id": "e", "side": "buy", "type": "limit", "status": "new"}, *legs]
            return {"id": "e", "legs": legs}
        def cancel(self, i): self.orders = []; self.log.append(i)
    api = Api("2024-01-02")
    if leg_visible:
        live.check(api, 500, sleep=lambda s: None)
    else:
        with pytest.raises(SystemExit):
            live.check(api, 500, sleep=lambda s: None)
    assert api.log == ["e"]
