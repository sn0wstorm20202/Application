"""The details of a stock over the server and on the page, and one running copy of the app."""

import http.client
import http.server
import json
import re
import shutil
import socket
import subprocess
import threading
import urllib.parse
from pathlib import Path

import pytest

from helpers import D1, M15, at, breakout15, company, d1, h1, m15, opening, setup15, write_data
from scanner import __main__ as cli
from scanner import backtest, history, indmoney, ipo_breakout, report, web
from scanner.history import HistoryFeed
from test_backtest import ROW, charts, history_file, inputs as backtest_inputs
from test_indmoney import TOKEN, FakeApi
from test_paper import World, bought, candles, match
from test_paper_browser import BROWSER
from test_web import ask, inputs, ipo, monitor, serve  # noqa: F401

NODE = shutil.which("node")
needs_node = pytest.mark.skipif(not NODE, reason="Node.js is needed to run the page script")


@pytest.fixture(autouse=True)
def no_waiting(monkeypatch):
    monkeypatch.setattr(indmoney.clock, "sleep", lambda seconds: None)


def everything(tmp_path):
    """A monitor with a backtest, paper trades, a late signal and an IPO list."""
    now = at(5, "08:00")
    chart = charts()
    api = FakeApi(chart)
    listed = history_file(tmp_path, ROW)

    def feed(folder, when_):
        return HistoryFeed(folder, when_, fetch=api, token=TOKEN, nse_fetch=api.nse)

    tester = backtest.Backtester(tmp_path / "bt", lambda: backtest_now, listed, feed)
    backtest_now = at(20, "12:00")
    assert tester.start(1, backtest_inputs()) == ""
    tester.worker.join(10)

    world = bought(tmp_path / "paper", 100, (101, 112, 100, 110), (110, 114, 108, 112),
                   now=now)
    late = match("LATE", n=4, breakout_day=11)
    made_candles = {M15: [], D1: [d1(4, 100, 131, 99, 128)], report.Timeframe.H1: []}
    found = inputs([ipo(), ipo(slug="low", name="Low Ltd", nse_symbol="LOW", page_symbol="LOW",
                               qib=ipo_breakout.QIB_MUST_EXCEED)])

    def take(given):
        return report.Scan(now, None, [late], [], False, "", {}, {"LATE": made_candles})

    made = web.Monitor(
        lambda: found, take, "INDMONEY DATA", 60, set(), lambda: now, lambda: now, tester,
        world.paper)
    made.run_round()
    return made, world


ADDRESSES = [("live", "TEST"), ("live", "LATE"), ("backtest", "TEST"), ("paper", "TEST")]


def address(view, symbol):
    return f"/api/activity/1/{view}/{urllib.parse.quote(symbol, safe='')}"


def test_the_route(tmp_path, serve, monkeypatch):
    made, world = everything(tmp_path)
    server = serve(made)
    state = made.state()
    assert "ENTRY" not in json.dumps(state) and "activity" not in json.dumps(state)

    def nothing(*args, **kwargs):
        raise AssertionError("an answer must come from memory")

    with monkeypatch.context() as patch:
        patch.setattr(history, "load", nothing)
        asked = len(world.api.urls)
        for view, symbol in ADDRESSES:
            response, body = ask(server, address(view, symbol))
            assert response.status == 200, (view, symbol)
            assert response.headers["Content-Type"].startswith("application/json")
            answer = json.loads(body)
            assert answer["symbol"] == symbol and answer["entry"]
            assert [h["name"] for h in answer["holds"]] == ["Shorter hold", "Longer hold"]
            assert "undefined" not in body.decode() and b"null" not in body
        assert len(world.api.urls) == asked
    for path in (
        "/api/activity/2/live/TEST", "/api/activity/0/live/TEST", "/api/activity/1/other/TEST",
        "/api/activity/1/live/NOBODY", "/api/activity/1/paper/NOBODY",
        "/api/activity/1/backtest/LATE", "/api/activity/1/live/A%20B",
        "/api/activity/1/live/..%2F.env", "/api/activity/1/live/", "/api/activity/1/live/TEST/x",
    ):
        assert ask(server, path)[0].status == 404, path
    assert ask(server, address("live", "TEST"), host="evil.example")[0].status == 403
    assert ask(server, address("live", "TEST"), "POST")[0].status == 501

    monkeypatch.setattr(web.activity, "answer", lambda *args: 1 / 0)
    assert ask(server, address("live", "TEST"))[0].status == 500
    assert json.loads(ask(server)[1])["scan"]["status"] == "ok"


