"use strict";

var POLL_AFTER_MS = 5000;
var LIMIT_MS = 4000;
var STALE_MS = 15000;

var lastGood = null;   // browser time of the last good answer
var lastTime = "";     // backend time in that answer
var downSince = "";
var busy = false;
var timer = null;
var shown = {};        // what each table was built from, as JSON text
var openSlug = null;
var choices = [];      // the LIVE and BACKTEST buttons
var state = null;
var chosen = {number: 1, view: "live"};
var isDown = false;
var starting = false;  // a POST is under way
var runMessage = "";   // why the last RUN did not start

function el(tag, text, className) {
  var node = document.createElement(tag);
  if (text !== undefined && text !== null) node.textContent = text;
  if (className) node.className = className;
  return node;
}

function byId(id) {
  return document.getElementById(id);
}

function fill(node, children) {
  node.textContent = "";
  children.forEach(function (child) { node.appendChild(child); });
}

function orNa(value) {
  return value === null ? "n/a" : value;
}

function cell(value, className) {
  return el("td", orNa(value), value === null ? className + " dim" : className);
}

function timePart(text) {
  return text ? text.split(" ").pop() : "";
}

function table(headings, numeric) {
  var result = el("table");
  var row = result.createTHead().insertRow();
  headings.forEach(function (heading, i) {
    var th = el("th", heading, numeric.indexOf(i) < 0 ? "" : "num");
    th.scope = "col";
    row.appendChild(th);
  });
  result.appendChild(el("tbody"));
  return result;
}

function wideRow(body, columns, text, className) {
  var cell = el("td", text, className);
  cell.colSpan = columns;
  body.insertRow().appendChild(cell);
  return cell;
}

// Rebuild only what changed, so the open row, scroll position and focus survive.
function changed(name, data) {
  var text = JSON.stringify(data);
  if (shown[name] === text) return false;
  shown[name] = text;
  return true;
}

function replaceKeepingScroll(box, node) {
  var top = box.scrollTop;
  var left = box.scrollLeft;
  fill(box, [node]);
  box.scrollTop = top;
  box.scrollLeft = left;
}

function showSignals() {
  var status = state.scan.status;
  if (!changed("signals", [state.signals, status, state.scan.unchecked, chosen.number])) return;
  var signals = state.signals.filter(function (signal) { return signal.strategy === chosen.number; });
  var headings = ["S", "STATE", "SYMBOL", "COMPANY", "DAY", "WINDOW", "LISTING HIGH",
    "BELOW HIGH", "BUY RANGE", "STOP", "ENTRY", "+25%", "+50%"];
  var result = table(headings, [4, 6, 7, 8, 9, 10, 11, 12]);
  var body = result.tBodies[0];
  signals.forEach(function (signal) {
    var row = body.insertRow();
    [[signal.strategy, ""], [signal.state, "wrap " + signal.tone], [signal.symbol, "white"],
      [signal.name, "wrap"], [signal.day, "num"],
      // "|| null": an older backend does not send these
      [signal.window || null, "wrap " + (signal.window_tone || "")], [signal.high, "num"],
      [signal.below || null, "num"], [signal.buy, "num"], [signal.stop, "num"], [signal.entry, "num white"],
      [signal.target_25, "num"], [signal.target_50, "num"]].forEach(function (pair) {
      row.appendChild(cell(pair[0], pair[1]));
    });
    wideRow(body, headings.length, signal.lines.slice(1).map(function (line) {
      return line.trim();
    }).join("\n"), "lines");
  });
  if (!signals.length) {
    var skipped = state.scan.unchecked;
    var empty = status === "ok" ? "No matching companies." + (skipped
      ? " " + skipped + " could not be checked, see data problems." : "")
      : status === "starting" ? "First scan running" : "NOT SCANNED";
    wideRow(body, headings.length, empty, "empty");
  }
  replaceKeepingScroll(byId("signals"), result);
}

function link(label, address) {
  var line = el("div", label + ": ");
  if (typeof address === "string" && address.indexOf("https://") === 0) {
    line.textContent = "";
    var anchor = el("a", label);
    anchor.href = address;
    anchor.target = "_blank";
    anchor.rel = "noopener noreferrer";
    line.appendChild(anchor);
  } else {
    line.appendChild(el("span", "n/a"));
  }
  return line;
}

