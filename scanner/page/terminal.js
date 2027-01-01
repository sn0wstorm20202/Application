"use strict";

var POLL_AFTER_MS = 5000;
var LIMIT_MS = 4000;
var STALE_MS = 15000;
var HOLD_KEY = "scanner.hold";  // the only thing the browser remembers
var NEW_VERSION = "These views need the new version of the scanner. Stop it with Ctrl+C "
  + "and start it again.";

var lastGood = null;   // browser time of the last good answer
var lastTime = "";     // backend time in that answer
var downSince = "";
var busy = false;
var timer = null;
var shown = {};        // what each table was built from, as JSON text
var openSlug = null;
var choices = [];      // the view buttons of every strategy
var state = null;
var chosen = {number: 1, view: "live"};
var isDown = false;
var starting = false;  // a POST is under way
var runMessage = "";   // why the last RUN did not start
var holdName = remembered();  // SHORTER or LONGER HOLD, for both paper views
var openRows = {};     // paper rows that are open, by strategy and symbol
var adding = false;    // the answer to ADD is awaited
var addMessage = "";   // why the last ADD was refused
var answers = {};      // the details of opened stocks, by view, strategy and symbol
var asking = {};       // those whose answer is awaited
var openDays = {};     // joined lines of an activity list that show each day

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
  var signals = state.signals.filter(function (signal) { return signal.strategy === chosen.number; });
  var opened = signals.filter(function (signal) { return openRows[signalKey(signal.symbol)]; });
  redrawPaper("signals", [state.signals, status, state.scan.unchecked, chosen.number,
    opened.map(function (signal) { return detailState("live", signal.symbol); })],
    function () { return signalsTable(signals, status); });
}

function signalKey(symbol) {
  return "signal " + chosen.number + " " + symbol;
}

function signalsTable(signals, status) {
  var headings = ["S", "STATE", "SYMBOL", "COMPANY", "QIB", "DAY", "WINDOW", "LISTING HIGH",
    "BELOW HIGH", "BUY RANGE", "STOP", "ENTRY", "+25%", "+50%"];
  var result = table(headings, [4, 5, 7, 8, 9, 10, 11, 12, 13]);
  var body = result.tBodies[0];
  signals.forEach(function (signal) {
    var row = body.insertRow();
    var key = signalKey(signal.symbol);
    [[signal.strategy, ""], [signal.state, "wrap " + signal.tone], [signal.symbol, "white"],
      [signal.name, "wrap"], [signal.qib || null, "num"], [signal.day, "num"],
      // "|| null": an older backend does not send these
      [signal.window || null, "wrap " + (signal.window_tone || "")], [signal.high, "num"],
      [signal.below || null, "num"], [signal.buy, "num"], [signal.stop, "num"], [signal.entry, "num white"],
      [signal.target_25, "num"], [signal.target_50, "num"]].forEach(function (pair) {
      row.appendChild(cell(pair[0], pair[1]));
    });
    var symbol = row.children[2];
    symbol.textContent = "";
    symbol.appendChild(openButton(signal.symbol, key, "live", signal.symbol));
    wideRow(body, headings.length, signal.lines.slice(1).map(function (line) {
      return line.trim();
    }).join("\n"), "lines");
    if (openRows[key]) {
      wideRow(body, headings.length, null, "detail")
        .appendChild(detailsBlock("live", signal.symbol, key));
    }
  });
  if (!signals.length) {
    var skipped = state.scan.unchecked;
    var empty = status === "ok" ? "No matching companies." + (skipped
      ? " " + skipped + " could not be checked, see data problems." : "")
      : status === "starting" ? "First scan running" : "NOT SCANNED";
    wideRow(body, headings.length, empty, "empty");
  }
  return result;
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
  button.setAttribute("data-key", "ipo " + ipo.slug);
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
    var cell_ = wideRow(body, columns, null, "detail");
    cell_.appendChild(detail(ipo));
    if (ipo.symbol) cell_.appendChild(detailsBlock("live", ipo.symbol, "ipo " + ipo.slug));
  }
}

function openIpo() {
  return state.ipos.filter(function (ipo) { return ipo.slug === openSlug && ipo.symbol; })[0];
}