def test_a_symbol_with_an_ampersand(tmp_path, serve):
    world = World(tmp_path, candles(100, symbol="M&M"), at(2, "14:00"))
    world.round(match("M&M"))
    world.go(at(3, "08:00"))
    made = web.Monitor(
        world.inputs, None, "x", 60, set(), lambda: world.now, lambda: world.now, None, world.paper)
    response, body = ask(serve(made), "/api/activity/1/paper/M%26M")
    assert response.status == 200 and json.loads(body)["symbol"] == "M&M"


# LIVE


def scanned(tmp_path):
    """One company in each state, scanned from CSV files at day 2, 11:00."""
    skipped = [*setup15(), breakout15(), opening(2, "09:30", 1200)]
    closed_early = [setup15()[0], m15(2, "09:15", 1001, 1010, 999, 1005)]
    daily = [d1(1, 990, 1000, 950, 970)]
    rows = [f"{s},{s} Ltd,2025-08-04,mainboard,112.4" for s in ("WAIT", "SKIP", "SIG", "DONE")]
    files = {("WAIT", "15m"): setup15(), ("SKIP", "15m"): skipped,
             ("SIG", "15m"): [*setup15(), breakout15(), opening(2, "09:30", 1006)],
             ("DONE", "15m"): closed_early, ("DONE", "1h"): [h1(2, "09:15", 1001, 1010, 999, 1005)]}
    for symbol in ("WAIT", "SKIP", "SIG", "DONE"):
        files[symbol, "1d"] = list(daily)
    files["DONE", "1d"] = [*daily, d1(2, 1001, 1010, 999, 1005)]
    write_data(tmp_path, rows, files)
    args = cli.parse_args(["--data-dir", str(tmp_path), "--web"])
    now = at(2, "16:00")
    made = web.Monitor(
        lambda: cli.read_inputs(args, now),
        lambda found: cli.take_scan(cli.make_feed(args, now), found, now),
        "CSV DATA", 60, set(), lambda: now, lambda: now)
    made.run_round()
    last = made._last.scan
    last.ended[ipo_breakout.NAME, "DONE"] = "Finished, broke out before the setup was ready"
    return made


def test_live_for_stocks_that_are_no_paper_trade(tmp_path):
    made = scanned(tmp_path)
    assert made.state()["scan"]["status"] == "ok"

    def told(symbol):
        return made.activity(1, "live", symbol)

    waiting = told("WAIT")
    assert waiting["entry"] == [
        "Waiting: needs a green close above 1,000.00. Now 3.0% below. Trading day 2 of 10."]
    hold = waiting["holds"][0]
    assert hold["exit"] == []
    assert hold["exit_text"] == "Not bought, so there is nothing to sell yet."
    assert [x["what"] for x in hold["activity"]][-1] == "Listed. The listing-day high was made."
    assert told("SKIP")["entry"][0].startswith("Skipped: the 15-minute candle of 05 Aug 2025 09:15")
    assert told("SKIP")["holds"][0]["activity"][0]["what"] == "Skipped, not bought."
    assert told("DONE")["entry"] == ["Finished, broke out before the setup was ready"]
    assert any("chart is finished" in x["what"] for x in told("DONE")["holds"][0]["activity"])
    sample = told("SIG")
    assert sample["entry"][0].startswith("Bought at 1,006.00 on 05 Aug 2025, 09:30")
    assert sample["notes"] == ["Not a paper trade. Counted as if it had been bought at the signal."]
    assert sample["holds"][0]["exit"][0]["rule"] == "Stop now"
    assert told("NOBODY") is None


def test_live_for_a_company_that_the_rules_leave_out(tmp_path):
    made, _ = everything(tmp_path)
    left_out = made.activity(1, "live", "LOW")
    assert left_out["entry"] == ["QIB too low (50x, must be above 50x)"]
    assert [h["activity"] for h in left_out["holds"]] == [[], []]


