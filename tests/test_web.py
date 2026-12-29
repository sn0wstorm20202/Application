"""The page: how each IPO is worded, the background scan and the server."""

import http.client
import json
import re
import shutil
import subprocess
import threading
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import pytest

from helpers import at, company
from scanner import __main__ as cli
from scanner import ipo_breakout, ipos, report, web
from scanner.feed import FeedDown
from scanner.indmoney import IndmoneyFeed
from scanner.ipos import Ipo, IpoBook
from scanner.market import State

NOW = at(3, "11:00")  # Wed 6 Aug 2025
TOKEN = "secret-token"


def ipo(**changes):
    """Listed on day 1, QIB final and passing."""
    values = dict(
        slug="test-ipo", name="Test Ltd", board="mainboard", status="closed", page_symbol="TEST",
        close_date=date(2025, 7, 30), qib=Decimal("80"), final=True, nse_symbol="TEST",
        nse_listing_date=date(2025, 8, 4))
    values.update(changes)
    return Ipo(**values)


def inputs(found=(), companies=(), typed=None, book_failed=False):
    book = IpoBook(list(found), NOW, book_failed, [])
    return report.Inputs(list(companies), typed or {}, set(), book, [])


def taken(found, matches=(), problems=(), ended=None):
    return report.Scan(NOW, None, list(matches), list(problems), True, "", ended or {})


def view(
    item, now=NOW, listed=True, matches=(), problems=(), scanned=True, typed=None, ended=None
):
    given = inputs([item], report.listed_companies(IpoBook([item], None, False, []), set(), now)
                   if listed else [], typed)
    scan = taken(given, matches, problems, ended) if scanned else None
    return report.strategy_view(ipo_breakout, item, given, scan, now)


def match(state, day=None):
    return SimpleNamespace(
        company=company(), strategy=ipo_breakout.NAME, state=state, breakout_day=day)


NOT_LISTED = dict(nse_symbol=None, nse_listing_date=None)


@pytest.mark.parametrize("changes, extra, text, tone", [
    (dict(name="NDR InvIT Trust"), {}, "Not a share (InvIT or REIT)", "out"),
    (dict(board=None), {}, "Not checked, board unknown", "warn"),
    (dict(status="upcoming", close_date=None, **NOT_LISTED), {}, "Not open yet", "out"),
    (dict(status="ongoing", close_date=date(2025, 8, 8)), {}, "Bidding open, QIB not final", "wait"),
    (dict(final=False, **NOT_LISTED), {}, "QIB not final yet", "wait"),
    (dict(final=False), {}, "Not checked, no final QIB", "warn"),
    (dict(qib=Decimal("22.0")), {}, "QIB too low (22x, must be above 50x)", "out"),
    (NOT_LISTED, {}, "QIB passes, not listed yet", "watch"),
    (dict(planned_listing=date(2025, 8, 6), **NOT_LISTED), {}, "QIB passes, not listed yet", "watch"),
    (dict(nse_listing_date=date(2025, 8, 7)), {}, "QIB passes, not listed yet", "watch"),
    (dict(planned_listing=date(2025, 8, 5), **NOT_LISTED), {}, "QIB passes, not in NSE's list", "warn"),
    (dict(nse_listing_date=date(2025, 8, 6)), {}, "Listing day, checked after the close", "watch"),
    ({}, dict(now=at(69, "15:30")), "Watching, day 69", "watch"),
    ({}, dict(now=at(69, "15:31")), "Past day 69, no longer shown", "out"),
    ({}, dict(scanned=False), "Not scanned", "warn"),
    ({}, dict(listed=False), "Not scanned", "warn"),
    ({}, dict(matches=[match(State.SIGNAL)]), "Confirmed signal", "signal"),
    ({}, dict(matches=[match(State.SKIPPED)]), "Skipped, do not buy", "out"),
    ({}, dict(problems=["TEST: bad"]), "Watching, day 3. See data problems", "warn"),
    ({}, dict(problems=["TEST_15m.csv row 2: bad"]), "Watching, day 3. See data problems", "warn"),
    ({}, dict(problems=["TESTING: bad", "TESTING_15m.csv row 2: bad"]), "Watching, day 3", "watch"),
    ({}, dict(ended={(ipo_breakout.NAME, "TEST"): "No breakout in 60 days"}),
     "No breakout in 60 days", "out"),
    ({}, dict(matches=[match(State.SIGNAL, 2)]), "Confirmed signal, MAIN WINDOW", "signal"),
    ({}, dict(matches=[match(State.SIGNAL, 11)]), "Confirmed signal, LATE", "signal"),
    ({}, dict(matches=[match(State.SKIPPED, 21)]), "Skipped, do not buy, VERY LATE", "out"),
    ({}, {}, "Watching, day 3", "watch"),
])
def test_how_the_strategy_sees_an_ipo(changes, extra, text, tone):
    assert view(ipo(**changes), **extra) == (text, tone)


