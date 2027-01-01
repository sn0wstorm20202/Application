"""The cup and handle addresses on the server: who may ask, which paths and keys are taken, what
/api/state holds, and that showing and pricing change no file."""

from __future__ import annotations

import csv
import io
import json
import subprocess
import sys
import urllib.parse
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest
from cup_helpers import SIGNAL, World, number, quiet, setup, stocks

from scanner import __main__ as cli
from scanner import web
from scanner.cup import app, backtest, candles, files, jobs
from scanner.cup.app import Cup, price_mark
from scanner.indmoney import Quote
from test_backtest_web import ask
from test_web import serve  # noqa: F401  (a fixture)

ROOT = Path(__file__).resolve().parent.parent
HOSTILE = "<img src=x onerror=alert(1)> \"&' <script>y</script>"
BUY = (101.5, 103.0, 100.5, 102.0)  # the day after the signal
VIEWS = ("live", "setups", "portfolio", "backtest")


class Feed:
    """A price for everything that is asked for."""

    quotes = {"CUPCO": Quote(*map(Decimal, ("104.00", "102.00", "105.00", "101.00", "102.00")))}

    def __init__(self, *args, **kwargs) -> None:
        pass

    def code(self, symbol: str) -> str:
        return symbol

    def live_quotes(self, codes: dict) -> dict:
        return {s: q for s, q in self.quotes.items() if s in codes}


class Made:
    """A small world after its jobs, and the service of the app on it."""

    def __init__(self, folder: Path) -> None:
        data = folder / "data"
        data.mkdir(parents=True)
        with open(data / "nse_equity_list.csv", "w", encoding="utf-8", newline="") as file:
            writer = csv.writer(file)
            writer.writerows([["SYMBOL", "NAME OF COMPANY"], ["CUPCO", HOSTILE]])
        self.world = World(data, stocks(setup(BUY, *quiet(3))), SIGNAL)
        for i in (SIGNAL - 1, SIGNAL, SIGNAL + 1):
            assert self.world.run(i) == 0
        self.now = self.world.clock(SIGNAL + 2, "12:00")
        assert jobs.backtest(self.world.folder, lambda: self.now) == 0
        self.cup = Cup(data, lambda: self.now, set(), spawn=self.no_jobs, make_feed=Feed,
                       pack=folder / "no-pack")
        self.key = next(iter(self.world.book()["trades"]))

    @staticmethod
    def no_jobs(*args):
        raise OSError("a test starts no job")

    def monitor(self, cup=...) -> web.Monitor:
        args = cli.parse_args(["--sample", "--web"])
        made = web.Monitor(
            lambda: cli.read_inputs(args, cli.SAMPLE_NOW),
            lambda found: cli.take_scan(cli.make_feed(args, cli.SAMPLE_NOW), found,
                                        cli.SAMPLE_NOW),
            "SAMPLE DATA", 60, set(), lambda: cli.SAMPLE_NOW, lambda: cli.SAMPLE_NOW,
            cup=self.cup if cup is ... else cup)
        made.run_round()
        return made

    def paths(self) -> dict[str, str]:
        """One address of each kind -> its content type."""
        key = urllib.parse.quote(self.key, safe="~")
        kind = "application/json; charset=utf-8"
        return {
            "/api/cup/state": kind,
            **{f"/api/cup/view/FINAL/DAILY/{view}": kind for view in VIEWS},
            "/api/cup/now/FINAL/DAILY": kind,
            f"/api/cup/details/FINAL/DAILY/paper/{key}": kind,
            f"/api/cup/details/FINAL/DAILY/backtest/{key}": kind,
            "/api/cup/backtest/FINAL/DAILY.csv": "text/csv; charset=utf-8",
        }


@pytest.fixture(scope="module")
def made(tmp_path_factory):
    found = Made(tmp_path_factory.mktemp("cup-web"))
    yield found
    found.cup.close()


def unchanged(folder: Path) -> dict:
    return {p.relative_to(folder).as_posix(): p.read_bytes()
            for p in sorted(folder.rglob("*")) if p.is_file() and p.suffix != ".lock"}