# The page


def answers(made):
    return {address(view, symbol): made.activity(1, view, symbol) for view, symbol in ADDRESSES}


def page(state, **details):
    result = subprocess.run(
        [NODE, str(Path(__file__).with_name("page_harness.js")), str(web.PAGE_DIR / "terminal.js")],
        input=json.dumps({**state, **details}), capture_output=True, text=True, timeout=60,
        encoding="utf-8")
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


@needs_node
def test_the_details_in_all_four_views(tmp_path):
    made, _ = everything(tmp_path)
    state = made.state()
    assert any(t.get("opens") for t in state["backtests"][0]["result"]["tables"])
    given = answers(made)
    assert any(x["days"] for x in given[address("backtest", "TEST")]["holds"][0]["activity"])
    given[address("live", "LATE")]["entry"].append("<img src=x onerror=alert(1)>")
    given[address("backtest", "TEST")]["pending"] = True
    later = json.loads(json.dumps(given))
    later[address("backtest", "TEST")]["pending"] = False
    later[address("paper", "TEST")]["entry"] = ["A NEWER ANSWER"]
    seen = page(state, activity=given, later=later, details={
        "slug": "test-ipo", "signal": "LATE", "backtest": "TEST", "row": "TEST", "later": later})
    assert "undefined" not in json.dumps(seen) and "NaN" not in json.dumps(seen)
    assert seen["start"]["asked"] == []  # nothing for closed rows

    for name, box in (("ipo", "ipos"), ("signal", "signals"), ("backtest", "backtest"),
                      ("setups", "setups"), ("portfolio", "portfolio")):
        for words in ("ENTRY", "EXIT", "ACTIVITY", "WHAT HAPPENED", "FOR THE TRADE", "Stop now"):
            assert words in seen[name][box], (name, words)
    assert seen["signal"]["signals_pressed"] == ["SHORTER HOLD"]
    assert seen["signal_longer"]["signals_pressed"] == ["LONGER HOLD"]
    assert "Booked P&L" not in seen["signal"]["signals"]
    assert "<img src=x onerror=alert(1)>" in seen["signal"]["signals"]  # text, not markup
    assert seen["backtest_longer"]["backtest_pressed"] == ["LONGER HOLD"]
    assert "Booked P&L" in seen["setups"]["setups"]  # what an opened row showed stays
    assert not any(k and k.startswith("hold ") for k in seen["setups"]["setups_buttons"])

    days = seen["days"]
    assert "Hide days" in days["backtest"] and days["focused"].startswith("days backtest 1 TEST")
    again = seen["refreshed"]
    assert "Hide days" in again["backtest"] and again["backtest_scroll"] == 40
    assert again["focused"] == days["focused"]
    paper_path = address("paper", "TEST")
    assert again["asked"].count(address("backtest", "TEST")) > days["asked"].count(
        address("backtest", "TEST"))  # asked again while a time is missing
    assert "A NEWER ANSWER" in seen["later"]["setups"]
    assert seen["later"]["setups_scroll"] == 50 and seen["later"]["focused"] == "1 TEST"
    assert seen["later"]["asked"].count(paper_path) > seen["portfolio"]["asked"].count(paper_path)

    failed = seen["failed"]["setups"]
    assert "The details cannot be had at the moment." in failed and "A NEWER ANSWER" in failed
    assert seen["down"]["down"] and "A NEWER ANSWER" in seen["down"]["setups"]
    assert "No details for this stock." in seen["gone"]["setups"]
    assert seen["preview"]["alarms"].startswith("TEST PREVIEW, saved data")
    assert seen["preview_down"]["alarms"].startswith("TEST PREVIEW, saved data")
    assert "TEST PREVIEW" not in seen["start"]["alarms"]


# A real browser, wide and narrow

