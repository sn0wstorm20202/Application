"""find_match: the strategy rules. "Case N" refers to the spec's Tester list."""

from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal as D

import pytest

from helpers import (
    at, below, breakout15, company, d1, h1, listing_daily, m15, opening, peak15, run, setup15,
    day,
)
from scanner.ipo_breakout import find_match
from scanner.market import State, Timeframe, TradingCalendar, build_candle_set

from scanner.ipo_breakout import BELOW_RANGE_NOTE as NOTE
from scanner.ipo_breakout import GAP_NOTE, HIGH_NOTES, ONE_PRICE_NOTE


def signal_at(entry_open, now=None):
    """Standard 15m setup, breakout on day 2, next candle opening at `entry_open`."""
    bars = [*setup15(), breakout15(), opening(2, "09:30", entry_open)]
    return run(now or at(2, "10:00"), m15=bars)[0]


# --- Case 1 and 2: the two real trades ---------------------------------------------

def aditya():
    who = company(listing=date(2025, 8, 5), symbol="ADITYA")
    bars = [
        m15(date(2025, 8, 5), "09:15", 1090, 1104, 1085, 1092),
        *[m15(date(2025, 8, 5), f"{h}:{m}", 1060, 1070, 1050, 1060)
          for h in ("10", "11") for m in ("00", "15", "30", "45")],
        m15(date(2025, 8, 6), "15:15", 1100, 1110, 1099, "1108.50"),
        m15(date(2025, 8, 7), "09:15", "1135.15", 1146, 1131, 1142),
    ]
    daily = [d1(date(2025, 8, 5), 1090, 1104, 1050, 1060)]
    return run(at(date(2025, 8, 7), "11:00"), m15=bars, d1=daily, who=who)[0]


def test_case1_aditya_infotech_levels():
    match = aditya()
    assert match.state is State.SIGNAL
    assert match.listing_day_high == D("1104.00")
    assert match.entry_price == D("1135.15")
    assert match.entry_at == at(date(2025, 8, 7), "09:15")
    assert match.stop_loss == D("993.60")
    assert match.raised_stop == D("1146.50")
    assert match.raise_triggers == (D("1271.37"), D("1362.18"))
    assert match.target_25 == D("1418.94")
    assert match.target_50 == D("1702.73")
    assert (match.buy_low, match.buy_high) == (D("1104.00"), D("1236.48"))
    assert match.stop_hit_at is None
    assert match.notes == [GAP_NOTE]  # the test only has a few of the candles


def aequs(low_on_22nd):
    listing = date(2025, 12, 12)  # Friday, so 22 Dec is trading day 7
    who = company(listing=listing, symbol="AEQUS")
    bars = [
        m15(listing, "09:15", 155, 157, 154, 155),
        *[m15(listing, f"{h}:{m}", 150, 151, 148, 150)
          for h in ("10", "11") for m in ("00", "15", "30", "45")],
        m15(date(2025, 12, 16), "15:15", 156, 159, "155.90", 158),
        m15(date(2025, 12, 17), "09:15", "160.90", 162, 160, 161),
        m15(date(2025, 12, 22), "11:00", 145, 146, low_on_22nd, 143),
    ]
    daily = [d1(listing, 155, 157, 148, 150)]
    return run(at(date(2025, 12, 22), "12:00"), m15=bars, d1=daily, who=who)[0]


def test_case2_aequs_stop_hit_when_candle_trades_at_the_stop():
    match = aequs("141.30")
    assert match.state is State.SIGNAL
    assert match.entry_price == D("160.90")
    assert match.entry_at == at(date(2025, 12, 17), "09:15")
    assert match.stop_loss == D("141.30")
    assert match.stop_hit_at == at(date(2025, 12, 22), "11:15")


def test_case2_aequs_stop_not_hit_one_paisa_above():
    assert aequs("141.31").stop_hit_at is None


# --- Case 3: boundaries ------------------------------------------------------------

@pytest.mark.parametrize("qib", ["0.4", "50", "50.01", None])
def test_any_qib_or_none_gives_the_same_result(qib):
    usual, lines = run(at(2, "09:15"), m15=setup15())
    match, problems = run(at(2, "09:15"), m15=setup15(), who=company(qib=qib))
    assert match is not None and problems == lines
    assert replace(match, company=usual.company) == usual


def test_sme_is_silently_excluded():
    assert run(at(2, "09:15"), m15=setup15(), who=company(board="sme")) == (None, [])


@pytest.mark.parametrize("low, shown", [("970.10", False), ("970.01", False), ("970.00", True)])
def test_case3_fall_must_reach_3_percent(low, shown):
    bars = [peak15(), *below(1, "09:30", 8, low=low)]
    match, _ = run(at(2, "09:15"), m15=bars)
    assert (match is not None) is shown


@pytest.mark.parametrize("count, shown", [(6, False), (7, True)])
def test_case3_setup_is_ready_once_the_next_candle_would_make_120_minutes(count, shown):
    match, _ = run(at(2, "09:15"), m15=[peak15(), *below(1, "09:30", count)])
    assert (match is not None) is shown
    if shown:
        assert match.state is State.SETUP_FORMED
        assert match.setup_done_at == at(1, "11:15")
        assert match.setup_timeframe is Timeframe.M15
        assert match.deepest_fall_pct == D("4.00")
        assert match.last_breakout_day == date(2025, 10, 24)
        assert match.breakouts == []


@pytest.mark.parametrize("count, shown", [(6, False), (7, True)])
def test_case3_the_breakout_candles_own_time_counts(count, shown):
    # Green close above on the 7th candle after the peak finishes the chart; the 8th counts.
    bars = [peak15(), *below(1, "09:30", count), breakout15(n=2, hhmm="09:15")]
    match, _ = run(at(2, "09:30"), m15=bars)
    assert (match is not None) is shown
    if not shown:  # and a perfect setup afterwards does not bring the chart back
        more = [*bars, *below(2, "09:30", 12), breakout15(n=3)]
        assert run(at(3, "09:30"), m15=more)[0] is None


