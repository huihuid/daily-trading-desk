"use strict";

const $ = (id) => document.getElementById(id);
const esc = (x) => String(x ?? "").replace(/[&<>"']/g, (c) =>
  ({"&":"&amp;", "<":"&lt;", ">":"&gt;", '"':"&quot;", "'":"&#39;"})[c]);
const money = (x) => x == null ? "—" : new Intl.NumberFormat("en-US", {
  style: "currency", currency: "USD", minimumFractionDigits: 2, maximumFractionDigits: 2,
}).format(x);
const pct = (x, n = 0) => x == null ? "—" : (100 * x).toFixed(n) + "%";
const shares = (x) => x.toLocaleString("en-US") + (x === 1 ? " share" : " shares");
const readableDate = (day) => new Intl.DateTimeFormat("en-US", {
  weekday:"short", month:"short", day:"numeric", year:"numeric", timeZone:"UTC",
}).format(new Date(day + "T00:00:00Z"));
const keys = ["equity", "peak", "month_start", "losses", "cooldown", "risk_used"];
const emptyPortfolio = () => ({ equity: 100000, pilot: true, holdings: [] });
const portfolioKey = () => "daily-desk-v1:" + (config.sample ? "demo" : "market");
let config, portfolio, report, sequence = 0, sample = false, expanded = false;

function readSaved() {
  try {
    const saved = localStorage.getItem(portfolioKey());
    if (saved) return JSON.parse(saved);
  } catch (_) {}
  return config.example || emptyPortfolio();
}

async function api(path, demo, options) {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), 6000);
  try {
    const response = await fetch(path + (demo ? "?mode=demo" : ""), {...options, signal: controller.signal});
    const data = await response.json();
    if (!response.ok) throw new Error(data.error || "Request failed.");
    return data;
  } catch (e) {
    if (e.name === "AbortError") throw new Error("The request timed out. Retry or try the offline demo.");
    if (e instanceof TypeError || e instanceof SyntaxError) {
      throw new Error("Could not reach the desk. Retry or reload the page.");
    }
    throw e;
  } finally {
    clearTimeout(timer);
  }
}

function message(element, text) {
  element.textContent = text;
  element.hidden = !text;
}

function nav() {
  const n = $("date").selectedIndex;
  $("previous").disabled = n >= config.dates.length - 1;
  $("next").disabled = n <= 0;
}

async function configure(keepDate = false) {
  const oldSample = config?.sample;
  const historical = keepDate && config && $("date").selectedIndex > 0 ? $("date").value : null;
  const id = ++sequence;
  config = null;
  report = null;
  $("report").hidden = true;
  $("loading").hidden = false;
  $("loading").textContent = "Preparing the desk…";
  $("source").textContent = "LOADING DAILY DATA";
  $("source").className = "source";
  $("sourceDetail").textContent = "Fetching completed sessions.";
  for (const name of ["date", "previous", "next", "edit"]) $(name).disabled = true;
  $("refresh").hidden = sample;
  $("refresh").disabled = true;
  $("mode").textContent = sample ? "Switch to market data" : "Try offline demo";
  message($("error"), "");
  try {
    const next = await api("/api/config", sample);
    if (id !== sequence) return;
    config = next;
    $("source").textContent = config.source;
    $("source").className = "source" + (config.sample ? " demo" : "");
    $("sourceDetail").textContent = config.detail;
    portfolio = readSaved();
    $("date").innerHTML = config.dates.map(d => '<option value="' + esc(d) + '">' + esc(readableDate(d)) + "</option>").join("");
    if (oldSample === config.sample && config.dates.includes(historical)) $("date").value = historical;
    $("symbols").innerHTML = config.universe.map(s => '<option value="' + esc(s) + '"></option>').join("");
    $("mode").hidden = config.forced_demo;
    $("refresh").hidden = config.forced_demo || sample;
    $("refresh").disabled = false;
    $("date").disabled = $("edit").disabled = false;
    nav();
    drawRules();
    await loadReport(portfolio);
  } catch (e) {
    if (id !== sequence) return;
    $("loading").hidden = true;
    $("refresh").disabled = false;
    $("source").textContent = "DATA UNAVAILABLE";
    $("sourceDetail").textContent = "No session was loaded.";
    message($("error"), e.message);
  }
}

