"""Faults that got past the first tests when the code was broken on purpose."""

import json
import re
import shutil
import socket
import subprocess
import threading
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from helpers import company
from scanner import __main__ as cli
from scanner import indmoney, ipos, nse_daily, report, web
from scanner.history import HistoryFeed
from scanner.ipos import IpoBook
from scanner.market import IST
from test_ipos import NOW as PAGES_NOW
from test_ipos import Site, no_waiting, page, row  # noqa: F401  (no real sleeping)
from test_web import NOW, Quotes, ask, inputs, ipo, monitor, serve, taken  # noqa: F401


def test_a_zero_qib_is_never_final():
    assert ipos.final_qib(ipo(qib=Decimal("0"))) is None


@pytest.mark.parametrize("changes, scanned", [
    (dict(qib=Decimal("0.4")), ["TEST"]), (dict(final=False), ["TEST"]), (dict(board="sme"), []),
    (dict(name="Test InvIT"), []),
])
def test_only_the_kind_of_share_decides_what_is_scanned(tmp_path, monkeypatch, changes, scanned):
    book = IpoBook([ipo(**changes)], NOW, False, [])
    monkeypatch.setattr(ipos, "load", lambda data_dir: book)
    args = cli.parse_args(["--live", "--data-dir", str(tmp_path)])
    args.as_of = NOW
    assert [c.symbol for c in cli.read_inputs(args, NOW).companies] == scanned


def test_the_ipo_view_follows_companies_csv():
    given = inputs([ipo()], typed={"TEST": company(board="sme")})
    text, _ = report.strategy_view(report.ipo_breakout, ipo(), given, taken(given), NOW)
    assert text == "Left out by the strategy"


@pytest.fixture
def sample_round():
    args = cli.parse_args(["--sample", "--web"])
    step = [None]

    def take(found):
        if step[0]:
            raise step[0]
        return cli.take_scan(cli.make_feed(args, cli.SAMPLE_NOW), found, cli.SAMPLE_NOW)

    made = monitor(args, take=take)
    made.run_round()
    return made, step


def test_the_page_prices_are_the_terminal_prices(sample_round):
    for signal in sample_round[0].state()["signals"]:
        printed = "\n".join(signal["lines"])
        assert f"Listing-day high {signal['high']} |" in printed
        assert f"Buy range: {signal['buy']}" in printed or signal["buy"] is None
        assert f"Stop loss: {signal['stop']}" in printed or signal["stop"] is None
        if signal["entry"]:
            assert f"Entry: {signal['entry']} at " in printed
            assert f"Shorter hold: sell half at +25% ({signal['target_25']}), " in printed
            assert f"the rest at +50% ({signal['target_50']})." in printed
        else:
            assert signal["target_25"] is None and signal["target_50"] is None


def test_signals_go_after_an_unexpected_error(sample_round):
    made, step = sample_round
    assert made.state()["signals"]
    step[0] = RuntimeError("boom")
    made.run_round()
    state = made.state()
    assert state["scan"]["status"] == "failed" and state["signals"] == []
    assert "Confirmed signal" not in [i["views"][0]["text"] for i in state["ipos"]]


def test_market_caps_go_after_a_failed_round():
    fail = [False]

    def take(found):
        if fail[0]:
            raise indmoney.FeedDown("down")
        return report.Scan(NOW, Quotes({"TEST": Decimal("10000000")}), [], [], True, "")

    made = monitor(None, "INDMONEY DATA", [NOW], read=lambda: inputs([ipo()]), take=take)
    made.run_round()
    assert made.state()["ipos"][0]["market_cap"] == "1"
    fail[0] = True
    made.run_round()
    assert made.state()["ipos"][0]["market_cap"] is None


def test_overdue_when_the_first_scan_never_finishes():
    times = [NOW]
    made = monitor(None, times=times)
    times[0] = NOW + timedelta(seconds=361)
    assert made.state()["scan"]["overdue"]