function showIpos() {
  var opened = openIpo();
  redrawPaper("ipos", [state.ipos, state.strategies, openSlug, chosen.number,
    opened ? detailState("live", opened.symbol) : null], iposTable);
}

function iposTable() {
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
  return result;
}

function toggle(slug) {
  openSlug = openSlug === slug ? null : slug;
  showIpos();
  var opened = openIpo();
  if (opened) ask("live", opened.symbol);
}

function showProblems() {
  if (!changed("problems", state.problems)) return;
  var list = el("ol");
  state.problems.forEach(function (line) { list.appendChild(el("li", line)); });
  replaceKeepingScroll(byId("problems"), state.problems.length ? list : el("p", "None."));
}

function backtestKey(symbol) {
  return "backtest " + chosen.number + " " + symbol;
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
    if (!part.opens) return;  // only the list of trades can be opened
    var symbol = values[0];
    var key = backtestKey(symbol);
    row.children[0].textContent = "";
    row.children[0].className = "white";
    row.children[0].appendChild(openButton(symbol, key, "backtest", symbol));
    if (openRows[key]) {
      wideRow(made.tBodies[0], values.length, null, "detail")
        .appendChild(detailsBlock("backtest", symbol, key));
    }
  });
  return made;
}

function openTrades() {
  var test = state && state.backtests && state.backtests[chosen.number - 1];
  var symbols = [];
  ((test && test.result && test.result.tables) || []).forEach(function (part) {
    if (!part.opens) return;
    part.rows.forEach(function (values) {
      if (openRows[backtestKey(values[0])]) symbols.push(values[0]);
    });
  });
  return symbols;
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
  redrawPaper("backtest", [test.number, test.result, openTrades().map(function (symbol) {
    return detailState("backtest", symbol);
  })], function () { return test.result ? resultView(test.result) : el("div"); });
}

function remembered() {
  try {
    return localStorage.getItem(HOLD_KEY);
  } catch (error) {
    return null;
  }
}

function chooseHold(name) {
  holdName = name;
  try {
    localStorage.setItem(HOLD_KEY, name);
  } catch (error) {
    // not remembered then
  }
  redraw();
}

function redraw() {
  if (!state) return;
  showSignals();
  showIpos();
  showBacktest();
  showPaper();
}

// The details of one stock: ENTRY, EXIT and ACTIVITY.

function detailsKey(view, symbol) {
  return view + "|" + chosen.number + "|" + symbol;
}

function resultHeading() {
  var test = state && state.backtests && state.backtests[chosen.number - 1];
  return (test && test.result && test.result.heading) || "";
}

// What the block of one stock is built from.
function detailState(view, symbol) {
  return [detailsKey(view, symbol), answers[detailsKey(view, symbol)] || null, holdName,
    openDays];
}

// Ask for the details of one stock, never twice at once.
function ask(view, symbol) {
  var key = detailsKey(view, symbol);
  var number = chosen.number;
  var of = view === "backtest" ? resultHeading() : "";
  if (asking[key]) return;
  asking[key] = true;
  var control = new AbortController();
  var limit = setTimeout(function () { control.abort(); }, LIMIT_MS);
  var old = answers[key] && answers[key].data;
  fetch("/api/activity/" + number + "/" + view + "/" + encodeURIComponent(symbol),
    {cache: "no-store", signal: control.signal})
    .then(function (response) {
      if (response.status === 404) return {missing: true, of: of};
      if (response.status !== 200) throw new Error("status " + response.status);
      return response.json().then(function (data) {
        if (!data.holds || !data.entry) throw new Error("not the details");
        return {data: data, of: of};
      });
    })
    .catch(function () { return {data: old || null, failed: true, of: of}; })
    .then(function (answer) {
      clearTimeout(limit);
      asking[key] = false;
      answers[key] = answer;
      redraw();
    });
}

