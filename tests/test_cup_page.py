"""CUP AND HANDLE on the page: run through page_harness.js, and in a real browser wide and narrow.

The state and the answers of /api/cup/ are those of a real server on a small world. The browser
gets them from a stand-in for fetch in one file on disk: no server and no network there."""

from __future__ import annotations

import copy
import json
import re
import shutil
import subprocess
import urllib.parse
from pathlib import Path

import pytest

from scanner import web
from test_cup_web import HOSTILE, Made
from test_paper_browser import BROWSER

HARNESS = Path(__file__).with_name("page_harness.js")
needs_node = pytest.mark.skipif(not shutil.which("node"), reason="Node.js is needed")
needs_browser = pytest.mark.skipif(not BROWSER, reason="Chrome or Edge is needed")
IPO = 0  # the choices in the band
CUP = 1
LIVE, BACKTEST, SETUPS, PORTFOLIO = 1, 2, 3, 4


def view(version: str, name: str, chart: str = "DAILY") -> str:
    return f"/api/cup/view/{version}/{chart}/{name}"


@pytest.fixture(scope="module")
def page(tmp_path_factory):
    """(/api/state, the answers of /api/cup/ by address, the key of the trade)."""
    made = Made(tmp_path_factory.mktemp("cup-page"))
    try:
        monitor = made.monitor()
        made.cup.state()
        made.cup.now("FINAL", "DAILY")
        made.cup.quotes()
        served = {"/api/cup/state": made.cup.state()}
        key = urllib.parse.quote(made.key, safe="~")
        for version in ("FINAL", "RAW"):
            served[f"/api/cup/now/{version}/DAILY"] = made.cup.now(version, "DAILY")
            for name in ("live", "setups", "portfolio", "backtest"):
                served[view(version, name)] = json.loads(made.cup.view(version, "DAILY", name))
        for kind in ("paper", "backtest"):
            served[f"/api/cup/details/FINAL/DAILY/{kind}/{key}"] = made.cup.details(
                "FINAL", "DAILY", kind, made.key)
        yield monitor.state(), served, made.key
    finally:
        made.cup.close()


def run(page, steps: list, served: dict | None = None, stored: str | None = None,
        state: dict | None = None) -> dict:
    found, answers, _ = page
    given = {**(state or found), "served": served or answers, "steps": steps}
    if stored is not None:
        given["stored"] = stored
    result = subprocess.run(
        [shutil.which("node"), str(HARNESS), str(web.PAGE_DIR / "terminal.js")],
        input=json.dumps(given), capture_output=True, text=True, timeout=60, encoding="utf-8")
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def choose(number: int) -> list:
    return ["band", CUP, number]


def switch(version: str | None = None, chart: str | None = None) -> list:
    if version:
        return ["click", "cup-versions", f"cup-versions {version}"]
    return ["click", "cup-charts", f"cup-charts {chart}"]


def row(page, name: str) -> str:
    return f"cup FINAL/DAILY/{name} {page[2]}"


@needs_node
def test_the_band_the_switches_and_the_hidden_ipo_panels(page):
    seen = run(page, [["look", "start"], choose(LIVE), ["look", "cup"], ["band", IPO, LIVE],
                      ["look", "ipo"], choose(LIVE), ["look", "again"]])
    start, cup = seen["start"], seen["cup"]
    assert "2) CUP AND HANDLE" in start["band"] and start["body"] == [] and start["asked"] == []
    assert cup["body"] == ["cup"] and cup["chosen"] == [[], ["LIVE"]]
    assert cup["title"] == "LIVE" and cup["docTitle"] == "IPO scanner"
    assert cup["versions"] == ["RAW PLAN, NO STOP", "FINAL RULES"]
    assert [c.split(" (")[0] for c in cup["charts"]] == ["5 MIN", "15 MIN", "1 HOUR", "DAILY"]
    count = page[1]["/api/cup/state"]["charts"]["FINAL-DAILY"]["count"]
    assert cup["version"] == ["FINAL RULES"] and cup["chart"] == [f"DAILY ({count})"]
    assert cup["rules"] == (
        "First green close above the line. Buy at the next open. Stop 10%. Sell after a close "
        "below the 100-day average.")
    assert cup["head"].startswith("PRICES UP TO ") and "Live prices of 12:00:00" in cup["message"]
    assert cup["testHidden"] and cup["problemsTitle"].startswith("DATA PROBLEMS (")
    assert seen["ipo"]["body"] == [] and seen["ipo"]["signals"]
    assert len(seen["ipo"]["asked"]) == len(cup["asked"])  # asked only while chosen
    assert seen["again"]["table"] == cup["table"]