def get(server, path: str, **changes):
    return ask(server, path, "GET", **changes)


def test_every_address_for_the_own_page_only(made, serve):  # noqa: F811
    server = serve(made.monitor())
    for path, kind in made.paths().items():
        response, body = get(server, path)
        assert response.status == 200 and response.headers["Content-Type"] == kind, path
        assert int(response.headers["Content-Length"]) == len(body)
        for name, value in web.HEADERS.items():
            assert response.headers[name] == value
        assert get(server, path, Host=f"localhost:{server.server_port}")[0].status == 200
        for host in (None, "evil.example", "127.0.0.1", "127.0.0.1:1",
                     [f"127.0.0.1:{server.server_port}"] * 2):
            assert get(server, path, Host=host)[0].status == 403, (path, host)
    sent = get(server, "/api/cup/backtest/FINAL/DAILY.csv")[0].headers["Content-Disposition"]
    assert sent == 'attachment; filename="cup-final-daily-backtest.csv"'


def test_a_view_is_the_file_as_it_is(made, serve):  # noqa: F811
    server = serve(made.monitor())
    for view in VIEWS:
        kept = files.view(made.world.folder, "FINAL", "DAILY", f"{view}.json").read_bytes()
        assert get(server, f"/api/cup/view/FINAL/DAILY/{view}")[1] == kept
    for path in ("/api/cup/view/FINAL/HOUR/live", "/api/cup/backtest/RAW/QUARTER.csv",
                 "/api/cup/details/FINAL/HOUR/paper/CUPCO~202601050915"):
        assert get(server, path)[0].status == 404, path


def test_odd_keys_and_paths(made, serve):  # noqa: F811
    server = serve(made.monitor())
    details = "/api/cup/details/FINAL/DAILY/paper/"
    for path in (
        "/api/cup", "/api/cup/", "/api/cup/nothing", "/api/cup/state/", "/api/cup/state/x",
        "/api/cup/view/final/DAILY/live", "/api/cup/view/FINAL/daily/live",
        "/api/cup/view/FINAL/WEEKLY/live", "/api/cup/view/FINAL/DAILY/levels",
        "/api/cup/view/FINAL/DAILY/summary", "/api/cup/view/FINAL/DAILY/live/x",
        "/api/cup/view/../../state", "/api/cup/view/FINAL/DAILY/..%2F..%2Fstore",
        "/api/cup/now/FINAL", "/api/cup/now/FINAL/DAILY/x",
        "/api/cup/backtest/FINAL/DAILY", "/api/cup/backtest/FINAL/DAILY.csvx",
        "/api/cup/backtest", "/api/cup/details/FINAL/DAILY/live/CUPCO~20260105",
        details, details + "cupco~20260105", details + "CUPCO", details + "CUPCO~2026010",
        details + "CUPCO~202601050915" + "1", details + "A" * 31 + "~20260105",
        details + "..%2F..%2F.env", details + "%2E%2E~20260105", details + "CUPCO~20260105%0A",
        details + "CUPCO%22~20260105", details + "CUPCO~20260105",  # a good key that none has
        details + "%D9%A1~20260105", details + "CUPCO~2026%D9%A1105",
    ):
        assert get(server, path)[0].status == 404, path
    good = urllib.parse.quote(made.key, safe="")  # the ~ may come encoded
    assert get(server, details + good)[0].status == 200


def test_symbols_with_and_signs_are_taken(made, serve):  # noqa: F811
    seen = []
    cup = type("Cup", (), {"details": lambda self, *a: seen.append(a) or {"symbol": "M&M"}})()
    server = serve(made.monitor(cup))
    assert get(server, "/api/cup/details/RAW/HOUR/paper/M%26M~202601050915")[0].status == 200
    assert seen == [("RAW", "HOUR", "paper", "M&M~202601050915")]


def test_a_fault_answers_500(made, serve):  # noqa: F811
    server = serve(made.monitor(object()))
    assert get(server, "/api/cup/state")[0].status == 500
    assert ask(server, "/api/cup/backtest")[0].status == 500


