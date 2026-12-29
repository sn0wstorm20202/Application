"""The main window and late breakouts, when a company is finished, candles without trades, no SME."""

import json
import shutil
import subprocess
from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from helpers import D1, M15, at, below, breakout15, company, d1, day, h1, m15, opening, peak15, run
from helpers import seen_at, setup15
from scanner import __main__ as cli
from scanner import ipos, report, web
from scanner.feed import load_holidays
from scanner.indmoney import FOLLOWED_FOR
from scanner.ipo_breakout import GAP_NOTE, LAST_BREAKOUT_DAY, SHOWN_DAYS, ended, window_label
from scanner.market import State, Timeframe, TradingCalendar, build_candle_set
from test_backtest import Run, charts, no_waiting, rows_of  # noqa: F401  (a fixture)
from test_indmoney import FakeApi, make

HOLIDAYS = load_holidays(Path(__file__).resolve().parent.parent / "nse_holidays.csv")[0]


def test_a_company_is_followed_for_the_whole_window():
    calendar = TradingCalendar(HOLIDAYS, set())
    listing, longest = date(2020, 1, 1), timedelta(0)
    while listing <= date(2027, 9, 30):
        if calendar.is_trading_day(listing):
            last = calendar.nth_day(listing, LAST_BREAKOUT_DAY + SHOWN_DAYS + report.MISSED_CLOSURES)
            longest = max(longest, last - listing)
        listing += timedelta(days=1)
    assert longest <= FOLLOWED_FOR
    assert ipos.CLOSED_FOLLOWED >= FOLLOWED_FOR + ipos.LISTS_WITHIN


@pytest.mark.parametrize("breakout, hhmm, trades", [
    (10, "15:15", "TRADES (1)"),  # bought at the day-11 open
    (11, "09:15", "TRADES (0)"),  # a morning breakout, with its entry the same day
])
def test_the_backtest_counts_the_main_window_only(tmp_path, breakout, hhmm, trades):
    entry = (11, "09:15") if hhmm == "15:15" else (11, "09:30")
    found = charts()
    found[("TEST", M15)] = [
        peak15(), *below(1, "09:30", 24),
        *(c for n in range(2, breakout) for c in below(n, "09:15", 25)),
        *below(breakout, "09:15", 24 if hhmm == "15:15" else 0), breakout15(breakout, hhmm),
        opening(*entry, 1006), opening(25, "09:15", 1010)]
    found[("TEST", Timeframe.H1)] = []
    found[("TEST", D1)] = [d1(1, 990, 1000, 950, 970),
                           *(d1(n, 995, 1012, 960, 1005) for n in range(2, 22))]
    run_ = Run(tmp_path, FakeApi(found))
    assert rows_of(run_.go(), "TRADES")["title"] == trades
    # Intraday candles are asked for up to day 11, not further.
    ends = [int(url.rsplit("end_time=", 1)[1]) / 1000 for url in run_.candle_urls()
            if "minute" in url]
    assert max(ends) == at(day(12), "00:00").timestamp()


@pytest.mark.parametrize("n, label, tone", [
    (2, "MAIN WINDOW", "signal"), (10, "MAIN WINDOW", "signal"),
    (11, "LATE: weak for the shorter hold", "wait"),
    (20, "LATE: weak for the shorter hold", "wait"),
    (21, "VERY LATE: few past trades", "warn"), (60, "VERY LATE: few past trades", "warn"),
])
def test_a_breakout_in_each_part_of_the_window(n, label, tone):
    bars = [*setup15(), breakout15(n, "15:15"), opening(n + 1, "09:15", 1006)]
    match, _ = run(at(n + 1, "10:00"), m15=bars)
    assert match.state is State.SIGNAL and match.entry_at == at(n + 1, "09:15")
    assert match.breakout_day == n and window_label(n) == (label, tone)
    assert f"  Breakout on trading day {n}: {label}" in report.match_lines(match, False)
    assert match.shown_until == day(n + 9)


@pytest.mark.parametrize("entry, state", [(1006, State.SIGNAL), (1130, State.SKIPPED)])
@pytest.mark.parametrize("n", [2, 21, 60])
def test_shown_until_the_9th_trading_day_after_the_breakout(n, entry, state):
    bars = [*setup15(), breakout15(n), opening(n, "09:30", entry)]
    daily = [d1(1, 990, 1000, 950, 970), *(d1(i, 1006, 1012, 960, 1005) for i in range(2, n + 10))]
    assert run(at(n + 9, "15:30"), m15=bars, d1=daily)[0].state is state
    assert run(at(n + 9, "15:31"), m15=bars, d1=daily) == (None, [])