@pytest.mark.parametrize("close, state", [(1000, State.SETUP_FORMED), (1000.01, State.BREAKOUT_CLOSED)])
def test_case3_close_must_be_strictly_above_the_high(close, state):
    match, _ = run(at(2, "09:30"), m15=[*setup15(), breakout15(c=close)])
    assert match.state is state


@pytest.mark.parametrize(
    "entry, shown", [("1119.99", True), ("1120.00", True), ("1120.01", False)]
)
def test_case3_next_open_up_to_12_percent_above(entry, shown):
    match = signal_at(float(entry))
    assert match.state is (State.SIGNAL if shown else State.SKIPPED)
    assert (match.skip_reason is None) is shown
    if not shown:
        assert "12.00% above" in match.skip_reason  # 12.001, shown to 2 decimals
        assert (match.target_25, match.raised_stop) == (None, None)


def test_case3_breakout_on_day_1_does_not_count():
    # The 15-minute peak (1020) is above the official daily high of 1000, so a later
    # day-1 candle can close above 1000 without becoming the day's peak.
    peak = m15(1, "09:15", 990, 1020, 985, 988)
    bars = [peak, *below(1, "09:30", 8), breakout15(n=1, hhmm="11:30"),
            opening(1, "11:45", 1006)]
    match, _ = run(at(1, "15:30"), m15=bars)
    assert match.state is State.SETUP_FORMED
    assert match.breakouts == []


@pytest.mark.parametrize("n", [2, 10, 11, 20, 21, 60])
def test_case3_breakout_on_days_2_to_60_counts(n):
    match, _ = run(at(n, "09:30"), m15=[*setup15(), breakout15(n=n)])
    assert match.state is State.BREAKOUT_CLOSED
    assert match.trading_day == n


def test_case3_day_60_close_breakout_is_bought_at_day_61_open():
    bars = [*setup15(), breakout15(n=60, hhmm="15:15"), opening(61, "09:15", 1006)]
    match, _ = run(at(61, "10:00"), m15=bars)
    assert match.state is State.SIGNAL
    assert match.entry_at == at(61, "09:15")
    assert match.trading_day == 61


def test_case3_breakout_on_day_61_does_not_count():
    bars = [*setup15(), breakout15(n=61), opening(61, "09:30", 1006)]
    assert run(at(61, "10:00"), m15=bars)[0] is None


# --- Case 4: green rule on each chart ----------------------------------------------

def chart_case(tf, *later):
    """One chart only, with its setup complete, seen as the last `later` candle closes."""
    now = later[-1].end
    if tf == "15m":
        return run(now, m15=[*setup15(), *later])[0]
    if tf == "1h":
        setup = [
            h1(1, "09:15", 990, 1000, 985, 988),
            h1(1, "10:15", 975, 980, 960, 975),
            h1(1, "11:15", 975, 980, 960, 975),
        ]
        return run(now, h1=[*setup, *later])[0]
    daily = [listing_daily(), d1(2, 975, 980, 960, 975), *later]
    return run(now, d1=daily)[0]


def bar(tf, n, o, c):
    values = (o, max(o, c) + 5, min(o, c) - 5, c)
    if tf == "1d":
        return d1(n, *values)
    return (m15 if tf == "15m" else h1)(n, "09:15", *values)


@pytest.mark.parametrize("tf", ["15m", "1h", "1d"])
@pytest.mark.parametrize("o, c", [(1010, 1005), (1005, 1005)], ids=["red", "flat"])
def test_case4_red_or_flat_close_above_is_not_a_breakout(tf, o, c):
    match = chart_case(tf, bar(tf, 3, o, c))
    assert match.state is State.SETUP_FORMED
    assert match.breakouts == []


@pytest.mark.parametrize("tf", ["15m", "1h", "1d"])
def test_case4_next_green_close_after_a_red_one_is_the_breakout(tf):
    # Price never goes back below L between the two candles.
    red, green = bar(tf, 3, 1010, 1005), bar(tf, 4, 1005, 1008)
    match = chart_case(tf, red, green)
    assert match.state is State.BREAKOUT_CLOSED
    assert [b.start for b in match.breakouts] == [green.start]
    assert match.breakouts[0].timeframe.value == tf


def test_case4_green_15m_and_red_1h_closing_together_gives_15m_only():
    quarter = breakout15(n=2, hhmm="10:00", o=1001, c=1005)
    hour = h1(2, "09:15", 1010, 1015, 1000, 1005)  # red, ends 10:15 too
    hours = [
        h1(1, "09:15", 990, 1000, 985, 988),
        h1(1, "10:15", 975, 980, 960, 975),
        h1(1, "11:15", 975, 980, 960, 975),
        hour,
    ]
    match, _ = run(at(2, "10:15"), m15=[*setup15(), quarter], h1=hours)
    assert quarter.end == hour.end
    assert [b.timeframe for b in match.breakouts] == [Timeframe.M15]


# --- Case 5: the 2-hour clock ------------------------------------------------------

def touch(n, hhmm, high=1000):
    return m15(n, hhmm, 975, high, 970, 975)


@pytest.mark.parametrize("high", [1000, 1020], ids=["touch", "wick above"])
def test_case5_a_touch_or_wick_does_not_restart_the_clock(high):
    bars = [peak15(), *below(1, "14:45", 3), touch(2, "09:15", high), *below(2, "09:30", 3)]
    match, _ = run(at(2, "10:15"), m15=bars)
    assert match.state is State.SETUP_FORMED
    assert match.setup_done_at == at(2, "10:15")


def test_case5_time_continues_overnight():
    bars = [peak15(), *below(1, "14:30", 4), *below(2, "09:15", 4)]
    match, _ = run(at(2, "10:15"), m15=bars)
    assert match.setup_done_at == at(2, "10:00")


def test_case5_the_1515_hour_candle_counts_as_a_full_hour():
    # INDOMIM's shape: peak at 14:15, 3% fall at 15:15, breakout in the first hour of day 2.
    hours = [
        h1(1, "14:15", 990, 1000, 985, 988),
        h1(1, "15:15", 975, 980, 960, 975),
        h1(2, "09:15", 995, 1010, 994, 1005),
    ]
    match, _ = run(at(2, "10:15"), h1=hours)
    assert match.state is State.BREAKOUT_CLOSED
    assert match.breakouts[0].start == at(2, "09:15")