def test_without_a_cup(made, serve):  # noqa: F811
    monitor = made.monitor(None)
    assert monitor.state()["cup"] is None
    server = serve(monitor)
    for path in made.paths():
        assert get(server, path)[0].status == 404, path
    assert ask(server, "/api/cup/backtest")[0].status == 404
    assert get(server, "/api/state")[0].status == 200


def test_asking_for_a_backtest(made, serve):  # noqa: F811
    server = serve(made.monitor())
    port = server.server_port
    path = "/api/cup/backtest"
    for changes, status in (
        (dict(Host="evil.example"), 403), (dict(Host=None), 403), (dict(Origin=None), 403),
        (dict(Origin="null"), 403), (dict(Origin="http://evil.example"), 403),
        (dict(Origin=f"https://127.0.0.1:{port}"), 403),
        (dict(Origin=[f"http://127.0.0.1:{port}"] * 2), 403), (dict(X_Scanner=None), 403),
        (dict(X_Scanner="add"), 403),
        (dict(Content_Length="1"), 400), (dict(Transfer_Encoding="chunked"), 400),
    ):
        assert ask(server, path, **changes)[0].status == status, changes
    name = f"evil.example:{port}"  # a web site whose name leads to 127.0.0.1
    assert ask(server, path, Host=name, Origin=f"http://{name}")[0].status == 403
    for other in ("/api/cup/backtest?x=1", "/api/cup/backtest/", "/api/cup/state",
                  "/api/cup/view/FINAL/DAILY/live"):
        assert ask(server, other)[0].status == 501, other
    assert not made.cup.state()["backtest"]["text"]

    response, answer = ask(server, path, Content_Length="0")
    assert (response.status, json.loads(answer)) == (202, {"message": ""})
    response, answer = ask(server, path)
    assert (response.status, json.loads(answer)) == (
        409, {"message": "The backtest is already asked for."})
    made.cup._backtest = False  # for the other tests


def test_the_state_of_the_page_holds_no_lists(made, serve):  # noqa: F811
    monitor = made.monitor()
    state = monitor.state()
    assert state["cup"] == 2 and len(state["strategies"]) == 1
    text = json.dumps(state)
    assert "CUPCO" not in text and "tables" not in json.dumps(state.get("cup"))
    assert len(text) == len(json.dumps(made.monitor(None).state())) - len("null") + 1


def test_details_and_activity(made, serve):  # noqa: F811
    server = serve(made.monitor())
    key = urllib.parse.quote(made.key, safe="~")
    found = json.loads(get(server, f"/api/cup/details/FINAL/DAILY/paper/{key}")[1])
    assert set(found) == {"symbol", "name", "entry", "exit", "notes", "activity"}
    assert found["symbol"] == "CUPCO" and found["name"] == HOSTILE  # as it is, as JSON text
    whats = [a["what"] for a in found["activity"]]
    assert whats[0] == "bought" and "cup complete" in whats
    assert all(set(a) == {"when", "what", "price", "text", "mark"} for a in found["activity"])
    tested = json.loads(get(server, f"/api/cup/details/FINAL/DAILY/backtest/{key}")[1])
    assert tested["activity"][-1]["what"] == "rim" and tested["activity"][0]["mark"] == ""


def test_live_prices_are_shown_and_change_no_file(made, serve):  # noqa: F811
    server = serve(made.monitor())
    before = unchanged(made.world.folder)
    assert json.loads(get(server, "/api/cup/now/FINAL/DAILY")[1])["on"] is False
    made.cup.quotes()
    found = json.loads(get(server, "/api/cup/now/FINAL/DAILY")[1])
    assert found["on"] and found["time"] == "12:00:00"
    assert found["rows"][made.key]["price"] == "104.00"
    for path in made.paths():
        get(server, path)
    assert unchanged(made.world.folder) == before


def quote(price, opened=100.0, high=110.0, low=90.0, prev=100.0) -> Quote:
    return Quote(*(Decimal(f"{x:.2f}") for x in (price, opened, high, low, prev)))


DAY = [99.0, 101.0, 98.0, 100.0]  # the last daily candle
TODAY = date(2026, 7, 1)
BEFORE, NOW = 20260630, 20260701