def judged(now, m15_=(), h1_=(), daily=None, **options):
    daily = [d1(1, 990, 1000, 950, 970)] if daily is None else daily
    charts_ = {M15: list(m15_), Timeframe.H1: list(h1_), D1: list(daily)}
    calendar = TradingCalendar(set(), {c.start.date() for chart in charts_.values() for c in chart})
    visible = {tf: seen_at(chart, now) for tf, chart in charts_.items()}
    return ended(company(), visible, calendar, now, **options)


def whole(last, low=960, high=980):
    """Full 15m, 1h and daily candles below the high, days 2 to `last`."""
    days = range(2, last + 1)
    return (
        [peak15(), *below(1, "09:30", 24), *(c for n in days for c in below(n, "09:15", 25))],
        [h1(1, "09:15", 990, 1000, 960, 975)]
        + [h1(1, f"{h}:15", 975, 980, 960, 975) for h in range(10, 16)]
        + [h1(n, f"{h:02}:15", 975, high, low, 975) for n in days for h in range(9, 16)],
        [d1(1, 990, 1000, 950, 970), *(d1(n, 975, high, low, 975) for n in days)],
    )


def test_ended_after_day_60_without_a_breakout():
    quarters, hours, daily = whole(60)
    assert judged(at(60, "15:30"), quarters, hours, daily) == ""
    # A daily breakout of day 60 is known from 15:45, so nothing is said before.
    assert judged(at(60, "15:44"), quarters, hours, daily) == ""
    assert judged(at(60, "15:46"), quarters, hours, daily) == "No breakout in 60 days"
    holed = [c for c in quarters if c.start != at(30, "11:00")]
    assert judged(at(61, "10:00"), holed, hours, daily) == ""
    assert judged(at(70, "10:00"), holed, hours, daily) == "Past day 69, no longer shown"
    short = whole(59)
    assert judged(at(61, "10:00"), *short) == ""  # the candles do not reach day 60
    assert judged(at(70, "10:00"), *short) == "Past day 69, no longer shown"


@pytest.mark.parametrize("entry, how", [(1006, "Breakout on"), (1130, "Skipped after")])
def test_ended_once_a_breakout_is_no_longer_shown(entry, how):
    bars = [peak15(), *below(1, "09:30", 24), *below(2, "09:15", 25),
            breakout15(3), opening(3, "09:30", entry)]
    daily = [d1(1, 990, 1000, 950, 970),
             *(d1(i, 1006, max(entry + 2, 1012), 960, 1005) for i in range(2, 13))]
    text = f"{how} day 3 (06 Aug 2025), no longer shown"
    assert judged(at(12, "15:30"), bars, daily=daily) == ""
    assert judged(at(12, "15:31"), bars, daily=daily) == text
    assert judged(at(13, "10:00"), bars, daily=daily, sure=True) == text
    # Candles that stop before the last shown day, or with a hole before the breakout, are not sure.
    assert judged(at(13, "10:00"), bars, daily=daily[:-1], sure=True) == ""
    holed = [c for c in bars if c.start != at(2, "11:00")]
    assert judged(at(13, "10:00"), holed, daily=daily, sure=True) == ""
    assert judged(at(13, "10:00"), holed, daily=daily) == text


def test_ended_when_every_chart_closed_above_before_the_setup():
    # A 2% fall only, then a close above on every chart.
    day_1 = [replace(c, open=Decimal(983), close=Decimal(983))
             for c in below(1, "09:30", 24, low=981, high=985)]
    day_2 = [replace(c, open=Decimal(1005), high=Decimal(1006), low=Decimal(1004),
                     close=Decimal(1005)) for c in below(2, "09:30", 24)]
    quarters = [replace(peak15(), low=Decimal(985)), *day_1, breakout15(), *day_2]
    hours = [h1(1, "09:15", 990, 1000, 981, 983),
             *(h1(1, f"{h}:15", 985, 988, 981, 985) for h in range(10, 16)),
             h1(2, "09:15", 995, 1010, 994, 1005),
             *(h1(2, f"{h}:15", 1005, 1006, 1004, 1005) for h in range(10, 16))]
    daily = [d1(1, 990, 1000, 950, 970), d1(2, 995, 1012, 990, 1005)]
    text = "Finished, broke out before the setup was ready"
    now = at(2, "15:30")
    assert judged(now, quarters, hours, daily) == text
    assert judged(now, quarters, [], daily) == ""  # an empty chart is undecided
    assert judged(now, [], hours, daily) == ""
    assert judged(at(2, "09:30"), quarters, hours, daily) == ""  # the other charts still form
    quiet = d1(2, 997, 1011, 990, 999)  # the daily chart is not closed yet
    assert judged(now, quarters, hours, [daily[0], quiet]) == ""
    holed = [c for c in quarters if c.start != at(1, "11:00")]
    assert judged(now, holed, hours, daily) == ""