async function loadReport(data, save = false) {
  if (!config) return;
  if (save && config.sample && !sample && !config.forced_demo) {
    message($("formError"), "Market data is unavailable. Retry market data or switch to the offline demo.");
    return;
  }
  const id = ++sequence;
  const selected = $("date").value;
  const month = selected.slice(0, 7);
  const monthLocks = portfolio.monthLocks ?? {};
  $("loading").hidden = false;
  $("loading").textContent = "Updating report…";
  $("report").hidden = true;
  message($("error"), "");
  try {
    const result = await api("/api/report", config.sample, {
      method: "POST", headers: {"Content-Type": "application/json"},
      body: JSON.stringify({date: selected, portfolio: {
        ...data, monthLocks: undefined, month_lock_date: monthLocks[month],
      }}),
    });
    if (id !== sequence) return;
    if (save) {
      const breach = result.market.month_lock_date;
      portfolio = {...data, monthLocks: breach ? {...monthLocks, [month]: breach} : monthLocks};
      try { localStorage.setItem(portfolioKey(), JSON.stringify(portfolio)); } catch (_) {}
      $("portfolio").close();
    }
    report = result;
    $("source").textContent = result.source;
    $("source").className = "source" + (result.sample ? " demo" : "");
    $("sourceDetail").textContent = config.sample ? config.detail +
      (selected !== config.dates[0] ? " Viewing historical demo session: " + selected + "." : "") : result.detail;
    expanded = false;
    drawMarket();
    drawWatch();
    drawPositions();
    $("report").hidden = false;
    $("loading").hidden = true;
  } catch (e) {
    if (id !== sequence) return;
    $("loading").hidden = true;
    if (save) {
      $("report").hidden = report?.date !== selected;
      message($("formError"), e.message);
    } else {
      message($("error"), e.message);
    }
  }
}

function spark(values) {
  const lo = Math.min(...values), hi = Math.max(...values);
  const xs = values.map((v, i) => [i * 104 / (values.length - 1), 31 - 28 * (v-lo) / (hi-lo || 1)]);
  const points = xs.map(([x, y]) => x.toFixed(2) + "," + y.toFixed(2)).join(" ");
  return '<svg viewBox="0 0 104 34" aria-hidden="true"><polygon points="0,34 ' + points +
    ' 104,34"></polygon><polyline points="' + points + '"></polyline></svg>';
}

function drawMarket() {
  const m = report.market;
  const indexes = Object.entries(m.indexes).map(([s, v]) => `
    <div class="index">
      <div><span class="index-name">${esc(s)}</span><strong>${money(v.close)}</strong>
      <small><b>Trend check ${v.trend ? "passed" : "not met"}:</b> close was
        ${[21, 50, 200].map(n => `${v.close > v["sma" + n] ? "above" : v.close < v["sma" + n] ? "below" : "at"} ${n}-day`).join(", ")}
        averages; 50-day average ${v.slope50 ? "rose" : "did not rise"} over five sessions.</small>
      <small>${v.distribution.length} selling days in 25 sessions</small>
      <small>Rally follow-through: ${v.follow_through ? esc(v.follow_through) : "none in 35 sessions"} (context only)</small></div>
      ${spark(v.series)}
    </div>`).join("");
  const state = m.regime === "Correction" ? "warning" : m.regime.includes("Pressure") ? "caution" : "good";
  $("market").innerHTML = `
    <div class="market-layout">
      <article class="panel regime">
        <span class="eyebrow label">R1 / MARKET CONDITION</span>
        <h3 class="${state}"><i></i>${esc(m.regime)}</h3>
        <p>${esc(m.summary)}</p>
        <ul class="market-drivers">${m.drivers.map(text => `<li>${esc(text)}</li>`).join("")}</ul>
        <div class="stats">
          <div><span>EXPOSURE CEILING</span><strong>${pct(m.ceiling)}</strong></div>
          <div><span>NEW BUY RISK / TRADE</span><strong>${pct(m.risk, 3)}</strong></div>
          <div><span>MAX NEW BUYS</span><strong>${m.gate ? 0 : m.new_limit}</strong></div>
        </div>
      </article>
      <article class="panel index-panel"><span class="eyebrow label">INDEX EVIDENCE / 32-SESSION CHARTS</span>${indexes}
        <p class="muted index-key">Selling day: down at least 0.2% on higher volume than the previous session.</p>
      </article>
    </div>
    <div class="tape">
      <span><b>${pct(m.breadth)}</b> of eligible stocks above their 50-day average</span>
      <span><b>${m.highs} / ${m.lows}</b> 52-week highs / lows</span>
      <span><b>${m.setups}</b> stocks with an entry signal</span>
      <span><b>${m.coverage} / ${m.configured}</b> eligible stocks</span>
    </div>
    ${m.notes.length ? '<p class="muted risk-note">' + esc(m.notes.join(" ")) + "</p>" : ""}
    ${m.gate ? '<p class="notice">' + esc(m.gate) + "</p>" : ""}`;
}

