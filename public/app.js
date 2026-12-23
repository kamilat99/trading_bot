"use strict";
const $ = (id) => document.getElementById(id);
const el = (tag, cls, text) => { const e = document.createElement(tag); if (cls) e.className = cls; if (text !== undefined) e.textContent = text; return e; };
const svg = (tag, attrs, text) => { const e = document.createElementNS("http://www.w3.org/2000/svg", tag); for (const k in attrs) e.setAttribute(k, attrs[k]); if (text !== undefined) e.textContent = text; return e; };
const usd = (x, d = 2) => x == null ? "–" : x.toLocaleString("en-US", { style: "currency", currency: "USD", minimumFractionDigits: d, maximumFractionDigits: d });
const signed = (x, d) => (x > 0 ? "+" : "") + usd(x, d);
const pct = (x, d = 1) => x == null ? "–" : (x > 0 ? "+" : "") + (x * 100).toFixed(d) + "%";
const day = (s) => new Date(s.length === 10 ? s + "T12:00" : s).toLocaleDateString("en-US", { month: "short", day: "numeric", year: "numeric" });
const tone = (x) => x > 0 ? "up" : x < 0 ? "down" : "";
const KEY = "dashboard-password";
let current = null;

function notice(text) { $("notice").hidden = !text; $("notice").textContent = text || ""; }

function show(view) {
  $("gate").hidden = view === "app";
  $("app").hidden = view !== "app";
  $("login").hidden = view === "setup";
  $("setup").hidden = view !== "setup";
  $("refresh").hidden = $("signout").hidden = view !== "app";
  if (view !== "app") $("updated").textContent = "";
}

async function load() {
  const pw = sessionStorage.getItem(KEY) || "";
  let r, body;
  $("refresh").disabled = true;
  try {
    r = await fetch("/api/data", { headers: { Authorization: "Bearer " + encodeURIComponent(pw) } });
    body = await r.json();
  } catch {
    notice("Could not reach the server. Check your connection and refresh.");
    if (!current) show("login");
    return;
  } finally { $("refresh").disabled = false; }
  if (r.ok) { notice(""); return render(body); }
  if (body.missing) {
    $("missing").replaceChildren(...body.missing.map((m) => { const li = el("li"); li.append(el("code", "", m)); return li; }));
    notice(""); return show("setup");
  }
  if (r.status === 401) { sessionStorage.removeItem(KEY); notice(pw ? "Wrong password." : ""); return show("login"); }
  notice(body.error || "Something went wrong.");
  if (!current) show("login");
}

function tile(label, value, sub, cls) {
  const t = el("div", "tile");
  t.append(el("div", "l", label), el("div", "v " + (cls || ""), value), el("div", "s", sub));
  return t;
}

function table(box, rows, cols, empty) {
  if (!rows.length) return box.replaceChildren(el("p", "empty", empty));
  const t = el("table"), head = el("tr"), body = el("tbody"), wrap = el("div", "scroll"), th = el("thead");
  cols.forEach(([name]) => head.append(el("th", "", name)));
  rows.forEach((r) => { const tr = el("tr"); cols.forEach(([, f, c]) => tr.append(el("td", c ? c(r) : "", f(r)))); body.append(tr); });
  th.append(head); t.append(th, body); wrap.append(t); wrap.tabIndex = 0;
  box.replaceChildren(wrap);
}