def test_the_last_price_below_at_and_above_the_high():
    for close, below_high in ((991, "0.90"), (1000, "0.00"), (1001, "-0.10")):
        bars = [*setup15(), m15(2, "09:15", 1002, 1003, 988, close)]  # red, so no breakout
        match, _ = run(at(2, "09:30"), m15=bars)
        assert match.state is State.SETUP_FORMED
        assert (match.last_price, match.last_price_at) == (Decimal(close), at(2, "09:30"))
        assert match.below_high_pct == Decimal(below_high)
        side = "above" if close > 1000 else "below"
        assert any(f"{below_high.lstrip('-')}% {side} the listing-day high" in line
                   for line in report.match_lines(match, False))


def test_those_waiting_are_sorted_by_the_distance_to_the_high(tmp_path):
    charts_ = {}
    for symbol, close in (("AAA", 970), ("BBB", 995), ("CCC", 980)):
        charts_[(symbol, M15)] = [*setup15(), m15(2, "09:15", 975, 998, 960, close)]
        charts_[(symbol, Timeframe.H1)] = []
        charts_[(symbol, D1)] = [d1(1, 990, 1000, 950, 970)]
    api = FakeApi(charts_)
    who = [company(symbol=s) for s in ("AAA", "BBB", "CCC")]
    matches, _ = report.scan(make(tmp_path, api, at(2, "09:30")), who, set(), at(2, "09:30"))
    assert [m.company.symbol for m in matches] == ["BBB", "CCC", "AAA"]


def test_a_finished_day_without_a_daily_candle_is_noted(tmp_path):
    api = FakeApi({("TEST", M15): [*setup15(), *below(2, "09:15", 25)], ("TEST", Timeframe.H1): [],
                   ("TEST", D1): [d1(1, 990, 1000, 950, 970)]})

    def notes(now):
        matches, _ = report.scan(make(tmp_path, api, now), [company()], set(), now)
        return matches[0].notes

    assert report.MISSING_DAILY_NOTE not in notes(at(2, "15:40"))  # today's is not due yet
    assert report.MISSING_DAILY_NOTE in notes(at(3, "09:10"))


def test_the_live_scan_takes_recent_listings_from_the_history_file(tmp_path, monkeypatch):
    history = tmp_path / "history.csv"
    history.write_text("\n".join([
        "symbol,name,listing_date,board,qib_subscription",
        "TYPED,H,2025-08-04,mainboard,60", "BOOK,H,2025-08-04,mainboard,60",
        "HIST,H,2025-08-04,mainboard,60", "NOQIB,H,2025-08-04,mainboard,60",
        "OLD,H,2025-03-03,mainboard,60"]), "utf-8")
    monkeypatch.setattr(cli, "HISTORY_FILE", history)
    (tmp_path / "companies.csv").write_text(
        "symbol,name,listing_date,board,qib_subscription\nTYPED,T,2025-08-04,mainboard,70\n")

    def listed(symbol, final=True):
        return ipos.Ipo(symbol, "L", "mainboard", "closed", nse_symbol=symbol, final=final,
                        nse_listing_date=date(2025, 8, 4), qib=Decimal(80))

    book = ipos.IpoBook(
        [listed("TYPED"), listed("BOOK"), listed("NOQIB", False), listed("ONLY", False)],
        None, False, [])
    monkeypatch.setattr(ipos, "load", lambda data_dir: book)
    args = cli.parse_args(["--live", "--data-dir", str(tmp_path), "--as-of", "2025-08-06 11:00"])
    found = cli.read_inputs(args, args.as_of)
    assert {c.symbol: (c.name, c.qib) for c in found.companies} == {
        "TYPED": ("T", 70), "BOOK": ("L", 80), "HIST": ("H", 60), "NOQIB": ("H", 60),
        "ONLY": ("L", None)}
    args = cli.parse_args(["--data-dir", str(tmp_path)])
    assert [c.symbol for c in cli.read_inputs(args, found.companies and at(3, "11:00")).companies] == [
        "TYPED"]