function detail(ipo) {
  var box = el("div");
  if (ipo.financials) {
    var years = ipo.financials.years;
    var result = table(["RS CRORE"].concat(years), years.map(function (_, i) { return i + 1; }));
    ipo.financials.rows.forEach(function (item) {
      var row = result.tBodies[0].insertRow();
      row.appendChild(el("td", item.label));
      item.values.forEach(function (value) {
        var below = value !== null && value.charAt(0) === "-";
        row.appendChild(el("td", orNa(value), below ? "num negative" : "num"));
      });
    });
    box.appendChild(result);
  } else {
    box.appendChild(el("div", "Financials: n/a"));
  }
  var kind = ipo.figures ? ipo.figures + (ipo.figures_at ? ", as of " + ipo.figures_at + " IST" : "")
    : "not open yet";
  box.appendChild(el("div", "Subscription figures: " + kind, "dim"));
  if (ipo.note) box.appendChild(el("div", ipo.note, "warn"));
  if (ipo.daily) box.appendChild(el("div", ipo.daily, "dim"));
  box.appendChild(link("Prospectus", ipo.prospectus));
  box.appendChild(link("Anchor book (NSE, PDF in a zip)", ipo.anchor));
  return box;
}

function ipoRow(body, ipo, columns) {
  var row = body.insertRow();
  var subscription = ipo.figures === "final" ? "num" : "num dim";
  row.appendChild(el("td", orNa(ipo.symbol), ipo.symbol_confirmed ? "white" : "dim"));

  var name = el("td", null, "wrap white");
  var button = el("button", ipo.name);
  button.type = "button";
  button.setAttribute("data-slug", ipo.slug);
  button.setAttribute("aria-expanded", "false");
  button.addEventListener("click", function () { toggle(ipo.slug); });
  name.appendChild(button);
  row.appendChild(name);

  var view = ipo.views[chosen.number - 1];
  row.appendChild(el("td", view.text, "wrap " + view.tone));
  [[ipo.qib, subscription], [ipo.retail, subscription], [ipo.nii, subscription],
    [ipo.total, subscription], [ipo.size, "num"], [ipo.price, "num"], [ipo.open, "num"],
    [ipo.close, "num"], [ipo.listing, "num"], [ipo.market_cap, "num"]].forEach(function (pair) {
    row.appendChild(cell(pair[0], pair[1]));
  });

  if (ipo.slug === openSlug) {
    button.setAttribute("aria-expanded", "true");
    wideRow(body, columns, null, "detail").appendChild(detail(ipo));
  }
}

function showIpos() {
  if (!changed("ipos", [state.ipos, state.strategies, openSlug, chosen.number])) return;
  var names = state.strategies.filter(function (s) { return s.number === chosen.number; })
    .map(function (s) { return s.number + ") " + s.name.toUpperCase(); });
  var headings = ["SYMBOL", "COMPANY"].concat(names, ["QIB", "RETAIL", "NII", "TOTAL",
    "SIZE RS CR", "PRICE", "OPEN", "CLOSE", "LISTING", "MKT CAP RS CR"]);
  var first = 2 + names.length;
  var numeric = [];
  for (var i = first; i < headings.length; i++) numeric.push(i);
  var result = table(headings, numeric);
  var body = result.tBodies[0];
  ["open", "upcoming", "closed"].forEach(function (group) {
    var members = state.ipos.filter(function (ipo) { return ipo.group === group; });
    var row = body.insertRow();
    row.className = "group";
    var heading = el("td", group.toUpperCase() + " (" + members.length + ")");
    heading.colSpan = headings.length;
    row.appendChild(heading);
    members.forEach(function (ipo) { ipoRow(body, ipo, headings.length); });
  });

  var focused = document.activeElement && document.activeElement.getAttribute("data-slug");
  replaceKeepingScroll(byId("ipos"), result);
  if (focused) {
    Array.prototype.forEach.call(result.querySelectorAll("button"), function (button) {
      if (button.getAttribute("data-slug") === focused) button.focus({preventScroll: true});
    });
  }
}

function toggle(slug) {
  openSlug = openSlug === slug ? null : slug;
  showIpos();
}