@pytest.mark.parametrize("level,found,text", [
    (dict(kind="near", line=105.0), quote(105.0), ""),
    (dict(kind="near", line=105.0), quote(105.05), "ABOVE THE LINE NOW"),
    (dict(kind="signal", line=100.0, buy=101.0, target=120.0), quote(101.0), "IN THE BUY ZONE NOW"),
    (dict(kind="signal", line=100.0, buy=101.0, target=120.0), quote(101.05), ""),
    (dict(kind="signal", line=100.0, buy=101.0, target=110.0), quote(105.0), "TARGET TOUCHED TODAY"),
    (dict(kind="signal", line=100.0, low=90.0, high=108.0, since=BEFORE),
     quote(107.0, opened=108.0), "OPENED AT 108.00, IN THE ALLOWED RANGE"),
    (dict(kind="signal", line=100.0, low=90.0, high=108.0, since=BEFORE),
     quote(107.0, opened=108.05), "OPENED AT 108.05, ABOVE THE ALLOWED RANGE"),
    (dict(kind="signal", line=100.0, low=90.0, high=108.0, since=BEFORE),
     quote(92.0, opened=90.0), "OPENED AT 90.00, BELOW THE ALLOWED RANGE"),
    (dict(kind="signal", line=100.0, low=90.0, high=108.0, since=NOW), quote(107.0), ""),
    (dict(kind="open", line=100.0, stop=90.0, since=BEFORE), quote(95.0), "STOP TOUCHED TODAY"),
    (dict(kind="open", line=100.0, stop=89.95, since=BEFORE), quote(95.0), ""),
    (dict(kind="open", line=100.0, target=110.0, since=BEFORE), quote(95.0),
     "TARGET TOUCHED TODAY"),
    (dict(kind="open", line=100.0, stop=90.0, since=NOW), quote(95.0), ""),
    (dict(kind="open", line=100.0, stop=90.0, since=202607010915), quote(95.0), ""),
])
def test_the_marks_at_their_limits(level, found, text):
    got = price_mark({**level, "day": DAY}, found, TODAY)
    assert got["text"] == (f"{text}, provisional" if text else "")


@pytest.mark.parametrize("prev,changed", [
    (105.0, False), (95.0, False), (105.05, True), (94.95, True)])
def test_more_than_5_percent_off_the_last_close(prev, changed):
    got = price_mark(dict(kind="near", line=105.0, day=DAY), quote(106.0, prev=prev), TODAY)
    assert (got["text"] == "Prices changed, wait for the evening update") is changed


def test_the_backtest_shows_the_newest_and_the_csv_has_all(tmp_path, monkeypatch):
    again = [(101.5, 103.0, 89.0, 90.0)]  # stopped, so that the file has a sale
    world = World(tmp_path, stocks(setup(BUY, *again, *quiet(3))), SIGNAL)
    for i in (SIGNAL - 1, SIGNAL + 2):
        assert world.run(i) == 0
    assert backtest.SHOWN == 500  # the limit of the page
    monkeypatch.setattr(backtest, "SHOWN", 0)
    assert jobs.backtest(world.folder, lambda: world.clock(SIGNAL + 3)) == 0
    trades = world.view("final-daily-backtest")["tables"][-1]
    rows = list(csv.reader(io.StringIO(files.view(
        world.folder, "FINAL", "DAILY", "backtest.csv").read_text("utf-8"))))
    assert len(rows) == 2  # the heading and the trade that the page no longer shows
    assert trades["rows"] == [] and trades["title"] == "TRADES (newest 0 of 1)"


