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
    addEventListener(type, run) { if (type === "click") this.click = run; },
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
let posted = [];    // every POST sent
let postReply = null;

const context = {
  document,
  Date: class extends Date { static now() { return now; } },
  AbortController,
  setTimeout(run, ms) { const t = {run, ms}; timeouts.push(t); return t; },
  clearTimeout(t) { timeouts = timeouts.filter((other) => other !== t); },
  setInterval(run) { everySecond = run; },
  fetch(url, options) {
    if (options.method !== "POST") return reply(options.signal);
    posted.push({url, headers: options.headers, mode: options.mode || null});
    return postReply();
  },
};

const good = (state) => () => Promise.resolve({status: 200, json: () => Promise.resolve(state)});
const settle = () => new Promise((done) => setImmediate(done));
const seen = {};

function classesOf(at) {   // "text=class" of every element that has a class
  const own = at.className ? [at.textContent + "=" + at.className] : [];
  return own.concat(...at.children.map(classesOf));
}

function look(name) {
  seen[name] = {
    down: document.body.classList.contains("down"),
    stale: byId("signals-panel").classList.contains("stale"),
    listStale: byId("ipos-panel").classList.contains("stale"),
    status: byId("status").textContent,
    title: document.title,
    alarms: byId("alarms").textContent,
    signals: byId("#signals-panel h2").textContent,
    rows: byId("signals").textContent,
    classes: classesOf(byId("signals")),
    ipos: byId(".list h2").textContent,
  };
}

function lookAtViews(name) {
  const rows = byId("ipos").children[0];
  seen[name] = {
    backtest: document.body.classList.contains("backtest"),
    down: document.body.classList.contains("down"),
    heading: byId("#backtest-panel h2").textContent,
    runDisabled: byId("run").disabled,
    runText: byId("run-text").textContent,
    error: byId("run-error").hidden ? null : byId("run-error").textContent,
    download: byId("download").hidden ? null : byId("download").href,
    result: byId("backtest").textContent,
    status: byId("status").textContent,
    alarms: byId("alarms").textContent,
    signalRows: byId("signals").textContent,
    iposHead: rows ? rows.children[0].textContent : "",
    pressed: byId("strategies").children.flatMap((choice) => choice.children)
      .filter((c) => c.getAttribute("aria-pressed") === "true").length,
    iposText: byId("ipos").textContent,
    negatives: negatives(byId("backtest")),
  };
}

function negatives(from) {
  return (from.className === "num negative" ? 1 : 0)
    + from.children.reduce((sum, child) => sum + negatives(child), 0);
}

async function views() {   // the LIVE and BACKTEST views
  const button = (strategy, view) => byId("strategies").children[strategy].children[view];
  await next(good(answer));
  lookAtViews("live");
  button(0, 2).click();
  lookAtViews("backtest");
  await next(good({...answer, scan: {...answer.scan, overdue: true}}));
  lookAtViews("backtest_overdue");
  await next(() => Promise.reject(new Error("refused")));
  lookAtViews("backtest_down");
  await next(good(answer));
  lookAtViews("backtest_recovered");
  postReply = () => Promise.resolve(
    {status: 409, json: () => Promise.resolve({message: "Another backtest is running."})});
  byId("run").click();
  await settle();
  lookAtViews("run_refused");
  postReply = () => Promise.reject(new Error("refused"));
  byId("run").click();
  await settle();
  lookAtViews("run_unanswered");
  postReply = () => Promise.resolve({status: 202, json: () => Promise.resolve({message: ""})});
  byId("run").click();
  await settle();
  lookAtViews("run_started");
  button(0, 1).click();
  lookAtViews("live_again");
  if (answer.strategies.length > 1) {
    button(1, 1).click();
    lookAtViews("second_live");
    button(1, 2).click();
    lookAtViews("second_backtest");
  }
  button(0, 2).click();
  const later = (changes) => good(
    {...answer, backtests: answer.backtests.map((test) => ({...test, ...changes}))});
  postReply = () => Promise.resolve(   // a run was started in another tab
    {status: 409, json: () => Promise.resolve({message: "Running: 1 of 9."})});
  byId("run").click();
  await settle();
  await next(later({can_run: false, status: "Running: 5 of 9."}));
  lookAtViews("run_elsewhere");
  await next(later({can_run: true, status: ""}));
  lookAtViews("run_elsewhere_done");
  await next(good({...answer, backtests: undefined,   // a backend from before the backtest
    scan: {...answer.scan, status: "not scanned", message: "Bad token."}}));
  lookAtViews("old_backend");
  await next(good(answer));
  postReply = () => new Promise(() => {});   // the answer to RUN is still on its way
  byId("run").click();
  await settle();
  lookAtViews("run_pending");
  seen.posted = posted;
  let i = 0;
  for (const later of answer.later || []) {   // further answers, with the BACKTEST view open
    await next(good(later));
    lookAtViews("later_" + i++);
  }
  if (answer.strategies.length > 1) {
    button(1, 2).click();
    lookAtViews("other_strategy");
    button(0, 2).click();
    postReply = () => Promise.reject(new Error("refused"));
    byId("run").click();
    await settle();
    button(0, 1).click();
    button(0, 2).click();
    lookAtViews("message_after_change");
  }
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
  if (answer.backtests) await views();
  if (answer.open) {   // open the IPO row of this company
    const find = (from) => from.textContent === answer.open && from.click
      ? from : from.children.map(find).find(Boolean);
    find(byId("ipos")).click();
    lookAtViews("opened");
  }
  process.stdout.write(JSON.stringify(seen));
})();
