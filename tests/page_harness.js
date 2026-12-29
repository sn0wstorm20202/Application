// Runs terminal.js against a minimal stand-in for the browser and prints what the page showed.
// Usage: node page_harness.js <terminal.js>, the /api/state answer on stdin.
"use strict";
const fs = require("fs");
const vm = require("vm");
const answer = JSON.parse(fs.readFileSync(0, "utf8"));

function node(tag) {
  const classes = new Set();
  let text = "";
  const made = {
    tag, children: [], attributes: {}, className: "", scrollTop: 0, scrollLeft: 0,
    get textContent() { return text + this.children.map((c) => c.textContent).join(""); },
    set textContent(value) { text = String(value); this.children = []; },
    appendChild(child) { this.children.push(child); return child; },
    insertRow() { return this.appendChild(node("tr")); },
    createTHead() { return this.appendChild(node("thead")); },
    get tBodies() { return this.children.filter((c) => c.tag === "tbody"); },
    setAttribute(name, value) { this.attributes[name] = value; },
    getAttribute(name) { return name in this.attributes ? this.attributes[name] : null; },
    addEventListener() {},
    querySelectorAll() { return []; },
    classList: {
      toggle(name, on) { if (on) classes.add(name); else classes.delete(name); },
      contains(name) { return classes.has(name); },
    },
  };
  return made;
}

const ids = {};
const byId = (id) => ids[id] || (ids[id] = node("div"));
const document = {
  body: node("body"), title: "", activeElement: null, visibilityState: "visible",
  createElement: node, getElementById: byId, querySelector: byId, addEventListener() {},
};
let now = 0;
let timeouts = [];
let everySecond = null;
let reply = null;   // how the next request is answered

const context = {
  document,
  Date: class extends Date { static now() { return now; } },
  AbortController,
  setTimeout(run, ms) { const t = {run, ms}; timeouts.push(t); return t; },
  clearTimeout(t) { timeouts = timeouts.filter((other) => other !== t); },
  setInterval(run) { everySecond = run; },
  fetch(url, options) { return reply(options.signal); },
};

const good = (state) => () => Promise.resolve({status: 200, json: () => Promise.resolve(state)});
const settle = () => new Promise((done) => setImmediate(done));
const seen = {};

function look(name) {
  seen[name] = {
    down: document.body.classList.contains("down"),
    stale: byId("signals-panel").classList.contains("stale"),
    listStale: byId("ipos-panel").classList.contains("stale"),
    status: byId("status").textContent,
    title: document.title,
    alarms: byId("alarms").textContent,
    signals: byId("#signals-panel h2").textContent,
    ipos: byId(".list h2").textContent,
  };
}

async function next(how) {   // fire the 5 second timer and let the answer arrive
  reply = how;
  const poll = timeouts.filter((t) => t.ms === 5000).pop();
  timeouts = timeouts.filter((t) => t !== poll);
  poll.run();
  await settle();
}

(async function () {
  reply = good(answer);
  vm.runInNewContext(fs.readFileSync(process.argv[2], "utf8"), context);
  await settle();
  look("good");
  await next(good({...answer, scan: {...answer.scan, overdue: true}}));
  look("overdue");
  await next(() => Promise.reject(new Error("refused")));
  look("refused");
  await next(good(answer));
  look("recovered");
  await next(() => Promise.resolve({status: 500, json: () => Promise.resolve(answer)}));
  look("error_status");
  await next(good(answer));
  await next((signal) => new Promise((ok, fail) => {
    signal.addEventListener("abort", () => fail(new Error("aborted")));
  }));
  timeouts.filter((t) => t.ms === 4000).forEach((t) => t.run());
  await settle();
  look("too_slow");
  await next(good(answer));
  now += 14000;
  everySecond();
  look("fourteen_seconds");
  now += 2000;
  everySecond();
  look("sixteen_seconds");
  process.stdout.write(JSON.stringify(seen));
})();