@needs_node
def test_both_switches_are_remembered(page):
    seen = run(page, [choose(LIVE), ["look", "first"], switch("RAW"), ["look", "raw"],
                      switch(chart="QUARTER"), ["look", "quarter"], switch(chart="HOUR"),
                      switch("FINAL"), ["look", "hour"], switch(chart="DAILY"), ["look", "back"]])
    assert seen["first"]["kept"] == {}
    assert seen["raw"]["kept"] == {"scanner.hold": "|RAW|DAILY"}
    assert seen["raw"]["rules"].endswith("No stop.")
    assert seen["quarter"]["kept"] == {"scanner.hold": "|RAW|QUARTER"}
    assert seen["quarter"]["table"] == "Nothing to show yet." and seen["quarter"]["head"] == ""
    assert "Stop 6%" in seen["hour"]["rules"] and "100-candle average" in seen["hour"]["rules"]
    assert seen["back"]["kept"] == {"scanner.hold": ""}

    again = run(page, [choose(LIVE), ["look", "first"]], stored="Longer hold|RAW|QUARTER")
    assert again["first"]["version"] == ["RAW PLAN, NO STOP"]
    assert again["first"]["chart"][0].startswith("15 MIN")
    assert "Stop 3%" in run(page, [choose(LIVE), ["look", "a"]],
                            stored="x|FINAL|QUARTER")["a"]["rules"]
    for stored in ("Longer hold", "Longer hold|OTHER|WEEKLY", "|", "a|b|c|d"):
        found = run(page, [choose(LIVE), ["look", "a"]], stored=stored)["a"]
        assert found["version"] == ["FINAL RULES"] and found["chart"][0].startswith("DAILY")


@needs_node
def test_the_four_views_and_markup_stays_text(page):
    seen = run(page, [choose(LIVE), ["look", "live"], choose(SETUPS), ["look", "setups"],
                      choose(PORTFOLIO), ["look", "portfolio"], choose(BACKTEST),
                      ["look", "backtest"]])
    live = seen["live"]
    for text in ("SIGNAL (", "NEAR THE LINE (", "RADAR (", "JUST CROSSED (", "PRICE NOW"):
        assert text in live["table"], text
    assert "FIRST GREEN CLOSE (" not in live["table"]  # the final rules have no such group
    assert HOSTILE in live["table"] and live["foreign"] == 0
    setups = seen["setups"]
    assert setups["title"] == "TRADE SETUPS - PAPER TRADES"
    assert "104.00" in setups["table"] and "PRICE NOW" in setups["table"]  # the open trade
    assert "PAPER TRADES: nothing is bought or sold" in setups["labels"]
    assert all(t in setups["table"] for t in ("TOTALS", "LIVE ONLY", "OPEN (1)", "NOT BOUGHT ("))
    assert seen["portfolio"]["title"] == "PORTFOLIO - PAPER TRADES"
    assert "ACCOUNT VALUE" in seen["portfolio"]["table"]
    assert "PRICE NOW" in seen["portfolio"]["table"]
    test = seen["backtest"]
    assert test["title"] == "BACKTEST" and not test["testHidden"] and not test["runDisabled"]
    assert test["download"] == "/api/cup/backtest/FINAL/DAILY.csv"
    assert "From " in test["table"] and "BY YEAR OF BUYING" in test["table"]
    assert "PRICE NOW" not in test["table"] and "Live prices" not in test["message"]
    assert all(s["foreign"] == 0 for s in seen.values())
    assert any(c.endswith("=num signal") or c.endswith("=num negative") for c in setups["classes"])


