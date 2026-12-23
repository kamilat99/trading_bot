const test = require("node:test"), assert = require("node:assert");
const { roundTrips, curve, summarize } = require("../api/_summary");
const handler = require("../api/data");

const fill = (id, side, qty, price, at, extra) => ({ id, symbol: "AMD", side, type: "limit", status: "filled", qty, filled_qty: qty, filled_avg_price: price, filled_at: at, ...extra });

test("round trips use average cost and ignore sells without a known buy", () => {
  const t = roundTrips([fill("0", "sell", "5", "9", "2025-12-01"), fill("1", "buy", "10", "100", "2026-01-02"),
    fill("2", "buy", "10", "110", "2026-01-03"), fill("3", "sell", "20", "126", "2026-01-09")]);
  assert.equal(t.length, 1);
  assert.equal(t[0].pnl, 420);
});

test("curve skips days before funding and carries SPY over gaps", () => {
  const ts = ["2026-01-01", "2026-01-02", "2026-01-05"].map((d) => Date.parse(d) / 1000);
  const c = curve({ timestamp: ts, equity: [0, 1000, 1100] }, [{ t: "2026-01-02T05:00:00Z", c: 500 }]);
  assert.equal(c.length, 2);
  assert.ok(Math.abs(c[1].bot - 0.1) < 1e-9);
  assert.equal(c[1].spy, 0);
});

test("held bracket stop is shown; a missing stop is null", () => {
  const order = fill("p", "buy", "10", "100", "2026-01-02", { legs: [
    { id: "s", symbol: "AMD", side: "sell", type: "stop", status: "held", stop_price: "95" },
    { id: "t", symbol: "AMD", side: "sell", type: "limit", status: "new", limit_price: "125" }] });
  const pos = (symbol) => ({ symbol, qty: "10", avg_entry_price: "100", current_price: "100", market_value: "1000", unrealized_pl: "0", unrealized_plpc: "0" });
  const s = summarize({ account: { equity: "1000", last_equity: "1000", cash: "0" }, positions: [pos("AMD"), pos("MU")], orders: [order], history: {}, clock: {} });
  assert.deepEqual([s.positions[0].stop, s.positions[0].target, s.positions[1].stop], [95, 125, null]);
});

async function call(env, auth, method = "GET") {
  const names = ["APCA_API_KEY_ID", "APCA_API_SECRET_KEY", "DASHBOARD_PASSWORD"];
  names.forEach((k) => delete process.env[k]);
  Object.assign(process.env, env);
  const out = {};
  const res = { setHeader() {}, status(c) { out.code = c; return this; }, json(b) { out.body = b; return this; } };
  await handler({ method, headers: auth ? { authorization: "Bearer " + encodeURIComponent(auth) } : {} }, res);
  return out;
}

test("the API needs configuration and the right password, and never leaks keys", async () => {
  const env = { APCA_API_KEY_ID: "id", APCA_API_SECRET_KEY: "topsecret", DASHBOARD_PASSWORD: "correct hörse" };
  assert.deepEqual((await call({})).body.missing.length, 3);
  assert.equal((await call({ ...env, DASHBOARD_PASSWORD: "short" }, "short")).code, 503);
  let hits = 0;
  global.fetch = async () => { hits++; return { ok: false, status: 401 }; };
  assert.equal((await call(env)).code, 401);
  assert.equal((await call(env, "nope")).code, 401);
  assert.equal((await call(env, "correct hörse", "POST")).code, 405);
  assert.equal(hits, 0);
  const r = await call(env, "correct hörse");
  assert.equal(r.code, 502);
  assert.ok(!JSON.stringify(r.body).includes("topsecret"));
});
