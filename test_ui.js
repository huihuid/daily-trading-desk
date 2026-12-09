"use strict";

const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const source = fs.readFileSync(path.join(__dirname, "ui.js"), "utf8");
const idle = () => new Promise(resolve => setImmediate(resolve));

async function testDemoPortfolio() {
  const day = "2026-04-29";
  const elements = new Map();
  const element = id => {
    if (!elements.has(id)) elements.set(id, {});
    return elements.get(id);
  };
  Object.assign(element("date"), {value: day, selectedIndex: 0});
  Object.assign(element("portfolio"), {
    showModal() { this.open = true; },
    close() { this.open = false; },
  });
  element("holdings").replaceChildren = () => { element("holdings").children = []; };

  const example = {equity: 100000, holdings: [], pilot: true};
  const requests = [];
  const storage = new Map();
  const context = vm.createContext({
    document: {getElementById: element, addEventListener() {}},
    localStorage: {getItem: key => storage.get(key), setItem: (key, value) => storage.set(key, value)},
    AbortController, setTimeout, clearTimeout,
    async fetch(url, options) {
      requests.push({url, options});
      const info = {sample: true, source: "Synthetic demo", detail: "Fictional data."};
      const payload = url.startsWith("/api/config")
        ? {...info, dates: [day], rules: {}, universe: [], example, forced_demo: false}
        : {...info, date: day, market: {}};
      return {ok: true, json: async () => payload};
    },
  });
  const startup = vm.runInContext(source, context);
  vm.runInContext("drawMarket = drawWatch = drawPositions = () => {};", context);
  await startup;
  assert.equal(requests[0].url, "/api/config");
  assert.equal(element("report").hidden, false);
  const apply = async equity => {
    element("edit").onclick();
    element("equity").value = equity;
    element("form").onsubmit({preventDefault() {}});
    await idle();
  };

  const beforeApply = requests.length;
  await apply("123456");
  assert.equal(element("formError").textContent,
    "Market data is unavailable. Retry market data or switch to the offline demo.");
  assert.equal(requests.length, beforeApply);
  assert.equal(storage.size, 0);
  assert.equal(element("portfolio").open, true);
  assert.equal(element("report").hidden, false);

  element("close").onclick();
  element("mode").onclick();
  await idle();
  await apply("234567");
  const savedRequest = requests[requests.length - 1];
  assert.equal(savedRequest.url, "/api/report?mode=demo");
  assert.equal(JSON.parse(savedRequest.options.body).portfolio.equity, "234567");
  assert.equal(JSON.parse(storage.get("daily-desk-v1:demo")).equity, "234567");
  assert.equal(storage.has("daily-desk-v1:market"), false);
  assert.equal(element("portfolio").open, false);
}

testDemoPortfolio().catch(error => {
  console.error(error);
  process.exitCode = 1;
});