MEASURE = """
setTimeout(function () {
  var view = VIEW, ids = {1: "ipos", 2: "backtest", 3: "setups", 4: "portfolio"}, id = ids[view];
  document.querySelectorAll("#strategies button")[view - 1].click();
  var box = document.getElementById(id);
  Array.prototype.filter.call(box.querySelectorAll("button"), function (button) {
    return view === 1 ? button.getAttribute("data-slug") === "test-ipo"
      : button.textContent === "TEST";
  })[0].click();
  setTimeout(function () {
    var act = box.querySelector(".act");
    var right = act.getBoundingClientRect().right;
    var cut = Array.prototype.filter.call(act.querySelectorAll("table, td, div"), function (node) {
      return node.getBoundingClientRect().right > right + 1
        || node.scrollWidth > node.clientWidth + 1
          && getComputedStyle(node).overflowX !== "visible";
    }).length;
    document.body.setAttribute("data-seen", JSON.stringify({
      width: document.documentElement.clientWidth, right: right,
      left: act.getBoundingClientRect().left, height: act.clientHeight, cut: cut,
      tables: act.querySelectorAll("table").length, images: document.querySelectorAll("img").length,
      text: act.textContent}));
  }, 300);
}, 300);
"""


@pytest.mark.skipif(not BROWSER, reason="Chrome or Edge is needed")
@pytest.mark.parametrize("width", [1366, 800])
@pytest.mark.parametrize("view", [1, 2, 3, 4])
def test_the_blocks_fit_the_window(tmp_path, width, view):
    made, _ = everything(tmp_path)
    state = made.state()
    given = answers(made)
    for found in given.values():
        found["entry"].append("<img src=x> " + "A long line of words " * 12)
    files = {name: (web.PAGE_DIR / name).read_text("utf-8")
             for name in ("index.html", "terminal.css", "terminal.js")}
    text = [json.dumps(json.dumps(data)).replace("</", "<\\/") for data in (state, given)]
    stand_in = (
        f"var STATE = JSON.parse({text[0]}), ANSWERS = JSON.parse({text[1]});"
        "window.fetch = function (url) { var found = url === '/api/state' ? STATE : ANSWERS[url];"
        " return Promise.resolve({status: found ? 200 : 404,"
        " json: function () { return Promise.resolve(found); }}); };")
    scripts = "".join(f"<script>{part}</script>" for part in (
        stand_in, files["terminal.js"], MEASURE.replace("VIEW", str(view))))
    html = re.sub(r"<script[^>]*></script>", "", files["index.html"])
    html = re.sub(r"<link[^>]*terminal\.css[^>]*>",
                  lambda _: f"<style>{files['terminal.css']}</style>", html)
    made_page = tmp_path / "page.html"
    made_page.write_text(html.replace("</body>", scripts + "</body>"), "utf-8")
    result = subprocess.run(
        [BROWSER, "--headless=new", "--disable-gpu", "--no-first-run",
         "--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND",
         f"--user-data-dir={tmp_path / 'profile'}", f"--window-size={width},768",
         "--virtual-time-budget=3000", "--dump-dom", made_page.as_uri()],
        capture_output=True, text=True, encoding="utf-8", timeout=60)
    found = re.search(r'data-seen="([^"]*)"', result.stdout)
    assert found, result.stderr[-500:]
    seen = json.loads(found[1].replace("&quot;", '"').replace("&lt;", "<").replace("&gt;", ">")
                      .replace("&amp;", "&"))
    assert seen["tables"] >= 1 and seen["height"] > 100 and seen["images"] == 0, seen
    assert seen["left"] >= 0 and seen["right"] <= seen["width"] and seen["cut"] == 0, seen


# One running copy


@pytest.fixture
def listening():
    sockets = []

    def start():
        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        sock.listen()
        sockets.append(sock)
        return sock.getsockname()[1]

    yield start
    for sock in sockets:
        sock.close()


@pytest.fixture
def other_server():
    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"<title>IPO scanner</title>")  # the server's name gives it away

        def log_message(self, *args):
            pass

    server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True).start()
    yield server.server_port
    server.shutdown()
    server.server_close()


def test_who_has_the_port(tmp_path, serve, listening, other_server):
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        free = probe.getsockname()[1]
    assert web.in_use(free) == ""
    made = web.Monitor(None, None, "x", 60, set(), lambda: at(1, "10:00"), lambda: at(1, "10:00"))
    assert web.in_use(serve(made).server_port) == "scanner"
    assert web.in_use(other_server) == "other"
    assert web.in_use(listening()) == "other"  # it accepts and never answers