def test_case5_the_first_hour_after_the_peak_is_too_early():
    hours = [h1(1, "15:15", 990, 1000, 960, 988), h1(2, "09:15", 960, 1010, 955, 1005)]
    assert run(at(2, "10:15"), h1=hours)[0] is None


def test_case5_1515_hour_candle_can_be_a_breakout():
    hours = [
        h1(1, "09:15", 990, 1000, 985, 988),
        h1(1, "10:15", 975, 980, 960, 975),
        h1(1, "11:15", 975, 980, 960, 975),
        h1(2, "15:15", 995, 1010, 994, 1005),
    ]
    match, _ = run(at(2, "15:30"), h1=hours)
    assert match.state is State.BREAKOUT_CLOSED
    assert match.breakouts[0].start == at(2, "15:15")


def test_search_starts_after_the_first_candle_with_the_days_high():
    # 2 hours deep below the high BEFORE the peak do not count.
    bars = [*below(1, "09:15", 8), m15(1, "11:15", 990, 1000, 985, 988)]
    assert run(at(2, "09:15"), m15=bars)[0] is None


def test_chart_without_listing_day_candles_gives_no_setup():
    match, problems = run(at(2, "11:15"), m15=below(2, "09:15", 8))
    assert match is None
    assert ("TEST: no listing-day candles in the 15m data, so no signal is given from it."
            in problems)


# --- Case 6 is in test_candles.py --------------------------------------------------

def test_case6_forming_candle_above_the_high_is_no_breakout():
    match, _ = run(at(2, "09:20"), m15=[*setup15(), breakout15()])
    assert match.state is State.SETUP_FORMED


# --- Case 7: waiting for the next open ---------------------------------------------

def test_case7_breakout_closed_becomes_signal_when_next_candle_appears():
    bars = [*setup15(), breakout15(), opening(2, "09:30", 1006)]
    before, _ = run(at(2, "09:29"), m15=bars)
    assert before is None or before.state is State.SETUP_FORMED  # still forming

    waiting, _ = run(at(2, "09:30"), m15=bars[:-1])
    assert waiting.state is State.BREAKOUT_CLOSED
    assert waiting.entry_expected_at == at(2, "09:30")
    assert (waiting.entry_at, waiting.entry_price) == (None, None)
    assert (waiting.buy_low, waiting.buy_high) == (D("1000.00"), D("1120.00"))
    assert waiting.stop_loss == D("900.00")
    assert (waiting.raised_stop, waiting.target_25, waiting.target_50) == (None, None, None)

    bought, _ = run(at(2, "09:30"), m15=bars)  # entry known as soon as it starts
    assert bought.state is State.SIGNAL
    assert bought.entry_price == D("1006.00")
    assert bought.entry_at == at(2, "09:30")


@pytest.mark.parametrize(
    "holidays, expected", [((), date(2025, 8, 11)), ((date(2025, 8, 11),), date(2025, 8, 12))]
)
def test_case7_friday_close_expects_the_next_trading_day(holidays, expected):
    bars = [*setup15(), breakout15(n=5, hhmm="15:15")]
    match, _ = run(at(5, "15:30"), m15=bars, holidays=holidays)
    assert match.state is State.BREAKOUT_CLOSED
    assert match.entry_expected_at == at(expected, "09:15")


# --- Case 8: several charts --------------------------------------------------------

def hour_setup():
    return [
        h1(1, "09:15", 990, 1000, 985, 988),
        h1(1, "10:15", 975, 980, 960, 975),
        h1(1, "11:15", 975, 980, 960, 975),
    ]


def test_case8_charts_closing_together_give_one_match_with_equal_ends():
    quarter = m15(3, "15:15", 995, 1010, 994, 1005)
    hour = h1(3, "15:15", 995, 1010, 994, 1005)
    daily = [listing_daily(), d1(2, 975, 980, 960, 975), d1(3, 975, 1010, 960, 1005)]
    match, _ = run(at(3, "15:30"), m15=[*setup15(), quarter],
                   h1=[*hour_setup(), hour], d1=daily)
    assert [b.timeframe for b in match.breakouts] == [
        Timeframe.M15, Timeframe.H1, Timeframe.D1
    ]
    assert {b.end for b in match.breakouts} == {at(3, "15:30")}


def two_charts(entry_open):
    quarters = [*setup15(), breakout15(), opening(2, "09:30", entry_open)]
    hours = [*hour_setup(), h1(2, "09:15", 995, 1010, 994, 1006),
             opening(2, "10:15", 1010, Timeframe.H1)]
    return run(at(2, "11:00"), m15=quarters, h1=hours)[0]


def test_case8_later_1h_breakout_is_listed_second_and_entry_unchanged():
    match = two_charts(1006)
    assert [b.timeframe for b in match.breakouts] == [Timeframe.M15, Timeframe.H1]
    assert match.entry_price == D("1006.00")
    assert match.entry_at == at(2, "09:30")


def test_case8_later_breakout_does_not_revive_a_skip():
    assert two_charts(1130).state is State.SKIPPED  # 13% above; the 1h next open is irrelevant


# --- Case 9: daily chart only ------------------------------------------------------

def test_case9_day_2_cannot_be_both_setup_and_breakout():
    daily = [listing_daily(), d1(2, 965, 1010, 960, 1005)]
    assert run(at(2, "15:30"), d1=daily)[0] is None


def test_case9_one_full_day_sets_up_and_day_3_breaks_out():
    daily = [listing_daily(), d1(2, 975, 980, 960, 975), d1(3, 995, 1010, 994, 1005)]
    match, _ = run(at(3, "15:30"), d1=daily)
    assert match.state is State.BREAKOUT_CLOSED
    assert match.setup_done_at == at(2, "15:30")
    assert match.breakouts[0].start == at(3, "09:15")
    assert match.entry_expected_at == at(4, "09:15")


# --- Case 10, 11 -------------------------------------------------------------------