def test_companies_from_the_ipo_list():
    found = [
        ipo(), ipo(slug="s", nse_symbol="SME", board="sme"),
        ipo(slug="t", nse_symbol="TRUST", name="X REIT"),
        ipo(slug="p", nse_symbol="PROV", final=False),
        ipo(slug="o", nse_symbol="OLD", nse_listing_date=date(2025, 4, 1)),
        ipo(slug="f", nse_symbol="FUTURE", nse_listing_date=date(2025, 8, 7)),
    ]
    listed = report.listed_companies(IpoBook(found, None, False, []), set(), NOW)
    assert [(c.symbol, c.qib) for c in listed] == [("TEST", Decimal("80")), ("PROV", None)]
    candles = {tf: [] for tf in report.Timeframe}
    _, problems = ipo_breakout.find_match(
        listed[1], candles, report.TradingCalendar(set(), set()), NOW)
    assert "not checked, missing or invalid QIB subscription" in problems[0]


def test_companies_csv_wins_and_a_disagreement_is_reported(tmp_path, monkeypatch):
    (tmp_path / "companies.csv").write_text(
        "symbol,name,listing_date,board,qib_subscription\nTEST,Typed,2025-08-04,mainboard,22\n")
    book = IpoBook([ipo(qib=Decimal("141.112"), nse_listing_date=date(2025, 8, 5))], NOW, False, [])
    monkeypatch.setattr(ipos, "load", lambda data_dir: book)
    args = cli.parse_args(["--live", "--data-dir", str(tmp_path)])
    args.as_of = NOW
    found = cli.read_inputs(args, NOW)
    assert found.companies == [] and found.typed["TEST"].name == "Typed"  # ruled out, not scanned
    assert found.problems == [
        "TEST: companies.csv and the IPO list disagree (QIB 22 / 141.112, "
        "listing date 2025-08-04 / 2025-08-05). companies.csv is used."
    ]
    close = company(qib="141.11")
    assert report.disagreements({"TEST": close}, [company(qib="141.112")]) == []


def monitor(args, source="SAMPLE DATA", times=None, **replaced):
    times = times or [cli.SAMPLE_NOW]
    return web.Monitor(
        replaced.get("read", lambda: cli.read_inputs(args, cli.SAMPLE_NOW)),
        replaced.get("take", lambda found: cli.take_scan(
            cli.make_feed(args, cli.SAMPLE_NOW), found, cli.SAMPLE_NOW)),
        source, 60, set(), lambda: times[0], lambda: times[0])


@pytest.fixture
def sample():
    made = monitor(cli.parse_args(["--sample", "--web"]))
    made.run_round()
    return made


