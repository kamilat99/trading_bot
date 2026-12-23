// Pure functions that turn Alpaca responses into what the page shows.
const WORKING = new Set(["new", "accepted", "held", "partially_filled", "pending_new", "accepted_for_bidding"]);
const num = (x) => (x === null || x === undefined || x === "" ? null : Number(x));

function flatten(orders) {
  const byId = new Map();
  for (const o of orders) for (const x of [o, ...(o.legs || [])]) byId.set(x.id, x);
  return [...byId.values()];
}

// Match each sell against the average cost of the shares held at that moment.
function roundTrips(flat) {
  const held = {}, out = [];
  const fills = flat.filter((o) => o.filled_at && num(o.filled_qty) > 0)
    .sort((a, b) => (a.filled_at < b.filled_at ? -1 : 1));
  for (const o of fills) {
    const qty = num(o.filled_qty), price = num(o.filled_avg_price);
    const h = held[o.symbol] || (held[o.symbol] = { qty: 0, cost: 0, since: null });
    if (o.side === "buy") {
      if (h.qty === 0) h.since = o.filled_at;
      h.qty += qty;
      h.cost += qty * price;
      continue;
    }
    const n = Math.min(qty, h.qty);
    if (n <= 0) continue; // bought before the window we loaded
    const entry = h.cost / h.qty;
    out.push({ symbol: o.symbol, qty: n, entry, exit: price, opened: h.since, closed: o.filled_at,
      pnl: n * (price - entry), pct: price / entry - 1 });
    h.qty -= n;
    h.cost -= n * entry;
  }
  return out.reverse();
}

// Percent return of the account and of SPY from the same first day.
function curve(history, spyBars) {
  const days = (history.timestamp || [])
    .map((t, i) => ({ date: new Date(t * 1000).toISOString().slice(0, 10), equity: num(history.equity[i]) }))
    .filter((d) => d.equity > 0);
  if (!days.length) return [];
  const spy = new Map((spyBars || []).map((b) => [b.t.slice(0, 10), b.c]));
  let last = null, base = null;
  return days.map((d) => {
    last = spy.get(d.date) ?? last;
    base = base ?? last;
    return { ...d, bot: d.equity / days[0].equity - 1, spy: last && base ? last / base - 1 : null };
  });
}

function summarize({ account, positions, orders, history, spyBars, clock }) {
  const flat = flatten(orders), working = flat.filter((o) => WORKING.has(o.status));
  const sell = (sym, types, field) => {
    const v = working.filter((o) => o.symbol === sym && o.side === "sell" && types.includes(o.type)).map((o) => num(o[field]));
    return v.length ? Math.max(...v) : null;
  };
  const equity = num(account.equity), lastEquity = num(account.last_equity);
  const trades = roundTrips(flat);
  return {
    updated: new Date().toISOString(),
    marketOpen: Boolean(clock && clock.is_open),
    equity, cash: num(account.cash), dayPnl: equity - lastEquity, dayPct: lastEquity ? equity / lastEquity - 1 : 0,
    curve: curve(history, spyBars),
    positions: positions.map((p) => {
      const price = num(p.current_price), stop = sell(p.symbol, ["stop", "stop_limit", "trailing_stop"], "stop_price");
      return { symbol: p.symbol, qty: num(p.qty), entry: num(p.avg_entry_price), price, value: num(p.market_value),
        pnl: num(p.unrealized_pl), pct: num(p.unrealized_plpc), stop, target: sell(p.symbol, ["limit"], "limit_price"),
        toStop: stop ? stop / price - 1 : null };
    }),
    pending: working.filter((o) => o.side === "buy").map((o) => ({ symbol: o.symbol, qty: num(o.qty),
      limit: num(o.limit_price), submitted: o.submitted_at,
      stop: num((o.legs || []).find((l) => l.type.startsWith("stop"))?.stop_price),
      target: num((o.legs || []).find((l) => l.type === "limit")?.limit_price) })),
    stats: { closed: trades.length, wins: trades.filter((t) => t.pnl > 0).length,
      realized: trades.reduce((s, t) => s + t.pnl, 0) },
    trades: trades.slice(0, 50),
  };
}

module.exports = { summarize, roundTrips, curve };