def locked(*starts):
    return {(M15, at(n, hhmm)) for n, hhmm in starts}


def test_rows_without_trades_are_remembered_only_if_flat(tmp_path):
    feed = make(tmp_path, FakeApi({}), at(1, "16:00"))
    flat = {"o": 990, "h": "990.0", "l": 990, "c": 990, "v": 0}
    rows = [{**flat, "ts": int(at(1, "10:00").timestamp())},
            {**flat, "ts": int(at(1, "10:15").timestamp()), "h": 995},
            {"ts": int(at(1, "10:30").timestamp()), "v": 0}]
    assert feed._candles("TEST", M15, rows) == [] and feed.problems == []
    assert feed.untraded == {"TEST": {(M15, at(1, "10:00"))}}
    assert feed._candles("DAY", D1, rows[:1]) == [] and "DAY" not in feed.untraded


def test_a_locked_share_is_not_missing_or_behind():
    bars = [peak15(), *below(1, "09:30", 24), *below(2, "09:15", 13)]  # up to 12:30, then locked
    quiet = locked(*((2, f"{h}:{m:02d}") for h in (13, 14) for m in (0, 15, 30, 45)),
                   (2, "12:30"), (2, "12:45"))
    now = at(2, "15:00")
    match, problems = run(now, m15=bars)
    assert any("data is behind" in line for line in problems)
    quiet_match, quiet_problems = run(now, m15=bars, untraded=quiet)
    assert quiet_problems == []
    assert quiet_match.data_through == now > match.data_through
    hole = quiet - locked((2, "14:00"))
    assert "1 candle(s) missing" in run(now, m15=bars, untraded=hole)[1][0]


def test_an_hour_built_around_a_candle_without_trades_is_whole():
    bars = [c for c in below(1, "09:15", 4) if c.start != at(1, "09:30")]
    now = at(1, "11:00")
    assert build_candle_set({M15: bars}, now)[Timeframe.H1][0].parts_missing
    built = build_candle_set({M15: bars}, now, locked((1, "09:30")))[Timeframe.H1][0]
    assert not built.parts_missing


def test_no_entry_price_from_a_candle_without_trades():
    bars = [*setup15(), breakout15(), opening(2, "09:45", 1010)]
    match, _ = run(at(2, "10:00"), m15=bars, untraded=locked((2, "09:30")))
    assert match.state is State.ENTRY_UNKNOWN and match.entry_price is None


def test_an_sme_row_that_cannot_be_read_is_not_named():
    def parse(row):
        if "bad" in row:
            raise ValueError("unreadable")
        return row

    rows = [({"slug": "a", "ipo_type": "SME", "bad": 1},), ({"slug": "b"},),
            ({"key": "c", "type": "SME", "bad": 1},)]
    assert ipos._rows(rows, parse) == ([{"slug": "b"}], [])
    with pytest.raises(ValueError, match="unreadable"):
        ipos._rows(rows[::2], parse)


@pytest.mark.parametrize("listed, row, hidden", [
    ("sme", None, True), ("mainboard", None, False), (None, None, False),
    ("mainboard", "sme", True), ("sme", "mainboard", False),
])
def test_which_ipos_are_sme(listed, row, hidden):
    ipo = ipos.Ipo("x", "X Ltd", listed, nse_symbol="TEST")
    typed = {"TEST": company(board=row)} if row else {}
    assert report.is_sme(ipo, typed) is hidden
    assert ipos._priority(ipos.Ipo("x", "X", "sme"), at(day(1), "12:00")) is None