def test_case10_close_above_before_the_setup_finishes_that_chart_only():
    early = h1(2, "09:15", 995, 1010, 985, 1005)  # above the high before any 3% fall
    hours = [h1(1, "09:15", 990, 1000, 985, 988), h1(1, "10:15", 985, 990, 980, 985),
             h1(1, "11:15", 985, 990, 980, 985), early,
             h1(2, "10:15", 975, 980, 960, 975), h1(2, "11:15", 975, 980, 960, 975),
             h1(4, "09:15", 995, 1010, 994, 1005)]
    assert run(at(4, "10:15"), h1=hours)[0] is None

    daily = [listing_daily(), d1(2, 995, 1010, 960, 975), d1(3, 975, 980, 960, 975),
             d1(4, 975, 1010, 970, 1005)]
    match, _ = run(at(4, "15:30"), h1=hours, d1=daily)
    assert [b.timeframe for b in match.breakouts] == [Timeframe.D1]


def test_red_close_above_before_the_setup_also_finishes_the_chart():
    red = m15(2, "09:15", 1010, 1015, 1000, 1005)
    bars = [peak15(), *below(1, "09:30", 4), red, *below(2, "09:30", 12), breakout15(n=3)]
    assert run(at(3, "09:30"), m15=bars)[0] is None


def test_the_breakout_candles_own_low_does_not_make_the_3_percent_fall():
    bars = [peak15(), *below(1, "09:30", 8, low=975), m15(2, "09:15", 975, 1010, 960, 1005)]
    assert run(at(2, "09:30"), m15=bars)[0] is None


@pytest.mark.parametrize("entry, noted", [(999.99, True), (900.01, True), (1000, False)])
def test_case11_open_below_the_high_is_still_a_signal(entry, noted):
    match = signal_at(entry)
    assert match.state is State.SIGNAL
    assert (NOTE in match.notes) is noted


@pytest.mark.parametrize("entry", [900, 899.99])
def test_case11_open_at_or_below_the_stop_is_skipped(entry):
    match = signal_at(entry)
    assert match.state is State.SKIPPED
    assert "at or below the stop loss" in match.skip_reason


def test_stop_hit_ignores_candles_before_entry_and_takes_the_first():
    bars = [*setup15(), breakout15(), opening(2, "09:30", 1006),
            m15(2, "10:00", 950, 960, 899, 955), m15(2, "10:15", 950, 960, 880, 955)]
    bars[1] = m15(1, "09:30", 975, 980, 890, 975)  # a dip long before the entry
    match, _ = run(at(2, "11:00"), m15=bars)
    assert match.stop_hit_at == at(2, "10:15")


# --- Case 12: expiry ---------------------------------------------------------------

def test_case12_formed_setup_disappears_at_day_60_close():
    assert run(at(60, "15:29"), m15=setup15())[0].state is State.SETUP_FORMED
    assert run(at(60, "15:31"), m15=setup15())[0] is None
    assert run(at(61, "10:00"), m15=setup15())[0] is None


def test_case12_signal_of_day_2_disappears_after_day_11():
    bars = [*setup15(), breakout15(), opening(2, "09:30", 1006)]
    assert run(at(11, "15:29"), m15=bars)[0].state is State.SIGNAL
    assert run(at(11, "15:31"), m15=bars) == (None, [])
    assert run(at(12, "10:00"), m15=bars) == (None, [])


def test_nothing_before_the_listing_day_close():
    assert run(at(1, "15:29"), m15=setup15()) == (None, [])


# --- Case 13: holidays -------------------------------------------------------------

def test_case13_holiday_does_not_count_as_a_trading_day():
    holiday = (date(2025, 8, 6),)
    bars = [*setup15(), breakout15(n=61)]  # 27 Oct is day 60 once 6 Aug is a holiday
    match, _ = run(at(61, "09:30"), m15=bars, holidays=holiday)
    assert match.state is State.BREAKOUT_CLOSED
    assert match.trading_day == 60


def test_case13_date_with_candles_counts_even_if_listed_as_holiday():
    holiday = (date(2025, 8, 6),)
    traded = m15(3, "09:15", 975, 980, 960, 975)  # 6 Aug
    bars = [*setup15(), traded, breakout15(n=61)]
    assert run(at(61, "09:30"), m15=bars, holidays=holiday)[0] is None


# --- Problem lines -----------------------------------------------------------------

@pytest.mark.parametrize("missing", ["listing", "board"])
def test_case14_missing_input_gives_one_problem_line(missing):
    who = company(**{missing: None})
    match, problems = run(at(2, "09:15"), m15=setup15(), d1=[listing_daily()], who=who)
    assert match is None
    assert len(problems) == 1 and "TEST" in problems[0]


def test_listing_date_on_a_weekend_is_a_problem():
    who = company(listing=date(2025, 8, 3))
    match, problems = run(at(2, "09:15"), m15=setup15(), d1=[listing_daily()], who=who)
    assert match is None
    assert len(problems) == 1 and "TEST" in problems[0]


def test_missing_listing_day_daily_candle_is_a_problem():
    match, problems = run(at(2, "09:15"), m15=setup15(), d1=[])
    assert match is None
    assert len(problems) == 1 and "TEST" in problems[0]


def test_stale_data_is_reported_but_does_not_block_the_match():
    match, problems = run(at(4, "10:00"), m15=setup15())
    assert match.state is State.SETUP_FORMED
    assert any("data is behind" in p for p in problems)


def test_trading_day_without_candles_is_reported():
    match, problems = run(at(3, "09:30"), m15=[*setup15(), breakout15(n=3)])
    assert match is not None
    assert any("no candles for 05 Aug 2025" in p for p in problems)


@pytest.mark.parametrize("trigger", [Timeframe.M15, Timeframe.H1])
def test_entry_prefers_the_trigger_chart_when_two_opens_start_together(trigger):
    quarters = [*setup15(), opening(2, "10:15", 1006)]
    hours = [*hour_setup(), opening(2, "10:15", 1008, Timeframe.H1)]
    if trigger is Timeframe.M15:
        quarters.append(breakout15(n=2, hhmm="10:00"))  # ends 10:15
    else:
        hours.append(h1(2, "09:15", 995, 1010, 994, 1005))  # ends 10:15
    quarters.sort(key=lambda c: c.start)  # build_candle_set delivers sorted charts
    hours.sort(key=lambda c: c.start)
    match, _ = run(at(2, "10:30"), m15=quarters, h1=hours)
    assert match.breakouts[0].timeframe is trigger
    assert match.entry_price == D("1006" if trigger is Timeframe.M15 else "1008")