function showProblems() {
  if (!changed("problems", state.problems)) return;
  var list = el("ol");
  state.problems.forEach(function (line) { list.appendChild(el("li", line)); });
  replaceKeepingScroll(byId("problems"), state.problems.length ? list : el("p", "None."));
}

function resultTable(part) {
  var made = table(part.headings, part.numeric);
  part.rows.forEach(function (values) {
    var row = made.tBodies[0].insertRow();
    values.forEach(function (value, i) {
      var kind = i === values.length - 1 ? "wrap" : "";
      if (part.numeric.indexOf(i) >= 0) {
        kind = value !== null && value.charAt(0) === "-" ? "num negative" : "num";
      }
      row.appendChild(cell(value, kind));
    });
  });
  return made;
}

function lineList(lines, className) {
  if (!lines.length) return el("p", "None.");
  var list = el("ul", null, className);
  lines.forEach(function (line) { list.appendChild(el("li", line)); });
  return list;
}

function resultView(result) {
  var box = el("div");
  box.appendChild(el("div", result.heading, "white"));
  box.appendChild(lineList(result.labels, "legend"));
  result.tables.forEach(function (part) {
    box.appendChild(el("h3", part.title));
    box.appendChild(resultTable(part));
  });
  result.lists.forEach(function (part) {
    box.appendChild(el("h3", part.title));
    box.appendChild(lineList(part.lines, "legend"));
  });
  return box;
}

function showBacktest() {
  var test = state && state.backtests && state.backtests[chosen.number - 1];
  byId("run").disabled = !test || !test.can_run || starting || isDown;
  if (!test) return;
  if (!test.can_run) runMessage = "";  // the status now says why
  byId("run-text").textContent = runMessage || test.status;
  byId("run-error").textContent = test.error || "";
  byId("run-error").hidden = !test.error;
  byId("download").href = "/api/backtest/" + test.number + ".csv";
  byId("download").hidden = !test.result;
  if (changed("backtest", [test.number, test.result])) {
    replaceKeepingScroll(byId("backtest"), test.result ? resultView(test.result) : el("div"));
  }
}

function run() {
  starting = true;
  runMessage = "";
  showBacktest();
  var control = new AbortController();
  var limit = setTimeout(function () { control.abort(); }, LIMIT_MS);
  var unanswered = "The backend did not answer.";
  // No `mode` here: with this page's referrer policy, "same-origin" would send Origin: null.
  fetch("/api/backtest/" + chosen.number,
    {method: "POST", headers: {"X-Scanner": "run"}, signal: control.signal})
    .then(function (response) {
      if (response.status === 202) return "";
      return response.json().then(function (answer) { return answer.message || unanswered; });
    })
    .catch(function () { return unanswered; })
    .then(function (message) {
      clearTimeout(limit);
      starting = false;
      runMessage = message;
      showBacktest();
      poll();
    });
}

function markChosen() {
  document.body.classList.toggle("backtest", chosen.view === "backtest");
  choices.forEach(function (choice) {
    var pressed = choice.number === chosen.number && choice.view === chosen.view;
    choice.button.setAttribute("aria-pressed", String(pressed));
  });
}

function choose(number, view) {
  chosen = {number: number, view: view};
  runMessage = "";
  markChosen();
  if (!state) return;
  showSignals();
  showIpos();
  showBacktest();
}

function showStrategies() {
  if (!changed("strategies", state.strategies)) return;
  choices = [];
  fill(byId("strategies"), state.strategies.map(function (s) {
    var box = el("span", null, "choice");
    box.appendChild(el("span", s.number + ") " + s.name));
    ["live", "backtest"].forEach(function (view) {
      var button = el("button", view.toUpperCase());
      button.type = "button";
      button.addEventListener("click", function () { choose(s.number, view); });
      choices.push({number: s.number, view: view, button: button});
      box.appendChild(button);
    });
    return box;
  }));
  markChosen();
}

function item(label, value) {
  var span = el("span", label + " ");
  if (value) span.appendChild(el("b", value));
  return span;
}

