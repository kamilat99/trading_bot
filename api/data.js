// Read-only view of the Alpaca PAPER account. Only GET requests are ever made.
const crypto = require("node:crypto");
const { summarize } = require("./_summary");

const PAPER = "https://paper-api.alpaca.markets", DATA = "https://data.alpaca.markets";
const NEEDED = ["APCA_API_KEY_ID", "APCA_API_SECRET_KEY", "DASHBOARD_PASSWORD"];
const hash = (s) => crypto.createHash("sha256").update(s).digest();

async function get(url) {
  const r = await fetch(url, { headers: { "APCA-API-KEY-ID": process.env.APCA_API_KEY_ID.trim(),
    "APCA-API-SECRET-KEY": process.env.APCA_API_SECRET_KEY.trim() }, signal: AbortSignal.timeout(8000) });
  if (!r.ok) throw Object.assign(new Error(`Alpaca returned ${r.status}`), { status: r.status });
  return r.json();
}

module.exports = async (req, res) => {
  res.setHeader("Cache-Control", "no-store");
  if (req.method !== "GET") return res.status(405).json({ error: "Read only" });
  const missing = NEEDED.filter((k) => !process.env[k]);
  if (missing.length) return res.status(503).json({ missing });
  if (process.env.DASHBOARD_PASSWORD.length < 12)
    return res.status(503).json({ error: "DASHBOARD_PASSWORD must be at least 12 characters." });
  const given = (req.headers.authorization || "").replace(/^Bearer /, "");
  // Sent URI-encoded so any character survives the header.
  let pw = "";
  try { pw = decodeURIComponent(given); } catch { /* treated as wrong */ }
  if (!crypto.timingSafeEqual(hash(pw), hash(process.env.DASHBOARD_PASSWORD)))
    return res.status(401).json({ error: "Wrong password" });
  try {
    const [account, positions, orders, history, clock] = await Promise.all([
      get(`${PAPER}/v2/account`), get(`${PAPER}/v2/positions`),
      get(`${PAPER}/v2/orders?status=all&limit=500&nested=true`),
      get(`${PAPER}/v2/account/portfolio/history?period=1A&timeframe=1D`), get(`${PAPER}/v2/clock`)]);
    const i = (history.equity || []).findIndex((e) => e > 0);
    let spyBars = [];
    if (i >= 0) {
      const start = new Date(history.timestamp[i] * 1000 - 5 * 864e5).toISOString().slice(0, 10);
      // The comparison line is optional; the page still works without it.
      spyBars = await get(`${DATA}/v2/stocks/SPY/bars?timeframe=1Day&adjustment=all&feed=iex&limit=1000&start=${start}`)
        .then((x) => x.bars || [], () => []);
    }
    return res.status(200).json(summarize({ account, positions, orders, history, spyBars, clock }));
  } catch (e) {
    const denied = e.status === 401 || e.status === 403;
    return res.status(502).json({ error: denied ? "Alpaca rejected the keys. Check they are PAPER account keys."
      : `Could not reach Alpaca (${e.message}).` });
  }
};