function ruleLink(strategy) {
  return `<a class="strategy-link" href="#rule-${esc(strategy)}" data-rule="${esc(strategy)}">${esc(config.rules[strategy][0])}</a>`;
}

function drawWatch() {
  const rows = report.watch;
  $("watchCount").textContent = rows.length + (rows.length === 1 ? " qualifying setup" : " qualifying setups");
  if (!rows.length) {
    $("watch").innerHTML = '<div class="empty">No setup met the rules on this session. Use the session selector to explore another day.</div>';
    return;
  }
  $("watch").innerHTML = `<div class="table-wrap"><table role="table" aria-labelledby="watchlistTitle"><thead role="rowgroup"><tr role="row">
    <th role="columnheader" scope="col">Rank / symbol</th><th role="columnheader" scope="col">Strategy / why it qualified</th><th role="columnheader" scope="col">Status</th>
    <th role="columnheader" scope="col">Reference / stop</th><th role="columnheader" scope="col">Target / reward to risk</th></tr></thead><tbody role="rowgroup">` +
    (expanded ? rows : rows.slice(0, 8)).map((v, i) => `<tr role="row">
      <td role="cell"><span class="rank">${String(i+1).padStart(2, "0")}</span> <strong>${esc(v.symbol)}</strong>
        <small>${esc(v.group)} · RS percentile ${v.rs} · score ${v.score}</small></td>
      <td role="cell">${ruleLink(v.strategy)}<small>${esc(v.reason)}</small></td>
      <td role="cell"><span class="chip ${v.triggered ? "good" : v.watch_only ? "caution" : "neutral"}">
        ${v.triggered ? "Triggered" : v.watch_only ? "Watch only" : "Setup"}</span></td>
      <td role="cell"><span class="watch-label caption" aria-hidden="true">Reference / stop</span>
        ${money(v.entry)}<small>${money(v.stop)} stop</small></td>
      <td role="cell"><span class="watch-label caption" aria-hidden="true">Target / reward to risk</span>
        ${money(v.target)}<small>${v.rr.toFixed(1)}R</small></td></tr>`).join("") +
    "</tbody></table></div>" + (rows.length > 8 ? '<button class="button subtle show" id="show">' +
      (expanded ? "Show top 8" : "Show all " + rows.length + " setups") + "</button>" : "");
  if ($("show")) $("show").onclick = () => { expanded = !expanded; drawWatch(); $("show").focus(); };
}