def test_setup_formed_reports_the_chart_that_completed_first():
    daily = [listing_daily(), d1(2, 975, 980, 960, 975)]  # completes day 2 15:30
    match, _ = run(at(3, "09:15"), h1=hour_setup(), d1=daily)  # 1h is ready on day 1 at 11:15
    assert match.setup_timeframe is Timeframe.H1
    assert match.setup_done_at == at(1, "11:15")


# --- The exact next candle gives the entry -----------------------------------------

def full_day(n, first="09:15", **kw):
    """Every 15-minute candle of a day from `first`, all below the high."""
    count = (at(n, "15:30") - at(n, first)).seconds // 900
    return below(n, first, count, **kw)


def test_a_later_candle_is_never_used_as_the_entry():
    bars = [*setup15(), breakout15()]
    late = [*bars, opening(2, "09:45", 1050)]
    waiting, _ = run(at(2, "09:44"), m15=late)
    assert waiting.state is State.BREAKOUT_CLOSED

    for now in (at(2, "09:45"), at(4, "10:00")):
        match, _ = run(now, m15=late)
        assert match.state is State.ENTRY_UNKNOWN
        assert (match.entry_at, match.entry_price, match.target_25) == (None, None, None)
        assert match.entry_expected_at == at(2, "09:30")
        assert (match.buy_high, match.stop_loss) == (D("1120.00"), D("900.00"))

    filled, _ = run(at(2, "10:00"), m15=[*bars, opening(2, "09:30", 1006), late[-1]])
    assert filled.state is State.SIGNAL
    assert filled.entry_price == D("1006.00")


def test_a_late_high_open_does_not_skip_the_company():
    match, _ = run(at(2, "10:00"), m15=[*setup15(), breakout15(), opening(2, "09:45", 1130)])
    assert match.state is State.ENTRY_UNKNOWN


def test_an_hour_built_without_its_first_part_is_not_the_entry():
    bars = [*setup15(), breakout15(n=2, hhmm="15:15"), opening(3, "09:30", 1050)]
    raw = {Timeframe.M15: bars, Timeframe.D1: [listing_daily()]}
    now = at(3, "10:30")
    calendar = TradingCalendar(set(), {c.start.date() for c in bars})
    match, _ = find_match(company(), build_candle_set(raw, now), calendar, now)
    assert match.state is State.ENTRY_UNKNOWN


def test_one_price_entry_candle_is_flagged_only_once_it_has_closed():
    bars = [*setup15(), breakout15(), m15(2, "09:30", 1050, 1050, 1050, 1050)]
    assert ONE_PRICE_NOTE not in run(at(2, "09:35"), m15=bars)[0].notes  # still forming
    match, _ = run(at(2, "09:45"), m15=bars)
    assert match.state is State.SIGNAL
    assert ONE_PRICE_NOTE in match.notes


def test_skip_of_day_2_is_shown_until_the_end_of_day_11():
    bars = [*setup15(), breakout15(), opening(2, "09:30", 1130)]
    assert run(at(11, "15:29"), m15=bars)[0].state is State.SKIPPED
    assert run(at(11, "15:31"), m15=bars)[0] is None


# --- Listing-day high and missing candles ------------------------------------------

def test_gap_note_only_when_the_trigger_chart_has_a_hole():
    day_1 = [peak15(), *full_day(1, "09:30")]
    whole = [*day_1, *below(2, "09:15", 4), breakout15(n=2, hhmm="10:15")]
    assert run(at(2, "10:30"), m15=whole)[0].notes == []
    holed = [c for c in whole if c.start != at(2, "09:45")]
    assert run(at(2, "10:30"), m15=holed)[0].notes == [GAP_NOTE]


def test_high_from_15m_needs_a_full_listing_day_from_10():
    day_1 = [m15(1, "10:00", 960, 975, 950, 970), m15(1, "10:15", 990, 1000, 985, 988),
             *full_day(1, "10:30")]
    match, _ = run(at(2, "09:15"), m15=day_1, d1=[])
    assert match.listing_day_high == D("1000")
    assert match.notes == [HIGH_NOTES[Timeframe.M15]]

    for lost in ("10:00", "10:15", "15:15"):
        holed = [c for c in day_1 if c.start != at(1, lost)]
        match, problems = run(at(2, "09:15"), m15=holed, d1=[])
        assert match is None
        assert any("high is not certain" in p for p in problems)


def test_1_hour_data_alone_is_enough_and_noted():
    hours = [h1(1, "09:15", 990, 1000, 985, 988),
             *[h1(1, f"{h}:15", 975, 980, 960, 975) for h in range(10, 16)]]
    match, _ = run(at(2, "09:15"), h1=hours, d1=[])
    assert match.state is State.SETUP_FORMED
    assert match.listing_day_high == D("1000")
    assert match.notes == [HIGH_NOTES[Timeframe.H1]]
    assert run(at(2, "09:15"), h1=hours[:3] + hours[4:], d1=[])[0] is None


def test_auction_noise_below_the_daily_low_is_ignored():
    # The daily low is 950, so a print at 800 is noise and must not count as the 3% fall.
    noise = m15(1, "09:30", 800, 800, 800, 800)
    match, _ = run(at(2, "09:15"), m15=[peak15(), noise, *below(1, "09:45", 10, low=975)])
    assert match is None


def test_gap_note_when_the_trigger_hour_was_built_from_incomplete_data():
    hours = [h1(1, "09:15", 990, 1000, 985, 988),
             *[h1(1, f"{h}:15", 975, 980, 960, 975) for h in range(10, 16)]]
    trigger = h1(2, "09:15", 995, 1010, 994, 1005)
    assert run(at(2, "10:15"), h1=[*hours, trigger])[0].notes == []
    partial = replace(trigger, built=True, parts_missing=True)
    assert run(at(2, "10:15"), h1=[*hours, partial])[0].notes == [GAP_NOTE]