function render(d) {
  current = d;
  show("app");
  $("updated").textContent = `${d.marketOpen ? "Market open" : "Market closed"} · updated ${new Date(d.updated).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })}`;
  const c = d.curve, end = c[c.length - 1], s = d.stats;
  $("tiles").replaceChildren(
    tile("Account value", usd(d.equity, 0), `${usd(d.cash, 0)} cash`),
    tile("Today", signed(d.dayPnl, 0), pct(d.dayPct, 2), tone(d.dayPnl)),
    tile("Since start", end ? pct(end.bot) : "–", end && end.spy != null ? `SPY ${pct(end.spy)}` : "No history yet", end && tone(end.bot)),
    tile("Closed trades", String(s.closed), s.closed ? `${s.wins} won · ${signed(s.realized, 0)}` : "None yet"));
  chart(c);
  table($("positions"), d.positions, [["Symbol", (r) => r.symbol], ["Shares", (r) => r.qty], ["Entry", (r) => usd(r.entry)],
    ["Price", (r) => usd(r.price)], ["Profit", (r) => signed(r.pnl, 0), (r) => tone(r.pnl)], ["%", (r) => pct(r.pct), (r) => tone(r.pct)],
    ["Stop", (r) => r.stop ? usd(r.stop) : "No stop", (r) => r.stop ? "" : "warn"], ["To stop", (r) => pct(r.toStop)],
    ["Target", (r) => usd(r.target)]], "Nothing held right now.");
  table($("pending"), d.pending, [["Symbol", (r) => r.symbol], ["Shares", (r) => r.qty], ["Buy at or below", (r) => usd(r.limit)],
    ["Stop", (r) => usd(r.stop)], ["Target", (r) => usd(r.target)]], "No orders waiting. The bot looks for new trades each weekday after the close.");
  table($("trades"), d.trades, [["Symbol", (r) => r.symbol], ["Opened", (r) => day(r.opened)], ["Closed", (r) => day(r.closed)],
    ["Shares", (r) => r.qty], ["Entry", (r) => usd(r.entry)], ["Exit", (r) => usd(r.exit)], ["Profit", (r) => signed(r.pnl, 0), (r) => tone(r.pnl)],
    ["%", (r) => pct(r.pct), (r) => tone(r.pct)]], "No closed trades yet.");
}

function chart(c) {
  const box = $("chart");
  $("legend").replaceChildren();
  if (c.length < 2) return box.replaceChildren(el("p", "empty", "The chart appears after two days of history."));
  const series = [["bot", "Bot"], ["spy", "SPY"]].filter(([k]) => c.some((p) => p[k] != null));
  series.forEach(([k, n]) => { const x = el("span"); x.append(el("span", "key " + k), n); $("legend").append(x); });
  const W = Math.max(box.clientWidth, 280), H = 260, L = 48, R = 58, T = 12, B = 26;
  const vals = c.flatMap((p) => series.map(([k]) => p[k])).filter((v) => v != null).concat(0);
  const lo0 = Math.min(...vals), hi0 = Math.max(...vals), raw = Math.max(hi0 - lo0, 0.01) / 4;
  const mag = 10 ** Math.floor(Math.log10(raw)), step = [1, 2, 5, 10].map((m) => m * mag).find((m) => m >= raw);
  const lo = Math.floor(lo0 / step) * step, hi = Math.max(Math.ceil(hi0 / step) * step, lo + step);
  const x = (i) => L + (W - L - R) * i / (c.length - 1), y = (v) => T + (H - T - B) * (hi - v) / (hi - lo);
  const g = svg("svg", { viewBox: `0 0 ${W} ${H}`, role: "img", tabindex: 0,
    "aria-label": `Return since start: ${series.map(([k, n]) => `${n} ${pct(c[c.length - 1][k])}`).join(", ")}` });
  for (let v = lo; v <= hi + step / 2; v += step) {
    const zero = Math.abs(v) < step / 2;
    g.append(svg("line", { x1: L, x2: W - R, y1: y(v), y2: y(v), class: zero ? "zero" : "grid" }),
      svg("text", { x: L - 8, y: y(v) + 4, "text-anchor": "end" }, (zero ? 0 : v * 100).toFixed(step < 0.01 ? 1 : 0) + "%"));
  }
  [0, c.length - 1].forEach((i, n) => g.append(svg("text", { x: x(i), y: H - 6, "text-anchor": n ? "end" : "start" }, day(c[i].date))));
  series.slice().reverse().forEach(([k]) => {
    let pen = "M", d = "";
    c.forEach((p, i) => { if (p[k] != null) { d += `${pen}${x(i).toFixed(1)},${y(p[k]).toFixed(1)}`; pen = "L"; } });
    g.append(svg("path", { d, class: "l-" + k }));
  });
  const end = c[c.length - 1], ys = series.map(([k]) => y(end[k]));
  const near = ys.length > 1 && Math.abs(ys[0] - ys[1]) < 16;
  series.forEach(([k, n], i) => { if (!near || !i) g.append(svg("text", { x: W - R + 8, y: ys[i] + 4 }, pct(end[k]))); });
  const hover = svg("g", { visibility: "hidden" }), rule = svg("line", { y1: T, y2: H - B, class: "zero" });
  const dots = series.map(([k]) => svg("circle", { r: 5, class: "d-" + k }));
  hover.append(rule, ...dots); g.append(hover);
  const tip = el("div", "tip"); tip.hidden = true;
  let at = c.length - 1;
  const move = (i) => {
    at = Math.min(Math.max(i, 0), c.length - 1);
    const p = c[at];
    hover.setAttribute("visibility", "visible");
    rule.setAttribute("x1", x(at)); rule.setAttribute("x2", x(at));
    dots.forEach((o, n) => { const v = p[series[n][0]]; o.setAttribute("visibility", v == null ? "hidden" : "inherit"); o.setAttribute("cx", x(at)); o.setAttribute("cy", y(v ?? 0)); });
    tip.replaceChildren(el("div", "", day(p.date)), ...series.map(([k, n]) => { const r = el("div"); r.append(el("span", "key " + k), `${n} ${pct(p[k])}`); return r; }), el("div", "", usd(p.equity, 0)));
    tip.hidden = false;
    const px = x(at) * box.clientWidth / W;
    tip.style.left = (px > box.clientWidth / 2 ? px - tip.offsetWidth - 12 : px + 12) + "px";
  };
  const leave = () => { tip.hidden = true; hover.setAttribute("visibility", "hidden"); };
  g.addEventListener("pointermove", (e) => { const r = g.getBoundingClientRect(); move(Math.round(((e.clientX - r.left) * W / r.width - L) / (W - L - R) * (c.length - 1))); });
  g.addEventListener("pointerleave", leave); g.addEventListener("blur", leave);
  g.addEventListener("focus", () => move(at));
  g.addEventListener("keydown", (e) => { const s = { ArrowLeft: -1, ArrowRight: 1 }[e.key]; if (s) { e.preventDefault(); move(at + s); } });
  box.replaceChildren(g, tip);
}

