// Runs terminal.js against a minimal stand-in for the browser and prints what the page showed.
// Usage: node page_harness.js <terminal.js>, the /api/state answer on stdin.
// With "paper" in the answer the paper views are gone through instead of the rest.
// With "steps" in the answer CUP AND HANDLE is driven step by step, its addresses answered from
// "served"; "stored" is what the browser remembered before.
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
    focus() { document.activeElement = this; },
    querySelectorAll(tag) {
      return this.children.flatMap(
        (c) => (c.tag === tag ? [c] : []).concat(c.querySelectorAll(tag)));
    },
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

const kept = {};        // what the page remembers in the browser
if (answer.paper && answer.paper.stored) kept["scanner.hold"] = answer.paper.stored;
if (answer.stored !== undefined) kept["scanner.hold"] = answer.stored;
const broken = () => { throw new Error("blocked"); };

const context = {
  document,
  localStorage: answer.paper && answer.paper.throws ? {getItem: broken, setItem: broken} : {
    getItem: (key) => (key in kept ? kept[key] : null),
    setItem: (key, value) => { kept[key] = String(value); },
  },
  Date: class extends Date { static now() { return now; } },
  AbortController,
  setTimeout(run, ms) { const t = {run, ms}; timeouts.push(t); return t; },
  clearTimeout(t) { timeouts = timeouts.filter((other) => other !== t); },
  setInterval(run) { everySecond = run; },
  fetch(url, options) {
    if (url.indexOf("/api/activity/") === 0) return activity(url, options.signal);
    if (url.indexOf("/api/cup/") === 0 && options.method !== "POST") return cup(url);
    if (options.method !== "POST") return reply(options.signal);
    posted.push({url, headers: options.headers, mode: options.mode || null});
    return postReply();
  },
};

// The answer to /api/activity/: from "activity" of the input by address, else 404.
let activityAnswers = answer.activity || {};
let activityDown = false;
const asked = [];
function activity(url) {
  asked.push(url);
  if (activityDown) return Promise.reject(new Error("refused"));
  const found = activityAnswers[url];
  return Promise.resolve(found
    ? {status: 200, json: () => Promise.resolve(found)} : {status: 404});
}

// The answers to /api/cup/: from "served" by address, else 404. An address can be held back,
// to answer late, or made to fail.
const served = answer.served || {};
const cupAsked = [];
const holding = new Set();
const failing = new Set();
const held = {};
function cup(url) {
  cupAsked.push(url);
  if (failing.has(url)) return Promise.reject(new Error("refused"));
  const body = served[url];
  const made = body === undefined || body === null
    ? {status: 404} : {status: 200, json: () => Promise.resolve(body)};
  if (!holding.has(url)) return Promise.resolve(made);
  return new Promise((done) => (held[url] = held[url] || []).push(() => done(made)));
}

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

async function papers() {   // the TRADE SETUPS and PORTFOLIO views
  const view = (number) => byId("strategies").children[0].children[number];
  const buttons = (id) => byId(id).querySelectorAll("button");
  const named = (id, key) => buttons(id).find((b) => b.getAttribute("data-key") === key);
  function lookAt(name) {
    seen[name] = {
      body: ["backtest", "setups", "portfolio"].filter((c) => document.body.classList.contains(c)),
      title: byId("#paper-panel h2").textContent,
      text: byId("paper-text").textContent,
      error: byId("paper-error").hidden ? null : byId("paper-error").textContent,
      labels: byId("paper-labels").textContent,
      shown: ["setups", "portfolio"].filter((id) => !byId(id).hidden),
      setups: byId("setups").textContent,
      portfolio: byId("portfolio").textContent,
      classes: classesOf(byId("setups")).concat(classesOf(byId("portfolio"))),
      holds: byId("paper-holds").children.map(
        (b) => [b.textContent, b.getAttribute("aria-pressed")]),
      adds: buttons("setups").filter((b) => b.textContent === "ADD").map((b) => b.disabled),
      scroll: byId("setups").scrollTop,
      focused: document.activeElement && document.activeElement.getAttribute("data-key"),
      views: byId("strategies").children[0].children.slice(1).map((b) => b.textContent),
      signals: byId("signals").textContent,
      kept: {...kept},
    };
  }
  await next(good(answer));
  view(3).click();
  lookAt("setups");
  const open = named("setups", answer.paper.row);
  if (!open) return lookAt("nothing");
  open.click();
  named("setups", answer.paper.row).focus();
  byId("setups").scrollTop = 50;
  lookAt("opened");
  await next(good(answer.paper.later));
  lookAt("refreshed");
  view(4).click();
  lookAt("portfolio");
  if (byId("paper-holds").children.length > 1) byId("paper-holds").children[1].click();
  lookAt("longer");
  view(3).click();
  lookAt("setups_longer");
  const add = () => buttons("setups").find((b) => b.textContent === "ADD");
  let release;
  postReply = () => new Promise((done) => { release = done; });
  add().click();
  await settle();
  lookAt("add_pending");
  seen.posted = posted.slice();
  release({status: 200, json: () => Promise.resolve({message: ""})});
  await settle();
  await next(() => Promise.reject(new Error("refused")));
  lookAt("down");
  await next(good(answer));
  lookAt("recovered");
  await next(good({...answer, papers: undefined}));
  lookAt("old_backend");
  view(4).click();
  lookAt("old_backend_portfolio");
  view(1).click();
  lookAt("old_backend_live");
}