def test_hours_built_from_holed_15m_data_do_not_give_the_high():
    # Every hour exists, but the missing 10:30 candle may have held the real high.
    bars = [c for c in (peak15(), *full_day(1, "09:30")) if c.start != at(1, "10:30")]
    now = at(2, "09:15")
    calendar = TradingCalendar(set(), {date(2025, 8, 4)})
    match, problems = find_match(
        company(), build_candle_set({Timeframe.M15: bars}, now), calendar, now
    )
    assert match is None
    assert any("high is not certain" in p for p in problems)


def test_candles_before_the_listing_date_are_reported():
    who = company(listing=2)
    daily = [listing_daily(), listing_daily(2, high=960)]
    _, problems = run(at(3, "09:15"), d1=daily, who=who)
    assert any("before its listing date 05 Aug 2025" in p for p in problems)


def test_a_feed_that_stops_during_the_day_is_reported():
    bars = [peak15(), *full_day(1, "09:30"), *below(2, "09:15", 3)]  # up to 10:00
    assert run(at(2, "10:15"), m15=bars)[1] == []
    assert any("data is behind" in p for p in run(at(2, "10:31"), m15=bars)[1])


def test_a_hole_on_another_chart_is_reported():
    # The 15m data stops on day 3 at 11:00, just before its breakout. The daily chart then
    # gives a later entry at another price.
    quarters = [peak15(), *full_day(1, "09:30"), *full_day(2), *below(3, "09:15", 7)]
    daily = [listing_daily(), d1(2, 975, 980, 960, 975), d1(3, 975, 1080, 960, 1075),
             opening(4, "09:15", 1085, Timeframe.D1)]
    match, problems = run(at(4, "09:20"), m15=quarters, d1=daily)
    assert match.entry_price == D("1085.00")
    [line] = [p for p in problems if "missing in the 15m data" in p]
    assert "18 candle(s)" in line and "first 06 Aug 2025 11:00" in line


def test_no_hole_is_reported_on_full_data_or_after_the_breakout():
    bars = [*[c for c in full_day(1) if c.start != at(1, "10:15")],
            m15(1, "10:15", 990, 1000, 985, 988)][3:]  # from 10:00, as after an auction
    bars = sorted([*bars, breakout15(), opening(2, "09:30", 1006)], key=lambda c: c.start)
    match, problems = run(at(2, "11:00"), m15=bars)
    assert match.state is State.SIGNAL
    assert not any("missing" in p for p in problems)


def test_a_candle_that_is_only_just_due_is_not_yet_a_hole():
    bars = [peak15(), *full_day(1, "09:30"), *below(2, "09:15", 1)]
    assert run(at(2, "09:59"), m15=bars)[1] == []
    assert any("1 candle(s) missing" in p for p in run(at(2, "10:00"), m15=bars)[1])


@pytest.mark.parametrize("now_day", [2, 3])
def test_a_listing_date_typed_late_is_reported_before_that_date(now_day):
    match, problems = run(at(now_day, "10:00"), m15=setup15(), d1=[listing_daily()],
                          who=company(listing=4))
    assert match is None
    assert len(problems) == 1 and "before its listing date 07 Aug 2025" in problems[0]


def test_a_fall_of_exactly_3_percent_is_enough_at_the_breakout():
    bars = [peak15(), *below(1, "09:30", 8, low="970.00"), breakout15()]
    assert run(at(2, "09:30"), m15=bars)[0].state is State.BREAKOUT_CLOSED


def test_the_breakout_candle_touching_the_stop_is_not_a_stop_hit():
    trigger = m15(2, "09:15", 995, 1010, 890, 1005)
    match, _ = run(at(2, "10:00"), m15=[*setup15(), trigger, opening(2, "09:30", 1006)])
    assert match.state is State.SIGNAL
    assert match.stop_hit_at is None


def test_the_high_comes_from_15m_before_1h():
    hours = [h1(1, "09:15", 990, 1001, 985, 988),
             *[h1(1, f"{h}:15", 975, 980, 960, 975) for h in range(10, 16)]]
    match, _ = run(at(2, "09:15"), m15=[peak15(), *full_day(1, "09:30")], h1=hours, d1=[])
    assert match.listing_day_high == D("1000")
    assert match.notes == [HIGH_NOTES[Timeframe.M15]]


def test_a_chart_without_listing_day_candles_gives_no_breakout():
    bars = [*below(2, "09:15", 8), breakout15(n=2, hhmm="11:15")]
    match, problems = run(at(2, "11:30"), m15=bars)
    assert match is None
    assert any("no listing-day candles in the 15m data" in line for line in problems)


def test_the_search_starts_after_the_first_of_two_equal_highs():
    # Counted from the first high the breakout is the 8th candle, from the second the 6th.
    bars = [peak15(), *below(1, "09:30", 1), m15(1, "09:45", 990, 1000, 985, 988),
            *below(1, "10:00", 5), breakout15()]
    assert run(at(2, "09:30"), m15=bars)[0].state is State.BREAKOUT_CLOSED


def test_a_missing_daily_row_is_reported_while_15m_data_is_current():
    quarters = [peak15(), *full_day(1, "09:30"), *full_day(2), *full_day(3),
                *below(4, "09:15", 1)]
    daily = [listing_daily(), d1(2, 975, 980, 960, 975)]  # day 3 has not arrived
    match, problems = run(at(4, "09:30"), m15=quarters, d1=daily)
    assert match.state is State.SETUP_FORMED
    [line] = problems
    assert "1 candle(s) missing in the 1d data, first 06 Aug 2025" in line
    complete = [*daily, d1(3, 975, 980, 960, 975)]
    assert run(at(4, "09:30"), m15=quarters, d1=complete)[1] == []


def test_a_listing_date_typed_too_early_is_reported():
    bars = [*setup15(), breakout15(), opening(2, "09:30", 1006)]
    match, problems = run(at(2, "10:00"), m15=bars, d1=[listing_daily()],
                          who=company(listing=date(2025, 7, 4)))
    assert match is None
    assert len(problems) == 1 and "after its listing date 04 Jul 2025" in problems[0]


