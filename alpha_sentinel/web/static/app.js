"use strict";
const $ = (s, r = document) => r.querySelector(s);
const esc = (x) => String(x ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const NA = '<span class="muted">unavailable</span>';
const num = (x, d = 2) => (x === null || x === undefined || x === "" || Number.isNaN(+x) ? NA : (+x).toLocaleString("en-US", { minimumFractionDigits: d, maximumFractionDigits: d }));
const pct = (x, d = 1) => (x === null || x === undefined ? NA : (100 * x).toFixed(d) + "%");
const signed = (x, d = 2, u = "") => (x === null || x === undefined ? NA : `<span class="${+x > 0 ? "pos" : +x < 0 ? "neg" : ""}">${+x > 0 ? "+" : ""}${(+x).toFixed(d)}${u}</span>`);
const px = (x) => (x === null || x === undefined ? NA : (+x).toLocaleString("en-US", { maximumSignificantDigits: 7 }));
const when = (ms) => (ms ? new Intl.DateTimeFormat("en-GB", { timeZone: "Asia/Karachi", day: "2-digit", month: "short", year: "numeric", hour: "2-digit", minute: "2-digit" }).format(ms) : "never");
const ago = (ms, now) => { if (!ms) return "never"; const m = Math.round((now - ms) / 60000); return m < 1 ? "just now" : m < 90 ? m + " min ago" : m < 2880 ? Math.round(m / 60) + " h ago" : Math.round(m / 1440) + " days ago"; };
const safeUrl = (u) => (/^https:\/\//.test(u || "") ? esc(u) : "#");
const css = (v) => getComputedStyle(document.documentElement).getPropertyValue(v).trim();
async function get(p) { const r = await fetch(p); if (!r.ok) throw new Error((await r.json().catch(() => ({}))).detail || "HTTP " + r.status); return r.json(); }
const table = (cols, rows, empty) => rows.length ? `<div class="scroll"><table><thead><tr>${cols.map((c) => `<th class="${c[2] || ""}" scope="col">${c[0]}</th>`).join("")}</tr></thead><tbody>${rows.map((r) => `<tr>${cols.map((c) => `<td class="${c[2] || ""}">${c[1](r)}</td>`).join("")}</tr>`).join("")}</tbody></table></div>` : `<p class="muted">${empty}</p>`;

const tick = (t, type) => new Intl.DateTimeFormat("en-GB", { timeZone: "Asia/Karachi", ...(type === 0 ? { year: "numeric" } : type === 1 ? { month: "short" } : type === 2 ? { day: "numeric", month: "short" } : { hour: "2-digit", minute: "2-digit" }) }).format(t * 1000);
let charts = [], book = "primary";
function chart(el) {
  const c = LightweightCharts.createChart(el, { autoSize: true, layout: { background: { color: css("--surface") }, textColor: css("--ink2"), attributionLogo: true }, grid: { vertLines: { visible: false }, horzLines: { color: css("--line") } }, rightPriceScale: { borderVisible: false }, timeScale: { borderVisible: false, timeVisible: true, tickMarkFormatter: tick }, localization: { timeFormatter: (t) => when(t * 1000) } });
  charts.push(c); return c;
}
function lines(el, sets, fmt) {
  const c = chart(el);
  sets.forEach((s) => { const l = c.addSeries(LightweightCharts.LineSeries, { color: s.color, lineWidth: 2, priceLineVisible: false, title: s.title, priceFormat: { type: "custom", minMove: 0.0001, formatter: fmt } }); l.setData(s.data); });
  c.timeScale().fitContent();
}
function candles(el, rows, marks = []) {
  const c = chart(el), s = c.addSeries(LightweightCharts.CandlestickSeries, { upColor: css("--s1"), wickUpColor: css("--s1"), downColor: css("--s2"), wickDownColor: css("--s2"), borderVisible: false });
  const p = rows.length ? rows[rows.length - 1][4] : 1, d = Math.max(2, 5 - Math.floor(Math.log10(p)));
  s.applyOptions({ priceFormat: { type: "price", precision: Math.min(d, 10), minMove: 10 ** -Math.min(d, 10) } });
  s.setData(rows.map((r) => ({ time: r[0] / 1000, open: r[1], high: r[2], low: r[3], close: r[4] })));
  marks.forEach((m) => s.createPriceLine({ price: m[1], color: css("--ink2"), lineStyle: 2, lineWidth: 1, title: m[0] }));
  c.timeScale().fitContent();
}

async function overview(m, o) {
  const prim = o.accounts.filter((a) => a.book === "primary"), bad = o.feeds.filter((f) => !f.ok);
  m.innerHTML = `
  ${o.eligible ? "" : '<p class="note">No strategy version has passed historical validation, so the primary accounts stay in cash. Experimental books run separately and never count toward review.</p>'}
  ${bad.length ? `<p class="note">${bad.length} of ${o.feeds.length} feeds failing or late: ${esc(bad.map((f) => f.feed).join(", "))}. Entries that need them are blocked. A silent feed is not evidence of safety.</p>` : ""}
  <h2>Validated paper trading: primary accounts</h2>
  <p class="muted">Three independent virtual accounts replaying the same ideas. They are never summed.</p>
  <div class="stats">${prim.map((a) => `<div class="card"><div class="muted">USD ${esc(a.size)}${a.size === o.reference ? " (reference)" : ""}</div><div class="big">${num(a.equity?.equity)}</div><div>${signed(a.equity ? 100 * (a.equity.equity / a.size - 1) : null, 2, "%")} since inception</div><div class="muted">Cash ${num(a.equity?.cash)} | drawdown ${pct(a.equity ? +a.equity.drawdown : null, 2)} | open ${a.open} | closed ${a.stats.n}</div>${a.halts.length ? `<div class="neg">Halted: ${esc(a.halts.join(", "))}</div>` : ""}${a.equity?.stale ? '<div class="neg">Marks are stale</div>' : ""}</div>`).join("") || '<p class="muted">Accounts open once every enabled venue has a real USD conversion rate.</p>'}</div>
  <div class="row"><label>Book <select id="bk">${[...new Set(["primary", ...o.accounts.map((a) => a.book)])].map((b) => `<option value="${esc(b)}" ${b === book ? "selected" : ""}>${b === "primary" ? "Primary (validated paper)" : "Experimental: " + esc(o.methods[b] || b)}</option>`).join("")}</select></label></div>
  <h2>Return since inception</h2><p class="muted">Lines overlap when all three accounts size a trade in proportion.</p><div class="legend" id="lg"></div><div class="chart" id="eq"></div>
  <h2>Drawdown from high-water mark</h2><div class="chart" id="dd"></div>
  <h2>Open positions</h2><div id="op"></div>
  <h2>Why there may be no trades (last 24 hours)</h2>${o.scan_lines.map((l) => `<p>${esc(l)}</p>`).join("")}
  <h2>Upcoming scheduled events</h2>${table([["When", (e) => when(e.event_time)], ["Event", (e) => esc(e.title)], ["Source", (e) => esc(e.reliability)]], o.calendar, "No future events are stored. Entries needing event coverage are blocked.")}`;
  $("#bk").onchange = (e) => { book = e.target.value; show(); };
  const [eq, pos] = await Promise.all([get("/api/equity?book=" + book), get("/api/positions?book=" + book)]);
  const cols = ["--s1", "--s2", "--s3"].map(css), sets = Object.entries(eq);
  $("#lg").innerHTML = sets.map(([k], i) => `<span><i style="background:${cols[i]}"></i>USD ${esc(k)}</span>`).join("");
  const mk = (f) => sets.map(([k, v], i) => ({ color: cols[i], title: "USD " + k, data: v.map((r) => ({ time: Math.floor(r.ts / 1000), value: f(r, k) })).filter((r, j, a) => !j || r.time > a[j - 1].time) }));
  if (sets.some(([, v]) => v.length)) { lines($("#eq"), mk((r, k) => 100 * (r.equity / k - 1)), (v) => v.toFixed(2) + "%"); lines($("#dd"), mk((r) => -100 * r.drawdown), (v) => v.toFixed(2) + "%"); }
  else $("#eq").outerHTML = $("#dd").outerHTML = '<p class="muted">No equity history yet.</p>';
  $("#op").innerHTML = positions(pos, "No open positions.");
}
const positions = (rows, empty) => table([["Account", (p) => esc(p.account)], ["Asset", (p) => `<button class="link" data-sig="${esc(p.signal_id)}">${esc(p.asset)}</button>`], ["Venue", (p) => esc(p.venue)], ["Strategy", (p) => esc(p.version_id)], ["Opened", (p) => when(p.opened_at)], ["Quantity", (p) => px(p.qty), "n"], ["Entry", (p) => px(p.entry), "n"], ["Stop", (p) => px(p.stop), "n"], ["Target", (p) => px(p.target), "n"], ["Planned loss", (p) => "$" + num(p.planned_loss_usd), "n"], ["Exit", (p) => esc(p.exit_reason || "open")], ["Net", (p) => p.pnl_usd === undefined ? "" : signed(p.pnl_usd), "n"], ["R", (p) => p.r === undefined ? "" : signed(p.r), "n"]], rows, empty);

async function scanner(m, o) {
  const [ins, dec, cl, uni] = await Promise.all([get("/api/instruments"), get(`/api/decisions?book=${book}&limit=200`), get(`/api/positions?book=${book}&state=CLOSED`), get("/api/universe")]);
  m.innerHTML = `<div class="row"><label>Market <select id="mk">${ins.map((i, k) => `<option value="${k}">${esc(i.asset)} on ${esc(i.venue)} (${esc(i.symbol)})</option>`).join("")}</select></label>
  <label>Timeframe <select id="tf"><option>15m</option><option selected>1h</option><option>4h</option><option>1d</option></select></label>
  <label>Book <select id="bk">${[...new Set(["primary", ...o.accounts.map((a) => a.book)])].map((b) => `<option value="${esc(b)}" ${b === book ? "selected" : ""}>${b === "primary" ? "Primary (validated paper)" : "Experimental: " + esc(o.methods[b] || b)}</option>`).join("")}</select></label></div>
  <div id="cv">${ins.length ? '<div class="chart" id="cc"></div>' : '<p class="muted">No candles stored yet.</p>'}</div>
  <h2>Setups and decisions, USD ${esc(o.reference)} account</h2>${table([["Bar close", (d) => when(d.ts)], ["Asset", (d) => `<button class="link" data-sig="${esc(d.signal_id)}">${esc(d.asset)}</button>`], ["Venue", (d) => esc(d.venue)], ["Strategy", (d) => esc(d.version_id)], ["Score", (d) => d.score, "n"], ["Outcome", (d) => (d.outcome === "OPEN_ORDER" ? "Paper order" : "No trade")], ["Reasons", (d) => esc(d.reasons.join(", "))]], dec, "No setups recorded for this book.")}
  <h2>Closed positions</h2>${positions(cl, "No closed positions.")}
  <h2>Universe ${esc(uni.day || "")}</h2>${table([["Rank", (r) => r.rank, "n"], ["Asset", (r) => esc(r.symbol) + ` <span class="muted">${esc(r.asset_id)}</span>`], ["Status", (r) => esc(r.status)], ["Listings", (r) => esc(Object.entries(JSON.parse(r.listings)).map((x) => x.join(" ")).join(", "))], ["Reasons", (r) => esc(JSON.parse(r.reasons).join(", "))]], uni.rows, "The market-cap ranking has not loaded. Only core assets are scanned.")}
  ${exportsRow(["decisions", "signals", "positions", "fills", "ledger", "equity", "scans", "universe", "hypothetical"])}`;
  $("#bk").onchange = (e) => { book = e.target.value; show(); };
  const draw = async () => { const i = ins[$("#mk").value]; if (!i) return; const r = await get(`/api/candles?venue=${encodeURIComponent(i.venue)}&symbol=${encodeURIComponent(i.symbol)}&tf=${$("#tf").value}`); $("#cv").innerHTML = '<div class="chart" id="cc"></div>'; candles($("#cc"), r); };
  $("#mk").onchange = $("#tf").onchange = draw; await draw();
}
const exportsRow = (ts) => `<div class="row"><span class="muted">CSV:</span>${ts.map((t) => `<a href="/api/export/${t}.csv?book=${encodeURIComponent(book)}">${t}</a>`).join("")}</div>`;

async function research(m) {
  const { results: r, unevaluated, lab } = await get("/api/research");
  if (!r) { m.innerHTML = '<p class="muted">No historical study has been run. Use <code>alpha-sentinel research</code>.</p>'; return; }
  const v = Object.entries(r.studies), g = (x, w, s = "base") => x[1][w]?.[s] || {};
  m.innerHTML = `<h2>Research lab: every experiment, failed ones included</h2>${lab.map((x) => `<p>${esc(x)}</p>`).join("")}<h2>Historical study on real Binance archive data</h2>
  <p>Generated ${when(r.generated_at)}. Price-only backtest with modelled costs. This is not forward performance and does not count toward review.</p>
  <p class="note">${r.qualified.length ? "Passed validation: " + esc(r.qualified.join(", ")) : `None of the ${v.length} registered versions passed validation.`} Holdout: ${esc(r.holdout_status)}.</p>
  <h3>Every registered version, validation window ${esc(r.plan.windows.validation.join(" to "))}</h3>
  ${table([["Version", (x) => esc(x[0]), "v"], ["Train n", (x) => g(x, "train").n, "n"], ["Train R/trade", (x) => signed(g(x, "train").expectancy_r), "n"], ["n", (x) => g(x, "validation").n, "n"], ["Win rate", (x) => pct(g(x, "validation").win_rate), "n"], ["Wilson 95%", (x) => { const w = g(x, "validation").wilson95; return w ? pct(w[0], 0) + " to " + pct(w[1], 0) : NA; }, "n"], ["R/trade", (x) => signed(g(x, "validation").expectancy_r), "n"], ["Bootstrap 95%", (x) => { const b = g(x, "validation").bootstrap; return b?.ci ? b.ci.map((y) => y.toFixed(2)).join(" to ") : "inconclusive"; }, "n"], ["Profit factor", (x) => num(g(x, "validation").profit_factor), "n"], ["R, double costs", (x) => signed(g(x, "validation", "double_costs").expectancy_r), "n"], ["R, one bar late", (x) => signed(g(x, "validation", "delay_1_bar").expectancy_r), "n"], ["Result", (x) => (x[1].qualified ? "passed" : "failed: " + esc(x[1].failures[0])), "w"]], v, "")}
  <h3>Portfolio replay through the full risk engine, train and validation windows</h3>
  ${table([["Book", (x) => esc(x[0])], ["Account", (x) => "$" + esc(x[1]), "n"], ["Closed", (x) => x[2].n, "n"], ["Win rate", (x) => pct(x[2].win_rate), "n"], ["Net return", (x) => signed(100 * x[2].net_return, 1, "%"), "n"], ["Max drawdown", (x) => pct(x[2].max_drawdown), "n"], ["Fees", (x) => "$" + num(x[2].fees_usd), "n"], ["Ended halted by", (x) => esc(x[2].active_halts.join(", ") || "none")]], Object.entries(r.portfolios).flatMap(([b, p]) => Object.entries(p).map(([z, s]) => [b, z, s])), "")}
  <h3>Benchmarks</h3>${Object.entries(r.benchmarks).map(([w, b]) => `<p>${esc(w)}: ${Object.entries(b).map(([k, s]) => `${esc(k)} ${signed(100 * s.net_return, 0, "%")} (drawdown ${pct(s.max_drawdown, 0)})`).join(" | ")}</p>`).join("")}
  <h3>Not evaluated</h3>${Object.entries(unevaluated).map(([k, t]) => `<p><strong>${esc(k)}.</strong> ${esc(t)}</p>`).join("")}`;
}

async function review(m, o) {
  const p = o.progress, c = p.verdict.checks, x = p.verdict.metrics;
  const names = { forward_days_90: "90 forward calendar days", closed_a1_200: "200 unique closed A1 trades", win_rate_above_90pct: "Observed win rate above 90%", positive_expectancy_after_cost_stress: "Positive expectancy after cost stress", profit_factor_1_8: "Profit factor at least 1.8", max_drawdown_8pct: "Maximum drawdown at most 8%", regime_coverage: "At least two volatility regimes", no_risk_violations: "No risk-control violations", no_critical_defects: "No unresolved critical defects" };
  m.innerHTML = `<h2>Review progress, USD ${esc(o.reference)} primary account</h2><p>${p.evidence_clock_started ? "Evidence clock started " + when(p.evidence_clock_started) : "The evidence clock has not started, because no strategy version is in primary validation."} ${Math.floor(p.days)} of 90 days, ${x.n} of 200 trades.</p>
  ${table([["Requirement", (r) => names[r[0]]], ["Status", (r) => (r[1] ? "Met" : "Not met")]], Object.entries(c), "")}
  <p>Observed win rate ${pct(x.win_rate)}. Wilson 95% interval ${x.wilson95 ? pct(x.wilson95[0]) + " to " + pct(x.wilson95[1]) : NA}. Evidence that the underlying rate exceeds 90%: ${esc(p.verdict.underlying_rate_above_90pct)}.</p><p class="muted">${esc(p.verdict.note)} Items shown as met with zero trades carry no evidence.</p>`;
}

async function sources(m, o) {
  const news = await get("/api/news");
  m.innerHTML = `<h2>Source health</h2>${table([["Feed", (f) => esc(f.feed)], ["Type", (f) => esc(f.kind)], ["Status", (f) => (f.ok ? "OK" : '<span class="neg">Failing or late</span>')], ["Last success", (f) => ago(f.last_success, o.now)], ["Detail", (f) => esc(f.last_error || f.detail)]], o.feeds, "The worker has not polled any feed yet.")}
  <h2>Market intelligence coverage</h2>${table([["Category", (c) => esc(c.category)], ["Working", (c) => esc(c.working.join(", ") || "none")], ["Not working", (c) => esc(c.down.join(", ") || "none")], ["Limits", (c) => esc(c.limit), "w"]], o.intel, "")}
  <h2>Open incidents</h2>${table([["Scope", (i) => esc(i.scope)], ["Title", (i) => esc(i.title)], ["Opened", (i) => when(i.opened_at)], ["Severity", (i) => esc(i.severity)]], o.incidents, "None recorded by the status pages that are currently reachable.")}
  <h2>News</h2>${table([["First seen", (n) => when(n.first_observed)], ["Story", (n) => `<a href="${safeUrl(n.url)}" rel="noreferrer noopener" target="_blank">${esc(n.title)}</a>`], ["Source", (n) => esc(n.source)], ["Severity", (n) => esc(n.severity)], ["Confirmation", (n) => esc(n.confirmation)], ["Assets", (n) => esc(JSON.parse(n.assets).join(", "))]], news, "No news stored.")}${exportsRow(["feeds", "news", "calendar"])}`;
}

async function reportsPage(m) {
  const [r, out] = await Promise.all([get("/api/reports"), get("/api/outbox")]);
  m.innerHTML = `<h2>Reports</h2>${r.map((x, i) => `<details ${i ? "" : "open"}><summary>${esc(x.kind)} ${when(x.window_end)}, delivery ${esc(x.state || "not queued")}</summary><div class="card"><pre>${esc(x.body)}</pre></div></details>`).join("") || '<p class="muted">Reports appear at 09:00, 23:00 and Sunday 19:00 while the worker runs.</p>'}
  <h2>Notifications</h2>${table([["Created", (x) => when(x.created_at)], ["Type", (x) => esc(x.kind)], ["State", (x) => esc(x.state)], ["Attempts", (x) => x.attempts, "n"], ["Receipt or error", (x) => esc(x.receipt || x.last_error || "")]], out, "None.")}`;
}

async function openDecision(id) {
  const b = $("#dlgbody"); b.innerHTML = "<p>Loading</p>"; $("#dlg").showModal();
  let d; try { d = await get(`/api/decision/${encodeURIComponent(id)}?book=${encodeURIComponent(book)}`); } catch (e) { b.innerHTML = `<p class="note">${esc(e.message)}</p>`; return; }
  const c = d.signal.payload, a = d.accounts[d.accounts.length - 1], plan = d.accounts.find((x) => x.snapshot.plan)?.snapshot.plan;
  b.innerHTML = `<h2>${esc(c.asset)} on ${esc(c.venue)}, ${esc(c.version_id)}</h2><p class="muted">Signal ${esc(id)}. Known at ${when(c.known_at)}. ${esc(a?.label || "")}</p><div class="chart" id="dc"></div>
  ${table([["Account", (x) => esc(x.account_id)], ["Outcome", (x) => esc(x.outcome)], ["Quantity", (x) => px(x.snapshot.qty), "n"], ["Size limited by", (x) => esc(x.snapshot.sizing?.binding || "")], ["Reasons", (x) => esc(x.reasons.join(", ") || "all gates passed")]], d.accounts, "No decision recorded.")}
  <h3>Gates</h3>${a ? table([["Gate", (x) => esc(x[0].replaceAll("_", " "))], ["Result", (x) => (x[1].length ? '<span class="neg">Fail</span>' : "Pass") + (a.snapshot.exempt_gates.includes(x[0]) ? " (not enforced in experimental books)" : "")], ["Detail", (x) => esc(x[1].join(", "))]], Object.entries(a.gates), "") : ""}
  <h3>Score ${a ? a.score : ""} of 100</h3><p>${a ? Object.entries(a.score_detail).map(([k, v]) => esc(k.replaceAll("_", " ")) + " " + v).join(", ") : ""}. A score is not a probability.</p>
  <h3>Fills</h3>${table([["Account", (f) => esc(f.account_id)], ["Time", (f) => when(f.ts)], ["Side", (f) => esc(f.side)], ["Quantity", (f) => px(f.qty), "n"], ["Price", (f) => px(f.price), "n"], ["Fee", (f) => num(f.fee, 4), "n"], ["Reason", (f) => esc(f.reason)]], d.fills, "No fills.")}
  ${d.hypothetical ? `<p>Hypothetical outcome if taken: ${esc(d.hypothetical.outcome)} ${d.hypothetical.r === null ? "" : (+d.hypothetical.r).toFixed(2) + "R"}. Kept apart from results.</p>` : ""}
  <details><summary>Features and raw record</summary><pre>${esc(JSON.stringify({ features: c.features, regime: c.regime, venue_choice: c.venue_choice, snapshot: a?.snapshot }, null, 1))}</pre></details>`;
  candles($("#dc"), d.candles, [["Level", c.level], ["Stop", c.stop], ...(plan ? [["Target", +plan.target]] : [])]);
}
document.addEventListener("click", (e) => { const b = e.target.closest("[data-sig]"); if (b) openDecision(b.dataset.sig); });

const PAGES = { overview: ["Overview", overview], scanner: ["Scanner", scanner], research: ["Research", research], review: ["Review", review], sources: ["Sources", sources], reports: ["Reports", reportsPage] };
async function show() {
  const k = PAGES[location.hash.slice(1)] ? location.hash.slice(1) : "overview";
  $("#nav").innerHTML = Object.entries(PAGES).map(([id, p]) => `<a href="#${id}" ${id === k ? 'aria-current="page"' : ""}>${p[0]}</a>`).join("");
  charts.forEach((c) => c.remove()); charts = [];
  const m = $("#main");
  try {
    const o = await get("/api/overview");
    $("#ns").hidden = !o.fixture;
    $("#pulse").textContent = `${o.worker_alive ? "Worker running" : "WORKER NOT RUNNING"}, last heartbeat ${ago(o.heartbeat, o.now)}. Last data ${ago(o.last_candle, Date.now())}. Last scan ${ago(o.last_scan, o.now)}. Uptime 24 h ${o.uptime_24h === null ? "unavailable" : (100 * o.uptime_24h).toFixed(1) + "%"}.`;
    await PAGES[k][1](m, o);
  } catch (e) {
    $("#pulse").textContent = "Data unavailable";
    m.innerHTML = k === "research" ? "" : `<p class="note">${esc(e.message)}</p>`;
    if (k === "research") await research(m).catch((x) => { m.innerHTML = `<p class="note">${esc(x.message)}</p>`; });
  }
}
addEventListener("hashchange", show);
setInterval(() => { if (!$("#dlg").open && !document.hidden && document.activeElement?.tagName !== "SELECT") { const y = scrollY; show().then(() => scrollTo(0, y)); } }, 60000);
show();