def test_a_second_start_says_so_and_changes_nothing(tmp_path, serve, capsys, monkeypatch):
    made = web.Monitor(None, None, "x", 60, set(), lambda: at(1, "10:00"), lambda: at(1, "10:00"))
    port = serve(made).server_port
    folder = tmp_path / "data"
    folder.mkdir()
    assert cli.main(["--live", "--data-dir", str(folder), "--web", str(port)]) == 0
    assert capsys.readouterr().out == (
        f"The scanner is already running at http://127.0.0.1:{port}/\n")
    assert list(folder.iterdir()) == []


def test_another_program_on_the_port(tmp_path, capsys, other_server):
    assert cli.main(["--sample", "--web", str(other_server)]) == 1
    assert capsys.readouterr().out == (
        f"Cannot start the page: port {other_server} is used by another program. Close that "
        f"program, or name another port, for example --web {other_server + 1}.\n")


def test_the_real_app_has_no_preview_line(tmp_path, monkeypatch):
    made = []

    class Server:
        def serve_forever(self):
            raise KeyboardInterrupt

        def server_close(self):
            pass

    monkeypatch.setattr(web, "in_use", lambda port: "")
    monkeypatch.setattr(
        web, "make_server", lambda port, monitor_: made.append(monitor_) or Server())
    monkeypatch.setattr(web.Monitor, "run_forever", lambda self: None)
    assert cli.main(["--sample", "--web"]) == 0
    assert made[0].state()["preview"] == ""


def test_a_start_that_is_still_loading_is_recognised():
    later = web.Later()
    server = web.make_server(0, later)
    try:
        with web.answering(server):
            assert web.in_use(server.server_port) == "scanner"
    finally:
        server.server_close()


def test_a_late_signal_with_a_new_high_today():
    now = at(5, "11:00")
    late = match("LATE", n=4, breakout_day=11)
    read = {
        D1: [d1(4, 100, 118, 99, 115)], M15: [m15(5, "10:00", 116, 124, 104, 105)],
        report.Timeframe.H1: [],
    }
    found = inputs([], [company(symbol="LATE")])
    made = web.Monitor(
        lambda: found,
        lambda given: report.Scan(now, None, [late], [], True, "", {}, {"LATE": read}),
        "x", 60, set(), lambda: now, lambda: now)
    made.run_round()
    for hold, level in ((0, "105.40"), (1, "93.00")):
        rule = made.activity(1, "live", "LATE")["holds"][hold]["exit"]
        trail = next(r for r in rule if r["rule"] == "Trail")["text"]
        assert f"below {level}, " in trail
        assert trail.endswith("highest high of 124.00, reached today, provisional.")


def test_nothing_scanned_says_nothing_about_buying():
    found = inputs([ipo()])
    made = web.Monitor(
        lambda: found, lambda given: 1 / 0, "x", 60, set(), lambda: at(3, "11:00"),
        lambda: at(3, "11:00"))
    made.run_round()
    answer = made.activity(1, "live", "TEST")
    assert answer["entry"] == ["Not scanned"] and answer["holds"] == []


def test_a_result_that_cannot_be_shown_has_one_line_only(tmp_path):
    folder = tmp_path / "backtest"
    folder.mkdir()
    (folder / "ipo-breakout.json").write_text("damaged", "utf-8")
    state = backtest.Backtester(tmp_path, lambda: at(3, "11:00")).state(True)[0]
    assert state["error"] and state["status"] == "" and state["can_run"]


def test_a_scan_that_works_again_lets_the_filling_in_be_tried_at_once(tmp_path):
    world = World(tmp_path, candles(100), at(2, "14:00"))
    world.round(worked=False)  # as with an ended token
    world.paper._fill_failed_at = world.now
    world.round()
    assert world.paper._fill_failed_at is None
    world.paper._fill_failed_at = world.now
    world.round()  # a scan that worked before too is no news
    assert world.paper._fill_failed_at == world.now
