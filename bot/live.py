"""One after-close cycle: reconcile, protect, trail/exit, then place tomorrow's entries.

Only positions the bot opened (recorded in the state file) are ever touched.
"""
import csv
import json
import time
from dataclasses import asdict
from datetime import datetime, timedelta
from pathlib import Path

from .data import NY
from .strategy import Plan, Position, allocate, make_plan, manage

PREFIX = "tbot-"
STOPS = ("stop", "stop_limit")
ALERTS = []     # problems a person must look at; `run` exits non-zero if there are any


def alert(msg):
    ALERTS.append(msg)
    print("ALERT", msg)


def check(api, price, sleep=time.sleep):
    """Prove the account and bracket orders work: place one that cannot fill, then cancel it."""
    a = api.account()
    print(f"Account {a['status']}, equity {float(a['equity']):,.2f}, {len(api.positions())} positions")
    if a["status"] != "ACTIVE" or a.get("trading_blocked"):
        raise SystemExit("FAIL: account cannot trade")
    pl = Plan("SPY", "", "check", "", round(price * .5, 2), round(price * .45, 2), round(price * .8, 2), 0, 0, 0, 1)
    parent = api.bracket_buy(pl, f"{PREFIX}check-{int(time.time())}")
    ids = {parent["id"], *(x["id"] for x in parent.get("legs") or [])}
    try:
        sleep(2)
        mine = [o for o in api.open_orders() if o["id"] in ids]
        if not any(o["side"] == "sell" and o["type"] in STOPS for o in mine):
            raise SystemExit(f"FAIL: stop leg not visible: {[(o['type'], o['status']) for o in mine]}")
        print("Bracket order accepted and its stop leg is visible")
    finally:
        api.cancel(parent["id"])
    sleep(2)
    if any(o["id"] in ids for o in api.open_orders()):
        raise SystemExit("FAIL: test order still open, cancel it in the Alpaca dashboard")
    print("Test order cancelled. CHECK PASSED")


def load_state(path):
    raw = json.loads(path.read_text()) if path.exists() else {}
    return {"peak": raw.get("peak", 0.0), "pending": raw.get("pending", {}),
            "positions": raw.get("positions", {}), "managed": raw.get("managed", "")}


def save_state(path, st):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(st, indent=2, default=str))
    tmp.replace(path)


def journal(path, **row):
    path.parent.mkdir(parents=True, exist_ok=True)
    keys = ["date", "event", "symbol", "qty", "price", "stop", "target", "r", "note"]
    new = not path.exists()
    with path.open("a", newline="") as fh:
        w = csv.DictWriter(fh, keys)
        if new:
            w.writeheader()
        w.writerow(row)


def last_session(api, now):
    days = api.calendar(str(now.date() - timedelta(days=10)), str(now.date()))
    done = [x["date"] for x in days
            if x["date"] < str(now.date()) or now.strftime("%H:%M") >= x["close"]]
    return done[-1]