def test_the_sample_page(sample, capsys):
    state = sample.state()
    assert state["scan"]["status"] == "ok" and state["problems"] == []
    assert not state["ipo_data"]["old"]
    cli.main(["--sample"])
    printed = capsys.readouterr().out.splitlines()
    for signal in state["signals"]:
        for line in signal["lines"]:
            assert line in printed
    assert [s["symbol"] for s in state["signals"]] == ["SIGNAL", "CLOSED", "FORMED", "SKIPPED"]
    assert [s["entry"] for s in state["signals"]] == ["1,135.15", None, None, None]
    views = {i["name"]: i["views"][0]["text"] for i in state["ipos"]}
    names = ["Signal", "Breakout Closed", "Setup Formed", "Low QIB", "No Setup", "Skipped", "Open",
             "Planned", "Upcoming", "Awaiting", "Old"]
    assert [views[f"Sample {name} Ltd"] for name in names] == [
        "Confirmed signal, MAIN WINDOW",
        "Breakout closed, waiting for the next open, MAIN WINDOW",
        "Setup formed, waiting for breakout", "QIB too low (22x, must be above 50x)",
        "Watching, day 3", "Skipped, do not buy, MAIN WINDOW", "Bidding open, QIB not final",
        "Not open yet", "Not open yet", "QIB passes, not listed yet",
        "Past day 69, no longer shown"]
    assert all(i["anchor"] is None for i in state["ipos"])


def test_rounds_that_fail():
    times = [NOW]
    step = [None]
    book = [IpoBook([ipo()], NOW, False, [])]

    def take(found):
        if step[0]:
            raise step[0]
        return report.Scan(NOW, None, [], [], True, "")

    made = monitor(None, "INDMONEY DATA", times, take=take,
                   read=lambda: report.Inputs([], {}, set(), book[0], ["a line"]))
    assert made.state()["scan"]["status"] == "starting" and made.state()["ipos"] == []
    made.run_round()
    assert made.state()["market"] == "open"

    step[0], book[0] = FeedDown("no token"), IpoBook([ipo(), ipo(slug="b")], NOW, False, [])
    made.run_round()
    state = made.state()
    assert (state["scan"]["status"], state["scan"]["message"]) == ("not scanned", "no token")
    assert state["signals"] == [] and len(state["ipos"]) == 2 and state["problems"] == ["a line"]
    assert state["ipos"][0]["views"][0]["text"] == "Not scanned"
    assert state["scan"]["last_ok"] and state["scan"]["data_time"] is None

    step[0] = KeyError("x")
    made.run_round()
    assert made.state()["scan"]["message"] == "KeyError: 'x'"
    step[0] = None
    made.run_round()
    assert made.state()["scan"]["status"] == "ok"

    times[0] = NOW + timedelta(seconds=360)
    assert not made.state()["scan"]["overdue"]
    times[0] = NOW + timedelta(seconds=361)
    assert made.state()["scan"]["overdue"]
    times[0] = at(3, "15:30")
    state = made.state()
    assert state["market"] == "closed" and state["ipo_data"]["old"]
    assert state["ipo_data"]["message"] == "IPO data is old, last updated 06 Aug 2025 11:00 IST."


class Quotes(IndmoneyFeed):
    def __init__(self, answer):
        self.answer = answer

    def market_caps(self, symbols):
        assert symbols == ["TEST"]
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


@pytest.mark.parametrize("answer, cap, problems", [
    ({"TEST": Decimal("284748800000")}, "28,475", []),
    (ValueError("bad answer."), None, ["Market cap: not available (bad answer)."]),
])
def test_market_cap(answer, cap, problems):
    made = monitor(None, "INDMONEY DATA", [NOW], read=lambda: inputs([ipo()]),
                   take=lambda found: report.Scan(NOW, Quotes(answer), [], [], True, ""))
    made.run_round()
    state = made.state()
    assert state["scan"]["status"] == "ok" and state["problems"] == problems
    assert state["ipos"][0]["market_cap"] == cap