@pytest.mark.parametrize("back, overdue", [(3, False), (60, True), (7200, True)])
def test_a_clock_set_back_never_gives_a_negative_age(back, overdue):
    times = [NOW]
    made = monitor(None, times=times, read=inputs, take=taken)
    made.run_round()
    times[0] = NOW - timedelta(seconds=back)
    scan = made.state()["scan"]
    assert scan["overdue"] is overdue and scan["seconds_ago"] == 0


def test_yesterdays_special_session_does_not_open_the_market_today():
    saturday = datetime(2025, 8, 9, 11, 0, tzinfo=IST)
    sunday = saturday + timedelta(days=1)
    times = [saturday]
    made = monitor(None, times=times, read=inputs,
                   take=lambda found: report.Scan(saturday, None, [], [], True, ""))
    made.run_round()
    assert made.state()["market"] == "open"
    times[0] = sunday
    assert made.state()["market"] == "closed"


def test_the_anchor_link_quotes_the_symbol():
    made = monitor(None, "INDMONEY DATA", [NOW], read=lambda: inputs([ipo(nse_symbol="M&M")]),
                   take=lambda found: taken(found))
    made.run_round()
    assert made.state()["ipos"][0]["anchor"].endswith("/ANCHOR_M%26M.zip")


def test_a_silent_connection_does_not_hold_up_others(serve):  # noqa: F811
    server = serve(monitor(None))
    with socket.create_connection(("127.0.0.1", server.server_port), timeout=5):
        assert ask(server)[0].status == 200


@pytest.mark.parametrize("missing", ["upcomingIpos", "closedIpos"])
def test_a_home_page_list_that_is_gone_is_reported(tmp_path, missing):
    site = Site()
    props = dict(openIpos=site.opened, upcomingIpos=[], closedIpos=[],
                 dashboardStats={"live_ipo_count": 1})
    del props[missing]
    site.answers["/ipo"] = (200, page(**props))
    book = ipos.refresh(tmp_path, PAGES_NOW, site)
    assert book.failed and f"no {missing} list" in book.problems[0]


@pytest.mark.parametrize("field, value", [
    ("name", 5), ("name", None), ("board", []), ("status", "gone"), ("final", "yes"), ("qib", 5),
    ("qib", "NaN"), ("figures_at", "2026-12-23T00:03:00"), ("open_date", 20261218),
    ("financials", {"Total Revenue": {"FY24": "much"}}), ("fetched_at", "2026-12-29T11:00:00"),
])
def test_a_damaged_value_in_the_saved_list_is_noticed(tmp_path, field, value):
    ipos.refresh(tmp_path, PAGES_NOW, Site())
    path = tmp_path / ipos.IPOS_FILE
    saved = json.loads(path.read_text("utf-8"))
    (saved if field == "fetched_at" else saved["ipos"][0])[field] = value
    path.write_text(json.dumps(saved), "utf-8")
    assert ipos.load(tmp_path) == IpoBook([], None, False, [ipos.UNREADABLE])
    book = ipos.refresh(tmp_path, PAGES_NOW + timedelta(minutes=1), Site())
    assert book.problems == [ipos.DAMAGED] and len(book.ipos) == 3
    assert (tmp_path / ipos.BAD_FILE).is_file()


def test_a_list_saved_this_instant_counts_as_new(tmp_path, monkeypatch):
    """Windows can date a file a moment after the clock that is read next."""
    site = Site()
    ipos.refresh(tmp_path, PAGES_NOW, site)
    shutil.copy(tmp_path / ipos.NSE_FILE, tmp_path / indmoney.INSTRUMENTS_FILE)
    written = (tmp_path / ipos.NSE_FILE).stat().st_mtime
    monkeypatch.setattr(indmoney.clock, "time", lambda: written - 1e-6)
    ipos.refresh(tmp_path, PAGES_NOW + timedelta(hours=1), site)
    assert site.asked.count(ipos.NSE_URL) == 1

    path = tmp_path / indmoney.INSTRUMENTS_FILE
    path.write_text("EXCH,SECURITY_ID,TRADING_SYMBOL,SERIES\nNSE,1,TEST,EQ\n", "utf-8")
    written = path.stat().st_mtime
    feed = indmoney.IndmoneyFeed(tmp_path, NOW, fetch=lambda *_: pytest.fail("fetched"), token="t")
    assert feed._scrip_code("TEST") == "NSE_1"


