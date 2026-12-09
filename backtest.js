"use strict";

const el = (id) => document.getElementById(id);
const escapeHTML = (value) => String(value).replace(/[&<>"']/g, (c) =>
  ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"}[c]));
const percent = (x) => x == null ? "—" : (x * 100).toFixed(2) + "%";
const delta = (x) => x == null ? "—" : (x > 0 ? "+" : "") + (x * 100).toFixed(2) + " pp";

function score(row, benchmark = false) {
  const metrics = [
    ["Total return", percent(row.total_return)], ["Annualized", percent(row.annualized_return)],
    ["Max drawdown", percent(row.max_drawdown)], ["vs SPY", delta(row.vs_spy)],
    ["Win rate", percent(row.win_rate)], ["Expectancy / trade", percent(row.expectancy)],
    ["Trades", row.trades ?? "—"],
  ];
  if (benchmark) metrics.splice(3);
  return `<article class="panel backtest-score${benchmark ? " backtest-benchmark" : ""}">
    <div class="backtest-identity"><span class="rule">${escapeHTML(row.id)}</span><h3>${escapeHTML(row.name)}</h3></div>
    <dl>${metrics.map(([name, value]) => `<div><dt>${name}</dt><dd>${escapeHTML(value)}</dd></div>`).join("")}</dl>
  </article>`;
}

async function loadBacktest() {
  const status = el("backtest-status");
  try {
    const response = await fetch("/api/backtest");
    const data = await response.json();
    if (!response.ok) throw new Error(data.error || "Could not load the backtest.");
    const tested = data.strategies.filter((r) => !r.reason).sort((a, b) => b.total_return - a.total_return);
    const beat = tested.filter((r) => r.vs_spy > 0).length;
    el("backtest-window").textContent = `${data.start} to ${data.end} · ${data.sessions.toLocaleString()} sessions · ${data.source}`;
    el("backtest-summary").textContent = `${beat} of ${tested.length} tested strategies beat SPY on total return. Scores are ranked by total return, not risk-adjusted return.`;
    el("backtest-scores").innerHTML =
      score({...data.benchmark, id: "BENCHMARK", name: "SPY buy-and-hold"}, true) +
      score({...data.core_overlay, id: "CORE + OVERLAY",
        name: `${percent(data.core_overlay.spy_weight)} SPY + ${percent(data.core_overlay.s5_weight)} S5`}) +
      tested.map((row) => score(row)).join("");
    el("backtest-unscored").innerHTML = data.strategies.filter((r) => r.reason).map((row) =>
      `<li class="panel"><span class="rule">${escapeHTML(row.id)}</span> <strong>${escapeHTML(row.name)}</strong>
        <p>${escapeHTML(row.reason)}</p></li>`).join("");
    const missing = data.missing_symbols.length ?
      ` No bars were returned for: ${data.missing_symbols.join(", ")}.` : " Every configured symbol returned bars.";
    const gaps = data.missing_index_sessions.length ?
      ` No new plans on sessions without validated index data: ${data.missing_index_sessions.join(", ")}. Existing orders and stops still used available equity quotes.` : "";
    el("backtest-data").textContent = `Starting capital: $${data.initial_equity.toLocaleString()} per strategy. Slippage: ${percent(data.slippage)} per fill. ${data.configured} configured stocks; at least ${data.minimum_eligible} eligible on any session.` +
      missing + ` Coverage met the desk’s minimum on ${data.eligible_days.toLocaleString()} of ${data.sessions.toLocaleString()} sessions.` +
      gaps + " SPY is compared on price return, not dividend-adjusted total return.";
    el("backtest-results").hidden = false;
    status.hidden = true;
  } catch (error) {
    status.textContent = error.message;
    status.className = "notice";
  }
}

loadBacktest();