function showStatus(down) {
  var parts = [el("span", down ? "BACKEND NOT ANSWERING" : "BACKEND RUNNING")];
  if (state) {
    var scan = state.scan;
    var words = {"ok": "OK", "not scanned": "NOT SCANNED", "failed": "FAILED"};
    parts.push(item("LAST SCAN", scan.finished
      ? timePart(scan.finished) + " (" + scan.seconds_ago + " s ago) " + (scan.overdue ? "OVERDUE" : words[scan.status])
        + (scan.unchecked ? ", " + scan.unchecked + " NOT CHECKED" : "")
        + ", every " + state.interval + " s"
      : "first scan running"));
    parts.push(item("DATA", state.source));
    parts.push(item("MARKET", state.market.toUpperCase() + (state.sample ? " (SAMPLE TIME)" : "")));
    parts.push(item("IPO DATA", orNa(state.ipo_data.as_of) + (state.ipo_data.old ? " OLD" : "")));
  }
  fill(byId("status"), parts);
}

function showAlarms(down) {
  var lines = [];
  if (down) {
    lines.push("BACKEND NOT ANSWERING since " + downSince
      + ". The scanner has stopped or is stuck. Everything below is old.");
  } else {
    var scan = state.scan;
    if (scan.status === "not scanned" || scan.status === "failed") {
      lines.push((scan.status === "failed" ? "SCAN FAILED: " : "NOT SCANNED: ") + scan.message
        + (scan.last_ok ? " Last good scan " + scan.last_ok + " IST." : " No good scan yet."));
    }
    if (scan.overdue) lines.push("SCAN OVERDUE");
    if (state.ipo_data.message) lines.push(state.ipo_data.message);
    if (scan.warning) lines.push(scan.warning);
  }
  var nodes = lines.map(function (line) { return el("div", line, "alarm"); });
  if (state && state.sample) {
    nodes.push(el("div", "SAMPLE DATA - NOT LIVE SIGNALS. All companies and prices are made up.",
      "alarm sample"));
  }
  if (changed("alarms", nodes.map(function (node) { return node.textContent; }))) {
    fill(byId("alarms"), nodes);
  }
}

function showTitles(down) {
  var overdue = Boolean(state && state.scan.overdue);
  byId("signals-panel").classList.toggle("stale", overdue);
  byId("ipos-panel").classList.toggle("stale", overdue);
  document.querySelector("#signals-panel h2").textContent = "SIGNALS" + (down || overdue ? " OLD" : "");
  document.querySelector(".list h2").textContent = "IPO LIST" + (down || overdue ? " OLD" : "");
  // An overdue live scan says nothing about the age of a backtest.
  document.querySelector("#backtest-panel h2").textContent = "BACKTEST" + (down ? " OLD" : "");
  byId("problems-title").textContent = "DATA PROBLEMS"
    + (state ? " (" + state.problems.length + ")" : "") + (down ? " OLD" : "");
  var status = state && state.scan.status;
  document.title = down ? "NOT RUNNING - IPO scanner"
    : status === "not scanned" || status === "failed" ? "NOT SCANNED - IPO scanner" : "IPO scanner";
}

function showAll(down) {
  isDown = down;
  document.body.classList.toggle("down", down);
  showStatus(down);
  showAlarms(down);
  showTitles(down);
  showBacktest();  // last, so that nothing wrong in it can hide an alarm
}

function good(answer) {
  state = answer;
  lastGood = Date.now();
  lastTime = timePart(answer.time);
  downSince = "";
  byId("time").textContent = answer.time + " IST";
  showStrategies();
  showSignals();
  showIpos();
  showProblems();
  showAll(false);
}

function down() {
  if (!downSince) downSince = lastTime || new Date().toLocaleTimeString("en-GB");
  showAll(true);
}

function poll() {
  if (busy) return;
  busy = true;
  clearTimeout(timer);
  var control = new AbortController();
  var limit = setTimeout(function () { control.abort(); }, LIMIT_MS);
  fetch("/api/state", {cache: "no-store", signal: control.signal})
    .then(function (response) {
      if (response.status !== 200) throw new Error("status " + response.status);
      return response.json();
    })
    .then(good)
    .catch(down)
    .finally(function () {
      clearTimeout(limit);
      busy = false;
      timer = setTimeout(poll, POLL_AFTER_MS);
    });
}

setInterval(function () {
  if (lastGood !== null && Date.now() - lastGood > STALE_MS) down();
}, 1000);

document.addEventListener("visibilitychange", function () {
  if (document.visibilityState === "visible") poll();
});

byId("run").addEventListener("click", run);
poll();