def test_live_over_a_long_holiday_stretch(tmp_path):
    """Listed 25 Mar 2026: trading day 61 is over three months later."""
    listing = date(2026, 3, 25)
    calendar = TradingCalendar(HOLIDAYS, set())
    days = [calendar.nth_day(listing, n) for n in range(1, 73)]
    assert [days[n - 1] for n in (10, 20, 21)] == [
        date(2026, 4, 10), date(2026, 4, 27), date(2026, 4, 28)]
    bars = [peak15(listing), *below(listing, "09:30", 24),
            *(c for d in days[1:59] for c in below(d, "09:15", 25)),
            *below(days[59], "09:15", 24), breakout15(days[59], "15:15"),
            opening(days[60], "09:15", 1006)]
    daily = [d1(listing, 990, 1000, 950, 970), *(d1(d, 975, 1012, 960, 975) for d in days[1:59]),
             d1(days[59], 975, 1012, 960, 1005), d1(days[60], 1006, 1012, 960, 975)]
    api = FakeApi({("TEST", M15): bars, ("TEST", Timeframe.H1): [], ("TEST", D1): daily})
    who = company(listing=listing)

    def scan(now):
        feed = make(tmp_path, api, now)
        return report.scan(feed, [who], HOLIDAYS, now)[0], feed

    assert [m.state for m in scan(at(days[59], "14:00"))[0]] == [State.SETUP_FORMED]
    [signal], _ = scan(at(days[60], "10:00"))
    assert signal.state is State.SIGNAL and signal.entry_at == at(days[60], "09:15")
    assert scan(at(days[68], "16:00"))[1].get_candles(who, D1)  # day 69, still followed
    ipo = ipos.Ipo("x", "X Ltd", "mainboard", nse_symbol="TEST", nse_listing_date=listing)
    book = ipos.IpoBook([ipo], None, False, [])
    for today, listed in ((days[71], True), (calendar.next_trading_day(days[71]), False)):
        assert bool(report.listed_companies(book, HOLIDAYS, at(today, "12:00"))) is listed


def with_rows(api, *starts, price=1100, high=None):
    """The API also sends rows without volume at these times, on both intraday charts."""
    extra = [{"ts": int(s.timestamp()), "o": price, "h": high or price, "l": price, "c": price,
              "v": 0} for s in starts]
    api.edit = lambda candles: candles + extra
    return api


def test_flat_rows_from_the_api_are_no_candles_and_no_holes(tmp_path):
    bars = [peak15(), *below(1, "09:30", 24), *below(2, "09:15", 13)]  # to 12:30, then locked
    locked_from = [at(2, "12:30") + timedelta(minutes=15 * i) for i in range(10)]
    charts = {("TEST", M15): bars, ("TEST", Timeframe.H1): [], ("TEST", D1): [d1(1, 990, 1000, 950, 970)]}
    now = at(2, "15:00")

    def scan(api):
        feed = make(tmp_path, api, now)
        matches, problems = report.scan(feed, [company()], set(), now)
        wanted = [p for p in problems if "missing in the 15m" in p or "behind" in p]
        return feed, matches, wanted

    feed, [match], problems = scan(with_rows(FakeApi(charts), *locked_from))
    assert problems == [] and match.state is State.SETUP_FORMED  # 1100 is no breakout
    assert len(feed.get_candles(company(), M15)) == len(bars)
    assert (M15, at(2, "12:30")) in feed.untraded["TEST"]

    feed, _, problems = scan(with_rows(FakeApi(charts), *locked_from, high=1110))  # prices move
    assert "TEST" not in feed.untraded and len(feed.get_candles(company(), M15)) == len(bars)
    assert any("data is behind" in line for line in problems)


def test_a_gap_with_moving_prices_is_still_reported(tmp_path):
    bars = [peak15(), *(c for c in below(1, "09:30", 24) if c.start != at(1, "11:00"))]
    api = FakeApi({("TEST", M15): bars, ("TEST", Timeframe.H1): [], ("TEST", D1): [d1(1, 990, 1000, 950, 970)]})
    now = at(1, "16:00")
    for high, missing in ((None, False), (1110, True)):
        with_rows(api, at(1, "11:00"), high=high)
        problems = report.scan(make(tmp_path, api, now), [company()], set(), now)[1]
        assert any("1 candle(s) missing in the 15m" in line for line in problems) is missing


def test_live_no_entry_price_from_a_row_without_volume(tmp_path):
    bars = [*setup15(), breakout15()]
    api = FakeApi({("TEST", M15): bars, ("TEST", Timeframe.H1): [], ("TEST", D1): [d1(1, 990, 1000, 950, 970)]})
    now = at(2, "10:00")
    [match], _ = report.scan(make(tmp_path, with_rows(api, at(2, "09:30")), now), [company()], set(), now)
    assert match.state is State.ENTRY_UNKNOWN and match.entry_price is None