// After each good answer of /api/state: ask again for what is open in the shown view.
function askOpen() {
  if (chosen.view === "live") {
    state.signals.forEach(function (signal) {
      if (signal.strategy === chosen.number && openRows[signalKey(signal.symbol)]) {
        ask("live", signal.symbol);
      }
    });
    var ipo = openIpo();
    if (ipo) ask("live", ipo.symbol);
  } else if (chosen.view === "backtest") {  // a result does not change, a time may come
    openTrades().forEach(function (symbol) {
      var answer = answers[detailsKey("backtest", symbol)];
      if (!answer || answer.failed || answer.of !== resultHeading()
          || (answer.data && (answer.data.pending || answer.data.retry))) {
        ask("backtest", symbol);
      }
    });
  } else {
    var hold = shownHold(state.papers && state.papers[chosen.number - 1]);
    if (!hold) return;
    var symbols = {};
    var rows = chosen.view === "portfolio" ? hold.portfolio.rows : [];
    if (chosen.view === "setups") {
      hold.setups.groups.forEach(function (group) { rows = rows.concat(group.rows); });
    }
    rows.forEach(function (row) {
      if (openRows[rowKey(row)]) symbols[row.symbol] = true;
    });
    Object.keys(symbols).forEach(function (symbol) { ask("paper", symbol); });
  }
}

function openButton(label, key, view, symbol) {
  var button = el("button", label);
  button.type = "button";
  button.setAttribute("data-key", key);
  button.setAttribute("aria-expanded", String(openRows[key] === true));
  button.addEventListener("click", function () {
    openRows[key] = !openRows[key];
    redraw();
    if (openRows[key]) ask(view, symbol);
  });
  return button;
}

var STATE_TONES = {"done": "signal", "waiting": "wait", "not used": "dim"};

function holdSwitch(holds, shownName, key) {
  var box = el("div", null, "holds");
  holds.forEach(function (hold) {
    var button = el("button", hold.name.toUpperCase());
    button.type = "button";
    button.setAttribute("data-key", "hold " + key + " " + hold.name);
    button.setAttribute("aria-pressed", String(hold.name === shownName));
    button.addEventListener("click", function () { chooseHold(hold.name); });
    box.appendChild(button);
  });
  return box;
}

function exitTable(rules) {
  var made = table(["RULE", "PRICE", "STATE"], []);
  rules.forEach(function (rule) {
    var row = made.tBodies[0].insertRow();
    row.appendChild(el("td", rule.rule, "white"));
    row.appendChild(el("td", rule.text, "wrap"));
    row.appendChild(el("td", rule.state_text, "wrap " + STATE_TONES[rule.state]));
  });
  return made;
}

function activityTable(lines, key) {
  var made = table(["WHEN", "CHART AND CANDLE", "WHAT HAPPENED", "PRICE", "P&L",
    "FOR THE TRADE"], [3, 4]);
  var body = made.tBodies[0];
  lines.forEach(function (line) {
    var row = body.insertRow();
    row.appendChild(el("td", line.when, "white"));
    row.appendChild(el("td", line.where, "wrap"));
    var what = el("td", null, "wrap " + line.tone);
    what.appendChild(el("div", line.what));
    row.appendChild(what);
    row.appendChild(el("td", line.price, "num"));
    // The backtest's gain is a long text that may wrap; an amount must stay whole.
    var long = line.gain.indexOf("(") >= 0 ? "wrap " : "";
    row.appendChild(el("td", line.gain, line.gain ? long + signed(line.gain) : "num"));
    row.appendChild(el("td", line.means, line.provisional ? "wrap wait" : "wrap"));
    if (!line.days.length) return;
    var days = key + " " + line.key;
    var button = el("button", openDays[days] ? "Hide days" : "Show each day", "days");
    button.type = "button";
    button.setAttribute("data-key", "days " + days);
    button.setAttribute("aria-expanded", String(openDays[days] === true));
    button.addEventListener("click", function () {
      openDays[days] = !openDays[days];
      redraw();
    });
    what.appendChild(button);
    if (!openDays[days]) return;
    line.days.forEach(function (day) {
      var each = body.insertRow();
      each.className = "dim";
      [day[0], "daily candle", "Highest high " + day[1], day[1], "", "Trail level " + day[2]]
        .forEach(function (value, i) {
          each.appendChild(el("td", value, i === 3 ? "num" : "wrap"));
        });
    });
  });
  return made;
}

