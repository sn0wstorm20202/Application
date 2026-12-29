"""Found in review: companies left out without a word, and a clock that runs fast."""

import threading
from datetime import date, datetime, timedelta
from decimal import Decimal
from email.utils import format_datetime
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

from helpers import at, company
from scanner import __main__ as cli
from scanner import indmoney, ipos, report, web
from scanner.feed import FeedDown
from scanner.ipos import IpoBook
from test_ipos import NOW as PAGES_NOW
from test_ipos import SHARES, Site, by_slug, detail, no_waiting, row  # noqa: F401
from test_web import NOT_LISTED, NOW, ask, inputs, ipo, monitor, serve, taken, view  # noqa: F401


def test_an_interrupted_update_is_reported_and_soon_repeated(tmp_path):
    def closed_by_the_user(url):
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        ipos.refresh(tmp_path, PAGES_NOW, closed_by_the_user)

    book = ipos.refresh(tmp_path, PAGES_NOW + timedelta(minutes=1), Site())
    assert book.failed and book.ipos == [] and book.problems == [ipos.UNFINISHED]
    book = ipos.refresh(tmp_path, PAGES_NOW + timedelta(minutes=3), Site())
    assert not book.failed and book.problems == [] and len(book.ipos) == 3


def test_an_unexpected_error_stays_reported_until_the_next_round(tmp_path, monkeypatch):
    ipos.refresh(tmp_path, PAGES_NOW, Site())
    later = PAGES_NOW + timedelta(minutes=20)
    with monkeypatch.context() as patch:
        patch.setattr(ipos, "_read_details", lambda *_: 1 / 0)
        first = ipos.refresh(tmp_path, later, Site())
    line = "IPO list: could not be updated (ZeroDivisionError)."
    assert first.problems == [line] and len(first.ipos) == 3
    again = ipos.refresh(tmp_path, later + timedelta(minutes=10), Site())
    assert again.failed and again.problems == [line]


def scan_inputs(tmp_path, monkeypatch, *found):
    monkeypatch.setattr(ipos, "load", lambda data_dir: IpoBook(list(found), NOW, False, []))
    args = cli.parse_args(["--live", "--data-dir", str(tmp_path)])
    args.as_of = NOW
    return cli.read_inputs(args, NOW)


@pytest.mark.parametrize("changes, reported", [
    (dict(planned_listing=date(2025, 8, 5)), True),
    (dict(planned_listing=date(2025, 8, 6)), False),   # today
    (dict(planned_listing=date(2025, 7, 10)), False),  # long over
    (dict(close_date=date(2025, 7, 29)), True),        # no planned date: 7 days after closing
    (dict(close_date=date(2025, 7, 31)), False),
    (dict(close_date=date(2025, 7, 29), qib=Decimal("22")), False),
    (dict(close_date=date(2025, 7, 29), final=False), True),
    (dict(close_date=date(2025, 7, 29), board="sme"), False),
    (dict(close_date=date(2025, 7, 29), name="Test InvIT"), False),
])
def test_a_passing_ipo_missing_from_nse_is_reported(tmp_path, monkeypatch, changes, reported):
    item = ipo(**NOT_LISTED, **changes)
    found = scan_inputs(tmp_path, monkeypatch, item)
    assert found.companies == []
    assert [line[:18] for line in found.problems] == (["TEST: not scanned."] if reported else [])
    if reported:
        if item.final:
            assert "Its QIB passes and" in found.problems[0]
            assert view(item, listed=False) == ("QIB passes, not in NSE's list", "warn")
        else:
            assert "Its final QIB is not known and" in found.problems[0]
        (tmp_path / "companies.csv").write_text(
            "symbol,name,listing_date,board,qib_subscription\nTEST,T,2025-08-05,mainboard,80\n")
        assert scan_inputs(tmp_path, monkeypatch, item).problems == []


def test_the_nse_list_is_read_more_often_while_a_listing_is_awaited(tmp_path):
    site = Site()
    site.shares = [site.shares[0], SHARES[1]]  # Done Ltd is not in it yet
    ipos.refresh(tmp_path, PAGES_NOW, site)
    old = ipos.clock.time() - 31 * 60
    indmoney.os.utime(tmp_path / ipos.NSE_FILE, (old, old))
    site.shares.append(SHARES[0])
    book = ipos.refresh(tmp_path, PAGES_NOW + timedelta(minutes=31), site)
    assert by_slug(book)["done-ipo"].nse_symbol == "DONE"
    indmoney.os.utime(tmp_path / ipos.NSE_FILE, (old, old))
    site.asked.clear()
    ipos.refresh(tmp_path, PAGES_NOW + timedelta(minutes=62), site)
    assert ipos.NSE_URL not in site.asked  # found, so every 4 hours again


def test_a_zero_qib_is_read_again_until_it_is_real(tmp_path):
    site = Site()
    site.closed, site.details["done-ipo"] = [row(qib=0)], detail(row(qib=0))
    assert not by_slug(ipos.refresh(tmp_path, PAGES_NOW, site))["done-ipo"].final
    site.closed, site.details["done-ipo"] = [row()], detail(row())
    book = ipos.refresh(tmp_path, PAGES_NOW + timedelta(minutes=61), site)
    assert ipos.final_qib(by_slug(book)["done-ipo"]) == 178