function drawPositions() {
  const projected = report.positions.reduce((weight, position) => weight + (position.weight ?? 0), 0);
  $("portfolioSummary").textContent = "Equity " + money(report.equity) + " · Priced exposure: " +
    pct(report.held / report.equity, 1) + " now → " + pct(projected, 1) + " after proposed trades. " + report.note +
    (report.excluded.length ? " Not yet held on this date: " + report.excluded.join(", ") + "." : "");
  if (!report.positions.length) {
    $("recs").innerHTML = '<div class="empty">No position actions for this portfolio. Add holdings in Portfolio settings to get manage-or-exit recommendations.</div>';
    return;
  }
  const colors = {BUY: "good", HOLD: "neutral", TRIM: "caution", EXIT: "warning", REVIEW: "caution"};
  $("recs").innerHTML = `<div class="positions">` + report.positions.map(v => {
    const trade = v.change > 0 ? "Buy " + shares(v.change) :
      v.change < 0 ? "Sell " + shares(-v.change) : "No trade proposed";
    const raisesStop = v.target > 0 && v.stop > v.active_stop;
    return `
    <article class="panel position">
      <div class="position-head"><h3>${esc(v.symbol)}</h3><span class="chip ${colors[v.action]}">${esc(v.action)}</span></div>
      <div class="attribution"><span class="caption">${v.action === "BUY" ? "Signal strategy" : "Entry strategy"}</span>
        ${ruleLink(v.strategy)}
        ${v.rule ? "<small>Applied rule: " + esc(v.rule) + "</small>" : ""}</div><p>${esc(v.reason)}</p>
      ${v.cap_alert ? '<small class="caution">' + esc(v.cap_alert) + '</small>' : ""}
      <dl>
        <div><dt>Proposed trade</dt><dd>${trade}</dd></div>
        <div><dt>Shares now → after</dt><dd>${v.held.toLocaleString("en-US")} → ${v.target.toLocaleString("en-US")}</dd></div>
        <div><dt>Target equity weight</dt><dd>${pct(v.weight, 1)}</dd></div>
        <div><dt>${v.action === "BUY" ? "Planning entry" : "Session close"}</dt><dd>${v.price ? money(v.price) : "—"}</dd></div>
        <div><dt>${v.action === "BUY" ? "Initial stop" : raisesStop ? "Raise stop after trim" : "Active stop"}</dt>
          <dd>${raisesStop ? money(v.active_stop) + " → " : ""}${money(v.stop)}</dd></div>
        <div><dt>Est. risk after trade</dt><dd>${money(v.risk_dollars)}</dd></div>
      </dl>
    </article>`;
  }).join("") + "</div>";
}

const playbookIdeas = {
  "S1-SEPA": "Mark Minervini looks for a stock already in an uptrend, then waits for smaller pullbacks and lighter trading. A move above the tight range on heavier volume is the sign buyers are taking control. VCP means volatility contraction pattern.",
  "S2-MOMO-BO": "The Qullamaggie-style breakout, used by traders including Luk and Stamatoudis, starts with a fast-rising leader. Instead of chasing the first surge, wait for it to pause in a tight range, then look for a break above that range.",
  "S3-EP": "Look for surprising news, often earnings or guidance, that changes how buyers value a stock. A big opening jump is the clue; strong early trading and a break above the opening range are the confirmation.",
  "S4-KELL-CYCLE": "Oliver Kell studies how trends turn and restart. A wedge pop is the first move back above short-term averages; a crossback is a pullback after that move. An outside reversal looks for a sharp bounce after an unusually deep drop toward support.",
  "S5-PULLBACK-RECLAIM": "Martin Luk looks for a pause in a fast-rising stock rather than chasing a breakout. The idea is to see buyers return near a short-term moving average, with a nearby low to define where the trade is wrong.",
  "S6-INTRADAY-SQUEEZE": "Goverdhan Gajjala looks for a stock that surges early, then pauses near its highs. Tight trading and lighter volume during that pause can set up another move during the same session.",
  "S7-LASTHOUR-ACCUM": "Afzal Lokhandwala scans late in the session for forceful buying. Unusually heavy trading and a price near the day’s high are clues that demand may continue after the close.",
  "S8-WEEKLY-BASE": "Ryan Pierpont studies weekly charts for a long pause that tightens before a breakout. The aim is to find room for a large move while keeping the stop close, and to sit out when there are few good setups.",
  "S9-CANSLIM-LEADER": "Traders such as Vibha Jha and Joe Mikulka pair strong earnings and sales growth with a stock already outperforming the market. They look for a break out of a base on heavy volume, with support from the broader market.",
  "S9b-TQQQ-REGIME": "Vibha Jha uses a leveraged Nasdaq-100 fund as a separate market-timing trade. The idea is to wait for evidence of a recovery after a correction, rather than treat every bounce as a new uptrend.",
  "S10-BEST-POSITION": "Tanmay Khandelwal combines big business potential, earnings growth, price strength and a longer-term trend. The company’s story matters alongside the chart; a strong chart alone is not enough.",
  "S11-THEME-POSITION": "J Law looks for several stocks in a group to move together. That makes a single stock’s strength more interesting; the focus is on the strongest names with room before the next likely barrier to a rise.",
  "S12-PARABOLIC-SHORT": "In the Qullamaggie-style short, an unusually steep run draws attention but is not the entry. Sellers wait for intraday signs that the run has stalled before looking for a reversal.",
};

