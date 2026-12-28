"""build_candle_set, candle_end and the trading calendar."""

from datetime import date
from decimal import Decimal as D

import pytest

from helpers import D1, H1, M15, at, breakout15, company, d1, h1, m15, setup15
from scanner.ipo_breakout import find_match
from scanner.market import State, TradingCalendar, build_candle_set, candle_end


def hour_of_quarters():
    return [
        m15(2, "09:15", 100, 105, 99, 101),
        m15(2, "09:30", 101, 110, 100, 102),
        m15(2, "09:45", 102, 103, 95, 98),
        m15(2, "10:00", 98, 104, 97, 103),
    ]


def ohlc(c):
    return (c.open, c.high, c.low, c.close)


def values(*v):
    return tuple(D(x) for x in v)


@pytest.mark.parametrize(
    "tf, start, end",
    [(M15, "15:15", "15:30"), (H1, "09:15", "10:15"), (H1, "15:15", "15:30"),
     (D1, "09:15", "15:30")],
)
def test_candle_end(tf, start, end):
    assert candle_end(at(1, start), tf) == at(1, end)


def test_future_candles_are_dropped():
    result = build_candle_set({M15: hour_of_quarters()}, at(2, "09:40"))
    assert [c.start for c in result[M15]] == [at(2, "09:15"), at(2, "09:30")]


def test_forming_candle_keeps_only_its_open():
    result = build_candle_set({M15: hour_of_quarters()}, at(2, "09:40"))
    last = result[M15][-1]
    assert not last.complete
    assert ohlc(last) == values(101, 101, 101, 101)


def test_hour_is_built_first_high_low_last():
    result = build_candle_set({M15: hour_of_quarters()}, at(2, "10:15"))
    [hour] = result[H1]
    assert (hour.start, hour.end, hour.complete) == (at(2, "09:15"), at(2, "10:15"), True)
    assert ohlc(hour) == values(100, 110, 95, 103)


def test_built_candle_incomplete_when_final_slot_missing_and_nothing_later():
    result = build_candle_set({M15: hour_of_quarters()[:3]}, at(2, "11:00"))
    assert result[H1][0].complete is False


def test_built_candle_complete_when_a_later_candle_exists():
    bars = [*hour_of_quarters()[:3], m15(2, "10:15", 103, 104, 102, 103)]
    result = build_candle_set({M15: bars}, at(2, "11:00"))
    assert result[H1][0].complete is True


def test_daily_candles_are_never_built():
    quarters = [*hour_of_quarters(), m15(2, "15:15", 103, 104, 102, 103)]
    assert build_candle_set({M15: quarters}, at(2, "16:00"))[D1] == []


def test_built_hour_knows_when_parts_or_its_open_are_missing():
    def hour(bars):
        [h] = build_candle_set({M15: bars}, at(2, "10:15"))[H1]
        return h.built, h.open_known, h.close_known, h.parts_missing

    bars = hour_of_quarters()
    assert hour(bars) == (True, True, True, False)
    assert hour([bars[0], *bars[2:]]) == (True, True, True, True)
    assert hour(bars[1:]) == (True, False, True, True)
    assert hour(bars[:-1]) == (True, True, False, True)


def find(bars, now):
    raw = {M15: [*setup15(), *bars], D1: [d1(1, 990, 1000, 950, 970)]}
    calendar = TradingCalendar(set(), {date(2025, 8, 4), date(2025, 8, 5)})
    return find_match(company(), build_candle_set(raw, now), calendar, now)[0]


def test_an_hour_still_forming_is_no_breakout():
    bars = [m15(2, "09:15", 975, 980, 970, 978), m15(2, "09:30", 978, 990, 975, 985),
            m15(2, "09:45", 985, 1000, 984, 999), m15(2, "10:00", 1006, 1009, 990, 995)]
    assert find(bars, at(2, "10:05")).state is State.SETUP_FORMED