@pytest.mark.parametrize("lost", [(1, "11:15"), (2, "10:15")])
def test_a_hole_in_the_1h_data_is_reported(lost):
    hours = [h1(1, "09:15", 990, 1000, 985, 988),
             *[h1(1, f"{h}:15", 975, 980, 960, 975) for h in range(10, 16)],
             *[h1(2, f"{h:02}:15", 975, 980, 960, 975) for h in range(9, 13)]]
    assert not any("missing in" in p for p in run(at(2, "13:15"), h1=hours)[1])
    holed = [c for c in hours if c.start != at(*lost)]
    assert any("1 candle(s) missing in the 1h data" in p
               for p in run(at(2, "13:15"), h1=holed)[1])


def test_a_short_special_session_has_no_missing_candles():
    """Seen live: the one-hour Diwali session of Sunday, 8 Nov 2026."""
    saturday = day(5) + timedelta(days=1)
    bars = [peak15(), *full_day(1, "09:30"), *[c for n in range(2, 6) for c in full_day(n)],
            *below(saturday, "13:45", 4), *full_day(6)]
    daily = [listing_daily(), *[d1(n, 975, 980, 960, 975) for n in (2, 3, 4, 5, saturday, 6)]]
    match, problems = run(at(6, "15:45"), m15=bars, d1=daily)
    assert match.state is State.SETUP_FORMED and match.trading_day == 7 and problems == []
    # The same on a weekday is a hole.
    del bars[-5]
    assert any("1 candle(s) missing" in p for p in run(at(6, "15:46"), m15=bars, d1=daily)[1])


def test_holes_after_day_60_do_not_matter():
    bars = [peak15(), *full_day(1, "09:30"),
            *[c for n in range(2, 61) for c in full_day(n)], *below(61, "11:00", 2)]
    daily = [listing_daily(), *[d1(n, 975, 980, 960, 975) for n in range(2, 61)]]
    match, problems = run(at(61, "11:30"), m15=bars, d1=daily)
    assert match is None
    assert problems == []


@pytest.mark.parametrize(
    "daily_high, doubted",
    [("999.99", True), ("1000", False), ("1020", False), ("1020.01", True), ("10000", True)],
)
def test_a_daily_high_that_does_not_fit_the_intraday_one_is_questioned(daily_high, doubted):
    daily = [d1(1, 960, daily_high, 950, 970)]
    _, problems = run(at(2, "09:15"), m15=[peak15(), *full_day(1, "09:30")], d1=daily)
    assert any("the highest intraday candle that day is 1,000" in p for p in problems) is doubted


def test_a_listing_date_typed_late_never_gives_a_signal():
    # Listed on day 1 (high 1000) but typed as day 2 (high 960).
    daily = [listing_daily(), d1(2, 950, 960, 900, 910), d1(3, 910, 920, 900, 915),
             d1(4, 915, 970, 910, 965), d1(5, 966, 970, 960, 968)]
    match, problems = run(at(5, "10:00"), d1=daily, who=company(listing=2))
    assert match is None
    assert len(problems) == 1 and "before its listing date" in problems[0]


def test_an_unlisted_closure_is_reported_on_the_real_last_shown_day():
    # NSE is closed on 15 Aug (day 10 by the file), so 19 Aug is really day 11: 2 + 9.
    traded = [n for n in range(2, 12) if n != 10]
    bars = [*setup15(), breakout15(), opening(2, "09:30", 1006),
            *[c for n in traded[1:] for c in full_day(n)]]
    daily = [listing_daily(), *[d1(n, 1006, 1012, 960, 1005) for n in traded]]
    closed = (date(2025, 8, 15),)
    known, _ = run(at(12, "10:00"), m15=bars, d1=daily, holidays=closed)
    assert known.state is State.SIGNAL

    match, problems = run(at(12, "10:00"), m15=bars, d1=daily)
    assert match is None
    assert len(problems) == 1 and "no candles for 15 Aug 2025" in problems[0]
    assert run(at(13, "10:00"), m15=bars, d1=daily) == (None, [])
    assert run(at(70, "10:00"), m15=[], d1=[]) == (None, [])  # after day 69, nothing to say


def test_an_auction_print_above_the_daily_high_is_still_questioned():
    # A daily row far too high makes every intraday candle look like auction noise.
    typo = [d1(1, 9900, 10000, 9500, 9700)]
    _, problems = run(at(2, "09:15"), m15=[peak15(), *full_day(1, "09:30")], d1=typo)
    assert any("the listing-day high is 10,000" in p for p in problems)


def unfinished(day_3_daily, spike_high=1006, low=960):
    """Full 15m data in which day 3 spikes to `spike_high` but closes at 975."""
    day_3 = full_day(3, low=low)
    day_3[8] = m15(3, "11:15", 975, spike_high, 970, 975)
    quarters = [peak15(), *full_day(1, "09:30"), *full_day(2), *day_3,
                opening(4, "09:15", 981)]
    daily = [listing_daily(), d1(2, 975, 980, 960, 975), day_3_daily]
    match, problems = run(at(4, "09:20"), m15=quarters, d1=daily)
    return match, [p for p in problems if "does not cover" in p]


def test_a_daily_row_saved_during_a_spike_is_questioned():
    match, lines = unfinished(d1(3, 975, 1006, 970, 1005))  # fell to 960 after it was saved
    assert match.state is State.SIGNAL  # false: day 3 really closed at 975
    assert len(lines) == 1 and "06 Aug 2025" in lines[0]


def test_a_daily_row_saved_before_the_rise_is_questioned():
    match, lines = unfinished(d1(3, 975, 980, 960, 975))
    assert match.state is State.SETUP_FORMED
    assert len(lines) == 1


@pytest.mark.parametrize(
    "high, low, doubted",
    [(1005, 960, False), ("1005.01", 960, True), (1000, "965.15", False), (1000, "965.14", True)],
)
def test_half_a_percent_outside_the_daily_range_is_allowed(high, low, doubted):
    _, lines = unfinished(d1(3, 975, 1000, 970, 975), spike_high=high,
                          low=970 if low == 960 else low)
    assert bool(lines) is doubted