async function refusedAdd() {
  byId("strategies").children[0].children[3].click();
  postReply = () => Promise.resolve(
    {status: 409, json: () => Promise.resolve({message: "LATE is already a paper trade."})});
  byId("setups").querySelectorAll("button").find((b) => b.textContent === "ADD").click();
  await settle();
  seen.refused_add = {
    text: byId("paper-text").textContent,
    adds: byId("setups").querySelectorAll("button")
      .filter((b) => b.textContent === "ADD").map((b) => b.disabled),
    posted: posted.slice(),
  };
  if (!answer.paper.message_later) return;
  now += 60000;  // a minute later the backend has something else to say
  await next(good({...answer, papers: [{...answer.papers[0], message: answer.paper.message_later}]}));
  seen.after_refused_add = {text: byId("paper-text").textContent};
}

// The details of an opened stock in all four views. "details" of the input names what to open;
// "activity" are the answers by address, "later" those of a second round.
async function details() {
  const what = answer.details;
  const view = (number) => byId("strategies").children[0].children[number];
  const buttons = (id) => byId(id).querySelectorAll("button");
  const named = (id, key) => buttons(id).find((b) => b.getAttribute("data-key") === key);
  const click = async (id, key) => { named(id, key).click(); await settle(); };
  function lookAt(name) {
    seen[name] = {asked: asked.slice(), alarms: byId("alarms").textContent,
      down: document.body.classList.contains("down"),
      focused: document.activeElement && document.activeElement.getAttribute("data-key")};
    for (const id of ["signals", "ipos", "backtest", "setups", "portfolio"]) {
      seen[name][id] = byId(id).textContent;
      seen[name][id + "_scroll"] = byId(id).scrollTop;
      seen[name][id + "_pressed"] = buttons(id)
        .filter((b) => b.getAttribute("aria-pressed") === "true").map((b) => b.textContent);
      seen[name][id + "_buttons"] = buttons(id).map((b) => b.getAttribute("data-key"));
    }
  }
  await next(good(answer));
  lookAt("start");
  await click("ipos", "ipo " + what.slug);
  lookAt("ipo");
  const signal = "signal 1 " + what.signal;
  await click("signals", signal);
  lookAt("signal");
  await click("signals", "hold " + signal + " Longer hold");
  lookAt("signal_longer");
  await click("signals", "hold " + signal + " Shorter hold");
  view(2).click();
  await settle();
  const trade = "backtest 1 " + what.backtest;
  await click("backtest", trade);
  lookAt("backtest");
  await click("backtest", "hold " + trade + " Longer hold");
  lookAt("backtest_longer");
  await click("backtest", "hold " + trade + " Shorter hold");
  const days = buttons("backtest").find((b) => b.getAttribute("data-key").startsWith("days "));
  const key = days.getAttribute("data-key");
  days.click();
  named("backtest", key).focus();
  byId("backtest").scrollTop = 40;
  await settle();
  lookAt("days");
  await next(good(answer));
  lookAt("refreshed");
  view(3).click();
  await settle();
  await click("setups", "1 " + what.row);
  byId("setups").scrollTop = 50;
  named("setups", "1 " + what.row).focus();
  lookAt("setups");
  view(4).click();
  await settle();
  lookAt("portfolio");
  view(3).click();
  await settle();
  activityAnswers = what.later;
  await next(good(answer));
  lookAt("later");
  activityDown = true;
  await next(good(answer));
  lookAt("failed");
  activityDown = false;
  await next(() => Promise.reject(new Error("refused")));
  lookAt("down");
  activityAnswers = {};
  await next(good(answer));
  lookAt("gone");
  await next(good({...answer, preview: "TEST PREVIEW, saved data"}));
  lookAt("preview");
  await next(() => Promise.reject(new Error("refused")));
  lookAt("preview_down");
}