function sample() {
  let e = 100000, s = 1, seed = 7;
  const rnd = () => (seed = seed * 16807 % 2147483647) / 2147483647 - 0.5;
  const curve = [], d = new Date(Date.now() - 130 * 864e5);
  while (d < Date.now()) {
    if (d.getDay() % 6) { curve.push({ date: d.toISOString().slice(0, 10), equity: e, bot: e / 1e5 - 1, spy: s - 1 }); e *= 1.0004 + rnd() * 0.009; s *= 1.0004 + rnd() * 0.018; }
    d.setDate(d.getDate() + 1);
  }
  const eq = curve[curve.length - 1].equity, prev = curve[curve.length - 2].equity, ago = (n) => new Date(Date.now() - n * 864e5).toISOString();
  return { updated: new Date().toISOString(), marketOpen: false, equity: eq, cash: eq * 0.58, dayPnl: eq - prev, dayPct: eq / prev - 1, curve,
    positions: [{ symbol: "AAA", qty: 60, entry: 200, price: 214, pnl: 840, pct: 0.07, stop: 200, toStop: -0.0654, target: 240 },
      { symbol: "BBB", qty: 110, entry: 150, price: 148.2, pnl: -198, pct: -0.012, stop: 145.5, toStop: -0.0182, target: 172.5 }],
    pending: [{ symbol: "CCC", qty: 40, limit: 310.4, stop: 302.1, target: 349 }],
    stats: { closed: 3, wins: 1, realized: 1010 },
    trades: [{ symbol: "DDD", opened: ago(20), closed: ago(6), qty: 80, entry: 120, exit: 141, pnl: 1680, pct: 0.175 },
      { symbol: "EEE", opened: ago(31), closed: ago(29), qty: 50, entry: 90, exit: 87, pnl: -150, pct: -0.0333 },
      { symbol: "FFF", opened: ago(44), closed: ago(40), qty: 130, entry: 64, exit: 60, pnl: -520, pct: -0.0625 }] };
}

$("login").addEventListener("submit", (e) => { e.preventDefault(); sessionStorage.setItem(KEY, $("pw").value); $("pw").value = ""; load(); });
$("refresh").addEventListener("click", load);
$("signout").addEventListener("click", () => { sessionStorage.removeItem(KEY); current = null; notice(""); load(); });
$("demo").addEventListener("click", () => { render(sample()); $("refresh").hidden = true; notice("Sample data. These numbers and symbols are made up and are not your account."); });
let timer;
addEventListener("resize", () => { clearTimeout(timer); timer = setTimeout(() => current && chart(current.curve), 150); });
load();
