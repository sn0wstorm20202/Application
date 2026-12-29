"""The two paper views in a real browser: what the stand-in of page_harness.js cannot see.

The page, its style and one answer of /api/state are put into one file, opened from disk in headless
Chrome or Edge. No server and no network. Skipped where neither browser is installed."""

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from scanner import web
from test_paper import no_waiting  # noqa: F401
from test_paper_web import two_states

BROWSERS = [
    shutil.which("chrome"), shutil.which("chromium"), shutil.which("msedge"),
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
]
BROWSER = next((path for path in BROWSERS if path and Path(path).exists()), None)
pytestmark = pytest.mark.skipif(not BROWSER, reason="Chrome or Edge is needed")

CLICK = """
setTimeout(function () {
  var view = VIEW, id = view === 3 ? "setups" : "portfolio";
  document.querySelectorAll("#strategies button")[view - 1].click();
  var box = document.getElementById(id);
  box.querySelector("td button").focus();
  box.querySelector("td button").click();  // the table is drawn again
  var active = document.activeElement;
  document.body.setAttribute("data-seen", JSON.stringify({
    width: innerWidth, height: box.clientHeight, table: box.scrollHeight,
    focus: active.isConnected && active !== document.body,
    images: document.querySelectorAll("img").length}));
}, 500);
"""


def look(tmp_path, view, width):
    """What a window of `width` shows of TRADE SETUPS (view 3) or PORTFOLIO (view 4)."""
    state, _ = two_states(tmp_path / "data_of_the_page")
    row = state["papers"][0]["holds"][0]["setups"]["groups"][1]["rows"][0]
    row["name"] = "<img src=x> " + "A long name " * 8
    files = {name: (web.PAGE_DIR / name).read_text("utf-8")
             for name in ("index.html", "terminal.css", "terminal.js")}
    answer = json.dumps(json.dumps(state)).replace("</", "<\\/")
    stand_in = ("window.fetch = function () { return Promise.resolve({ok: true, status: 200, "
                f"json: function () {{ return Promise.resolve(JSON.parse({answer})); }}}}); }};")
    scripts = "".join(f"<script>{text}</script>" for text in (
        stand_in, files["terminal.js"], CLICK.replace("VIEW", str(view))))
    html = files["index.html"]
    html = re.sub(r"<script[^>]*></script>", "", html)
    html = re.sub(r"<link[^>]*terminal\.css[^>]*>", lambda _: f"<style>{files['terminal.css']}</style>",
                  html)
    html = html.replace("</body>", scripts + "</body>")
    made = tmp_path / "page.html"
    made.write_text(html, "utf-8")
    result = subprocess.run(
        [BROWSER, "--headless=new", "--disable-gpu", "--no-first-run",
         "--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND",
         f"--user-data-dir={tmp_path / 'profile'}", f"--window-size={width},900",
         "--virtual-time-budget=2000", "--dump-dom", made.as_uri()],
        capture_output=True, text=True, encoding="utf-8", timeout=60)
    found = re.search(r'data-seen="([^"]*)"', result.stdout)
    assert found, result.stderr[-500:]
    return json.loads(found[1].replace("&quot;", '"'))


@pytest.mark.parametrize("view", [3, 4])
def test_both_views_show_their_table_in_a_wide_window(tmp_path, view):
    seen = look(tmp_path, view, 1400)
    assert seen["height"] > 80 and seen["focus"] and seen["images"] == 0, seen


@pytest.mark.parametrize("view", [3, 4])
def test_both_views_show_their_table_in_a_narrow_window(tmp_path, view):
    """FAILS on the code as it was tested: the tables are a few pixels high below 900 pixels."""
    seen = look(tmp_path, view, 800)
    assert seen["width"] < 900
    assert seen["height"] > 80, seen


# The second round: the first columns, the fixed symbol column and the text at CHECK PRICES

CHECK_TEXT = ("Stop price 90.00 (first). Check for a bonus or split. If there is none, your stop "
              "was hit. Another rule would sell: 15% trail.")