def test_a_row_of_zeros_is_still_reported(tmp_path):
    feed = make(tmp_path, FakeApi({}), at(1, "16:00"))
    feed._candles("TEST", M15, [{"ts": int(at(1, "10:00").timestamp()),
                                 "o": 0, "h": 0, "l": 0, "c": 0, "v": 0}])
    assert "TEST" not in feed.untraded


def test_a_locked_hour_does_not_hide_a_hole_in_the_15_minute_chart():
    bars = [peak15(), *(c for c in below(1, "09:30", 24) if c.start != at(1, "10:15"))]
    _, problems = run(at(1, "16:00"), m15=bars, untraded={(Timeframe.H1, at(1, "10:15"))})
    assert any("1 candle(s) missing in the 15m" in line for line in problems)


def test_a_lock_before_the_breakout_is_not_noted_as_a_gap():
    bars = [c for c in [peak15(), *below(1, "09:30", 24), breakout15(), opening(2, "09:30", 1006)]
            if c.start != at(1, "11:00")]
    assert GAP_NOTE in run(at(2, "10:00"), m15=bars)[0].notes
    assert GAP_NOTE not in run(at(2, "10:00"), m15=bars, untraded=locked((1, "11:00")))[0].notes


def test_data_is_never_up_to_a_time_after_now():
    bars = [peak15(), *below(1, "09:30", 24), *below(2, "09:15", 13)]
    match, _ = run(at(2, "14:00"), m15=bars, untraded=locked((2, "15:00")))
    assert match.data_through == at(2, "12:30")


def test_live_an_hour_indmoney_lacks_is_built_around_a_locked_candle(tmp_path):
    bars = [peak15(), *(c for c in below(1, "09:30", 24) if c.start != at(1, "11:30"))]
    hours = [h1(1, f"{hour}:15", 975, 980, 960, 975) for hour in (9, 10, 12, 13, 14, 15)]
    api = FakeApi({("TEST", M15): bars, ("TEST", Timeframe.H1): hours,
                   ("TEST", D1): [d1(1, 990, 1000, 950, 970)]})
    with_rows(api, at(1, "11:30"), price=975)
    api_edit = api.edit
    # The row is of the 15-minute chart only: 11:30 is no start on the 1-hour chart.
    api.edit = lambda candles: api_edit(candles) if len(candles) == len(bars) else candles
    now = at(1, "16:00")
    problems = report.scan(make(tmp_path, api, now), [company()], set(), now)[1]
    assert not any("missing in the" in line for line in problems)


def test_the_first_live_scan_may_take_some_minutes():
    times = [at(3, "11:00")]
    for source, overdue in (("INDMONEY DATA", False), ("FILE DATA", True)):
        times[0] = at(3, "11:00")
        made = web.Monitor(None, None, source, 60, set(), lambda: times[0], lambda: times[0])
        times[0] = at(3, "11:08")
        assert made.state()["scan"]["overdue"] is overdue
        times[0] = at(3, "11:11")
        assert made.state()["scan"]["overdue"]


@pytest.mark.skipif(not shutil.which("node"), reason="Node.js is needed to run the page script")
def test_the_window_columns_also_with_an_old_answer():
    bars = [*setup15(), breakout15(11), opening(11, "09:30", 1006)]
    match, _ = run(at(11, "10:00"), m15=bars)
    signal = web._signal(match, False)
    assert (signal["window"], signal["window_tone"], signal["below"]) == (
        "LATE: weak for the shorter hold", "wait", f"{match.below_high_pct}%")
    old = {k: v for k, v in signal.items() if k not in ("window", "window_tone", "below")}
    made = web.Monitor(None, None, "FILE DATA", 60, set(), lambda: at(3, "11:00"),
                       lambda: at(3, "11:00"))
    state = made.state()
    state.pop("backtests")
    for given, label, gaps in ((signal, True, 0), (old, False, 2)):
        result = subprocess.run(
            [shutil.which("node"), str(Path(__file__).with_name("page_harness.js")),
             str(web.PAGE_DIR / "terminal.js")],
            input=json.dumps({**state, "signals": [given], "open": None}), capture_output=True,
            text=True, timeout=30, encoding="utf-8")
        assert result.returncode == 0, result.stderr
        rows = json.loads(result.stdout)["good"]["rows"]
        assert "WINDOWLISTING HIGHBELOW HIGH" in rows
        assert ("LATE: weak for the shorter hold1,000.00" in rows) is label
        assert rows.count("n/a") == gaps