@needs_node
def test_the_details_of_a_row(page):
    key = row(page, "setups")
    backtest = row(page, "backtest")
    seen = run(page, [choose(SETUPS), ["click", "cup", key], ["look", "open"], ["poll"],
                      ["look", "polled"], ["click", "cup", key], ["look", "shut"],
                      choose(BACKTEST), ["click", "cup", backtest], ["look", "backtest"]])
    opened = seen["open"]["table"]
    for text in ("ENTRY", "REAL FIGURE", "PASSED", "EXIT", "ACTIVITY", "WHAT HAPPENED", "MARK",
                 "bought", "cup complete", "Stop 10% below the buy price", HOSTILE):
        assert text in opened, text
    assert seen["open"]["foreign"] == 0
    details = [u for u in seen["polled"]["asked"] if "/details/" in u]
    assert len(details) == 1  # the file did not change: not asked again
    assert "REAL FIGURE" not in seen["shut"]["table"]
    assert "left rim" in seen["backtest"]["table"].lower()


@needs_node
def test_a_late_answer_of_an_earlier_switch_is_not_shown(page):
    served = copy.deepcopy(page[1])
    served[view("FINAL", "live")]["head"] = "HEAD OF FINAL"
    served[view("RAW", "live")]["head"] = "HEAD OF RAW"
    held = view("FINAL", "live")
    seen = run(page, [["hold", held], choose(LIVE), ["look", "waiting"], switch("RAW"),
                      ["look", "raw"], ["release", held], ["look", "after"], switch("FINAL"),
                      ["look", "final"]], served)
    assert seen["waiting"]["table"] == "Loading." and seen["waiting"]["head"] == ""
    assert seen["raw"]["head"] == "HEAD OF RAW"
    assert seen["after"]["head"] == "HEAD OF RAW" and seen["after"]["table"] == seen["raw"]["table"]
    assert seen["final"]["head"] == "HEAD OF FINAL"
    assert seen["final"]["asked"].count(held) == 1


@needs_node
def test_a_view_is_asked_again_only_when_its_stamp_changes(page):
    served = copy.deepcopy(page[1])
    newer = copy.deepcopy(served["/api/cup/state"])
    newer["charts"]["FINAL-DAILY"]["live"] = "newer"
    changed = {**served[view("FINAL", "live")], "head": "THE NEW HEAD"}
    seen = run(page, [choose(LIVE), ["poll"], ["look", "same"],
                      ["serve", "/api/cup/state", newer], ["serve", view("FINAL", "live"), changed],
                      ["poll"], ["look", "newer"]], served)
    assert seen["same"]["asked"].count(view("FINAL", "live")) == 1
    assert seen["newer"]["asked"].count(view("FINAL", "live")) == 2
    assert seen["newer"]["head"] == "THE NEW HEAD"


@needs_node
def test_a_failed_answer_keeps_what_is_shown(page):
    served = copy.deepcopy(page[1])
    seen = run(page, [choose(LIVE), ["look", "good"], ["fail", "/api/cup/state"], ["poll"],
                      ["look", "failed"], ["unfail", "/api/cup/state"], ["poll"],
                      ["look", "recovered"]], served)
    text = "The cup and handle data cannot be had at the moment."
    assert text not in seen["good"]["message"] and text in seen["failed"]["message"]
    assert seen["failed"]["table"] == seen["good"]["table"]
    assert text not in seen["recovered"]["message"]


@needs_node
def test_down_and_back(page):
    seen = run(page, [choose(BACKTEST), ["down"], ["look", "down"], ["poll"], ["look", "back"]])
    down = seen["down"]
    assert down["title"] == "BACKTEST OLD" and "down" in down["body"] and down["runDisabled"]
    assert down["problemsTitle"].endswith(" OLD") and down["table"]
    assert seen["back"]["title"] == "BACKTEST" and not seen["back"]["runDisabled"]


@needs_node
def test_an_older_backend_without_the_strategy(page):
    old = {k: v for k, v in page[0].items() if k != "cup"}
    seen = run(page, [choose(PORTFOLIO), ["poll", old], ["look", "old"], ["poll"],
                      ["look", "back"]])
    assert "CUP AND HANDLE" not in seen["old"]["band"] and seen["old"]["body"] == ["portfolio"]
    assert seen["old"]["chosen"] == [["PORTFOLIO"]]
    assert "2) CUP AND HANDLE" in seen["back"]["band"] and seen["back"]["body"] == ["portfolio"]
    seen = run(page, [["look", "a"]], state=old)
    assert "CUP AND HANDLE" not in seen["a"]["band"] and seen["a"]["asked"] == []