MEASURE = """
setTimeout(function () {
  var view = VIEW, id = view === 3 ? "setups" : "portfolio";
  document.querySelectorAll("#strategies button")[view - 1].click();
  var box = document.getElementById(id);
  box.querySelector("td.pin button").click();
  var table = box.querySelectorAll("table")[1];
  function at(node) {
    var r = node.getBoundingClientRect();
    return {left: r.left, right: r.right, height: r.height};
  }
  var head = Array.prototype.slice.call(table.querySelectorAll("th"));
  var column = function (name) {
    return at(head.filter(function (th) { return th.textContent === name; })[0]);
  };
  var seen = {width: document.documentElement.clientWidth, status: column("STATUS"),
    rupees: column("P&L RS"), percent: column("P&L %"),
    check: at(table.querySelector("div.check")),
    checkText: table.querySelector("div.check").textContent};
  table.style.minWidth = "2600px";  // the columns wrap to nearly fit; more are not to be had
  box.scrollLeft = 600;
  seen.scrolled = box.scrollLeft;
  seen.symbol = at(table.querySelector("td.pin button"));
  seen.opened = at(table.querySelector("td.detail .stuck"));
  document.body.setAttribute("data-seen", JSON.stringify(seen));
}, 500);
"""


def measured(tmp_path, view, width, height):
    state, _ = two_states(tmp_path / "data_of_the_page")
    hold = state["papers"][0]["holds"][0]
    for row in (hold["setups"]["groups"][1]["rows"][0], hold["portfolio"]["rows"][0]):
        row.update(status="CHECK PRICES", tone="warn", check=CHECK_TEXT, name="A long name " * 8)
    files = {name: (web.PAGE_DIR / name).read_text("utf-8")
             for name in ("index.html", "terminal.css", "terminal.js")}
    answer = json.dumps(json.dumps(state)).replace("</", "<\\/")
    stand_in = ("window.fetch = function () { return Promise.resolve({ok: true, status: 200, "
                f"json: function () {{ return Promise.resolve(JSON.parse({answer})); }}}}); }};")
    scripts = "".join(f"<script>{text}</script>" for text in (
        stand_in, files["terminal.js"], MEASURE.replace("VIEW", str(view))))
    html = re.sub(r"<script[^>]*></script>", "", files["index.html"])
    html = re.sub(r"<link[^>]*terminal\.css[^>]*>",
                  lambda _: f"<style>{files['terminal.css']}</style>", html)
    made = tmp_path / "page.html"
    made.write_text(html.replace("</body>", scripts + "</body>"), "utf-8")
    result = subprocess.run(
        [BROWSER, "--headless=new", "--disable-gpu", "--no-first-run",
         "--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND",
         f"--user-data-dir={tmp_path / 'profile'}", f"--window-size={width},{height}",
         "--virtual-time-budget=2000", "--dump-dom", made.as_uri()],
        capture_output=True, text=True, encoding="utf-8", timeout=60)
    found = re.search(r'data-seen="([^"]*)"', result.stdout)
    assert found, result.stderr[-500:]
    return json.loads(found[1].replace("&quot;", '"').replace("&amp;", "&"))


@pytest.mark.parametrize("view", [3, 4])
def test_status_and_pnl_are_in_sight_and_the_symbol_stays(tmp_path, view):
    seen = measured(tmp_path, view, 1366, 768)
    for name in ("status", "rupees", "percent"):
        assert seen[name]["right"] <= seen["width"], (name, seen)
    assert seen["scrolled"] == 600, seen
    for name in ("symbol", "opened"):
        assert 0 <= seen[name]["left"] < seen["width"] / 2, (name, seen)


@pytest.mark.parametrize("view", [3, 4])
def test_the_text_at_check_prices_is_visible_in_a_narrow_window(tmp_path, view):
    seen = measured(tmp_path, view, 800, 900)
    assert seen["width"] < 900
    assert seen["checkText"] == CHECK_TEXT and seen["check"]["height"] > 16, seen
    assert 0 <= seen["check"]["left"] and seen["check"]["right"] <= seen["width"], seen
