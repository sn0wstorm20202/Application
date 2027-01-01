"""The backtest: exits, the run, its figures, the kept candles and the shared request limit."""

import csv
import io
import json
import re
import threading
from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import pytest

from helpers import at, below, breakout15, d1, day, h1, m15, opening, peak15, setup15
from scanner import backtest, history, indmoney, ipo_breakout, report, web
from scanner.backtest import Backtester, figures, simulate, universe
from scanner.feed import FeedDown, load_companies, load_holidays
from scanner.history import HistoryFeed
from scanner.indmoney import IndmoneyFeed, Limiter
from scanner.ipos import Ipo, IpoBook
from scanner.market import ExitPlan, State, Timeframe, TradingCalendar, build_candle_set
from test_indmoney import TOKEN, FakeApi

M15, H1, D1 = Timeframe
ROOT = Path(__file__).resolve().parent.parent
SHORT, LONG = ipo_breakout.EXIT_PLANS
NOW = at(date(2025, 9, 1), "12:00")


@pytest.fixture(autouse=True)
def no_waiting(monkeypatch):
    monkeypatch.setattr(indmoney.clock, "sleep", lambda seconds: None)


# Exits: bought at 100 with the stop at 90


def bought(hhmm="09:15"):
    return SimpleNamespace(entry_at=at(1, hhmm), entry_price=Decimal(100), stop_loss=Decimal(90))


def daily(n, o, h=None, low=None, c=None):
    """One daily candle on the n-th day from the buy day (0)."""
    d = date(2025, 8, 4) + timedelta(days=n)
    return d1(d, o, o if h is None else h, o if low is None else low, o if c is None else c)


def sold(plan, days, match=None, m15_=(), h1_=()):
    return simulate(plan, match or bought(), {D1: days, M15: list(m15_), H1: list(h1_)})


def pct(exit_):
    return round(exit_.return_pct, 2)


FIRST = daily(0, 100, 101, 99, 100)


@pytest.mark.parametrize("plan, days, reason, result", [
    (SHORT, [FIRST, daily(1, 95, 96, 89, 90)], "stop", "-10.5"),
    (SHORT, [FIRST, daily(1, 85, 96, 84, 90)], "stop", "-15.5"),
    (SHORT, [FIRST, daily(1, 100, 130, 89, 100)], "stop", "-10.5"),
    (SHORT, [FIRST, daily(1, 100, 150, 99, 140)], "targets", "37.0"),
    (SHORT, [FIRST, daily(1, 130, 131, 120, 125)], "open", "27.0"),
    (SHORT, [FIRST, daily(1, 101, 120, 100.9, 115), daily(2, 110, 111, 100.9, 110)],
     "raised stop", "0.5"),
    (SHORT, [FIRST, daily(1, 101, 120, 100, 101), daily(2, 96, 97, 95, 96)], "raised stop", "-4.5"),
    (LONG, [FIRST, daily(1, 101, 125, 101.5, 110), daily(2, 105, 106, 101, 102)],
     "raised stop", "8.5"),
    (SHORT, [FIRST, daily(1, 105, 110, 104, 93.5), daily(2, 94, 95, 93, 94)], "open", "-6.5"),
    (SHORT, [FIRST, daily(1, 105, 110, 104, 93.49), daily(2, 94, 95, 93, 94)],
     "15% trail", "-6.5"),
    (SHORT, [daily(0, 100), daily(1, 85), daily(2, 84, 86, 83, 85)], "stop", "-16.5"),
    (SHORT, [FIRST, daily(1, 105, 110, 104, 93), daily(2, 92), daily(3, 91, 92, 91, 92)],
     "15% trail", "-9.5"),
])
def test_exits(plan, days, reason, result):
    found = sold(plan, days)
    assert (found.reason, pct(found)) == (reason, Decimal(result).quantize(Decimal("0.01")))


def test_the_time_limit():
    days = [daily(n, 100, 101, 99, 100) for n in range(122)]
    days[121] = daily(121, 103, 104, 102, 103)
    short, longer = sold(SHORT, days), sold(LONG, days)
    assert (short.reason, short.day, short.days, pct(short)) == (
        "time limit", days[121].start.date(), 121, Decimal("2.5"))
    assert (longer.reason, longer.day, longer.days) == ("open", None, 121)


@pytest.mark.parametrize("m15_, h1_", [
    ([m15(1, "09:15", 90, 91, 85, 90), m15(1, "11:15", 100, 101, 95, 100)], []),
    ([], [h1(1, "09:15", 90, 91, 85, 90), h1(1, "11:15", 100, 101, 95, 100)]),
])
def test_what_happened_before_the_buy_does_not_count(m15_, h1_):
    days = [daily(0, 100, 130, 85, 100)]
    found = sold(SHORT, days, bought("11:15"), m15_, h1_)
    assert (found.reason, pct(found)) == ("open", Decimal("-0.5"))
    assert sold(SHORT, days).reason == "stop"  # bought at 09:15, the whole day counts


# The shipped list


def test_the_history_file():
    companies, problems = load_companies(backtest.HISTORY_FILE)
    holidays, _ = load_holidays(ROOT / "nse_holidays.csv")
    calendar = TradingCalendar(holidays, set())
    assert problems == [] and len({c.symbol for c in companies}) == len(companies)
    assert sum(c.qib is not None and c.qib > 50 for c in companies) >= 213
    assert sum(c.qib is None or c.qib <= 50 for c in companies) > 200
    assert all(c.board == "mainboard" for c in companies)
    assert all(calendar.is_trading_day(c.listing_date) for c in companies)


# The run

ROW = "TEST,Test Ltd,2025-08-04,mainboard,112.4"


def charts(symbol="TEST", after=(), without=()):
    """Listed on day 1, a 15-minute breakout on day 2 and a buy at 09:30 at 1006.

    Nothing is missing up to the buy, nor a daily candle up to NOW. `after` replaces daily
    candles, `without` takes some away.
    """
    days = {day(3) + timedelta(days=i): None for i in range((NOW.date() - day(3)).days)}
    daily_ = {d: d1(d, 1010, 1020, 1000, 1010) for d in days if d.weekday() < 5}
    daily_ |= {c.start.date(): c for c in after}
    hours = [h1(1, f"{hour}:15", 975, 980, 960, 975) for hour in range(10, 16)]
    # Whole up to day 11, but never above the high: no trade without the 15-minute chart.
    later = [h1(n, f"{hour:02}:15", 1000, 1000, 1000, 1000)
             for n in range(2, 12) for hour in range(9, 16)]
    return {
        # The last one and the first are for the later windows of the 15-minute chart: an empty
        # one is a hole.
        (symbol, M15): [opening(11, "09:15", 1010), peak15(), *below(1, "09:30", 24), breakout15(),
                        opening(2, "09:30", 1006), opening(6, "09:15", 1010)],
        (symbol, H1): [h1(1, "09:15", 990, 1000, 960, 975), *hours, *later],
        (symbol, D1): [d1(1, 990, 1000, 950, 970), d1(2, 995, 1012, 990, 1005),
                       *(c for d, c in daily_.items() if d not in map(day, without))],
    }


def history_file(tmp_path, *rows):
    path = tmp_path / "history.csv"
    path.write_text(
        "\n".join(["symbol,name,listing_date,board,qib_subscription", *(rows or [ROW])]) + "\n",
        "utf-8")
    return path


def inputs(found=(), holidays=()):
    return report.Inputs([], {}, set(holidays), IpoBook(list(found), None, False, []), [])


class Run:
    def __init__(self, tmp_path, api, rows=(), now=NOW):
        self.api, self.now = api, now
        self.nse = lambda url: (404, b"")  # NSE's daily files; a test can replace it
        self.file = history_file(tmp_path, *rows)
        self.folder = tmp_path / "data"
        self.tester = self.new()

    def new(self):
        return Backtester(
            self.folder, lambda: self.now, self.file,
            lambda folder, now: HistoryFeed(
                folder, now, fetch=self.api, token=TOKEN, nse_fetch=lambda url: self.nse(url)))

    def go(self, given=None):
        assert self.tester.start(1, given or inputs()) == ""
        self.tester.worker.join(10)
        return self.tester.state(True)[0]

    def candle_urls(self):
        return [url for url in self.api.urls if "historical" in url]