def cycle(api, feats, cfg, state_dir=Path("state/paper"), now=None, sleep=time.sleep):
    now = now or datetime.now(NY)
    path, jr = state_dir / "state.json", state_dir / "journal.csv"
    if api.clock()["is_open"]:
        raise SystemExit("Market is open. Run after the close: signals need final daily bars.")
    st = load_state(path)
    day = str(feats["SPY"].index[-1].date())
    fresh = day == last_session(api, now)
    if not fresh:
        alert(f"price data ends {day}, not the last session: no new entries or stop moves")

    broker = {p["symbol"]: p for p in api.positions()}
    orders = api.open_orders()

    # Entries are good for one session only.
    for o in orders:
        cid = o.get("client_order_id") or ""
        if o["side"] == "buy" and cid.startswith(PREFIX) and not cid.endswith(day):
            api.cancel(o["id"])

    # Newly filled entries become managed positions.
    for sym, pl in list(st["pending"].items()):
        if sym in broker:
            entry = float(broker[sym]["avg_entry_price"])
            risk = max(entry - pl["stop"], 0.25 * (pl["limit"] - pl["stop"]))
            st["positions"][sym] = asdict(Position(
                sym, int(float(broker[sym]["qty"])), entry, pl["stop"], pl["target"], risk,
                pl["date"], pl["setup"], pl["conviction"], 0, entry))
            journal(jr, date=day, event="entry", symbol=sym, qty=broker[sym]["qty"], price=entry,
                    stop=pl["stop"], target=pl["target"], note=pl["setup"])
            del st["pending"][sym]
        elif pl["date"] != day:
            # Not held: either never filled, or filled and stopped out the same session.
            px = api.last_exit(sym) if any_fill(api, sym, pl) else None
            if px:
                journal(jr, date=day, event="exit", symbol=sym, qty=pl["qty"], price=px,
                        note="entered and exited within one session")
            del st["pending"][sym]

    positions = {}
    for sym, raw in list(st["positions"].items()):
        if sym in broker:
            positions[sym] = Position(**raw)
            positions[sym].qty = int(float(broker[sym]["qty"]))
        else:
            px = api.last_exit(sym)
            journal(jr, date=day, event="exit", symbol=sym, qty=raw["qty"], price=px,
                    r=round((px - raw["entry"]) / raw["risk"], 2) if px else "")
            del st["positions"][sym]
    save_state(path, st)

    exiting = set()
    for sym, p in positions.items():
        sells = [o for o in orders if o["symbol"] == sym and o["side"] == "sell"]
        why = None
        if fresh and sym in feats and str(feats[sym].index[-1].date()) == day and st["managed"] != day:
            why = manage(p, feats[sym].iloc[-1], cfg)
        if why:
            exiting.add(sym)
            for o in sells:
                try:
                    api.cancel(o["id"])
                except RuntimeError as e:  # cancelling one leg may already cancel its sibling
                    print("WARN", e)
            sleep(2)
            api.market_sell(sym, p.qty)
            print(f"EXIT {sym}: {why} (sells at next open)")
            journal(jr, date=day, event="exit_order", symbol=sym, qty=p.qty, note=why)
        elif not any(o["type"] == "market" for o in sells):
            stops = [o for o in sells if o["type"] in STOPS]
            if not stops:
                # No protection at the broker (e.g. a partially filled bracket): restore it.
                for o in sells:
                    api.cancel(o["id"])
                if sells:
                    sleep(2)
                try:
                    api.stop_sell(sym, p.qty, p.stop)
                    print(f"PROTECT {sym}: stop {p.stop}")
                except RuntimeError as e:  # keep going: other positions still need managing
                    alert(f"{sym} MAY HAVE NO STOP, check the broker now: {e}")
            for o in stops:
                if p.stop > float(o["stop_price"]) + 0.005:
                    try:
                        api.move_stop(o["id"], p.stop)
                        print(f"TRAIL {sym}: stop {o['stop_price']} -> {p.stop}")
                    except RuntimeError as e:  # the old, lower stop is still working
                        print(f"WARN {sym}: stop not raised: {e}")
        st["positions"][sym] = asdict(p)
        save_state(path, st)
    if fresh:
        st["managed"] = day

    equity = float(api.account()["equity"])
    st["peak"] = max(st["peak"], equity)
    placed = []
    if (state_dir / "HALT").exists():
        print("HALT file present: no new entries")
    elif fresh and not st["pending"]:
        uni = cfg["universe"]
        other = sum(abs(float(x["market_value"])) * uni.get(s, {}).get("leverage", 1)
                    for s, x in broker.items() if s not in positions)
        busy = set(broker) | {o["symbol"] for o in orders}
        plans = [pl for s, f in feats.items() if s not in busy and str(f.index[-1].date()) == day
                 and (pl := make_plan(s, day, f.iloc[-1], cfg))]
        px = {s: float(broker[s]["current_price"]) for s in positions}
        for pl in allocate(plans, list(positions.values()), equity, st["peak"], px, cfg, other):
            # Record intent first: a crash after submission must not orphan a position.
            st["pending"][pl.symbol] = asdict(pl)
            save_state(path, st)
            try:
                api.bracket_buy(pl, f"{PREFIX}{pl.symbol}-{day}")
            except RuntimeError as e:
                print("WARN order rejected:", e)
                del st["pending"][pl.symbol]
                continue
            placed.append(pl)
            print(describe(pl))
    save_state(path, st)
    print(f"{day} equity {equity:,.0f} | {len(positions)} open, {len(exiting)} exiting, "
          f"{len(placed)} new orders")
    return placed


def any_fill(api, sym, pl):
    return api.entry_filled(f"{PREFIX}{sym}-{pl['date']}")


def describe(pl: Plan):
    return (f"BUY {pl.symbol:5} x{pl.qty} limit {pl.limit:.2f} stop {pl.stop:.2f} "
            f"({1 - pl.stop / pl.limit:.1%}) target {pl.target:.2f} R:R {pl.rr:.1f} | {pl.setup}/"
            f"{pl.regime} tech {pl.tech:.2f} fund {pl.fund:.2f} conviction {pl.conviction:.2f}")