def test_an_hour_with_a_late_last_part_is_no_breakout():
    bars = [m15(2, "09:15", 975, 980, 970, 978), m15(2, "09:30", 1010, 1012, 1003, 1005)]
    assert find(bars, at(2, "10:16")).state is State.SETUP_FORMED


def test_an_hour_with_an_unknown_open_cannot_be_called_green():
    # The missing 09:15 candle opened at 1010, so the real hour is red.
    bars = [m15(2, "09:30", 995, 1012, 994, 1009), m15(2, "09:45", 1009, 1010, 1003, 1004),
            m15(2, "10:00", 1006, 1007, 1003, 1005)]
    match = find(bars, at(2, "10:15"))
    assert [b.timeframe for b in match.breakouts] == [M15]


def test_supplied_candle_wins_over_built_one():
    official = h1(2, "09:15", 100, 112, 94, 107)
    result = build_candle_set({M15: hour_of_quarters(), H1: [official]}, at(2, "15:30"))
    assert [ohlc(c) for c in result[H1]] == [values(100, 112, 94, 107)]


@pytest.mark.parametrize("tf", [M15, H1, D1])
def test_case6_changing_a_forming_candle_changes_nothing(tf):
    """A forming candle on any chart: high, low and close must not be visible."""
    make = {M15: lambda *v: m15(2, "09:15", *v), H1: lambda *v: h1(2, "09:15", *v),
            D1: lambda *v: d1(2, *v)}[tf]
    now = at(2, "09:20")
    listing = d1(1, 990, 1000, 950, 970)
    results = []
    for forming in (make(975, 980, 960, 975), make(975, 1500, 1, 1400)):
        raw = {M15: setup15(), H1: [], D1: [listing]}
        raw[tf] = [*raw[tf], forming]
        candles = build_candle_set(raw, now)
        calendar = TradingCalendar(set(), {date(2025, 8, 4), date(2025, 8, 5)})
        results.append((candles, find_match(company(), candles, calendar, now)))
    assert results[0] == results[1]
    match = results[0][1][0]
    assert match.state is State.SETUP_FORMED


def test_replay_cannot_see_a_breakout_that_is_still_forming():
    now = at(2, "09:29")
    raw = {M15: [*setup15(), breakout15()], D1: [d1(1, 990, 1000, 950, 970)]}
    candles = build_candle_set(raw, now)
    calendar = TradingCalendar(set(), {date(2025, 8, 4), date(2025, 8, 5)})
    match, _ = find_match(company(), candles, calendar, now)
    assert match.state is State.SETUP_FORMED


def test_case13_calendar_counts_listing_as_day_1_and_skips_holidays():
    calendar = TradingCalendar({date(2025, 8, 6)}, set())
    listing = date(2025, 8, 4)
    assert calendar.day_number(listing, listing) == 1
    assert calendar.day_number(listing, date(2025, 8, 7)) == 3
    assert calendar.nth_day(listing, 3) == date(2025, 8, 7)
    assert calendar.next_trading_day(date(2025, 8, 8)) == date(2025, 8, 11)


def test_case13_special_session_counts():
    calendar = TradingCalendar({date(2025, 8, 6)}, {date(2025, 8, 6), date(2025, 8, 9)})
    assert calendar.is_trading_day(date(2025, 8, 6))
    assert calendar.is_trading_day(date(2025, 8, 9))  # Saturday with candles


def test_an_hour_without_its_last_part_has_no_close_to_judge():
    # The missing 10:00 candle closed at 992, so the real hour did not close above 1000.
    bars = [m15(2, "09:15", 985, 996, 984, 995), m15(2, "09:30", 995, 999, 994, 998),
            m15(2, "09:45", 998, 1003, 997, 1002), m15(2, "10:15", 991, 993, 990, 992)]
    match = find(bars, at(2, "10:30"))
    assert H1 not in [b.timeframe for b in match.breakouts]