def test_a_second_strategy_appears_by_itself(monkeypatch):
    second = SimpleNamespace(
        NAME="Second", QIB_MUST_EXCEED=Decimal("1"), LAST_BREAKOUT_DAY=8, SHOWN_DAYS=1,
        is_excluded=lambda who: False, find_match=lambda *args: (None, []))
    monkeypatch.setattr(report, "STRATEGIES", [ipo_breakout, second])
    made = monitor(cli.parse_args(["--sample", "--web"]))
    made.run_round()
    state = made.state()
    assert [s["name"] for s in state["strategies"]] == ["IPO Breakout", "Second"]
    assert all(len(i["views"]) == 2 for i in state["ipos"])


@pytest.fixture
def serve():
    servers = []

    def start(made):
        server = web.make_server(0, made)
        threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True).start()
        servers.append(server)
        return server

    yield start
    for server in servers:
        server.shutdown()
        server.server_close()


def ask(server, path="/api/state", method="GET", host=...):
    connection = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=5)
    connection.putrequest(method, path, skip_host=True)
    if host is not None:
        connection.putheader("Host", f"127.0.0.1:{server.server_port}" if host is ... else host)
    connection.endheaders()
    response = connection.getresponse()
    body = response.read()
    connection.close()
    return response, body


def test_server(sample, serve):
    server = serve(sample)
    assert server.server_address[0] == "127.0.0.1"
    for path, kind in (("/", "text/html"), ("/terminal.css", "text/css"),
                       ("/terminal.js", "text/javascript"), ("/api/state?x=1", "application/json")):
        response, body = ask(server, path)
        assert response.status == 200 and response.headers["Content-Type"].startswith(kind)
        assert int(response.headers["Content-Length"]) == len(body)
        assert response.headers["Server"] == "scanner"
        for name, value in web.HEADERS.items():
            assert response.headers[name] == value
        assert not any(name.startswith("Access-Control") for name in response.headers)
    assert ask(server, host=f"localhost:{server.server_port}")[0].status == 200
    for host in (None, "evil.example", "127.0.0.1", "127.0.0.1:1"):
        assert ask(server, host=host)[0].status == 403
    for path in ("/../.env", "/.env", "/nothing", "/page/index.html"):
        assert ask(server, path)[0].status == 404
    response = ask(server, "/", "POST")[0]
    assert response.status == 501 and response.headers["X-Content-Type-Options"] == "nosniff"
    with pytest.raises(OSError):
        web.make_server(server.server_port, sample)


def test_requests_never_scan_or_wait(serve):
    release, started = threading.Event(), threading.Event()
    calls = []

    def read():
        calls.append(1)
        started.set()
        release.wait(5)
        return inputs()

    made = monitor(None, read=read, take=lambda found: taken(found))
    server = serve(made)
    worker = threading.Thread(target=made.run_round)
    worker.start()
    assert started.wait(5)
    for _ in range(5):
        assert json.loads(ask(server)[1])["scan"]["running"]
        assert ask(server, "/")[0].status == 200
    release.set()
    worker.join()
    assert calls == [1]


def test_the_token_is_in_no_answer(tmp_path, serve, monkeypatch):
    env = tmp_path / ".env"
    env.write_text(f"INDSTOCKS_TOKEN={TOKEN}")

    def fetch(url, token):
        return 403, json.dumps({"message": f"bad {token}"}).encode()

    found = inputs([ipo()], [company()])
    made = monitor(
        None, "INDMONEY DATA", [NOW], read=lambda: found,
        take=lambda given: cli.take_scan(
            IndmoneyFeed(tmp_path, NOW, wall=NOW, fetch=fetch, token=TOKEN), given, NOW))
    monkeypatch.setattr("scanner.indmoney.clock.sleep", lambda seconds: None)
    made.run_round()
    server = serve(made)
    body = ask(server)[1]
    assert b"refused the access token" in body and TOKEN.encode() not in body