function drawRules() {
  $("rulesList").innerHTML = Object.entries(config.rules).map(([id, [title, status, description]]) => `
    <details class="playbook"><summary id="rule-${esc(id)}"><span class="rule">${esc(id)}</span>
      <strong>${esc(title)}</strong><span class="caption">${esc(status)}</span></summary>
      <div class="playbook-body">
        <p><b>What to look for:</b> ${esc(playbookIdeas[id])}</p>
        <p><b>How the desk applies it:</b> ${esc(description)}</p>
      </div></details>`).join("");
}

function holdingRow(row = {}) {
  const template = document.createElement("div");
  template.className = "holding";
  template.innerHTML = `<div class="grid fields">
    <label>Ticker<input name="symbol" list="symbols" value="${esc(row.symbol)}" placeholder="NVDA" required></label>
    <label>Shares<input name="shares" type="number" min="1" step="1" value="${esc(row.shares)}" required></label>
    <label>Entry price ($)<input name="entry" type="number" min=".01" step="any" value="${esc(row.entry)}" required></label>
    <label>Initial stop ($)<input name="initial_stop" type="number" min=".001" step="any" value="${esc(row.initial_stop)}" required></label>
    <label>Active stop ($)<input name="stop" type="number" min=".001" step="any" value="${esc(row.stop)}" placeholder="Initial stop"></label>
    <label>Entry date<input name="opened" type="date" value="${esc(row.opened || $("date").value)}" required></label>
    <label>Entry strategy<select name="strategy" required>${Object.keys(config.rules).map(s =>
      '<option' + (s === row.strategy ? " selected" : "") + '>' + esc(s) + '</option>').join("")}</select></label>
    <label class="check"><input name="trimmed" type="checkbox" ${row.trimmed ? "checked" : ""}> Already trimmed</label>
    <button type="button" class="button subtle remove">Remove holding</button></div>`;
  template.querySelector(".remove").onclick = () => {
    const next = template.nextElementSibling;
    template.remove();
    (next?.querySelector("input") || $("add")).focus();
  };
  $("holdings").append(template);
  return template;
}

function fillForm(p) {
  for (const key of keys) $(key).value = p[key] ?? "";
  $("pilot").checked = p.pilot;
  $("holdings").replaceChildren();
  p.holdings.forEach(holdingRow);
  $("loadExample").hidden = !config.example;
  message($("formError"), "");
}

$("date").onchange = () => { nav(); loadReport(portfolio); };
function stepDate(step, button) {
  $("date").selectedIndex += step;
  $("date").onchange();
  if (button.disabled) $("date").focus();
}
$("previous").onclick = () => stepDate(1, $("previous"));
$("next").onclick = () => stepDate(-1, $("next"));
$("mode").onclick = () => { sample = !sample; configure(); };
$("refresh").onclick = () => configure(true);
$("edit").onclick = () => { fillForm(portfolio); $("portfolio").showModal(); };
$("close").onclick = () => $("portfolio").close();
$("loadExample").onclick = () => fillForm(config.example);
$("add").onclick = () => {
  if ($("holdings").children.length < 25) holdingRow().querySelector("input").focus();
};
$("form").onsubmit = (event) => {
  event.preventDefault();
  const data = Object.fromEntries(keys.map(key => [key, $(key).value]));
  data.pilot = $("pilot").checked;
  data.holdings = [...$("holdings").children].map(row => Object.fromEntries([...row.querySelectorAll("[name]")]
    .map(input => [input.name, input.type === "checkbox" ? input.checked : input.value])));
  loadReport(data, true);
};
document.addEventListener("click", event => {
  const target = event.target.closest("[data-rule], a[href='#glossary']");
  if (target) $(target.hash.slice(1)).parentElement.open = true;
});
configure();