def test_the_web_process_never_imports_numpy(made, tmp_path):
    made.cup.close()  # the other process takes the folder
    try:
        code = f"""
import http.client, sys, threading
from pathlib import Path
from scanner import web
from scanner.cup.app import Cup
cup = Cup(Path({str(made.world.data)!r}), lambda: None, set(), pack=Path("no-pack"))
cup._clock = lambda: __import__("datetime").datetime.fromisoformat({made.now.isoformat()!r})
monitor = web.Monitor(None, None, "SAMPLE DATA", 60, set(), cup._clock, cup._clock, cup=cup)
server = web.make_server(0, monitor)
threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True).start()
for path in {list(made.paths())!r} + ["/api/state"]:
    connection = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=10)
    connection.request("GET", path)
    status = connection.getresponse().status
    assert status == 200, (path, status)
    connection.close()
server.shutdown()
cup.close()
print("numpy" in sys.modules)
"""
        found = subprocess.run([sys.executable, "-B", "-c", code], cwd=ROOT, capture_output=True,
                               text=True, timeout=60)
        assert (found.stdout.strip(), found.stderr) == ("False", "")
    finally:
        made.cup = Cup(made.world.data, lambda: made.now, set(), spawn=Made.no_jobs,
                       make_feed=Feed, pack=tmp_path / "no-pack")


# ---------------------------------------------------------------- long lists stay short


def test_one_line_for_one_reason_of_check_prices():
    lost = "CHECK PRICES: the new calculation does not find this signal any more."
    lines = [f"S{i:02d} (RAW PLAN on 15 MIN): {lost}" for i in range(25)]
    lines += [f"S00 (FINAL RULES on 1 HOUR): {lost}"]
    alone = ("ABC (RAW PLAN on DAILY): CHECK PRICES: the new calculation buys at 612.00 on "
             "04 Jan 2027, saved is 611.50.")
    rescaled = "CHECK PRICES: XYZ was rescaled on 04 Jan 2027 and NSE's list gives no reason."
    other = "A damaged file is not a CHECK."
    got = jobs.short_checks([*lines, alone, rescaled, other, other])
    names = ", ".join(f"S{i:02d}" for i in range(20))
    assert got == [other, (
        "CHECK PRICES: the new calculation does not find the signal, 25 stock(s): "
        f"{names} and 5 more. Open the stock for the figures."), alone, rescaled]
    assert jobs.short_checks(got) == got


def test_one_line_for_the_candles_that_do_not_fit():
    day = number(date(2026, 12, 30))
    stocks_ = [f"S{i:02d}" for i in range(30)]
    (line,) = candles.check_texts(
        {"candle_check": {str(day): stocks_[:25], str(day + 1): stocks_[10:], str(day - 1): []}})
    names = ", ".join(stocks_[:20])
    assert line == (
        "CHECK PRICES: the candles of 30 stock(s) on 2 days from 30 Dec 2026 to "
        f"31 Dec 2026 do not fit NSE's high and low: {names} and 10 more.")
    assert candles.check_texts({}) == []


def test_the_stamp_follows_the_file(made):
    state = made.cup.state()
    assert state["charts"]["FINAL-DAILY"]["live"] and state["charts"]["FINAL-HOUR"]["live"] == ""
    assert state["charts"]["FINAL-DAILY"]["count"] is not None
    assert app.VIEWS == VIEWS


def test_the_addresses_of_5_min(made, serve):  # noqa: F811
    seen = []

    class Asked:
        def view(self, *a):
            seen.append(a)
            return b"{}"

        def now(self, *a):
            return seen.append(a) or {"on": False}

        def details(self, *a):
            return seen.append(a) or {"symbol": "X"}

        def csv(self, *a):
            seen.append(a)
            return "cup-final-five-backtest.csv", b"symbol\n"

    server = serve(made.monitor(Asked()))
    for path in ("view/FINAL/FIVE/live", "now/RAW/FIVE",
                 "details/FINAL/FIVE/paper/CUPCO~202610060915", "backtest/FINAL/FIVE.csv"):
        assert get(server, f"/api/cup/{path}")[0].status == 200, path
    assert seen == [("FINAL", "FIVE", "live"), ("RAW", "FIVE"),
                    ("FINAL", "FIVE", "paper", "CUPCO~202610060915"), ("FINAL", "FIVE")]
    for path in ("view/FINAL/5/live", "view/FINAL/five/live", "view/FINAL/FIVEX/live"):
        assert get(server, f"/api/cup/{path}")[0].status == 404, path