def test_a_name_with_markup_stays_text(serve):
    made = monitor(None, read=lambda: inputs([ipo(name="<script>x</script>")]),
                   take=lambda found: taken(found))
    made.run_round()
    assert json.loads(ask(serve(made))[1])["ipos"][0]["name"] == "<script>x</script>"


def test_page_files():
    files = {p.name: p.read_text("utf-8") for p in web.PAGE_DIR.iterdir()}
    assert set(files) == {"index.html", "terminal.css", "terminal.js"}
    everything = "".join(files.values())
    for banned in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "parseFloat",
                   "sessionStorage", "eval(", "bloomberg", "Bloomberg", "http://", "@import", "url("):
        assert banned not in everything
    assert everything.count("https://") == 1  # the check before a link is made
    # The browser remembers one thing only: SHORTER or LONGER HOLD.
    uses = re.findall(r"localStorage.*", everything)
    assert uses == ["localStorage.getItem(HOLD_KEY);", "localStorage.setItem(HOLD_KEY, name);"]
    assert everything.count("Storage") == len(uses)
    assert everything.count('var HOLD_KEY = "scanner.hold";') == 1
    assert not re.search(r"<style|style=|<script(?![^>]*\bsrc=)|\son\w+=", files["index.html"])
    assert ".style." not in files["terminal.js"]


# No SME IPOs, and the note on replaced daily candles


def state_of(found, typed=None, daily=None):
    given = inputs(found, typed=typed)
    scan = report.Scan(NOW, SimpleNamespace(daily_notes=daily or {}), [], [], True, "")
    made = web.Monitor(
        lambda: given, lambda _: scan, "INDMONEY DATA", 60, set(), lambda: NOW, lambda: NOW)
    made.run_round()
    return made.state()


def test_sme_ipos_are_not_sent_to_the_page():
    def made(name, **changes):
        return ipo(slug=name, name=name, nse_symbol=name.upper(), **changes)

    found = [
        made("open", board="sme", status="ongoing", close_date=date(2025, 8, 8)),
        made("planned", board="sme", status="upcoming", close_date=None),
        made("closed", board="sme"),
        made("typedsme"), made("typedmain", board="sme"), made("unknown", board=None),
        made("trust REIT"), made("plain"),
    ]
    typed = {"TYPEDSME": company(board="sme"), "TYPEDMAIN": company(board="mainboard")}
    state = state_of(found, typed)
    assert sorted(i["name"] for i in state["ipos"]) == [
        "plain", "trust REIT", "typedmain", "unknown"]
    assert all("board" not in i for i in state["ipos"])


def test_the_sample_sme_ipo_is_not_shown(sample):
    assert "Sample Small Ltd" in (cli.SAMPLE_DIR / "ipos.json").read_text("utf-8")
    assert "Sample Small Ltd" not in [i["name"] for i in sample.state()["ipos"]]


@pytest.mark.skipif(not shutil.which("node"), reason="Node.js is needed to run the page script")
def test_the_page_shows_the_daily_note_in_the_opened_row():
    state = state_of([ipo()], daily={"TEST": "Daily candles come from NSE."})
    assert state["ipos"][0]["daily"] == "Daily candles come from NSE."
    assert state["problems"] == []
    old = {**state, "ipos": [{k: v for k, v in state["ipos"][0].items() if k != "daily"}]}
    for answer, shown in ((state, True), (old, False)):
        result = subprocess.run(
            [shutil.which("node"), str(Path(__file__).with_name("page_harness.js")),
             str(web.PAGE_DIR / "terminal.js")],
            input=json.dumps({**answer, "open": "Test Ltd", "backtests": None}),
            capture_output=True, text=True, timeout=30, encoding="utf-8", check=True)
        opened = json.loads(result.stdout)["opened"]
        assert "Subscription figures" in opened["iposText"] and "BOARD" not in opened["iposHead"]
        assert ("Daily candles come from NSE." in opened["iposText"]) is shown
        assert "undefined" not in opened["iposText"]