// "stuck": it stays in sight when a wide table around it is scrolled sideways.
function detailsBlock(view, symbol, key) {
  var box = el("div", null, view === "paper" ? "act" : "act stuck");
  var answer = answers[detailsKey(view, symbol)];
  if (!answer) {
    box.appendChild(el("div", "Loading.", "dim"));
    return box;
  }
  if (answer.missing) {
    box.appendChild(el("div", "No details for this stock.", "dim"));
    return box;
  }
  if (answer.failed) {
    box.appendChild(el("div", "The details cannot be had at the moment.", "warn"));
  }
  var data = answer.data;
  if (!data) return box;
  box.appendChild(el("h4", "ENTRY"));
  data.entry.forEach(function (line) { box.appendChild(el("div", line, "white")); });
  data.notes.forEach(function (line) { box.appendChild(el("div", line, "warn")); });
  var hold = data.holds.filter(function (h) { return h.name === holdName; })[0] || data.holds[0];
  if (!hold) return box;
  box.appendChild(el("h4", "EXIT"));
  // "if": only a paper trade has a status, and an older backend sends none
  if (hold.status) {
    box.appendChild(el("div", "Status now: " + hold.status, hold.status_tone));
  }
  // In TRADE SETUPS and PORTFOLIO the switch above the table counts.
  if (view !== "paper") box.appendChild(holdSwitch(data.holds, hold.name, key));
  box.appendChild(hold.exit.length ? exitTable(hold.exit) : el("div", hold.exit_text, "dim"));
  box.appendChild(el("h4", "ACTIVITY"));
  box.appendChild(hold.activity.length ? activityTable(hold.activity, key)
    : el("div", "Nothing has happened yet.", "dim"));
  return box;
}

// A POST of this page. `answered` gets "" or why it was refused.
function post(address, word, done, answered) {
  var control = new AbortController();
  var limit = setTimeout(function () { control.abort(); }, LIMIT_MS);
  var unanswered = "The backend did not answer.";
  // No `mode` here: with this page's referrer policy, "same-origin" would send Origin: null.
  fetch(address, {method: "POST", headers: {"X-Scanner": word}, signal: control.signal})
    .then(function (response) {
      if (response.status === done) return "";
      return response.json().then(function (answer) { return answer.message || unanswered; });
    })
    .catch(function () { return unanswered; })
    .then(function (message) {
      clearTimeout(limit);
      answered(message);
      poll();
    });
}

function run() {
  starting = true;
  runMessage = "";
  showBacktest();
  post("/api/backtest/" + chosen.number, "run", 202, function (message) {
    starting = false;
    runMessage = message;
    showBacktest();
  });
}

function add(symbol) {
  adding = true;
  addMessage = "";
  showPaper();
  post("/api/paper/" + chosen.number + "/add/" + encodeURIComponent(symbol), "add", 200,
    function (message) {
      adding = false;
      addMessage = message;
      showPaper();
    });
}

function signed(value) {
  if (value === null) return "num";
  return value.charAt(0) === "-" ? "num negative" : "num signal";
}

function rowKey(row) {
  return chosen.number + " " + row.symbol;
}

function symbolCell(row) {
  var made = el("td", null, "white pin");
  made.appendChild(openButton(row.symbol, rowKey(row), "paper", row.symbol));
  return made;
}

function paperDetail(row) {
  var box = el("div", null, "stuck");
  if (row.booked !== undefined) {
    box.appendChild(el("div", "Booked P&L " + orNa(row.booked) + ", open P&L " + orNa(row.open)
      + ", costs " + orNa(row.costs)));
    if (!row.sales.length) box.appendChild(el("div", "No sale yet.", "dim"));
    row.sales.forEach(function (line) { box.appendChild(el("div", line)); });
  }
  row.notes.forEach(function (line) { box.appendChild(el("div", line, "warn")); });
  if (!box.children.length) box.appendChild(el("div", "No notes.", "dim"));
  box.appendChild(detailsBlock("paper", row.symbol, rowKey(row)));
  return box;
}

// columns: [heading, numeric, function (row) giving the cell]
function paperRows(body, columns, rows) {
  rows.forEach(function (row) {
    var line = body.insertRow();
    columns.forEach(function (column) { line.appendChild(column[2](row)); });
    if (openRows[rowKey(row)]) {
      wideRow(body, columns.length, null, "detail").appendChild(paperDetail(row));
    }
  });
}