def test_two_unlisted_closures_are_both_reported_on_the_real_last_shown_day():
    # Closed on 6 and 15 Aug, neither in the file. 21 Aug is really day 12: 3 + 9.
    traded = [n for n in range(4, 15) if n != 10]
    bars = [*setup15(), breakout15(n=4), opening(4, "09:30", 1006),
            *[c for n in traded[1:] for c in full_day(n)]]
    daily = [listing_daily(), d1(2, 975, 980, 960, 975),
             *[d1(n, 1006, 1012, 960, 1005) for n in traded]]
    match, problems = run(at(14, "10:00"), m15=bars, d1=daily)
    assert match is None
    assert len(problems) == 2
    assert "no candles for 06 Aug 2025" in problems[0]
    assert "no candles for 15 Aug 2025" in problems[1]
    # A closure later on, long after the last shown day, says nothing about this company.
    later = [*daily, d1(date(2025, 9, 5), 975, 980, 960, 975)]
    known = (date(2025, 8, 6), date(2025, 8, 15))
    assert run(at(date(2025, 9, 5), "10:00"), m15=bars, d1=later, holidays=known) == (None, [])


def test_a_daily_row_is_not_questioned_while_forming_or_after_the_breakout():
    quarters = [peak15(), *full_day(1, "09:30"), *full_day(2, low=900)]
    forming = [listing_daily(), d1(2, 975, 980, 900, 975)]
    assert run(at(2, "12:00"), m15=quarters, d1=forming)[1] == []

    narrow = [listing_daily(), d1(2, 1005, 1006, 1004, 1005)]  # does not reach 900
    assert "does not cover" in run(at(2, "15:30"), m15=quarters, d1=narrow)[1][0]
    quarters[25] = breakout15()  # the entry is settled at 09:30, before that daily candle
    match, problems = run(at(2, "15:30"), m15=quarters, d1=narrow)
    assert match.state is State.SIGNAL
    assert problems == []


def hour_against_quarters(o, h, low, c, last=(990, 992, 988, 992)):
    """Day 2's first hour as supplied, over 15m candles that end it at 992."""
    quarters = [peak15(), *full_day(1, "09:30"), m15(2, "09:15", 995, 998, 990, 996),
                m15(2, "09:30", 996, 1000, 995, 999), m15(2, "09:45", 999, 1000, 988, 990),
                m15(2, "10:00", *last), opening(2, "10:15", 991)]
    hours = [h1(1, "09:15", 990, 1000, 960, 975),
             *[h1(1, f"{n}:15", 975, 980, 960, 975) for n in range(10, 16)],
             h1(2, "09:15", o, h, low, c)]
    match, problems = run(at(2, "10:20"), m15=quarters, h1=hours)
    return match, [p for p in problems if "do not match the 15-minute ones" in p]


def test_a_1h_row_saved_before_it_finished_is_questioned():
    match, lines = hour_against_quarters(995, 1002, 988, 1001)
    assert match.state is State.SIGNAL  # false: the 15m candles end this hour at 992
    assert len(lines) == 1 and "first 05 Aug 2025 09:15" in lines[0]
    match, lines = hour_against_quarters(995, 1000, 988, 992)
    assert match.state is State.SETUP_FORMED
    assert lines == []


@pytest.mark.parametrize(
    "hour, doubted",
    [((995, 1002, 988, 1000), False), ((995, 1002, 988, "1000.01"), True),
     ((994, "995.03", 988, 995), False), ((994, "995.02", 988, 995), True),
     ((995, 1000, 993, 995), True)],
    ids=["close 0.5% off", "close just over", "high just inside", "high too low", "low too high"],
)
def test_half_a_percent_between_the_1h_and_15m_candles_is_allowed(hour, doubted):
    # The 15m candles reach 1000 and 988, and end the hour at 995.
    assert bool(hour_against_quarters(*hour, last=(990, 996, 988, 995))[1]) is doubted


def test_a_listing_day_row_saved_before_the_low_is_questioned():
    early = [d1(1, 990, 1000, 986, 988)]  # the high is final, but the day then fell to 960
    bars = [peak15(), *full_day(1, "09:30"), breakout15(), opening(2, "09:30", 1006)]
    _, problems = run(at(2, "10:00"), m15=bars, d1=early)
    assert any("the daily candle of 04 Aug 2025 does not cover" in p for p in problems)
    bars[2] = m15(1, "09:45", 800, 800, 800, 800)  # auction noise is no reason to doubt it
    assert run(at(2, "10:00"), m15=bars)[1] == []


def test_an_hour_is_not_compared_while_it_is_forming():
    quarters = [peak15(), *full_day(1, "09:30"), *full_day(2)]
    hours = [h1(1, "09:15", 990, 1000, 960, 975),
             *[h1(1, f"{n}:15", 975, 980, 960, 975) for n in range(10, 16)],
             h1(2, "09:15", 975, 980, 960, 975),
             h1(2, "10:15", 975, 976, 974, 975)]  # too narrow, but it ends only at 11:15
    assert run(at(2, "10:50"), m15=quarters, h1=hours)[1] == []
    assert "do not match" in run(at(2, "11:15"), m15=quarters, h1=hours)[1][0]


def test_the_close_is_not_compared_when_the_last_15m_candle_is_missing():
    # The 09:45 candle closed at 990, but the hour went on to close at 999.
    quarters = [peak15(), *full_day(1, "09:30"), m15(2, "09:15", 995, 998, 990, 996),
                m15(2, "09:30", 996, 1000, 995, 999), m15(2, "09:45", 999, 1000, 988, 990)]
    hours = [h1(1, "09:15", 990, 1000, 960, 975),
             *[h1(1, f"{n}:15", 975, 980, 960, 975) for n in range(10, 16)],
             h1(2, "09:15", 995, 1000, 988, 999)]
    assert not any("do not match" in p for p in run(at(2, "10:20"), m15=quarters, h1=hours)[1])