@needs_node
def test_running_the_backtest(page):
    seen = run(page, [choose(BACKTEST), ["post", 409, "The backtest is already asked for."],
                      ["press", "cup-run"], ["look", "refused"], ["post", 202, ""],
                      ["press", "cup-run"], ["look", "started"]])
    assert seen["refused"]["runText"] == "The backtest is already asked for."
    assert seen["started"]["runText"] == ""
    assert seen["started"]["posted"][0] == {
        "url": "/api/cup/backtest", "headers": {"X-Scanner": "run"}, "mode": None}


@needs_node
def test_a_long_table_shows_200_rows_until_asked(page):
    served = copy.deepcopy(page[1])
    table = served[view("FINAL", "setups")]["tables"][2]  # OPEN
    one = table["rows"][0]
    table["rows"] = [{**one, "key": f"X{i}~20260105"} for i in range(500)]
    button = "all FINAL/DAILY/setups 2"
    seen = run(page, [choose(SETUPS), ["look", "short"], ["click", "cup", button],
                      ["look", "all"]], served)
    assert "SHOW ALL (500)" in seen["short"]["table"] and button in seen["short"]["keys"]
    assert len([k for k in seen["short"]["keys"] if k.startswith("cup ")]) == 200
    assert len([k for k in seen["all"]["keys"] if k.startswith("cup ")]) == 500
    assert "SHOW ALL" not in seen["all"]["table"]


@needs_node
def test_not_set_up_yet(page):
    state = {"status": "not set up", "message": "NOT SET UP: the folder is not there.",
             "working": "", "problems": [], "charts": {}, "prices": {"on": False, "message": ""},
             "backtest": {"can_run": False, "text": ""}}
    seen = run(page, [choose(BACKTEST), ["look", "a"]], {"/api/cup/state": {
        **state, "charts": {"FINAL-DAILY": {"count": None, "upto": "", "live": "", "setups": "",
                                            "portfolio": "", "backtest": ""}}}})
    found = seen["a"]
    assert "NOT SET UP" in found["message"] and found["runDisabled"] and found["download"] is None
    assert found["chart"] == ["DAILY"] and found["table"] == "Nothing to show yet."


# ---------------------------------------------------------------- a real browser

LOOK = """
setTimeout(function () {
  document.querySelectorAll("#strategies .choice")[1].querySelectorAll("button")[NUMBER].click();
  setTimeout(function () {
    var box = document.getElementById("cup");
    var button = box.querySelector("td.pin button");
    button.focus();
    button.click();  // the table is drawn again
    setTimeout(function () {
      var active = document.activeElement;
      function shown(id) {
        return getComputedStyle(document.getElementById(id)).display !== "none";
      }
      var entry = box.querySelector(".act table");
      var symbol = box.querySelector("td.pin button");
      box.scrollLeft = 500;
      document.body.setAttribute("data-seen", JSON.stringify({
        width: document.documentElement.clientWidth, height: box.clientHeight,
        table: box.scrollHeight, focus: active.isConnected && active !== document.body,
        images: document.querySelectorAll("img").length,
        cup: shown("cup-panel"), ipos: shown("ipos-panel"), paper: shown("paper-panel"),
        test: shown("cup-test"), news: shown("cup-news"),
        entry: entry ? entry.getBoundingClientRect().height : 0,
        symbol: symbol.getBoundingClientRect().left}));
    }, 200);
  }, 300);
}, 300);
"""


def browse(tmp_path, page, number: int, width: int) -> dict:
    state, served, _ = page
    files = {name: (web.PAGE_DIR / name).read_text("utf-8")
             for name in ("index.html", "terminal.css", "terminal.js")}
    answers = {"/api/state": state, **served}
    data = json.dumps(json.dumps(answers)).replace("</", "<\\/")
    stand_in = (
        f"var ANSWERS = JSON.parse({data});"
        "window.fetch = function (url) { var a = ANSWERS[url]; return Promise.resolve("
        "{status: a ? 200 : 404, json: function () { return Promise.resolve(a); }}); };")
    scripts = "".join(f"<script>{text}</script>" for text in (
        stand_in, files["terminal.js"], LOOK.replace("NUMBER", str(number - 1))))
    html = re.sub(r"<script[^>]*></script>", "", files["index.html"])
    html = re.sub(r"<link[^>]*terminal\.css[^>]*>",
                  lambda _: f"<style>{files['terminal.css']}</style>", html)
    made = tmp_path / "page.html"
    made.write_text(html.replace("</body>", scripts + "</body>"), "utf-8")
    result = subprocess.run(
        [BROWSER, "--headless=new", "--disable-gpu", "--no-first-run",
         "--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND",
         f"--user-data-dir={tmp_path / 'profile'}", f"--window-size={width},900",
         "--virtual-time-budget=3000", "--dump-dom", made.as_uri()],
        capture_output=True, text=True, encoding="utf-8", timeout=60)
    found = re.search(r'data-seen="([^"]*)"', result.stdout)
    assert found, result.stderr[-500:]
    return json.loads(found[1].replace("&quot;", '"'))