function paperTable(columns) {
  var numeric = [];
  columns.forEach(function (column, i) { if (column[1]) numeric.push(i); });
  var made = table(columns.map(function (column) { return column[0]; }), numeric);
  made.children[0].children[0].children[0].className = "pin";  // the SYMBOL heading
  return made;
}

function text(heading, name, kind) {
  return [heading, false, function (row) { return cell(row[name], kind || ""); }];
}

function number(heading, name) {
  return [heading, true, function (row) { return cell(row[name], "num"); }];
}

function gain(heading, name) {
  return [heading, true, function (row) { return cell(row[name], signed(row[name])); }];
}

function statusCell(row) {
  var made = el("td", null, "verdict wrap " + row.tone);
  made.appendChild(el("div", row.status));
  // "if": an older backend does not send it
  if (row.check) made.appendChild(el("div", row.check, "check"));
  if (row.can_add) {
    var button = el("button", "ADD", "add");
    button.type = "button";
    button.disabled = adding || isDown;
    button.setAttribute("data-key", "add " + rowKey(row));
    button.addEventListener("click", function () { add(row.symbol); });
    made.appendChild(button);
  }
  return made;
}

function setupsView(hold) {
  var box = el("div");
  var totals = table(["TOTALS", "TRADES", "OPEN", "CLOSED", "WIN RATE", "P&L RS"], [1, 2, 3, 4, 5]);
  hold.setups.totals.forEach(function (total) {
    var line = totals.tBodies[0].insertRow();
    [[total.name, "white"], [total.trades, "num"], [total.open, "num"], [total.closed, "num"],
      [total.win_rate, "num"], [total.pnl, signed(total.pnl)]].forEach(function (pair) {
      line.appendChild(cell(pair[0], pair[1]));
    });
  });
  box.appendChild(totals);

  var columns = [["SYMBOL", false, symbolCell], ["STATUS", false, statusCell],
    gain("P&L RS", "pnl"), gain("P&L %", "pnl_pct"), text("COMPANY", "name", "wrap"),
    number("QIB", "qib"), text("MARK", "origin", "white"), number("DAY", "day"),
    ["WINDOW", false, function (row) { return cell(row.window, "wrap " + row.window_tone); }],
    text("FIRST CHART", "chart"), number("BOUGHT", "bought"), number("BUY", "buy"),
    number("SHARES", "shares"), number("AMOUNT", "amount"), number("FIRST STOP", "stop"),
    number("+25%", "target_25")];
  if (hold.second_target) columns.push(number("+50%", "target_50"));
  columns.push(text("EXIT", "exit"));
  var result = paperTable(columns);
  var body = result.tBodies[0];
  hold.setups.groups.forEach(function (group) {
    var line = body.insertRow();
    line.className = "group";
    var heading = el("td");
    heading.appendChild(el("div", group.name + " (" + group.rows.length + ")", "stuck"));
    heading.colSpan = columns.length;
    line.appendChild(heading);
    paperRows(body, columns, group.rows);
  });
  box.appendChild(result);
  return box;
}

function portfolioView(hold) {
  var box = el("div");
  var totals = table(hold.portfolio.totals.map(function (pair) { return pair[0]; }),
    hold.portfolio.totals.map(function (_, i) { return i; }));
  var line = totals.tBodies[0].insertRow();
  hold.portfolio.totals.forEach(function (pair) {
    line.appendChild(cell(pair[1], pair[0].indexOf("P&L") >= 0 ? signed(pair[1]) : "num"));
  });
  box.appendChild(totals);

  var columns = [["SYMBOL", false, symbolCell], ["STATUS", false, statusCell],
    gain("P&L RS", "pnl"), gain("P&L %", "pnl_pct"), number("QIB", "qib"), number("BOUGHT", "bought"),
    number("DAYS", "days"), number("SHARES LEFT", "shares"), number("BUY", "buy"),
    number("PRICE", "price"),
    ["PRICE OF", false, function (row) {
      return cell(row.price_text, row.price_old ? "warn" : "");
    }],
    number("NEXT TARGET", "target"),
    number("HIGHEST HIGH", "highest"), number("DROP", "drop"), number("TRAIL LEVEL", "trail"),
    number("STOP NOW", "stop")];
  if (hold.days_limit) columns.push(number("DAYS LEFT", "days_left"));
  var result = paperTable(columns);
  paperRows(result.tBodies[0], columns, hold.portfolio.rows);
  if (!hold.portfolio.rows.length) {
    wideRow(result.tBodies[0], columns.length, "No open paper trades.", "empty");
  }
  box.appendChild(result);
  return box;
}