def test_a_list_row_without_an_isin_keeps_the_known_one(tmp_path):
    site = Site()
    ipos.refresh(tmp_path, PAGES_NOW, site)
    site.closed = [row(general_info={}, symbol=None)]
    done = by_slug(ipos.refresh(tmp_path, PAGES_NOW + timedelta(hours=1), site))["done-ipo"]
    assert (done.isin, done.page_symbol, done.nse_symbol) == ("INE000000001", "DONE", "DONE")


def test_a_replay_without_a_saved_list_says_so(tmp_path):
    args = cli.parse_args(["--live", "--data-dir", str(tmp_path), "--as-of", "2025-08-06 11:00"])
    assert cli.read_inputs(args, args.as_of).problems[0].startswith("No IPO list is saved yet")


def test_companies_that_could_not_be_checked_are_counted():
    lines = ["TEST: could not be checked (ValueError: HTTP 500)", "B: not checked, missing QIB.",
             "C: data is behind."]
    given = inputs([ipo()], [company(symbol=s) for s in ("TEST", "B", "C", "D")])
    made = monitor(None, "INDMONEY DATA", [NOW], read=lambda: given,
                   take=lambda found: taken(found, problems=lines))
    made.run_round()
    state = made.state()
    assert state["scan"]["unchecked"] == 2
    assert state["ipos"][0]["views"][0]["text"] == "Not checked, see data problems"


@pytest.mark.parametrize("hhmm, wait", [
    ("08:00", 900), ("08:58", 121), ("09:00", 60), ("15:59", 60), ("16:00", 900), ("23:30", 900),
])
def test_fewer_scans_while_nothing_trades(hhmm, wait):
    times = [at(3, hhmm)]
    made = monitor(None, "INDMONEY DATA", times, read=inputs, take=taken)
    made.run_round()
    assert made.state()["interval"] == wait
    times[0] += timedelta(seconds=wait + 100)
    assert not made.state()["scan"]["overdue"]


def test_a_scan_from_before_the_open_is_not_current_for_long():
    times = [at(3, "08:45")]
    made = monitor(None, "INDMONEY DATA", times, read=inputs, take=taken)
    made.run_round()
    times[0] = at(3, "09:06")  # the laptop slept, or the next scan hangs
    assert made.state()["scan"]["overdue"]


def test_a_sleeping_computer_scans_soon_after_waking(monkeypatch):
    times = [at(3, "08:00")]
    made = monitor(None, "INDMONEY DATA", times, read=inputs, take=taken)
    made.run_round()
    slept = []

    def sleep(seconds):
        slept.append(seconds)
        times[0] = at(3, "09:20")  # the lid was closed during this step

    monkeypatch.setattr(web.time, "sleep", sleep)
    made._rest()
    assert slept == [5]


def test_files_are_not_scanned_less_often_at_night():
    made = monitor(None, "FILE DATA", [at(3, "23:30")], read=inputs, take=taken)
    made.run_round()
    assert made.state()["interval"] == 60


@pytest.mark.parametrize("refused", [1, 2, 3])
def test_a_locked_file_never_costs_the_saved_list(tmp_path, monkeypatch, refused):
    ipos.refresh(tmp_path, PAGES_NOW, Site())
    left = [refused]
    read_text = Path.read_text

    def locked(path, *args, **kwargs):
        if path.name == ipos.IPOS_FILE and left[0]:
            left[0] -= 1
            raise PermissionError
        return read_text(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", locked)
    book = ipos.refresh(tmp_path, PAGES_NOW + timedelta(hours=1), Site())
    assert "could not be updated (PermissionError)" in book.problems[-1]
    left[0] = 0
    assert len(ipos.load(tmp_path).ipos) == 3


def test_a_failed_scan_is_repeated_soon_at_night():
    def refuse(found):
        raise FeedDown("no token")

    made = monitor(None, "INDMONEY DATA", [at(3, "23:30")], read=inputs, take=refuse)
    made.run_round()
    assert made.state()["interval"] == 60


def test_a_holiday_added_while_running_closes_the_market():
    given = inputs()
    made = monitor(None, times=[NOW], read=lambda: given,
                   take=lambda found: report.Scan(NOW, None, [], [], False, ""))
    given.holidays.add(NOW.date())
    made.run_round()
    assert made.state()["market"] == "closed"


def test_a_wrong_clock_stops_the_scan(monkeypatch):
    ahead = [0]

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response_only(200)
            real = datetime.now(indmoney.IST) - timedelta(seconds=ahead[0])
            self.send_header("Date", format_datetime(real))
            self.end_headers()
            self.wfile.write(b"body")

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{server.server_port}/"
    try:
        for ahead[0] in (0, 5, -50):  # right, a little fast, a little slow
            assert indmoney.http_get(url, "t") == (200, b"body")
        ahead[0] = 90
        with pytest.raises(FeedDown, match="clock is (89|90|91) seconds fast"):
            indmoney.http_get(url, "t")
        assert indmoney.http_get(url) == (200, b"body")  # not for the public pages
        ahead[0] = -300
        with pytest.raises(FeedDown, match="clock is (299|300|301) seconds slow"):
            indmoney.http_get(url, "t")
    finally:
        server.shutdown()
        server.server_close()


def test_the_wait_covers_the_settling_seen_live():
    """Live, a finished candle's prices still changed about 2 seconds after its end."""
    assert indmoney.SETTLE >= timedelta(seconds=indmoney.CLOCK_FAST_LIMIT + 5)