@needs_browser
@pytest.mark.parametrize("number", [SETUPS, PORTFOLIO])
@pytest.mark.parametrize("width", [1400, 800])
def test_in_a_browser(tmp_path, page, number, width):
    seen = browse(tmp_path, page, number, width)
    assert (seen["width"] < 900) is (width < 900)
    assert seen["height"] > 80 and seen["focus"] and seen["images"] == 0, seen
    assert seen["cup"] and seen["news"], seen
    assert not seen["ipos"] and not seen["paper"] and not seen["test"], seen
    assert seen["entry"] > 100 and 0 <= seen["symbol"] < seen["width"] / 2, seen


# ---------------------------------------------------------------- 5 MIN

NOTE = "5 MIN is being set up: its candles are read from the pack."


def noted(page) -> dict:
    """The answers with a note on 5 MIN, as the app sends it while there is no 5 MIN book."""
    served = copy.deepcopy(page[1])
    charts = served["/api/cup/state"]["charts"]
    for book, entry in charts.items():
        entry["note"] = NOTE if book.endswith("FIVE") else ""
    return served


@needs_node
def test_5_min_is_remembered_and_the_note_shows_only_there(page):
    seen = run(page, [choose(LIVE), ["look", "daily"], switch(chart="FIVE"), ["look", "five"],
                      switch(chart="QUARTER"), ["look", "quarter"]], noted(page))
    assert seen["five"]["kept"] == {"scanner.hold": "|FINAL|FIVE"}
    assert seen["five"]["chart"][0].startswith("5 MIN")
    assert "Stop 2%" in seen["five"]["rules"] and "100-candle average" in seen["five"]["rules"]
    assert seen["five"]["message"].startswith(NOTE)
    assert NOTE not in seen["daily"]["message"] and NOTE not in seen["quarter"]["message"]
    again = run(page, [choose(LIVE), ["look", "a"]], noted(page), stored="x|RAW|FIVE")["a"]
    assert again["chart"][0].startswith("5 MIN") and again["message"].startswith(NOTE)
    old = run(page, [choose(LIVE), ["look", "a"]], stored="x|FINAL|QUARTER")["a"]
    assert old["chart"][0].startswith("15 MIN") and "Stop 3%" in old["rules"]


NARROW = """
setTimeout(function () {
  document.querySelectorAll("#strategies .choice")[1].querySelectorAll("button")[0].click();
  setTimeout(function () {
    var buttons = document.querySelectorAll("#cup-charts button");
    buttons[0].click();
    setTimeout(function () {
      var shown = Array.prototype.map.call(document.querySelectorAll("#cup-charts button"),
        function (b) {
          var box = b.getBoundingClientRect();
          return [b.textContent.split(" (")[0], box.left, box.right, box.height];
        });
      document.body.setAttribute("data-seen", JSON.stringify({
        width: document.documentElement.clientWidth, buttons: shown,
        message: document.getElementById("cup-message").textContent}));
    }, 200);
  }, 300);
}, 300);
"""


@needs_browser
def test_the_four_charts_in_a_browser_of_800_px(tmp_path, page, monkeypatch):
    monkeypatch.setitem(globals(), "LOOK", NARROW)
    seen = browse(tmp_path, (page[0], noted(page), page[2]), LIVE, 800)
    assert [b[0] for b in seen["buttons"]] == ["5 MIN", "15 MIN", "1 HOUR", "DAILY"]
    for name, left, right, height in seen["buttons"]:
        assert 0 <= left < right <= seen["width"] and height > 10, (name, seen)
    assert seen["message"].startswith(NOTE)