function redrawPaper(name, data, make) {
  if (!changed(name, data)) return;
  var box = byId(name);
  var focused = document.activeElement && document.activeElement.getAttribute("data-key");
  var node = make();
  replaceKeepingScroll(box, node);
  if (focused) {
    Array.prototype.forEach.call(node.querySelectorAll("button"), function (button) {
      if (button.getAttribute("data-key") === focused) button.focus({preventScroll: true});
    });
  }
}

// SHORTER or LONGER HOLD of the paper views, as the switch above them says.
function shownHold(paper) {
  var holds = paper ? paper.holds : [];
  return holds.filter(function (h) { return h.name === holdName; })[0] || holds[0];
}

function showPaper() {
  if (!state) return;
  var view = chosen.view === "portfolio" ? "portfolio" : "setups";
  var paper = state.papers && state.papers[chosen.number - 1];
  var holds = paper ? paper.holds : [];
  var hold = shownHold(paper);
  document.querySelector("#paper-panel h2").textContent =
    (view === "portfolio" ? "PORTFOLIO" : "TRADE SETUPS") + " - PAPER TRADES"
    + (isDown ? " OLD" : "");
  byId("paper-text").textContent = !paper ? NEW_VERSION
    : [addMessage, paper.status || paper.message].filter(Boolean).join(" ");
  byId("paper-error").textContent = (paper && paper.error) || "";
  byId("paper-error").hidden = !(paper && paper.error);
  var names = holds.map(function (h) { return h.name; });
  if (changed("holds", [names, hold && hold.name])) {
    fill(byId("paper-holds"), names.map(function (name) {
      var button = el("button", name.toUpperCase());
      button.type = "button";
      button.setAttribute("aria-pressed", String(name === hold.name));
      button.addEventListener("click", function () { chooseHold(name); });
      return button;
    }));
  }
  var labels = paper ? paper.labels : [];
  if (changed("labels", labels)) {
    fill(byId("paper-labels"), labels.map(function (line) { return el("li", line); }));
  }
  byId("setups").hidden = view !== "setups";
  byId("portfolio").hidden = view !== "portfolio";
  var opened = Object.keys(openRows).filter(function (key) { return openRows[key]; });
  // Without anything to show, neither table may keep what it had.
  (hold ? [view] : ["setups", "portfolio"]).forEach(function (name) {
    var details = opened.map(function (key) {
      return detailState("paper", key.split(" ").pop());
    });
    redrawPaper(name, [chosen.number, hold || null, opened, adding || isDown, details],
      function () {
      if (!hold) return el("div");
      return name === "portfolio" ? portfolioView(hold) : setupsView(hold);
    });
  });
}

function markChosen() {
  ["backtest", "setups", "portfolio"].forEach(function (view) {
    document.body.classList.toggle(view, chosen.view === view);
  });
  choices.forEach(function (choice) {
    var pressed = choice.number === chosen.number && choice.view === chosen.view;
    choice.button.setAttribute("aria-pressed", String(pressed));
  });
}

function choose(number, view) {
  chosen = {number: number, view: view};
  runMessage = "";
  addMessage = "";
  markChosen();
  if (!state) return;
  redraw();
  askOpen();
}

function showStrategies() {
  if (!changed("strategies", state.strategies)) return;
  choices = [];
  fill(byId("strategies"), state.strategies.map(function (s) {
    var box = el("span", null, "choice");
    box.appendChild(el("span", s.number + ") " + s.name));
    [["live", "LIVE"], ["backtest", "BACKTEST"], ["setups", "TRADE SETUPS"],
      ["portfolio", "PORTFOLIO"]].forEach(function (pair) {
      var view = pair[0];
      var button = el("button", pair[1]);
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
  // "if": an older backend does not send it
  if (state && state.preview) nodes.unshift(el("div", state.preview, "alarm sample"));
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
  showBacktest();  // after the alarms, so that nothing wrong in it can hide one
  showPaper();  // last, for the same reason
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
  askOpen();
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