def rows_of(state, title):
    result = state["result"]
    return next(t for t in result["tables"] + result["lists"] if t["title"].startswith(title))


def test_a_run_finds_the_trade_that_find_match_finds(tmp_path):
    api = FakeApi(charts())
    run = Run(tmp_path, api)
    state = run.go()
    assert state["error"] is None and state["status"] == "" and state["can_run"]
    trades = rows_of(state, "TRADES")
    assert trades["title"] == "TRADES (1)"
    assert trades["rows"][0][:6] == [
        "TEST", "112.40x", "05 Aug 2025 09:30", "1,006.00", "15-minute", "900.00"]
    company = load_companies(run.file)[0][0]
    raw = {tf: api.charts[("TEST", tf)] for tf in Timeframe}
    calendar = TradingCalendar(set(), {c.start.date() for c in raw[D1]})
    match, _ = ipo_breakout.find_match(
        company, build_candle_set(raw, at(3, "15:30")), calendar, at(3, "15:30"))
    assert match.state is State.SIGNAL and match.entry_at == at(2, "09:30")
    assert rows_of(state, "NOT TESTED") == {"title": "NOT TESTED (0)", "lines": []}
    assert state["result"]["heading"] == (
        "Run on 01 Sep 2025 12:00 IST. 1 companies listed from 04 Aug 2025 to 04 Aug 2025, "
        "candles up to 29 Aug 2025.")
    result = rows_of(state, "RESULT")
    assert result["rows"][0] == ["Trades", "1", "1", "0", "0"]
    name, text = run.tester.csv(1)
    assert name == "ipo-breakout-backtest-2025-09-01.csv"
    row = next(csv.DictReader(io.StringIO(text)))
    assert (row["buy_time"], row["buy_price"], row["also_without_15m_chart"]) == (
        "2025-08-05 09:30", "1006.00", "no")
    assert row["shorter_hold_exit"] == "open" and row["longer_hold_exit_date"] == ""


def test_a_skipped_trade_is_none(tmp_path):
    found = charts()
    found[("TEST", M15)][-2] = opening(2, "09:30", 1200)
    state = Run(tmp_path, FakeApi(found)).go()
    assert rows_of(state, "TRADES")["rows"] == []
    assert rows_of(state, "NOT TESTED")["lines"] == []
    assert rows_of(state, "RESULT")["rows"][2] == ["Win rate (return above 0)", None, None, None, None]


def test_today_is_never_asked_for(tmp_path):
    run = Run(tmp_path, FakeApi(charts()), now=at(3, "16:00"))
    state = run.go()
    assert "candles up to 05 Aug 2025" in state["result"]["heading"]
    ends = [int(re.search(r"end_time=(\d+)", url)[1]) / 1000 for url in run.candle_urls()]
    assert max(ends) == at(3, "09:15").replace(hour=0, minute=0).timestamp()


def test_holidays_come_from_the_inputs(tmp_path):
    run = Run(tmp_path, FakeApi(charts()))
    state = run.go(inputs(holidays=[day(1)]))  # its candles still make the day a trading day
    assert rows_of(state, "TRADES")["title"] == "TRADES (1)"


def test_who_is_tested(tmp_path):
    def listed(slug, **changes):
        values = dict(
            slug=slug, name=f"{slug} Ltd", board="mainboard", status="closed", qib=Decimal("80"),
            final=True, nse_symbol=slug.upper(), nse_listing_date=date(2025, 8, 5))
        values.update(changes)
        return Ipo(**values)

    path = history_file(tmp_path, ROW, "LOW,Low Ltd,2025-08-04,mainboard,10")
    book = [
        listed("new"), listed("new"), listed("test"), listed("low"), listed("sme", board="sme"),
        listed("reit", name="X REIT"), listed("open", final=False), listed("few", qib=Decimal("2")),
        listed("today", nse_listing_date=NOW.date()),
    ]
    found, problems = universe(path, ipo_breakout, IpoBook(book, None, False, []), NOW.date())
    assert problems == []
    assert [(c.symbol, c.qib) for c in found] == [
        ("LOW", 10), ("TEST", Decimal("112.4")), ("FEW", 2), ("NEW", 80), ("OPEN", None)]
    with pytest.raises(FeedDown):
        universe(tmp_path / "none.csv", ipo_breakout, IpoBook([], None, False, []), NOW.date())


def test_companies_that_cannot_be_tested(tmp_path, monkeypatch):
    found = charts("GOOD") | charts("LATE") | charts("NOBUY") | charts("BOOM") | {
        ("EMPTY", D1): []}
    for tf in Timeframe:
        found[("LATE", tf)] = [c for c in found[("LATE", tf)] if c.start.date() != day(1)]
    found[("NOBUY", D1)] = [c for c in found[("NOBUY", D1)] if c.start.date() != day(2)]
    real = ipo_breakout.find_match

    def find_match(company, *args):
        if company.symbol == "BOOM":
            raise KeyError("x")
        return real(company, *args)

    monkeypatch.setattr(ipo_breakout, "find_match", find_match)
    rows = [ROW.replace("TEST", s) for s in ("BOOM", "EMPTY", "GOOD", "LATE", "NOBUY", "GONE")]
    state = Run(tmp_path, FakeApi(found), rows).go()
    lines = rows_of(state, "NOT TESTED")["lines"]
    assert sorted(lines) == [
        "BOOM: KeyError: 'x'",
        "EMPTY: no daily candle",
        "GONE: not in INDmoney's NSE list",
        "LATE: its first candle is from 05 Aug 2025, not from its listing date 04 Aug 2025",
        "NOBUY: no daily candle on the buy day, 05 Aug 2025",
    ]
    assert [row[0] for row in rows_of(state, "TRADES")["rows"]] == ["GOOD"]


def test_a_run_that_stops_keeps_the_old_result(tmp_path):
    run = Run(tmp_path, FakeApi(charts()))
    old = run.go()["result"]
    for rows in ([ROW.replace("TEST", f"GONE{n}") for n in range(5)], []):
        if rows:
            history_file(tmp_path, *rows)
        else:
            run.file.unlink()
        state = run.go()
        assert state["result"] == old
        assert state["error"].startswith("The run of 01 Sep 2025 12:00 stopped: ")
        assert state["error"].endswith("The result below is from an earlier run.")
    history_file(tmp_path)
    assert run.go()["error"] is None


def test_a_refused_token_is_reported_without_it(tmp_path):
    run = Run(tmp_path, lambda url, token: (403, json.dumps({"message": f"no {token}"}).encode()))
    state = run.go()
    assert "refused the access token" in state["error"] and TOKEN not in state["error"]
    assert state["result"] is None and state["can_run"]


def test_a_price_jump(tmp_path):
    found = charts(after=[d1(3, 500, 510, 495, 500)])
    state = Run(tmp_path, FakeApi(found)).go()
    assert rows_of(state, "TRADES")["rows"][0][-1] == (
        "Price jumped -50% overnight on 06 Aug 2025. A split? Check it.")
    assert state["result"]["labels"][-1].endswith("see their notes: 1.")


@pytest.mark.parametrize("returns", [[], [1, 2, 3]])
def test_figures_without_values(returns):
    found = dict(figures([backtest.Exit("open", None, 4, Decimal(r)) for r in returns]))
    assert found["Average without the best 3"] is None and found["Gained per 1 lost"] is None
    assert found["Average loss (return 0 or below)"] is None
    assert found["Trades"] == str(len(returns))