def test_an_attempt_time_in_the_future_is_ignored(tmp_path):
    ipos.refresh(tmp_path, PAGES_NOW, Site())
    site = Site()
    site.closed = [row()]
    ipos.refresh(tmp_path, PAGES_NOW - timedelta(days=1), site)  # the clock went back
    assert "/ipo/closed" in site.asked


def test_no_token_leaves_for_indmoney_or_nse_even_when_one_is_set(monkeypatch):
    monkeypatch.setenv(indmoney.TOKEN_NAME, "secret-token")
    sent = []

    def answer(request, timeout):
        sent.append(dict(request.header_items()))
        raise OSError("stop")

    monkeypatch.setattr(indmoney._opener, "open", answer)
    for url in (ipos.SITE + "/ipo", ipos.NSE_URL):
        with pytest.raises(OSError):
            ipos.public_get(url)
    assert sent == [{"User-agent": "candle-scanner/1.0"}] * 2


@pytest.mark.skipif(not shutil.which("node"), reason="Node.js is needed to run the page script")
def test_the_page_never_shows_old_data_as_current(sample_round):
    result = subprocess.run(
        [shutil.which("node"), str(Path(__file__).with_name("page_harness.js")),
         str(web.PAGE_DIR / "terminal.js")],
        input=json.dumps(sample_round[0].state()), capture_output=True, text=True, timeout=30,
        encoding="utf-8")
    assert result.returncode == 0, result.stderr
    seen = json.loads(result.stdout)
    for name in ("good", "recovered", "fourteen_seconds"):
        assert not (seen[name]["down"] or seen[name]["stale"] or seen[name]["listStale"]), name
        assert " OK, every" in seen[name]["status"], name
        assert seen[name]["title"] == "IPO scanner" and seen[name]["signals"] == "SIGNALS", name
    assert seen["overdue"]["stale"] and seen["overdue"]["signals"] == "SIGNALS OLD"
    assert seen["overdue"]["listStale"] and seen["overdue"]["ipos"] == "IPO LIST OLD"
    assert " OVERDUE, every" in seen["overdue"]["status"]
    assert "SCAN OVERDUE" in seen["overdue"]["alarms"]
    for name in ("refused", "error_status", "too_slow", "sixteen_seconds"):
        assert seen[name]["down"], name
        assert seen[name]["title"] == "NOT RUNNING - IPO scanner", name
        assert "BACKEND NOT ANSWERING since" in seen[name]["alarms"], name
        assert (seen[name]["signals"], seen[name]["ipos"]) == ("SIGNALS OLD", "IPO LIST OLD"), name


def test_old_data_is_styled_grey():
    css = (web.PAGE_DIR / "terminal.css").read_text("utf-8")
    rule = re.search(r"([^{}]*)\{\s*color: #808080 !important; \}", css)[1]
    selectors = {part.strip() for part in rule.split("*/")[-1].split(",")}
    assert {"body.down section", "body.down section *", "body.down .status *",
            ".stale", ".stale *"} <= selectors


def test_the_token_never_goes_to_nse(tmp_path, monkeypatch):
    monkeypatch.setenv(indmoney.TOKEN_NAME, "secret-token")
    monkeypatch.setattr(nse_daily.clock, "sleep", lambda seconds: None)
    sent = []

    def answer(request, timeout):
        sent.append((request.full_url, dict(request.header_items())))
        raise OSError("stop")

    monkeypatch.setattr(indmoney._opener, "open", answer)
    now = datetime(2026, 12, 29, 16, 0, tzinfo=IST)
    for number, make_feed in enumerate((indmoney.IndmoneyFeed, HistoryFeed)):
        folder = tmp_path / str(number)
        feed = make_feed(folder, now, token="secret-token")
        feed.add_missing_days("TEST", [], {now.date() - timedelta(days=1)})
    assert [headers for _, headers in sent] == [{"User-agent": "candle-scanner/1.0"}] * 2
    assert all(url.startswith("https://nsearchives.nseindia.com/") for url, _ in sent)