// PORTFOLIO on the longer hold with one row opened, then two good answers. "longer" of the
// input names the row.
async function longerPortfolio() {
  byId("strategies").children[0].children[4].click();
  await next(good(answer));
  byId("paper-holds").children[1].click();
  await settle();
  byId("portfolio").querySelectorAll("button")
    .find((b) => b.getAttribute("data-key") === answer.longer.row).click();
  await settle();
  seen.opened = asked.slice();
  await next(good(answer));
  await next(good(answer));
  seen.refreshed = asked.slice();
}

function tags(from, wanted) {
  return (wanted.includes(from.tag) ? 1 : 0)
    + from.children.reduce((sum, child) => sum + tags(child, wanted), 0);
}

// CUP AND HANDLE: "steps" of the input, each [what, ...].
async function cupSteps() {
  const calm = async () => { for (let i = 0; i < 5; i++) await settle(); };
  const pressed = (id) => byId(id).querySelectorAll("button")
    .filter((b) => b.getAttribute("aria-pressed") === "true").map((b) => b.textContent);
  function lookAt(name) {
    seen[name] = {
      body: ["cup", "down", "backtest", "setups", "portfolio"]
        .filter((c) => document.body.classList.contains(c)),
      band: byId("strategies").textContent,
      chosen: byId("strategies").children.map((choice) => choice.children
        .filter((c) => c.getAttribute("aria-pressed") === "true").map((c) => c.textContent)),
      docTitle: document.title,
      title: byId("#cup-panel h2").textContent,
      versions: byId("cup-versions").children.map((b) => b.textContent),
      charts: byId("cup-charts").children.map((b) => b.textContent),
      version: pressed("cup-versions"),
      chart: pressed("cup-charts"),
      rules: byId("cup-rules").textContent,
      head: byId("cup-head").textContent,
      headClass: byId("cup-head").className,
      message: byId("cup-message").textContent,
      labels: byId("cup-labels").textContent,
      testHidden: Boolean(byId("cup-test").hidden),
      runDisabled: byId("cup-run").disabled,
      runText: byId("cup-run-text").textContent,
      download: byId("cup-download").hidden ? null : byId("cup-download").href,
      table: byId("cup").textContent,
      classes: classesOf(byId("cup")),
      keys: byId("cup").querySelectorAll("button").map((b) => b.getAttribute("data-key")),
      rows: byId("cup").querySelectorAll("tr").length,
      problemsTitle: byId("cup-problems-title").textContent,
      problems: byId("cup-problems").textContent,
      kept: {...kept},
      asked: cupAsked.slice(),
      posted: posted.slice(),
      foreign: Object.values(ids).reduce((sum, at) => sum + tags(at, ["img", "script"]), 0),
      signals: byId("signals").textContent,
      ipos: byId("ipos").textContent,
      paper: byId("paper-text").textContent,
      activityAsked: asked.slice(),
    };
  }
  for (const [what, first, second] of answer.steps) {
    if (what === "band") {
      byId("strategies").children[first].children[second].click();
    } else if (what === "click") {
      const found = byId(first).querySelectorAll("button")
        .find((b) => b.getAttribute("data-key") === second);
      if (!found) throw new Error("no button " + second + " in " + first);
      found.focus();
      found.click();
    } else if (what === "press") {
      byId(first).click();
    } else if (what === "poll") {
      await next(good(first || answer));
    } else if (what === "down") {
      await next(() => Promise.reject(new Error("refused")));
    } else if (what === "serve") {
      served[first] = second;
    } else if (what === "hold") {
      holding.add(first);
    } else if (what === "release") {
      holding.delete(first);
      (held[first] || []).splice(0).forEach((done) => done());
    } else if (what === "fail") {
      failing.add(first);
    } else if (what === "unfail") {
      failing.delete(first);
    } else if (what === "post") {
      postReply = () => Promise.resolve(
        {status: first, json: () => Promise.resolve({message: second})});
    } else if (what === "look") {
      lookAt(first);
    } else {
      throw new Error("unknown step " + what);
    }
    await calm();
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
  if (answer.steps) {
    await cupSteps();
    process.stdout.write(JSON.stringify(seen));
    return;
  }
  if (answer.longer) {
    await longerPortfolio();
    process.stdout.write(JSON.stringify(seen));
    return;
  }
  if (answer.details) {
    await details();
    process.stdout.write(JSON.stringify(seen));
    return;
  }
  if (answer.paper) {
    await (answer.paper.refuse ? refusedAdd() : papers());
    process.stdout.write(JSON.stringify(seen));
    return;
  }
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