def test_one_run_at_a_time_and_the_saved_result(tmp_path, monkeypatch):
    release = threading.Event()
    api = FakeApi(charts())

    def slow(url, token):
        release.wait(5)
        return api(url, token)

    run = Run(tmp_path, slow)
    second = SimpleNamespace(NAME="Second", is_excluded=lambda c: False)
    monkeypatch.setattr(report, "STRATEGIES", [ipo_breakout, second])
    assert run.tester.start(1, None) == "Wait for the first scan to finish."
    assert run.tester.start(2, inputs()) == "No backtest is defined for this strategy."
    assert run.tester.start(1, inputs()) == ""
    assert run.tester.start(1, inputs()).startswith("Running since 12:00:00: ")
    release.set()
    run.tester.worker.join(10)
    old = run.tester.state(True)[0]["result"]
    assert run.new().state(True)[0]["result"] == old and run.new().csv(1) == run.tester.csv(1)

    path = run.folder / "backtest" / "ipo-breakout.json"
    path.write_bytes(path.read_bytes()[:-3])
    state = run.new().state(True)[0]
    assert state["result"] is None and "cannot be read" in state["error"]

    sample = Backtester(None, lambda: NOW)
    assert sample.start(1, inputs()).startswith("A backtest needs live INDmoney data.")
    assert sample.worker is None


def test_another_strategy_waits(tmp_path, monkeypatch):
    second = SimpleNamespace(NAME="Second", EXIT_PLANS=(SHORT,), is_excluded=lambda c: False)
    monkeypatch.setattr(report, "STRATEGIES", [ipo_breakout, second])
    run = Run(tmp_path, FakeApi(charts()))
    run.tester._running = (1, "Running")
    assert run.tester.start(2, inputs()) == "Another backtest is running."


# Kept candles


def feed(tmp_path, api, now=NOW):
    return HistoryFeed(tmp_path, now, fetch=api, token=TOKEN)


def test_a_day_is_asked_for_once(tmp_path):
    run = Run(tmp_path, FakeApi(charts()))
    first = run.go()["result"]
    asked = len(run.candle_urls())
    assert run.go()["result"] == first and len(run.candle_urls()) == asked
    run.now = NOW + timedelta(days=1)
    run.go()
    later = run.candle_urls()[asked:]
    # With all kept days of the last year, and once more because the new day is not in the answer.
    assert len(later) == 2 and all("1day" in url for url in later)
    assert f"start_time={int(at(1, '00:00').timestamp())}000" in later[0]


@pytest.mark.parametrize("damage", [
    lambda b: b"garbage", lambda b: b[: len(b) // 2], lambda b: b.replace(b"1020", b"1021"),
])
def test_a_damaged_file_is_fetched_again(tmp_path, damage):
    run = Run(tmp_path, FakeApi(charts()))
    first = run.go()["result"]
    path = run.folder / "backtest" / "candles" / "TEST_1d.json"
    good = path.read_bytes()
    assert damage(good) != good
    path.write_bytes(damage(good))
    asked = len(run.candle_urls())
    assert run.go()["result"] == first and path.read_bytes() == good
    again = run.candle_urls()[asked:]
    assert again and all("1day" in url for url in again)


def test_a_stopped_fetch_goes_on_where_it_stopped(tmp_path):
    api = FakeApi(charts())
    listed = load_companies(history_file(tmp_path))[0][0]
    api.answers = [
        (200, "\n".join(["EXCH,SEGMENT,SECURITY_ID,TRADING_SYMBOL,SERIES", *api.rows]).encode()),
        (200, json.dumps({"success": True, "data": {"NSE_1": {"candles": [
            {"ts": int(at(4, "10:00").timestamp()), "o": 1, "h": 1, "l": 1, "c": 1, "v": 1}]}}}).encode()),
        (403, b"{}"),
    ]
    through = date(2025, 8, 20)
    with pytest.raises(FeedDown):
        feed(tmp_path, api).chart(listed, M15, through)
    kept = history.load(tmp_path / "candles" / "TEST_15m.json")
    assert kept["until"] == "2025-08-10" and len(kept["rows"]) == 1
    api.urls.clear()
    api.charts[("TEST", M15)] = [m15(4, "10:00", 1, 1, 1, 1)]
    feed(tmp_path, api).chart(listed, M15, through)
    assert f"start_time={int(at(4, '00:00').timestamp())}000" in api.urls[0]


def test_one_empty_window_is_not_kept_for_good(tmp_path):
    """Review: SUNSHINE was bought later for good after its first window came back empty once."""
    api = FakeApi(charts())
    run = Run(tmp_path, api)
    (tmp_path / "other").mkdir()
    right = Run(tmp_path / "other", FakeApi(charts()))
    empty = json.dumps({"success": True, "data": {"NSE_1": {"candles": None}}}).encode()
    left = [1]

    def fetch(url, token):
        if "15minute" in url and left[0]:
            left[0] -= 1
            return 200, empty
        return api(url, token)

    run.api = fetch
    assert rows_of(run.go(), "TRADES")["rows"] == []
    assert rows_of(run.go(), "TRADES") == rows_of(right.go(), "TRADES")


def test_a_short_answer_is_shown_and_asked_for_again(tmp_path):
    whole = charts()
    api = FakeApi(whole)
    api.charts = whole | {("TEST", M15): [c for c in whole[("TEST", M15)]
                                          if c.start != at(1, "11:00")]}
    run = Run(tmp_path, api)
    state = run.go()
    assert any("1 candle(s) missing in the 15m data" in line
               for line in rows_of(state, "DATA NOTES")["lines"])
    assert rows_of(state, "TRADES")["rows"][0][-1] == "The buy may be wrong, see DATA NOTES."
    api.charts = whole
    state = run.go()
    assert rows_of(state, "TRADES")["rows"][0][-1] == ""
    assert not any(t["title"].startswith("DATA NOTES") for t in state["result"]["lists"])


def right_on_the_next_run(tmp_path, faulty):
    """The state after a run on `faulty`, and that the next run on whole candles is like new."""
    api = FakeApi(charts())
    api.charts = faulty
    run = Run(tmp_path, api)
    state = run.go()
    api.charts = charts()
    again = run.go()["result"]
    (tmp_path / "new").mkdir()
    assert again == Run(tmp_path / "new", FakeApi(charts())).go()["result"]
    return state


def test_a_hole_in_the_1_hour_chart_is_named_and_asked_for_again(tmp_path):
    """Review: the 15-minute candles hide it, but the figures without them were wrong for good."""
    faulty = charts()
    del faulty[("TEST", H1)][3]
    lines = rows_of(right_on_the_next_run(tmp_path, faulty), "DATA NOTES")["lines"]
    assert len(lines) == 1 and lines[0].startswith("TEST: 1 candle(s) missing in the 1h data")
    assert lines[0].endswith("(Without the 15-minute chart.)")


def test_a_note_only_without_the_15_minute_chart_is_shown(tmp_path, monkeypatch):
    """Review: that trade can be held longer, over days that the other one does not need."""
    found = charts()
    found[("TEST", H1)][7:9] = [h1(2, "09:15", 995, 1012, 990, 1005),
                                h1(2, "10:15", 1007, 1010, 1000, 1005)]
    monkeypatch.setattr(backtest, "_gaps", lambda match, *_: (
        "" if match.entry_at == at(2, "09:30") else "2 daily candle(s) missing."))
    state = Run(tmp_path, FakeApi(found)).go()
    assert rows_of(state, "TRADES")["rows"][0][-1] == ""
    assert rows_of(state, "DATA NOTES")["lines"] == [
        "TEST: 2 daily candle(s) missing. (Without the 15-minute chart.)"]


def test_a_daily_chart_that_starts_late_is_named(tmp_path):
    """Review: an empty first window made a trade vanish without a word."""
    faulty = charts()
    faulty[("TEST", D1)] = [c for c in faulty[("TEST", D1)] if c.start.date() > day(11)]
    state = right_on_the_next_run(tmp_path, faulty)
    assert "TEST: no daily candles." in rows_of(state, "DATA NOTES")["lines"]


@pytest.mark.parametrize("gone, title, text", [
    (slice(0, 1), "NOT TESTED", "its first candle is from"),  # the listing day
    (slice(12, 14), "TRADES", "2 daily candle(s) missing while held"),
])
def test_what_is_named_is_also_asked_for_again(tmp_path, gone, title, text):
    faulty = charts()
    if gone.start == 0:
        faulty = {key: [c for c in chart if c.start.date() != day(1)]
                  for key, chart in faulty.items()}
    else:
        del faulty[("TEST", D1)][gone]
    part = rows_of(right_on_the_next_run(tmp_path, faulty), title)
    assert text in str(part)


def test_missing_charts_since_august_2024_are_named(tmp_path):
    found = charts()
    found[("TEST", M15)] = found[("TEST", H1)] = []
    lines = rows_of(Run(tmp_path, FakeApi(found)).go(), "DATA NOTES")["lines"]
    assert "TEST: no 15-minute and no 1-hour candles." in lines


def test_a_run_with_many_failures_keeps_the_old_result(tmp_path):
    """Review: 42 of 213 companies tested must not replace the good result."""
    names = [f"A{n}" for n in range(12)]
    found = {}
    for name in names:
        found |= charts(name)
    api = FakeApi(found)
    run = Run(tmp_path, api, [ROW.replace("TEST", name) for name in names])
    old = run.go()["result"]
    down = {f"NSE_{api.symbols.index(name) + 1}&" for name in names if names.index(name) % 2}

    def fetch(url, token):
        return (400, b"{}") if any(code in url for code in down) else api(url, token)

    run.api, run.now = fetch, NOW + timedelta(days=1)
    state = run.go()
    assert "6 of 12 companies could not be fetched" in state["error"] and state["result"] == old


def test_an_empty_answer_is_not_kept_for_good(tmp_path):
    run = Run(tmp_path, FakeApi(charts()))
    run.api.edit = lambda rows: []
    assert "no candles for any company" in run.go()["error"]
    run.api.edit = lambda rows: rows
    assert len(rows_of(run.go(), "TRADES")["rows"]) == 1


def test_days_kept_while_the_clock_was_ahead_are_asked_for_again(tmp_path):
    api = FakeApi(charts())
    listed = load_companies(history_file(tmp_path))[0][0]
    feed(tmp_path, api, NOW + timedelta(days=300)).chart(listed, D1, date(2030, 1, 1))
    api.charts[("TEST", D1)].append(d1(4, 1010, 1020, 1000, 1015))
    found = feed(tmp_path, api, at(5, "12:00")).chart(listed, D1, date(2030, 1, 1))
    assert found[-1].start.date() == day(4)


def test_missing_days_while_holding_are_noted(tmp_path):
    run = Run(tmp_path, FakeApi(charts(without=[12])))
    state = run.go()
    note = "1 daily candle(s) missing while held, first 19 Aug 2025. The exit may be wrong."
    assert rows_of(state, "TRADES")["rows"][0][-1] == note
    assert "Trades whose prices should be checked, see their notes: 1." in state["result"]["labels"]
    assert rows_of(run.go(inputs(holidays=[day(12)])), "TRADES")["rows"][0][-1] == ""


def test_missing_days_after_the_sale_do_not_matter(tmp_path):
    sold_ = [d1(3, 880, 890, 870, 880)]
    state = Run(tmp_path, FakeApi(charts(after=sold_, without=[10]))).go()
    assert rows_of(state, "TRADES")["rows"][0][-1] == ""


def test_a_shorter_history_file_is_pointed_out(tmp_path):
    run = Run(tmp_path, FakeApi(charts()), rows=[ROW, ROW.replace("TEST", "GONE")])
    assert not any("complete?" in line for line in run.go()["result"]["labels"])
    history_file(tmp_path, ROW)
    for tester in (run.tester, run.new()):  # still said by the next run, and after a restart
        run.tester = tester
        assert run.go()["result"]["labels"][0] == (
            "Only 1 companies this time, 2 in an earlier run. Is history.csv complete?")


def halved(found, until=NOW):
    return {key: [replace(c, open=c.open / 2, high=c.high / 2, low=c.low / 2, close=c.close / 2)
                  if c.start < until else c for c in chart] for key, chart in found.items()}


def test_changed_prices_throw_all_three_charts_away(tmp_path):
    api = FakeApi(charts())
    run = Run(tmp_path, api)
    run.go()
    api.charts = halved(api.charts)
    api.charts[("TEST", D1)].append(d1(NOW.date(), 505, 510, 500, 505))
    api.urls.clear()
    run.now = NOW + timedelta(days=1)
    run.go()
    asked = run.candle_urls()
    assert all(any(name in url for url in asked) for name in ("15minute", "60minute", "1day"))
    kept = history.load(run.folder / "backtest" / "candles" / "TEST_1d.json")
    assert Decimal(str(kept["rows"][0]["h"])) == 500


def test_an_old_listing_has_no_intraday_candles(tmp_path):
    api = FakeApi(charts())
    old = load_companies(history_file(tmp_path, ROW.replace("2025-08-04", "2024-07-31")))[0][0]
    for tf in (M15, H1):
        assert feed(tmp_path, api).chart(old, tf, NOW.date()) == []
    assert api.urls == []


# The limiter


class Clock:
    def __init__(self):
        self.now = 100.0
        self.slept = []

    def sleep(self, seconds):
        self.slept.append(seconds)
        self.now += seconds

    def monotonic(self):
        return self.now


def test_two_feeds_share_the_limit(tmp_path, monkeypatch):
    fake, times = Clock(), []
    monkeypatch.setattr(indmoney.clock, "sleep", fake.sleep)
    monkeypatch.setattr(indmoney.clock, "monotonic", fake.monotonic)
    monkeypatch.setattr(indmoney, "LIMITER", Limiter())

    def fetch(url, token):
        times.append(fake.now)
        return 200, b""

    live = IndmoneyFeed(tmp_path, NOW, wall=NOW, fetch=fetch, token=TOKEN)
    old = HistoryFeed(tmp_path, NOW, fetch=fetch, token=TOKEN)
    for one in (live, old, old, live):
        one._get("/x")
    assert [b - a for a, b in zip(times, times[1:])] == [0.25] * 3
    assert old.requests == 2


@pytest.mark.parametrize("fails", [False, True])
def test_background_work_waits_for_a_live_scan(fails):
    limiter, done = Limiter(), threading.Event()

    def work():
        limiter.wait(background=True)
        done.set()

    try:
        with limiter.live_scan():
            worker = threading.Thread(target=work, daemon=True)
            worker.start()
            live = threading.Thread(target=limiter.wait, daemon=True)
            live.start()
            live.join(2)
            assert not live.is_alive()  # a live request does not wait
            assert not done.wait(0.05)
            if fails:
                raise KeyError
    except KeyError:
        pass
    assert done.wait(5)


def test_a_round_marks_the_live_scan(monkeypatch):
    limiter, marked = Limiter(), []
    monkeypatch.setattr(web, "LIMITER", limiter)

    def take(found):
        marked.append(limiter._scans)
        return report.Scan(NOW, None, [], [], True, "")

    made = web.Monitor(inputs, take, "SAMPLE DATA", 60, set(), lambda: NOW, lambda: NOW)
    made.run_round()
    assert marked == [1] and limiter._scans == 0


# Exit rules: cases that tell a wrong order or a wrong price from the right one


def test_the_time_limit_counts_candles_not_calendar_days():
    days = [daily(2 * n, 100, 101, 99, 100) for n in range(122)]  # a candle every other day
    found = sold(SHORT, days)
    assert (found.reason, found.day) == ("time limit", days[121].start.date())
    assert sold(SHORT, days[:121]).reason == "open"  # day 120 is pending, not yet sold


def test_the_high_of_a_locked_day_raises_the_stop():
    found = sold(SHORT, [FIRST, daily(1, 120), daily(2, 110, 111, 100.9, 110)])
    assert (found.reason, pct(found)) == ("raised stop", Decimal("0.50"))


def test_the_15_minute_candles_come_before_the_1_hour_ones_on_the_buy_day():
    found = sold(SHORT, [daily(0, 100, 101, 85, 100)], bought("11:15"),
                 [m15(1, "11:15", 100, 101, 95, 100)], [h1(1, "11:15", 100, 101, 85, 100)])
    assert found.reason == "open"


def test_the_open_of_the_buy_day_is_the_buy_price():
    found = sold(SHORT, [daily(0, 130, 131, 95, 100)], bought("11:15"),
                 [m15(1, "11:15", 100, 126, 95, 100)])
    assert pct(found) == Decimal("12.00")  # half at 125, not at the day's open of 130


def test_targets_are_not_rounded():
    match = SimpleNamespace(
        entry_at=at(1, "09:15"), entry_price=Decimal("99.99"), stop_loss=Decimal(90))
    found = sold(SHORT, [daily(0, 99.99), daily(1, 100, 150, 99, 140)], match)
    assert found.return_pct == Decimal(37)


def test_the_figures_of_wins_losses_and_open_trades():
    exits = [
        backtest.Exit(reason, None, days, Decimal(r))
        for r, days, reason in (
            (10, 1, "stop"), (30, 2, "targets"), (-5, 3, "stop"), (0, 4, "open"), (5, 10, "open"))
    ]
    assert dict(figures(exits)) == {
        "Trades": "5",
        "Of these still open": "2",
        "Win rate (return above 0)": "60.0%",
        "Average return": "+8.00%",
        "Average win": "+15.00%",
        "Average loss (return 0 or below)": "-2.50%",
        "Best": "+30.00%",
        "Worst": "-5.00%",
        "Average without the best 3": "-2.50%",
        "Gained per 1 lost": "9.00",
        "Average days held": "4",
        "Total with Rs 1 lakh in each trade": "+0.40 lakh on 5 lakh",
    }


# The run: several trades, holidays, failures


def old_daily_trade(symbol="OLD"):
    """Listed in March 2024 (daily chart only): breakout on day 3, bought on day 4."""
    d = [date(2024, 3, n) for n in (4, 5, 6, 7)]
    return {
        (symbol, D1): [
            d1(d[0], 990, 1000, 950, 970), d1(d[1], 975, 980, 960, 970),
            d1(d[2], 990, 1012, 985, 1005), d1(d[3], 1010, 1020, 1000, 1010),
        ],
        (symbol, M15): [], (symbol, H1): [],
    }


def hourly_trade(symbol="HOUR"):
    """A 1-hour breakout. Its 1-hour candle after the buy dips to 850, the 15-minute ones do not."""
    hours = [f"{h:02d}:15" for h in range(10, 16)]
    return {
        (symbol, M15): [m15(1, "09:15", 990, 1000, 985, 988),
                        *(m15(2, t, 975, 980, 960, 975) for t in ("09:15", "09:30")),
                        *(m15(2, t, 1006, 1008, 1000, 1006) for t in ("10:15", "10:30"))],
        (symbol, H1): [h1(1, "09:15", 990, 1000, 985, 988),
                       h1(1, "10:15", 975, 980, 960, 975), h1(1, "11:15", 975, 980, 960, 975),
                       h1(2, "09:15", 995, 1012, 990, 1005),
                       h1(2, hours[0], 1006, 1008, 850, 1006)],
        (symbol, D1): [d1(1, 990, 1000, 950, 970), d1(2, 975, 1012, 960, 1005),
                       d1(3, 1010, 1020, 1000, 1010)],
    }


def test_tables_of_several_trades(tmp_path):
    rows = [ROW, "OLD,Old Ltd,2024-03-04,mainboard,50", "HOUR,Hour Ltd,2025-08-04,mainboard,", ROW]
    run = Run(tmp_path, FakeApi(charts() | old_daily_trade() | hourly_trade()), rows)
    state = run.go()
    trades = rows_of(state, "TRADES")["rows"]
    assert [(r[0], r[4]) for r in trades] == [  # newest buy first
        ("HOUR", "1-hour"), ("TEST", "15-minute"), ("OLD", "daily")]
    assert [r[:2] for r in rows_of(state, "BY BUYING YEAR")["rows"]] == [["2024", "1"], ["2025", "2"]]
    assert [r[:2] for r in rows_of(state, "BY FIRST CHART")["rows"]] == [
        ["15-minute", "1"], ["1-hour", "1"], ["daily", "1"]]
    assert [r[:2] for r in rows_of(state, "BY QIB")["rows"]] == [
        ["Above 50x", "1"], ["50x or less", "1"], ["Not known", "1"]]
    assert [r[1] for r in trades] == [None, "112.40x", "50.00x"]
    assert rows_of(state, "DATA NOTES")["lines"] != []  # the doubled row of the list is reported
    found = {r["symbol"]: r for r in csv.DictReader(io.StringIO(run.tester.csv(1)[1]))}
    assert [found[s]["qib"] for s in ("HOUR", "TEST", "OLD")] == ["", "112.4", "50"]
    # Without the 15-minute chart the exits still use it for the hours after the buy.
    assert found["HOUR"]["shorter_hold_exit"] == "open"
    assert found["HOUR"]["also_without_15m_chart"] == "same buy"
    result = rows_of(state, "RESULT")["rows"]
    assert result[0] == ["Trades", "3", "3", "2", "2"]
    assert result[1] == ["Of these still open", "3", "3", "2", "2"]


def test_a_holiday_of_the_inputs_does_not_count_as_a_day(tmp_path):
    found = {
        ("TEST", M15): [*setup15(), breakout15(11), opening(11, "09:30", 1006)],
        ("TEST", H1): [],
        ("TEST", D1): [d1(n, 975, 980, 960, 975) if 1 < n < 11 else d1(n, 990, 1000, 950, 970)
                       for n in (1, 2, 4, 5, 6, 7, 8, 9, 10)] + [d1(11, 995, 1012, 990, 1005)],
    }
    run = Run(tmp_path, FakeApi(found))
    assert rows_of(run.go(), "TRADES")["rows"] == []  # 18 Aug is day 11
    state = run.go(inputs(holidays=[day(3)]))  # 6 Aug was a holiday, so 18 Aug is day 10
    assert rows_of(state, "TRADES")["title"] == "TRADES (1)"


def test_the_holidays_decide_how_far_intraday_candles_go(tmp_path):
    run = Run(tmp_path, FakeApi(charts()))
    run.go(inputs(holidays=[day(3)]))
    ends = [int(re.search(r"end_time=(\d+)", url)[1]) // 1000
            for url in run.candle_urls() if "15minute" in url]
    assert max(ends) == int(at(date(2025, 8, 20), "00:00").timestamp())  # day 11 is 19 Aug


def test_five_failures_in_a_row_stop_a_run_that_has_other_candles(tmp_path):
    gone = [ROW.replace("TEST", f"A{n}") for n in range(5)]
    run = Run(tmp_path, FakeApi(charts("ZGOOD")), [*gone, ROW.replace("TEST", "ZGOOD")])
    state = run.go()
    assert "5 companies in a row" in state["error"] and state["result"] is None


def test_failures_that_are_not_in_a_row_do_not_stop_a_run(tmp_path):
    names = [f"A{n}" for n in range(4)] + ["GOOD", "Z0"]
    run = Run(tmp_path, FakeApi(charts("GOOD")), [ROW.replace("TEST", s) for s in names])
    state = run.go()
    assert state["error"] is None and rows_of(state, "NOT TESTED")["title"] == "NOT TESTED (5)"
    assert state["result"]["labels"][0] == (
        "5 of 6 companies could not be tested, see NOT TESTED.")


def test_no_candle_for_any_company_keeps_the_old_result(tmp_path):
    run = Run(tmp_path, FakeApi(charts()))
    old = run.go()["result"]
    history_file(tmp_path, ROW.replace("TEST", "HOLLOW"))
    run.api = FakeApi({("HOLLOW", D1): []})
    run.tester = run.new()
    state = run.go()
    assert "no candles for any company" in state["error"] and state["result"] == old


def test_a_result_that_cannot_be_saved_is_still_shown(tmp_path, monkeypatch):
    run = Run(tmp_path, FakeApi(charts()))
    real = history.save

    def save(path, data):
        if path.name == "ipo-breakout.json":
            raise OSError(28, "No space left on device")
        real(path, data)

    monkeypatch.setattr(history, "save", save)
    state = run.go()
    assert state["result"] is not None and "could not be saved" in state["error"]
    monkeypatch.setattr(history, "save", real)
    assert run.go()["error"] is None


def test_candles_that_cannot_be_written_stop_the_run_and_free_it(tmp_path, monkeypatch):
    run = Run(tmp_path, FakeApi(charts()))
    old = run.go()["result"]
    run.now = NOW + timedelta(days=1)
    real = history.save

    def full(path, data):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(history, "save", full)
    state = run.go()
    assert "stopped: OSError: " in state["error"] and state["result"] == old and state["can_run"]
    monkeypatch.setattr(history, "save", real)
    assert run.go()["error"] is None


def test_a_saved_result_with_parts_missing(tmp_path):
    run = Run(tmp_path, FakeApi(charts()))
    history.save(run.folder / "backtest" / "ipo-breakout.json", {"result": {}})
    state = run.new().state(True)[0]
    assert state["result"] is None and "cannot be read" in state["error"]


def test_two_starts_at_the_same_moment_give_one_run(tmp_path):
    run = Run(tmp_path, FakeApi(charts()))
    both_past_the_status_check = threading.Barrier(2)

    class Results(dict):
        def __contains__(self, key):
            try:
                both_past_the_status_check.wait(2)
            except threading.BrokenBarrierError:
                pass
            return super().__contains__(key)

    run.tester._results = Results()
    release = threading.Event()
    api = run.api
    run.api = lambda url, token: (release.wait(5), api(url, token))[1]
    reasons = []
    starts = [
        threading.Thread(target=lambda: reasons.append(run.tester.start(1, inputs())))
        for _ in range(2)
    ]
    for one in starts:
        one.start()
    for one in starts:
        one.join(5)
    release.set()
    run.tester.worker.join(10)
    assert sorted(reasons) == ["", "Another backtest is running."]


# Kept candles: what else must be asked for again


@pytest.mark.parametrize("field", ["high", "low", "close"])
def test_one_changed_price_of_the_last_kept_day_is_noticed(tmp_path, field):
    api = FakeApi(charts())
    listed = load_companies(history_file(tmp_path))[0][0]
    feed(tmp_path, api).chart(listed, D1, day(3))
    last = api.charts[("TEST", D1)][2]
    api.charts[("TEST", D1)][2] = replace(last, **{field: getattr(last, field) + 1})
    later = feed(tmp_path, api)
    found = later.chart(listed, D1, day(4))
    assert later.rescaled == 1
    assert getattr(found[2], field) == getattr(last, field) + 1


def test_a_split_worked_in_late_is_noticed(tmp_path):
    """The days after the split come first, the older ones are rescaled some days later."""
    api = FakeApi(charts())
    listed = load_companies(history_file(tmp_path))[0][0]
    feed(tmp_path, api).chart(listed, D1, day(8))
    api.charts = halved(api.charts, until=at(5, "00:00"))
    later = feed(tmp_path, api)
    found = later.chart(listed, D1, day(9))
    assert later.rescaled == 1 and found[0].high == 500 and len(found) == 9


def test_only_a_year_of_kept_days_is_compared(tmp_path):
    api = FakeApi({("TEST", D1): [d1(date(2024, 9, 2) + timedelta(days=7 * i), 10, 11, 9, 10)
                                  for i in range(60)]})
    listed = load_companies(history_file(tmp_path, ROW.replace("2025-08-04", "2024-09-02")))[0][0]
    feed(tmp_path, api, at(date(2025, 9, 10), "12:00")).chart(listed, D1, date(2030, 1, 1))
    api.urls.clear()
    feed(tmp_path, api, at(date(2025, 10, 10), "12:00")).chart(listed, D1, date(2030, 1, 1))
    asked = [url for url in api.urls if "1day" in url]
    start = at(date(2025, 10, 10), "00:00") - timedelta(days=364)
    assert len(asked) == 2  # the second for the last day, which the answer lacks
    assert f"start_time={int(start.timestamp())}000" in asked[0]


def test_a_rescaling_seen_on_an_intraday_chart_leaves_one_scale(tmp_path):
    api = FakeApi(charts(after=[d1(3, 1010, 1020, 1000, 1010), d1(4, 1010, 1020, 1000, 1010)]))
    run = Run(tmp_path, api, now=at(3, "12:00"))
    run.go()
    before = {key: list(found) for key, found in api.charts.items()}

    def fetch(url, token):  # the prices are halved after the daily chart has been read
        if "15minute" in url:
            api.charts = halved(before)
        return api(url, token)

    run.api = fetch
    run.tester = run.new()
    run.now = at(4, "12:00")
    state = run.go()
    assert rows_of(state, "TRADES")["rows"][0][3] == "503.00"
    kept = history.load(run.folder / "backtest" / "candles" / "TEST_1d.json")
    assert Decimal(str(kept["rows"][0]["h"])) == 500


def test_a_new_listing_date_makes_the_kept_file_useless(tmp_path):
    api = FakeApi(charts())
    listed = load_companies(history_file(tmp_path))[0][0]
    feed(tmp_path, api).chart(listed, D1, day(3))
    api.urls.clear()
    found = feed(tmp_path, api).chart(replace(listed, listing_date=day(2)), D1, day(3))
    assert f"start_time={int(at(2, '00:00').timestamp())}000" in api.urls[-1]
    assert [c.start.date() for c in found] == [day(2), day(3)]


def test_candles_outside_the_asked_days_are_not_kept(tmp_path):
    api = FakeApi(charts())
    today = int(at(date(2025, 9, 1), "09:15").timestamp())
    api.edit = lambda rows: rows + [{"ts": today, "o": 1, "h": 1, "l": 1, "c": 1, "v": 1}]
    listed = load_companies(history_file(tmp_path))[0][0]
    feed(tmp_path, api).chart(listed, D1, NOW.date())
    kept = history.load(tmp_path / "candles" / "TEST_1d.json")
    assert today not in [row["ts"] for row in kept["rows"]]


def test_a_run_over_midnight_keeps_the_day_it_started_on(tmp_path):
    api = FakeApi(charts())
    run = Run(tmp_path, api, now=at(3, "23:59"))

    def fetch(url, token):
        run.now = at(4, "00:01")
        return api(url, token)

    run.api = fetch
    run.tester = run.new()
    state = run.go()
    assert state["result"]["heading"].startswith("Run on 06 Aug 2025 23:59 IST.")
    assert state["result"]["heading"].endswith("candles up to 05 Aug 2025.")


@pytest.mark.parametrize("plans", [(SHORT,), (SHORT, LONG, ExitPlan(
    "Third way", ((Decimal(10), Decimal(1)),), Decimal(5), Decimal(1), Decimal(10), None))])
def test_a_second_strategy_with_its_own_exit_plans(tmp_path, monkeypatch, plans):
    second = SimpleNamespace(
        NAME="Second Way", EXIT_PLANS=plans, MAIN_WINDOW_LAST_DAY=8,
        is_excluded=ipo_breakout.is_excluded, find_match=ipo_breakout.find_match)
    monkeypatch.setattr(report, "STRATEGIES", [ipo_breakout, second])
    run = Run(tmp_path, FakeApi(charts()))
    assert run.tester.start(2, inputs()) == ""
    run.tester.worker.join(10)
    first, other = run.tester.state(True)
    assert first["result"] is None and other["error"] is None
    n = len(plans)
    assert len(rows_of(other, "RESULT")["headings"]) == 1 + 2 * n
    trades = rows_of(other, "TRADES")
    assert len(trades["headings"]) == len(trades["rows"][0]) == 7 + 2 * n
    assert trades["numeric"] == [1, 3, 5, *range(6, 6 + 2 * n, 2)]
    name, text = run.tester.csv(2)
    assert name == "second-way-backtest-2025-09-01.csv" and run.tester.csv(1) is None
    assert len(next(csv.reader(io.StringIO(text)))) == 11 + 5 * n
    assert run.new().csv(2) == (name, text)


# The limiter: what the backtest and the live scan send


def test_history_requests_wait_for_a_live_scan(tmp_path, monkeypatch):
    limiter, asked = Limiter(), threading.Event()
    monkeypatch.setattr(indmoney, "LIMITER", limiter)

    def fetch(url, token):
        asked.set()
        return 200, b""

    old = HistoryFeed(tmp_path, NOW, fetch=fetch, token=TOKEN)
    with limiter.live_scan():
        worker = threading.Thread(target=old._get, args=("/x",), daemon=True)
        worker.start()
        assert not asked.wait(0.05)
    assert asked.wait(5)
    worker.join(5)


def test_a_repeated_request_goes_through_the_limiter_too(tmp_path, monkeypatch):
    waits = []
    monkeypatch.setattr(
        indmoney, "LIMITER", SimpleNamespace(wait=lambda background: waits.append(background)))
    old = HistoryFeed(tmp_path, NOW, fetch=lambda url, token: (500, b""), token=TOKEN)
    with pytest.raises(ValueError):
        old._get("/x")
    assert waits == [True] * indmoney.ATTEMPTS


def test_market_caps_are_part_of_the_live_scan(tmp_path, monkeypatch):
    limiter, marked = Limiter(), []
    monkeypatch.setattr(web, "LIMITER", limiter)
    live = IndmoneyFeed(tmp_path, NOW, wall=NOW, fetch=None, token=TOKEN)
    live.market_caps = lambda symbols: marked.append(limiter._scans) or {}
    made = web.Monitor(
        inputs, lambda found: report.Scan(NOW, live, [], [], True, ""), "INDMONEY DATA", 60,
        set(), lambda: NOW, lambda: NOW)
    made.run_round()
    assert marked == [1] and limiter._scans == 0


# Price jumps, data notes and the texts of a result


@pytest.mark.parametrize("opened, noted", [(750, False), (740, True), (1350, False), (1360, True)])
def test_the_limits_of_a_price_jump(opened, noted):
    daily_ = [FIRST, daily(1, 1000), daily(2, opened / 10)]  # after a close of 100
    daily_[1] = daily(1, 100)
    match = bought()
    note = backtest._jump(match, [backtest.Exit("open", None, 2, Decimal(0))], daily_)
    assert bool(note) is noted


def test_a_jump_counts_only_while_the_trade_is_held():
    days = [daily(-2, 100), daily(-1, 200), daily(0, 200), daily(1, 200), daily(2, 90)]
    sold_on = backtest.Exit("stop", days[3].start.date(), 1, Decimal(0))
    assert backtest._jump(bought(), [sold_on], days) == ""  # before the buy, and after the sale
    held = backtest.Exit("open", None, 2, Decimal(0))
    assert "-55%" in backtest._jump(bought(), [sold_on, held], days)  # one plan still holds


def test_a_missing_entry_candle_is_reported(tmp_path):
    found = charts()
    del found[("TEST", M15)][-2]
    state = Run(tmp_path, FakeApi(found)).go()
    assert rows_of(state, "TRADES")["rows"] == []
    assert rows_of(state, "NOT TESTED")["lines"] == [
        "TEST: entry price unknown, no candle for 05 Aug 2025 09:30"]


def test_unusable_candles_are_reported(tmp_path):
    api = FakeApi(charts())
    api.edit = lambda rows: rows and rows + [{**rows[-1], "ts": rows[-1]["ts"] + 86400, "o": "x"}]
    state = Run(tmp_path, api, now=at(8, "12:00")).go()
    listed = state["result"]["lists"]
    assert any("could not be used" in line for part in listed for line in part["lines"])


def test_the_labels(tmp_path):
    labels = Run(tmp_path, FakeApi(charts()), now=at(4, "12:00")).go()["result"]["labels"]
    assert "Returns are after 0.5% costs and before tax." in labels
    assert "Past results do not promise future ones." in labels
    assert "Small sample: 1 trades." in labels and len(labels) == 7
    assert labels[0] == (
        "Only breakouts in the main window, trading days 2 to 10, are counted. Later ones are "
        "shown live, but not mixed in here.")


def test_a_sold_trade_in_the_table_and_the_csv(tmp_path):
    after = [d1(3, 880, 890, 870, 880)]  # opens below the stop of 900
    state_run = Run(tmp_path, FakeApi(charts(after=after)))
    state = state_run.go()
    assert rows_of(state, "TRADES")["rows"][0][6:10] == [
        "-13.02%", "stop, 06 Aug 2025", "-13.02%", "stop, 06 Aug 2025"]
    row = next(csv.DictReader(io.StringIO(state_run.tester.csv(1)[1])))
    assert (row["first_stop"], row["listing_day_high"]) == ("900.00", "1000.00")
    assert (row["shorter_hold_exit"], row["shorter_hold_exit_date"], row["shorter_hold_days"],
            row["longer_hold_return_pct"]) == ("stop", "2025-08-06", "1", "-13.02")


def test_the_csv_names_a_different_buy_without_the_15_minute_chart(tmp_path):
    found = charts()
    found[("TEST", H1)] = [
        h1(1, "09:15", 990, 1000, 985, 988), h1(1, "10:15", 975, 980, 960, 975),
        h1(1, "11:15", 975, 980, 960, 975), h1(2, "09:15", 995, 1012, 990, 1005),
        h1(2, "10:15", 1008, 1012, 1000, 1008)]
    run = Run(tmp_path, FakeApi(found))
    run.go()
    row = next(csv.DictReader(io.StringIO(run.tester.csv(1)[1])))
    assert row["also_without_15m_chart"] == "2025-08-05 10:15 at 1008.00"


def test_progress_while_a_run_goes(tmp_path):
    api = FakeApi(charts("AAA") | charts("BBB"))
    run = Run(tmp_path, api, [ROW.replace("TEST", s) for s in ("AAA", "BBB")])
    seen = []

    def fetch(url, token):
        seen.append(run.tester.state(True)[0]["status"])
        return api(url, token)

    run.api = fetch
    run.tester = run.new()
    run.go()
    assert seen[0] == "Running since 12:00:00: 0 of 2 companies, 0 requests sent."
    assert seen[-1].startswith("Running since 12:00:00: 1 of 2 companies, ")
    assert not seen[-1].endswith(" 0 requests sent.")


def test_a_save_that_is_cut_off_leaves_the_old_file(tmp_path, monkeypatch):
    path = tmp_path / "kept.json"
    history.save(path, {"n": 1})
    real = Path.write_text

    def cut(self, text, **kwargs):
        real(self, text[: len(text) // 2], **kwargs)
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(Path, "write_text", cut)
    with pytest.raises(OSError):
        history.save(path, {"n": 2})
    assert history.load(path) == {"n": 1}


def test_a_candle_without_a_time_is_not_kept(tmp_path):
    api = FakeApi(charts())
    api.edit = lambda rows: rows + [{"o": 1}]
    listed = load_companies(history_file(tmp_path))[0][0]
    with pytest.raises(ValueError, match="without a usable time"):
        feed(tmp_path, api).chart(listed, D1, day(3))
    assert not (tmp_path / "candles" / "TEST_1d.json").exists()


def test_a_later_run_stores_no_day_twice_and_cuts_at_the_asked_day(tmp_path):
    api = FakeApi(charts())
    listed = load_companies(history_file(tmp_path))[0][0]
    feed(tmp_path, api).chart(listed, D1, day(2))
    feed(tmp_path, api).chart(listed, D1, day(3))
    rows = history.load(tmp_path / "candles" / "TEST_1d.json")["rows"]
    assert len(rows) == len({row["ts"] for row in rows}) == 3
    assert [c.start.date() for c in feed(tmp_path, api).chart(listed, D1, day(2))] == [
        day(1), day(2)]


def test_a_moved_candle_time_counts_as_changed_prices(tmp_path):
    api = FakeApi(charts())
    listed = load_companies(history_file(tmp_path))[0][0]
    feed(tmp_path, api).chart(listed, D1, day(3))
    api.edit = lambda rows: [{**row, "ts": row["ts"] + 60} for row in rows]
    later = feed(tmp_path, api)
    later.chart(listed, D1, day(4))
    assert later.rescaled == 1


def test_a_company_the_strategy_could_not_check(tmp_path, monkeypatch):
    monkeypatch.setattr(
        ipo_breakout, "find_match",
        lambda *args: (None, ["TEST: could not be checked, a price is missing."]))
    state = Run(tmp_path, FakeApi(charts())).go()
    assert rows_of(state, "NOT TESTED")["lines"] == [
        "TEST: could not be checked, a price is missing."]


def test_what_fails_only_without_the_15_minute_chart_is_noted(tmp_path, monkeypatch):
    real, seen = ipo_breakout.find_match, []
    run = Run(tmp_path, FakeApi(charts()))

    def find_match(company, candles, *args):
        seen.append(run.tester.state(True)[0]["status"])
        if not candles[M15]:
            raise KeyError("x")
        return real(company, candles, *args)

    monkeypatch.setattr(ipo_breakout, "find_match", find_match)
    state = run.go()
    assert rows_of(state, "TRADES")["title"] == "TRADES (1)"
    assert rows_of(state, "DATA NOTES")["lines"] == [
        "TEST: left out without the 15-minute chart, KeyError: 'x'"]
    assert not (run.folder / "backtest" / "candles" / "TEST_1d.json").exists()  # ask again
    assert seen[0] == "Running since 12:00:00: calculating."


# Daily candles that INDmoney lacks, and candles without trades


def nse_of(candles):
    """Stands in for NSE's site with the prices of these daily candles. Lists the days asked."""
    by_day = {f"{c.start:%d%m%Y}": c for c in candles}
    asked = []

    def nse(url):
        asked.append(url[-12:-4])
        c = by_day.get(url[-12:-4])
        if c is None:
            return 404, b""
        return 200, (
            "SYMBOL,SERIES,DATE1,OPEN_PRICE,HIGH_PRICE,LOW_PRICE,CLOSE_PRICE\n"
            f"TEST,EQ,{c.start:%d-%b-%Y},{c.open},{c.high},{c.low},{c.close}\n").encode()

    return nse, asked


def test_without_a_daily_chart_the_trade_is_followed_with_nse_candles(tmp_path):
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    normal = rows_of(Run(tmp_path / "a", FakeApi(charts())).go(), "TRADES")["rows"]
    found = charts()
    nse, asked = nse_of(found[("TEST", D1)])
    found[("TEST", D1)] = []
    run = Run(tmp_path / "b", FakeApi(found))
    run.nse = nse
    state = run.go()
    assert rows_of(state, "TRADES")["rows"] == normal  # no note about the buy or a gap
    assert len(asked) == 20 and asked[-1] == "29082025"  # every day, far beyond the window
    assert rows_of(state, "DATA NOTES")["lines"] == [
        "TEST: Daily candles of 20 day(s), first 04 Aug 2025, come from NSE's official daily "
        "file, because INDmoney has none."]
    assert (run.folder / "backtest" / "nse_daily" / "2025-08-29.csv").exists()


def test_a_later_gap_in_indmoneys_daily_chart_is_left(tmp_path):
    nse, asked = nse_of(charts()[("TEST", D1)])
    run = Run(tmp_path, FakeApi(charts(without=(12,))))
    run.nse = nse
    note = rows_of(run.go(), "TRADES")["rows"][0][-1]
    assert asked == [] and note.startswith("1 daily candle(s) missing while held")


def test_one_run_asks_nse_for_at_most_60_files(tmp_path):
    asked = []
    made = HistoryFeed(
        tmp_path, NOW, fetch=FakeApi(charts()), token=TOKEN,
        nse_fetch=lambda url: asked.append(url) or (500 if len(asked) > 99 else 404, b""))
    days = {date(2025, 1, 1) + timedelta(days=i) for i in range(70)}
    assert made.add_missing_days("TEST", [], days) == [] and len(asked) == 60


class Locked(FakeApi):
    """Also sends a row without volume at `start` on one intraday chart."""

    start = None
    chart = "15minute"

    def __call__(self, url, token):
        status, body = super().__call__(url, token)
        if self.chart in url:
            answer = json.loads(body)
            found = answer["data"]["NSE_1"]
            since = int(re.search(r"start_time=(\d+)", url)[1]) / 1000
            until = int(re.search(r"end_time=(\d+)", url)[1]) / 1000
            if since <= self.start.timestamp() < until:
                found["candles"] = (found["candles"] or []) + [
                    {"ts": int(self.start.timestamp()), "o": 1001, "h": 1001, "l": 1001,
                     "c": 1001, "v": 0}]
            body = json.dumps(answer).encode()
        return status, body


def test_the_buy_price_never_comes_from_a_row_without_volume(tmp_path):
    found = charts()
    del found[("TEST", M15)][-2]  # the candle at 09:30, after the breakout
    api = Locked(found)
    api.start = at(2, "09:30")
    state = Run(tmp_path, api).go()
    assert rows_of(state, "TRADES")["rows"] == []
    assert rows_of(state, "NOT TESTED")["lines"] == [
        "TEST: entry price unknown, no candle for 05 Aug 2025 09:30"]


def test_a_locked_candle_is_no_data_note_and_nothing_is_fetched_again(tmp_path):
    found = charts()
    found[("TEST", M15)] = [c for c in found[("TEST", M15)] if c.start != at(1, "11:00")]
    api = Locked(found)
    api.start = at(1, "11:00")
    run = Run(tmp_path, api)
    state = run.go()
    assert rows_of(state, "TRADES")["title"] == "TRADES (1)"
    assert not any(t["title"].startswith("DATA NOTES") for t in state["result"]["lists"])
    asked = len(run.candle_urls())
    run.go()
    assert len(run.candle_urls()) == asked


def test_a_locked_hour_is_no_data_note_without_the_15_minute_chart_either(tmp_path):
    found = charts()
    found[("TEST", H1)] = [c for c in found[("TEST", H1)] if c.start != at(1, "12:15")]
    api = Locked(found)
    api.start, api.chart = at(1, "12:15"), "60minute"
    state = Run(tmp_path, api).go()
    assert not any(t["title"].startswith("DATA NOTES") for t in state["result"]["lists"])


@pytest.mark.parametrize("change", ["window", "costs", "exits", "old file"])
def test_a_result_made_with_other_rules_is_not_shown(tmp_path, monkeypatch, change):
    """Review: after the window had changed, the page showed the old figures as current."""
    run = Run(tmp_path, FakeApi(charts()))
    run.go()
    assert run.new().state(True)[0]["result"] is not None
    if change == "window":
        monkeypatch.setattr(ipo_breakout, "MAIN_WINDOW_LAST_DAY", 8)
    elif change == "costs":
        monkeypatch.setattr(backtest, "COSTS_PCT", Decimal("0.4"))
    elif change == "exits":
        monkeypatch.setattr(ipo_breakout, "EXIT_PLANS", ipo_breakout.EXIT_PLANS[:1])
    else:
        path = run.folder / "backtest" / "ipo-breakout.json"
        saved = history.load(path)
        del saved["rules"]
        history.save(path, saved)
    run.tester = run.new()
    state = run.tester.state(True)[0]
    assert state["result"] is None and run.tester.csv(1) is None and state["can_run"]
    assert state["error"] == (
        "OLDER RULES, RUN AGAIN. The saved result was made with other rules, so it is not shown.")
    assert run.go()["error"] is None
