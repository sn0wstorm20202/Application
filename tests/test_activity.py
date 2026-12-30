"""ENTRY, EXIT and ACTIVITY of a stock, the diary and the look-up of the time of day.

The candles of the four trades of the user's tables are typed by hand: only the days and the
15-minute candles that carry an event, and quiet days between them.
"""

import json
import random
import threading
from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal

import pytest

from helpers import D1, H1, M15, at, breakout15, d1, day, h1, m15, opening, run, setup15
from scanner import activity, backtest, history, indmoney, ipo_breakout, paper, web
from scanner.activity import Times
from scanner.backtest import simulate
from scanner.history import DayFeed
from scanner.indmoney import Limiter
from scanner.market import TradingCalendar
from test_indmoney import TOKEN, FakeApi
from test_paper import NOBODY, World, bought, candles, match, rescale
from test_web import monitor

SHORT, LONG = ipo_breakout.EXIT_PLANS


@pytest.fixture(autouse=True)
def no_waiting(monkeypatch):
    monkeypatch.setattr(indmoney.clock, "sleep", lambda seconds: None)


# Helpers


def times_of(world, make_feed=None):
    def feed(folder, now):
        return DayFeed(folder, now, fetch=world.api, token=TOKEN, nse_fetch=world.api.nse)

    return Times(world.folder, lambda: world.now, make_feed or feed)


def told(world, symbol="TEST", times=None, view="paper"):
    """The details as the page gets them, with every time that can be looked up."""
    made = web.Monitor(
        lambda: world.inputs(), lambda found: None, "INDMONEY DATA", 60, set(),
        lambda: world.now, lambda: world.now, world.backtester, world.paper, times)
    answer = made.activity(1, view, symbol)
    if times is not None and answer["pending"]:
        times.work()
        answer = made.activity(1, view, symbol)
    return answer


def lines(answer, hold=0, highs=True):
    """(when, where, what, price, gain, means), oldest first."""
    return [
        (x["when"], x["where"], x["what"], x["price"], x["gain"], x["means"])
        for x in reversed(answer["holds"][hold]["activity"])
        if highs or not x["key"].startswith("high ")
    ]


def whats(answer, hold=0):
    return [line[2] for line in lines(answer, hold)]


def rules(answer, hold=0):
    return {
        r["rule"]: (r["text"], r["state"], r["state_text"]) for r in answer["holds"][hold]["exit"]}


# The user's tables


def quarter(d, hhmm, high, low):
    middle = (Decimal(str(high)) + Decimal(str(low))) / 2
    return m15(d, hhmm, middle, high, low, middle)


def whole_day(d, levels):
    """Every 15-minute candle of a day: quiet ones, except those in `levels` (hhmm: high, low)."""
    made, price = [], levels["09:15"][1]  # the quiet ones stay at the first candle's low
    for n in range(25):
        hhmm = f"{9 + (15 + 15 * n) // 60:02}:{(15 + 15 * n) % 60:02}"
        made.append(quarter(d, hhmm, *levels.get(hhmm, (price, price))))
    return made


def from_the_opening(d, *given):
    """The given 15-minute candles of day `d` and a quiet one in every slot before the last."""
    made = {c.start: c for c in given}
    start = at(d, "09:15")
    while start < max(made):
        made.setdefault(start, quarter(d, f"{start:%H:%M}", 104, 103))
        start += timedelta(minutes=15)
    return [made[key] for key in sorted(made)]


def trading_days(first, last, holidays):
    days = (first + timedelta(days=i) for i in range((last - first).days + 1))
    return [d for d in days if d.weekday() < 5 and d not in holidays]


def typed(symbol, first, last, holidays, key, quiet, quarters):
    """Candles of one share: `key` has the daily candles that matter, `quiet` (from a day on) the
    price of the others."""
    daily = []
    for d in trading_days(first, last, holidays):
        if d in key:
            daily.append(d1(d, *key[d]))
        else:
            price = Decimal(str([p for since, p in quiet if since <= d][-1]))
            daily.append(d1(d, price, price + 1, price - 1, price))
    hours = [h1(first, f"{hour}:15", daily[0].low, daily[0].low, daily[0].low, daily[0].low)
             for hour in range(10, 16)]
    return {(symbol, D1): daily, (symbol, M15): quarters, (symbol, H1): hours}


def listing_day(d, peak_at, high, start, fall, fall_at, low, low_at):
    """A listing day from 10:00: the high, the first candle 3% below it and the lowest."""
    made = []
    for n in range(3, 25):
        hhmm = f"{9 + (15 + 15 * n) // 60:02}:{(15 + 15 * n) % 60:02}"
        if hhmm == peak_at:
            made.append(m15(d, hhmm, start, high, start, start))
        elif hhmm == fall_at:
            made.append(quarter(d, hhmm, start, fall))
        elif hhmm == low_at:
            made.append(quarter(d, hhmm, start, low))
        else:
            price = start if hhmm < fall_at else fall
            made.append(quarter(d, hhmm, price, price))
    return made


TONBO_DAY, NOV5, NOV6 = date(2026, 10, 23), date(2026, 11, 5), date(2026, 11, 6)
HOLIDAYS = {date(2026, 11, 10), date(2026, 11, 24), date(2026, 9, 14), date(2025, 8, 15),
            date(2025, 8, 27), date(2025, 10, 2), date(2025, 10, 22), date(2025, 11, 5)}


def tonbo():
    buy = date(2026, 10, 26)
    quarters = [
        *listing_day(TONBO_DAY, "10:00", 1211, 1200, 1170, "10:15", "1013.70", "14:15"),
        m15(buy, "09:15", 1200, 1268, 1199, 1267), m15(buy, "09:30", "1266.55", 1290, 1260, 1280),
        *whole_day(NOV5, {"09:15": (1360, 1330), "11:30": (1420, 1360), "12:30": ("1530.30", 1420),
                          "15:15": (1500, 1480)}),
        *whole_day(NOV6, {"09:15": (1560, 1500), "09:30": (1600, 1550), "14:00": (1644, 1590)}),
    ]
    key = {
        TONBO_DAY: (1200, 1211, "1013.70", 1170), buy: (1200, 1290, 1199, 1280),
        date(2026, 10, 27): (1280, "1330.50", 1270, 1300),
        date(2026, 10, 28): (1300, 1344, 1290, 1340),
        NOV5: (1345, "1530.30", 1330, 1500), NOV6: (1500, 1644, 1500, 1630),
        date(2026, 11, 16): (1630, 1650, 1600, 1620),
        date(2026, 11, 17): (1620, "1673.30", 1600, 1650),
        date(2026, 11, 23): (1500, 1510, 1400, 1404), date(2026, 11, 25): (1415, 1500, 1410, 1480),
        date(2026, 12, 22): (1900, 2047, 1890, 2000),
    }
    quiet = [(buy, 1280), (date(2026, 10, 29), 1320), (NOV6, 1600), (date(2026, 11, 25), 1600),
             (date(2026, 12, 23), 1800)]
    return typed("TONBO", TONBO_DAY, date(2026, 12, 28), HOLIDAYS, key, quiet, quarters)


def kanohar():
    listed, buy = date(2026, 9, 16), date(2026, 9, 17)
    quarters = [
        *listing_day(listed, "12:15", 787, 780, 760, "12:30", "744.65", "15:15"),
        m15(buy, "09:15", 780, 798, 779, "797.80"), m15(buy, "09:30", "797.55", 800, 795, 798),
        *whole_day(date(2026, 9, 22), {"09:15": (900, 850), "10:00": ("904.60", 880)}),
        *whole_day(date(2026, 9, 28), {"09:15": (880, 850), "14:45": (850, 800)}),
    ]
    key = {
        listed: (780, 787, "744.65", 760), buy: (780, "884.85", 779, 870),
        date(2026, 9, 22): (870, "904.60", 850, 900), date(2026, 9, 23): (900, "937.70", 890, 930),
        date(2026, 9, 28): (880, 880, 800, 810),
    }
    return typed("KANOHAR", listed, date(2026, 10, 5), HOLIDAYS, key,
                 [(buy, 860), (date(2026, 9, 23), 900), (date(2026, 9, 29), 810)], quarters)


def cpplus():
    listed, breakout = date(2025, 8, 5), date(2025, 8, 7)
    quarters = [
        *listing_day(listed, "14:15", 1104, 1090, 1070, "14:30", 1050, "15:00"),
        quarter(date(2025, 8, 6), "09:45", 1050, 1026),
        *(quarter(date(2025, 8, 6), hhmm, 1050, 1040) for hhmm in ("10:00", "10:15", "10:30")),
        m15(breakout, "15:00", 1090, 1138, 1089, "1136.90"),
        m15(breakout, "15:15", "1136.70", 1140, 1130, 1138),
        *whole_day(date(2025, 8, 21), {"09:15": (1300, 1200), "10:00": (1320, 1280)}),
        *whole_day(date(2025, 9, 4), {"09:15": (1400, 1380), "13:45": (1425, 1390)}),
        # Nothing of 14 Nov 2025: its time cannot be known.
    ]
    key = {
        listed: (1090, 1104, 1050, 1070),
        date(2025, 8, 6): (1050, 1050, 1026, 1040), breakout: (1090, 1140, 1089, 1138),
        date(2025, 8, 21): (1200, 1320, 1200, 1300), date(2025, 9, 4): (1385, 1425, 1380, 1400),
        date(2025, 11, 13): (1500, "1645.10", 1490, 1640),
        date(2025, 11, 14): (1650, 1710, 1620, 1630),
    }
    return typed("CPPLUS", listed, date(2025, 11, 20), HOLIDAYS, key,
                 [(breakout, 1138), (date(2025, 8, 22), 1300), (date(2025, 9, 5), 1500),
                  (date(2025, 11, 17), 1600)], quarters)


def b6(tmp_path, chart, symbol, listed, now):
    """The trade, filled in from its candles as at the first start of the paper trades."""
    world = World(tmp_path, chart, at(now, "08:00"),
                  rows=(f"{symbol},{symbol} Ltd,{listed},mainboard,112.4",))
    world.holidays = HOLIDAYS
    world.round()
    world.go()
    return world


def test_tonbo_shorter_and_longer_hold(tmp_path):
    world = b6(tmp_path, tonbo(), "TONBO", TONBO_DAY, date(2026, 12, 29))
    answer = told(world, "TONBO", times_of(world))
    assert answer["entry"] == [
        "Bought at 1,266.55 on 26 Oct 2026, 09:30, trading day 2.",
        "Why: the 15-minute candle of 09:15 closed green at 1,267.00, above the listing-day high "
        "of 1,211.00. Before that, price had fallen 16.3% below that high, and more than 2 hours "
        "had passed.",
        "First stop 1,089.90, which is 10% below the listing-day high.",
    ]
    start = [
        ("23 Oct 2026, 10:00", "15-minute candle 10:00", "Listed. The listing-day high was made.",
         "1,211.00", "", ""),
        ("23 Oct 2026, 10:15", "15-minute candle 10:15",
         "Price fell 3% below the high, to 1,174.67 or lower.", "1,013.70", "",
         "The lowest was 1,013.70 at 14:15, 16.3% below. Setup ready from 12:00."),
        ("26 Oct 2026, 09:15", "15-minute candle 09:15",
         "Breakout on trading day 2: green close above the high.", "1,267.00", "", ""),
    ]
    short = lines(answer, highs=False)
    assert short[:3] == start
    assert short[3][:4] == (
        "26 Oct 2026, 09:30", "open of the next candle", "Bought 78 shares for Rs 98,790.90.",
        "1,266.55")
    assert short[3][5].startswith("First stop 1,089.90. Added by the app itself. REBUILT:")
    assert short[4:] == [
        ("05 Nov 2026, 11:30", "15-minute candle 11:30",
         "+12% reached. Stop moved from 1,089.90 to 1,279.22.", "1,418.54", "",
         "From 06 Nov 2026."),
        ("06 Nov 2026, 09:30", "15-minute candle 09:30", "First profit booked: sold 39 shares.",
         "1,583.19", "+12,348.86", "39 shares left."),
        ("23 Nov 2026", "daily candle", "Closed below the trail level of 1,422.31.", "1,404.00",
         "", "Will be sold at the next open."),
        ("25 Nov 2026, 09:15", "open of the day", "Sold 39 shares: 15% trail.", "1,415.00",
         "+5,789.55", "Trade closed, +17,644.46 (+17.86%) after costs of 493.95."),
    ]
    joined = [x for x in answer["holds"][0]["activity"] if x["days"]]
    assert joined[0]["what"] == "Highest high rose on 3 days, from 1,644.00 to 1,673.30."
    assert joined[0]["means"] == "Trail level now 1,422.31."
    assert joined[0]["days"] == [
        ["06 Nov 2026", "1,644.00", "1,397.40"], ["16 Nov 2026", "1,650.00", "1,402.50"],
        ["17 Nov 2026", "1,673.30", "1,422.31"]]

    longer = lines(answer, 1, highs=False)
    assert longer[:3] == start
    assert longer[4:] == [
        ("05 Nov 2026, 12:30", "15-minute candle 12:30",
         "+20% reached. Stop moved from 1,089.90 to 1,279.22.", "1,519.86", "",
         "From 06 Nov 2026."),
        ("06 Nov 2026, 09:30", "15-minute candle 09:30", "First profit booked: sold 26 shares.",
         "1,583.19", "+8,232.58", "52 shares left."),
    ]
    newest = answer["holds"][1]["activity"][0]
    assert (newest["price"], newest["means"]) == ("2,047.00", "Trail level now 1,535.25.")
    assert rules(answer, 1)["Trail"] == (
        "Sell if a day closes below 1,535.25, 25% under the highest high of 2,047.00.",
        "waiting", "Waiting")

    assert rules(answer) == {
        "Stop now": ("1,279.22. Sells everything if touched.", "done",
                     "Raised once, on 05 Nov 2026. It was 1,089.90."),
        "Stop moves up": ("At 1,418.54 (+12%), to 1,279.22 (+1%).", "done", "Done on 05 Nov 2026"),
        "First profit": ("Half at 1,583.19 (+25%).", "done", "Done on 06 Nov 2026"),
        "Second profit": ("The other half at 1,899.83 (+50%).", "not used", "Not reached"),
        "Trail": ("Sell if a day closes below 1,422.31, 15% under the highest high of 1,673.30.",
                  "done", "Done on 23 Nov 2026"),
        "Time limit": (rules(answer)["Time limit"][0], "not used", "Not reached"),
    }
    assert rules(answer)["Time limit"][0].startswith("120 trading days after the buy, ")
    longer_rules = rules(answer, 1)
    assert longer_rules["First profit"][0] == "One third at 1,583.19 (+25%)."
    assert longer_rules["Second profit"] == (
        "None. The rest follows the trail.", "not used", "Not used")
    assert longer_rules["Time limit"] == ("None.", "not used", "Not used")


def test_kanohar_the_raised_stop_is_touched(tmp_path):
    world = b6(tmp_path, kanohar(), "KANOHAR", date(2026, 9, 16), date(2026, 10, 6))
    found = lines(told(world, "KANOHAR", times_of(world)), highs=False)
    assert found[3][:4] == (
        "17 Sep 2026, 09:30", "open of the next candle", "Bought 125 shares for Rs 99,693.75.",
        "797.55")
    assert found[4:] == [
        ("22 Sep 2026, 09:15", "15-minute candle 09:15",
         "+12% reached. Stop moved from 708.30 to 805.53.", "893.26", "", "From 23 Sep 2026."),
        ("28 Sep 2026, 14:45", "15-minute candle 14:45", "Raised stop touched, sold 125 shares.",
         "805.53", "+997.50", "Trade closed, +499.03 (+0.50%) after costs of 498.47."),
    ]


def test_cpplus_with_a_day_without_15_minute_candles(tmp_path):
    world = b6(tmp_path, cpplus(), "CPPLUS", date(2025, 8, 5), date(2025, 11, 21))
    found = lines(told(world, "CPPLUS", times_of(world)), highs=False)
    assert found[3][:4] == (
        "07 Aug 2025, 15:15", "open of the next candle", "Bought 87 shares for Rs 98,892.90.",
        "1,136.70")
    assert [(x[0], x[1], x[3]) for x in found[4:]] == [
        ("21 Aug 2025, 09:15", "15-minute candle 09:15", "1,273.10"),
        ("04 Sep 2025, 13:45", "15-minute candle 13:45", "1,420.88"),
        ("14 Nov 2025", "during the day, time not known", "1,705.05"),
    ]
    assert found[4][2] == "+12% reached. Stop moved from 993.60 to 1,148.07."
    assert found[5][2] == "First profit booked: sold 43 shares."
    assert found[6][2] == "Second profit booked: sold 44 shares."


def test_the_backtest_view_has_the_same_events(tmp_path):
    api = FakeApi(tonbo())
    history_file = tmp_path / "history.csv"
    history_file.write_text(
        "symbol,name,listing_date,board,qib_subscription\n"
        f"TONBO,TONBO Ltd,{TONBO_DAY},mainboard,112.4\n", "utf-8")
    now = at(date(2026, 12, 29), "08:00")
    tester = backtest.Backtester(
        tmp_path / "data", lambda: now, history_file,
        lambda folder, when_: history.HistoryFeed(
            folder, when_, fetch=api, token=TOKEN, nse_fetch=api.nse))
    assert tester.start(1, replace_inputs(HOLIDAYS)) == ""
    tester.worker.join(10)
    made = web.Monitor(
        lambda: None, lambda found: None, "x", 60, set(), lambda: now, lambda: now, tester, None,
        Times(tmp_path / "data", lambda: now, lambda folder, when_: DayFeed(
            folder, when_, fetch=api, token=TOKEN, nse_fetch=api.nse)))
    made.activity(1, "backtest", "TONBO")
    made._times.work()
    answer = made.activity(1, "backtest", "TONBO")
    found = lines(answer, highs=False)
    assert [(x[0], x[3]) for x in found] == [
        ("23 Oct 2026, 10:00", "1,211.00"), ("23 Oct 2026, 10:15", "1,013.70"),
        ("26 Oct 2026, 09:15", "1,267.00"), ("26 Oct 2026, 09:30", "1,266.55"),
        ("05 Nov 2026, 11:30", "1,418.54"), ("06 Nov 2026, 09:30", "1,583.19"),
        ("23 Nov 2026", "1,404.00"), ("25 Nov 2026, 09:15", "1,415.00")]
    assert found[3][2] == "Bought."
    assert found[5][2:5] == (
        "First profit booked: sold half.", "1,583.19",
        "+12.50% (Rs +12,500.00 on Rs 1,00,000)")
    assert found[5][5] == "Half left."
    assert found[7][5].startswith("Trade closed, +") and found[7][5].endswith("% after 0.5% costs.")
    assert tester.details(1, "OTHER") is None
    saved = tester._results["ipo-breakout"]
    del saved["details"]
    old = made.activity(1, "backtest", "TONBO")
    assert old["entry"] == ["Run the backtest again to see what happened to its trades."]
    assert old["holds"] == []


def replace_inputs(holidays):
    from test_backtest import inputs

    return inputs(holidays=holidays)


# Single kinds of events. Bought on day 2 at 09:15 at 100, stop 90.


def closed_world(tmp_path, *bars, now=None, **given):
    return bought(tmp_path, *bars, now=now, **given)


def test_a_raise_and_a_target_on_one_day_stand_in_the_right_order(tmp_path):
    quarters = from_the_opening(
        3, m15(3, "10:00", 104, 113, 103, 112), m15(3, "11:00", 112, 126, 111, 120))
    world = closed_world(tmp_path, 100, (104, 126, 103, 120), (120, 121, 119, 120), m15_=quarters)
    found = lines(told(world, times=times_of(world)), highs=False)[-2:]
    assert [x[2] for x in found] == [
        "+12% reached. Stop moved from 90.00 to 101.00.", "First profit booked: sold 500 shares."]
    assert [x[0] for x in found] == ["06 Aug 2025, 10:00", "06 Aug 2025, 11:00"]


def test_the_stop_and_a_target_on_one_day(tmp_path):
    world = closed_world(tmp_path, 100, (100, 130, 85, 100), now=at(4, "09:05"))  # sale final
    found = next(x for x in lines(told(world)) if x[2].startswith("Stop touched"))
    assert found[2] == "Stop touched, sold 1,000 shares."
    assert found[5].endswith("A target was touched on the same day. The stop is counted first.")
    assert found[1] == "during the day, time not known" and found[0] == "06 Aug 2025"


def test_a_gap_is_sold_at_the_open(tmp_path):
    world = closed_world(tmp_path, 100, (88, 89, 87, 88))
    found = lines(told(world))[-1]
    assert found[:4] == (
        "06 Aug 2025, 09:15", "open of the day", "Stop touched, sold 1,000 shares.", "88.00")


def test_a_locked_day_and_the_sale_that_stays_due(tmp_path):
    world = closed_world(tmp_path, 100, (100, 112, 99, 100), (95, 95, 95, 95), (96, 97, 95, 96))
    answer = told(world)
    for hold in (0, 1):
        assert any(w.startswith("Locked at the circuit") for w in whats(answer, hold)) is True
    locked = next(x for x in lines(answer) if x[1] == "whole day")
    assert locked[5] == "The sale stays due." and locked[3] == "95.00"
    assert lines(answer, 1)[-1][2].startswith("Locked")


def test_the_buy_day_counts_only_after_the_buy(tmp_path):
    world = World(tmp_path, candles((99, 113, 85, 105), m15_=[
        m15(2, "09:15", 99, 100, 85, 90), m15(2, "11:15", 100, 113, 99, 105)]), at(2, "11:30"))
    world.round(match(hhmm="11:15"), intraday=[m15(2, "11:15", 100, 113, 99, 105)])
    world.go(at(3, "09:00"))
    found = lines(told(world, times=times_of(world)), highs=False)[-1]
    assert found[0] == "05 Aug 2025, 11:15" and found[2].startswith("+12% reached.")


def test_touched_today_is_provisional_and_not_saved(tmp_path):
    world = closed_world(tmp_path, 100, now=at(3, "11:00"))
    world.quote("TEST", 95, high=126, low=89, opened=100)
    world.paper.refresh_quotes()
    before = world.path().read_bytes()
    for hold in (0, 1):
        items = [x for x in told(world)["holds"][hold]["activity"] if x["provisional"]]
        assert {x["what"] for x in items} == {"Stop touched", "Target touched"}
        assert all(x["where"] == "live price" for x in items)
        assert all(x["means"].startswith("Provisional.") for x in items)
    assert world.path().read_bytes() == before


def test_a_split_between_two_events(tmp_path):
    world = bought(tmp_path, 100, (101, 115, 100.5, 114))
    rescale(world.api, "TEST", Decimal("0.5"))
    world.api.charts[("TEST", D1)].append(d1(4, 54, 55, 53, 54))
    world.go(at(5, "09:00"))
    world.api.charts[("TEST", D1)].append(d1(5, 58, 63, 57, 62))
    world.go(at(6, "09:00"))
    for view_hold in (0, 1):
        answer = told(world)
        assert answer["notes"] == [
            "Prices from before the bonus or split are shown in today's prices."]
        found = lines(answer, view_hold, highs=False)
        split = next(x for x in found if x[2].startswith("Bonus or split"))
        assert split[1] == "INDmoney's old prices" and split[2] == "Bonus or split: prices x 1/2."
        stop = "45.00" if view_hold else "50.50"
        was = "90.00" if view_hold else "101.00"
        assert split[3] == "50.00"
        assert split[5] == (
            f"Buy price 100.00 to 50.00, shares 1,000 to 2,000, stop {was} to {stop}.")
    assert "First profit booked: sold 1,000 shares." in whats(told(world))
    assert rules(told(world))["Stop now"][0] == "50.50. Sells everything if touched."
    world.restart()
    world.round()
    world.go()
    assert "Bonus or split: prices x 1/2." in whats(told(world))


def test_the_same_after_a_restart(tmp_path):
    world = bought(tmp_path, 100, (104, 126, 103, 120), (120, 121, 99, 100), (99, 100, 98, 99))
    before = told(world)
    world.restart()
    world.round()
    world.go()
    assert told(world) == before


def test_a_trade_saved_by_an_older_version(tmp_path):
    from test_stop_12 import old_world, start

    world = start(old_world(tmp_path))
    world.go()
    answer = told(world, "LIVEFINAL")
    assert answer["entry"][1:] == [
        "Breakout: 15-minute candle of 05 Aug 2025 09:15, trading day 2.", "First stop 90.00.",
        "More was not kept, because an older version saved this trade."]
    assert answer["notes"] == [
        "The other events were not kept, because an older version saved this trade."]
    for hold in (0, 1):
        assert whats(answer, hold) == ["Bought 1,000 shares for Rs 100,000.00.",
                                       "Sold 1,000 shares: stop."]


def test_a_part_of_no_whole_share(tmp_path):
    world = bought(tmp_path, 60000, (60000, 80000, 59000, 79000), price="60000", stop="54000")
    answer = told(world)
    for hold, word in ((0, "half"), (1, "one third")):
        assert (f"First profit booked: sold 0 shares, because {word} of 1 is no whole share."
                in whats(answer, hold))


def test_highs_that_follow_each_other_are_joined(tmp_path):
    world = bought(tmp_path, 100, (101, 104, 100, 103), (103, 106, 102, 105), (105, 108, 104, 107))
    items = told(world)["holds"][0]["activity"]
    assert items[0]["what"] == "Highest high rose on 4 days, from 101.00 to 108.00."
    assert [d[1] for d in items[0]["days"]] == ["101.00", "104.00", "106.00", "108.00"]
    assert items[0]["means"] == "Trail level now 91.80."


# Every sale of every trade adds up


def random_bars(rng):
    last, bars = 100.0, [100]
    for _ in range(rng.randint(1, 30)):
        drift = rng.choice((0.02, 0.05, 0.12))
        o, c = (round(max(20, last * (1 + rng.uniform(-drift, drift * 1.15))), 2) for _ in range(2))
        h = round(max(o, c) * (1 + rng.uniform(0, drift)), 2)
        low = round(min(o, c) * (1 - rng.uniform(0.001, drift)), 2)
        bars.append((o, h, low, c))
        last = c
    return bars


def test_the_gains_add_up_for_many_trades(tmp_path):
    rng = random.Random(20261230)
    chart, matches, series = {}, [], {}
    for n in range(80):
        symbol = f"S{n:03}"
        price = Decimal(rng.choice((99, 103, 373, 1037, 3331, 7001)))
        scale = price / 100
        bars = [
            tuple((Decimal(str(v)) * scale).quantize(Decimal("0.01")) for v in bar)
            if isinstance(bar, tuple) else price
            for bar in random_bars(rng)
        ]
        stop = (price * Decimal("0.9")).quantize(Decimal("0.01"))
        chart |= candles(*bars, symbol=symbol)
        matches.append(match(symbol, price=str(price), stop=str(stop)))
        series[symbol] = matches[-1]
    world = World(tmp_path, chart, at(2, "14:00"))
    world.round(*matches)
    world.go(at(40, "09:30"))
    sold = 0
    for hold, plan in enumerate(ipo_breakout.EXIT_PLANS):
        groups = world.groups(hold)
        rows = groups["OPEN"] | groups["CLOSED"]
        assert len(rows) == 80
        for symbol, given in series.items():
            row = rows[symbol]
            answer = told(world, symbol)
            gains = [Decimal(x["gain"].replace(",", ""))
                     for x in answer["holds"][hold]["activity"] if x["gain"]]
            assert sum(gains, Decimal(0)) == Decimal(row["booked"].replace(",", "")), (symbol, hold)
            raw = {D1: [c for c in chart[symbol, D1]], M15: [], H1: []}
            found = simulate(plan, given, raw)
            events = [(e.day, e.price) for e in found.events if e.kind == "sale"]
            assert events == [(s.day, s.price) for s in found.state.sales]
            assert len(gains) == len(events)
            sold += len(gains)
            ended = found.day is not None
            parts = activity.in_parts(found.state.sales, given.entry_price, ended)[2]
            if ended:
                total = sum(Decimal(p.split("%")[0]) for p in parts) - backtest.COSTS_PCT
                assert f"{total:+.2f}" == f"{found.return_pct:+.2f}", (symbol, hold)
    assert sold > 100


# ENTRY of a stock that is not bought


def waiting(found, candles_, day_=2):
    return activity.waiting(found, found.story if found else candles_, day_)


def test_entry_of_a_setup_that_waits():
    found, _ = run(at(1, "15:30"), m15=setup15())
    assert waiting(found, ()) == (
        "Waiting: needs a green close above 1,000.00. Now 3.0% below. Trading day 1 of 10.",)
    late = replace(found, trading_day=14, below_high_pct=Decimal("-1.30"))
    assert waiting(late, ()) == (
        "Waiting: needs a green close above 1,000.00. Now 1.3% above. Trading day 14 of 60. The "
        "main window ended on day 10.",)


def test_entry_of_a_closed_breakout_an_unknown_and_a_skipped_one():
    bars = [*setup15(), breakout15()]
    found, _ = run(at(2, "09:30"), m15=bars)
    why, then = waiting(found, ())
    assert why.startswith("Why: the 15-minute candle of 09:15 closed green at 1,005.00")
    assert then == (
        "Waiting for the next open, expected 05 Aug 2025 09:30. It is bought up to 1,120.00, 12% "
        "above the listing-day high, and only above the stop of 900.00.")
    found, _ = run(at(2, "11:00"), m15=bars)
    assert waiting(found, ())[1] == "Entry price unknown, no candle for 05 Aug 2025 09:30."
    found, _ = run(at(2, "11:00"), m15=[*bars, opening(2, "09:30", 1200)])
    assert waiting(found, ()) == (
        "Skipped: the 15-minute candle of 05 Aug 2025 09:15 broke out. The next open, 1,200.00, "
        "was 20.00% above the listing-day high. The limit is 12%.",)


def story_of(now, **charts):
    from helpers import company, listing_daily, seen_at

    charts_ = {M15: list(charts.get("m15", ())), H1: [], D1: [listing_daily()]}
    calendar = TradingCalendar(set(), {c.start.date() for v in charts_.values() for c in v})
    visible = {tf: seen_at(v, now) for tf, v in charts_.items()}
    return ipo_breakout.story(company(), visible, calendar, now)


def test_entry_before_the_fall_and_before_two_hours():
    quiet = [setup15()[0], m15(1, "09:30", 985, 990, 980, 985)]
    assert activity.waiting(None, story_of(at(1, "15:30"), m15=quiet), 3) == (
        "Waiting: price must first fall to 970.00 or lower, 3% below the listing-day high of "
        "1,000.00, and at least 2 hours must pass. Lowest so far 980.00. Trading day 3 of 10.",)
    fallen = [setup15()[0], m15(1, "09:30", 985, 990, 960, 965)]
    assert activity.waiting(None, story_of(at(1, "15:30"), m15=fallen), 3) == (
        "Waiting: at least 2 hours must pass after the high. Lowest so far 960.00. Trading day 3 "
        "of 10.",)


def test_the_entry_events_of_every_kind():
    red = m15(2, "09:15", 1010, 1012, 1001, 1005)
    found, _ = run(at(2, "11:00"), m15=[*setup15(), red, breakout15(2, "09:30"),
                                          opening(2, "09:45", 1006)])
    assert sorted(e.kind for e in found.story) == ["breakout", "fell", "listed", "ready", "red"]
    flat = m15(2, "09:15", 1005, 1008, 1001, 1005)
    found, _ = run(at(2, "11:00"), m15=[*setup15(), flat])
    assert [e.text for e in found.story if e.kind == "red"] == ["flat"]
    early = [setup15()[0], m15(2, "09:15", 1001, 1010, 999, 1005)]  # before any 3% fall
    told_ = story_of(at(2, "15:30"), m15=early)
    assert [(e.kind, e.text) for e in told_ if e.kind == "finished"] == [
        ("finished", "before price had fallen 3%")]


def test_the_exit_figures_follow_the_plan(tmp_path, monkeypatch):
    other = replace(
        SHORT, raise_at_pct=Decimal(15), raised_stop_pct=Decimal(2), trail_pct=Decimal(10),
        max_days=30, targets=((Decimal(20), Decimal("0.5")), (Decimal(40), Decimal("0.5"))))
    monkeypatch.setattr(ipo_breakout, "EXIT_PLANS", (other, LONG))
    world = bought(tmp_path, 100)
    found = rules(told(world))
    assert found["Stop moves up"][0] == "At 115.00 (+15%), to 102.00 (+2%)."
    assert found["First profit"][0] == "Half at 120.00 (+20%)."
    assert found["Trail"][0].startswith("Sell if a day closes below 90.90, 10% under")
    assert found["Time limit"][0].startswith("30 trading days after the buy, ")
    assert all(state == "waiting" for name, (_, state, _) in found.items())


# The diary


def checks(world):
    items = told(world)["holds"][0]["activity"]
    return [x for x in items if x["what"] == "CHECK PRICES appeared."]


def diary(world, symbol="TEST"):
    return [(e["kind"], e.get("text", "")) for e in world.saved()["trades"][symbol]["diary"]]


def test_check_prices_by_old_prices_and_how_it_ends(tmp_path):
    world = bought(tmp_path, 100, (100, 110, 99, 105))
    good = list(world.api.charts[("TEST", D1)])
    rescale(world.api, "TEST", Decimal("0.8437"))
    world.go(at(5, "08:00"))
    assert "CHECK PRICES appeared." in whats(told(world))
    assert diary(world) == []  # `changed` keeps it while it stands
    world.restart()
    world.round()
    world.go(at(5, "09:05"))
    appeared = checks(world)
    assert len(appeared) == 1 and appeared[0]["where"] == "INDmoney's old prices"
    assert not appeared[0]["provisional"]
    world.api.charts[("TEST", D1)] = good + [d1(4, 105, 106, 104, 105)]
    world.go(at(5, "11:00"))
    world.go(at(5, "13:00"))
    assert [k for k, _ in diary(world)] == ["check", "check_over"]
    assert diary(world)[1][1] == "The old prices fit again."
    assert whats(told(world)).count("CHECK PRICES appeared.") == 1
    assert whats(told(world)).count("CHECK PRICES ended.") == 1


@pytest.mark.parametrize("ending", ["split", "nothing"])
def test_check_prices_by_a_jump_and_how_it_ends(tmp_path, ending):
    world = bought(tmp_path, 100, (100, 101, 99, 100), now=at(4, "08:00"))
    world.api.charts[("TEST", D1)].append(d1(4, 52, 53, 51, 52))
    world.go(at(5, "09:00"))
    world.go(at(5, "12:00"))
    assert [k for k, _ in diary(world)] == ["check"]
    if ending == "split":
        world.api.charts[("TEST", D1)] = [
            d1(2, 50, 50.5, 49.5, 50), d1(3, 50, 50.5, 49.5, 50), d1(4, 52, 53, 51, 52),
            d1(5, 52, 53, 51, 52)]
        world.go(at(6, "09:00"))
        said = "INDmoney worked in the bonus or split."
        assert [k for k, _ in diary(world)] == ["check", "split", "check_over"]
    else:
        world.api.charts[("TEST", D1)] += [d1(n, 52, 53, 51, 52) for n in range(5, 16)]
        world.go(at(16, "09:00"))
        said = "Nothing was worked in within 10 trading days, so the prices count as they are."
        assert [k for k, _ in diary(world)][:2] == ["check", "check_over"]
    assert [t for k, t in diary(world) if k == "check_over"] == [said]


def test_a_jump_that_only_the_quote_shows_saves_nothing(tmp_path):
    world = bought(tmp_path, 100, now=at(3, "11:00"))
    world.quote("TEST", 52, high=53, low=51, opened=52)
    world.paper.refresh_quotes()
    before = world.path().read_bytes()
    shown = checks(world)
    assert shown[0]["provisional"] and world.path().read_bytes() == before
    assert diary(world) == []


@pytest.mark.parametrize("low, noted", [(85, True), (98, False)])
def test_a_corrected_candle_is_noted_if_it_changes_something(tmp_path, low, noted):
    world = bought(tmp_path, 100, (100, 101, 99, 100), now=at(3, "15:45"))
    world.go(at(4, "08:00"))
    world.api.charts[("TEST", D1)][-1] = d1(3, 100, 101, low, 99.5)
    world.go(at(4, "09:05"))  # the day is read again
    found = [x for x in diary(world) if x[0] == "corrected"]
    if not noted:
        assert found == []
        return
    assert found == [("corrected", "Shorter hold"), ("corrected", "Longer hold")]
    for hold in (0, 1):
        line = next(x for x in lines(told(world), hold) if x[2] == "A candle was corrected later.")
        assert line[1] == "daily candle of 06 Aug 2025" and line[3] == "99.50"
        assert line[5] == "Close 99.50 instead of 100.00. This changed the trade."


def test_a_sale_that_becomes_final_is_noted_once_for_live_trades(tmp_path):
    world = bought(tmp_path, 100, (100, 101, 85, 90), now=at(4, "09:05"))
    world.go(at(4, "11:00"))
    assert diary(world) == [("final", "Shorter hold"), ("final", "Longer hold")]
    for hold in (0, 1):
        assert "The sale became final." in whats(told(world), hold)
    rebuilt = World(tmp_path / "rebuilt", candles(100, (100, 101, 85, 90)), at(3, "14:00"))
    rebuilt.round(match())
    rebuilt.go(at(4, "09:05"))
    assert diary(rebuilt) == []


# The time of day


def two_stocks(tmp_path):
    chart = {}
    for symbol in ("AAA", "BBB"):
        chart |= candles(
            100, (104, 126, 103, 120), symbol=symbol,
            m15_=from_the_opening(
                3, m15(3, "10:00", 104, 113, 103, 112), m15(3, "11:00", 112, 126, 111, 120)))
    world = World(tmp_path, chart, at(2, "14:00"))
    world.round(match("AAA"), match("BBB"))
    world.go(at(4, "08:00"))
    # As if the 15-minute candles of the event day were no longer at hand.
    world.paper._quarters = lambda symbol, track: []
    with world.paper._lock:
        for key, track in world.paper._tracks.items():
            world.paper._tracks[key] = replace(track, candles={**track.candles, M15: []})
        for slug, book in world.paper._books.items():
            trades = {
                s: replace(t, closed={n: replace(c, events=tuple(
                    replace(e, start=None, chart=None) for e in c.events))
                    for n, c in t.closed.items()})
                for s, t in book.trades.items()}
            world.paper._books[slug] = replace(book, trades=trades)
    return world


def day_requests(world):
    return [u for u in world.api.urls if "15minute" in u]


def test_each_day_is_looked_up_once_and_kept(tmp_path):
    world = two_stocks(tmp_path)
    times = times_of(world)
    before = len(day_requests(world))
    monitor_ = web.Monitor(
        world.inputs, None, "x", 60, set(), lambda: world.now, lambda: world.now, None,
        world.paper, times)
    for symbol in ("AAA", "BBB", "AAA"):
        answer = monitor_.activity(1, "paper", symbol)
        assert answer["pending"]
        assert any(x["where"] == "during the day, time is being looked up"
                   for x in answer["holds"][0]["activity"])
    assert len(times._queue) == 2 and len(day_requests(world)) == before
    times.work()
    assert len(day_requests(world)) == before + 2
    for symbol in ("AAA", "BBB"):
        answer = monitor_.activity(1, "paper", symbol)
        assert not answer["pending"]
        for hold in (0, 1):
            assert "15-minute candle 11:00" in [x["where"] for x in answer["holds"][hold]["activity"]]
    kept = {p.name for p in (world.folder / "event_candles").glob("*.json")}
    assert {"AAA.json", "BBB.json"} <= kept
    again = times_of(world)  # after a restart: the file, no request
    for symbol in ("AAA", "BBB"):
        assert not told(world, symbol, again)["pending"]
    assert len(day_requests(world)) == before + 2
    (world.folder / "event_candles" / "AAA.json").write_text("damaged", "utf-8")
    told(world, "AAA", times_of(world))
    assert len(day_requests(world)) == before + 3


def event(high=126, low=103, level=125, d=3):
    from scanner.market import Event

    return Event("sale", day(d), price=Decimal(level), level=Decimal(level), high=Decimal(high),
                 low=Decimal(low), text="+25%")


def clocked(tmp_path, bars=None, now=None):
    if bars is None:
        bars = from_the_opening(3, m15(3, "11:00", 112, 126, 111, 120))
    world = World(tmp_path, candles(100, m15_=bars), now or at(5, "08:00"))
    return world, times_of(world)


def test_no_token_or_internet_then_later_there(tmp_path):
    world, times = clocked(tmp_path)
    working = times._make_feed

    def no_token(folder, now):
        raise indmoney.FeedDown("No token.")

    times._make_feed = no_token
    assert times.find("TEST", event(), None) == ("looking", None)
    times.work()
    assert times.find("TEST", event(), None) == ("failed", None) and not times._queue
    times._make_feed = working
    world.now += timedelta(seconds=61)
    assert times.find("TEST", event(), None)[0] == "looking"
    times.work()
    assert times.find("TEST", event(), None) == ("known", at(3, "11:00"))


def test_an_empty_day_a_high_not_reached_and_an_old_day(tmp_path):
    world, times = clocked(tmp_path, bars=[])
    assert times.find("TEST", event(), None)[0] == "looking"
    times.work()
    asked = len(day_requests(world))
    assert times.find("TEST", event(), None) == ("unknown", None)
    times.work()
    assert len(day_requests(world)) == asked  # not asked again
    _, times = clocked(tmp_path / "low", bars=[m15(3, "11:00", 100, 110, 99, 100)])
    times.find("TEST", event(), None)
    times.work()
    assert times.find("TEST", event(), None) == ("unknown", None)
    old = replace(event(), day=date(2024, 7, 31))
    assert times.find("TEST", old, None) == ("unknown", None) and not times._queue


def test_prices_rescaled_since_the_day_was_asked_for(tmp_path):
    world, times = clocked(tmp_path)
    times.find("TEST", event(), None)
    times.work()
    rescale(world.api, "TEST", Decimal("0.5"))
    halved = event(high=63, low="51.5", level="62.5")
    assert times.find("TEST", halved, None)[0] == "looking"
    times.work()
    assert times.find("TEST", halved, None) == ("known", at(3, "11:00"))


def test_a_day_waits_for_a_live_scan(tmp_path, monkeypatch):
    limiter, asked = Limiter(), threading.Event()
    monkeypatch.setattr(indmoney, "LIMITER", limiter)
    world, times = clocked(tmp_path)

    def fetch(url, token):
        asked.set()
        return world.api(url, token)

    times._make_feed = lambda folder, now: DayFeed(folder, now, fetch=fetch, token=TOKEN)
    times.find("TEST", event(), None)
    with limiter.live_scan():
        worker = threading.Thread(target=times.work, daemon=True)
        worker.start()
        assert not asked.wait(0.05)
    assert asked.wait(5)
    worker.join(5)


def test_the_times_change_no_row_no_total_and_no_book(tmp_path):
    world = two_stocks(tmp_path)
    before = world.state(), world.path().read_bytes()
    times = times_of(world)
    told(world, "AAA", times)
    assert (world.state(), world.path().read_bytes()) == before
    assert not told(world, "AAA")["pending"]  # without them what is not at hand is not known
    assert any(x["where"] == "during the day, time not known"
               for x in told(world, "AAA")["holds"][0]["activity"])



def test_a_sale_that_is_not_final_says_so_and_the_status_follows_the_row(tmp_path):
    world = closed_world(tmp_path, 100, (100, 101, 85, 90), now=at(4, "08:00"))
    for hold in (0, 1):
        answer = told(world)
        assert answer["holds"][hold]["status"] == world.groups(hold)["CLOSED"]["TEST"]["status"]
        sale = answer["holds"][hold]["activity"][0]
        assert sale["provisional"] and sale["means"].endswith(
            "Not final yet: the daily candle is read again.")
    world.go(at(4, "09:05"))
    assert not any(x["provisional"] for x in told(world)["holds"][0]["activity"])


def test_a_hold_that_is_sold_lists_nothing_of_a_later_split(tmp_path):
    world = bought(tmp_path, 100, (100, 101, 85, 90), 90, now=at(4, "09:05"))
    rescale(world.api, "TEST", Decimal("0.5"))
    world.api.charts[("TEST", D1)].append(d1(5, 45, 46, 44, 45))
    world.go(at(6, "09:00"))
    assert not any(w.startswith("Bonus or split") for w in whats(told(world)))


def test_a_slot_without_trades_is_not_a_missing_candle():
    from scanner.market import Event

    stop = Event("sale", day(3), level=Decimal(101), price=Decimal(101), high=Decimal(110),
                 low=Decimal(100), text="raised stop")
    quarters = [(at(3, "09:15"), Decimal(110), Decimal(105)), (at(3, "09:30"), None, None),
                (at(3, "09:45"), Decimal(104), Decimal(100))]
    assert activity.time_of(stop, quarters, None) == at(3, "09:45")
    assert activity.time_of(stop, [quarters[0], quarters[2]], None) is None


# EXIT against the row, with a running price


def figure(text):
    return text.split()[0].rstrip(".,")


def compare(world):
    """Every figure of EXIT beside the row of each open hold. Returns how many were compared."""
    compared = 0
    for hold in (0, 1):
        row = world.port(hold).get("TEST")
        if row is None:
            continue
        answer = told(world)
        found, status = rules(answer, hold), row["status"]
        at_ = (world.now, hold, status)
        assert answer["holds"][hold]["status"] == status, at_
        assert figure(found["Stop now"][0]) == figure(row["stop"]), at_
        text, state, _ = found["Trail"]
        if state != "done":
            level, highest = figure(row["trail"]), figure(row["highest"])
            assert f"closes below {level}, " in text and f"highest high of {highest}" in text, (
                at_, text, row["trail"], row["highest"])
            done = [x["price"] for x in answer["holds"][hold]["activity"]
                    if x["key"].startswith("high ")]
            before = Decimal((done[0] if done else "100").replace(",", ""))
            running = Decimal(highest.replace(",", "")) > max(before, Decimal(100))
            assert ("provisional" in text) == running, (at_, text, before)
        if "below" in status and "BELOW TRAIL" in status:
            assert status.split("below ")[1].split(",")[0] in text, at_
        target = row["target"].split("done, ")[-1].split(",")
        if not row["target"].endswith("trail only"):
            price = ",".join(target[:-1])
            assert any(
                f" at {price} (" in found[name][0] and found[name][1] != "done"
                for name in ("First profit", "Second profit")), (at_, price, found)
        said = [state_text for _, _, state_text in found.values()]
        if status.startswith("STOP TOUCHED"):
            assert "Touched today, provisional" in found["Stop now"][2], at_
        if status.startswith("TARGET TOUCHED"):
            assert "Touched today, provisional" in said, at_
        compared += 1
    return compared


@pytest.mark.parametrize("seed", range(30))
def test_exit_says_what_the_row_says(tmp_path, seed):
    """Random histories: a few completed days, then a day with a running price."""
    rng = random.Random(seed)
    bars = random_bars(rng)[:rng.randint(1, 8)]  # seed 0 to 29, also the buy day alone
    world = bought(tmp_path, *bars, now=at(2 + len(bars), "08:00"))
    day_ = 2 + len(bars) - (seed % 5 == 0)  # sometimes the last completed day is today
    day_ = max(day_, 2 + len(bars))
    last = bars[-1][3] if isinstance(bars[-1], tuple) else bars[-1]
    opened = round(last * rng.uniform(0.95, 1.05), 2)
    high, low, compared = opened, opened, 0
    for hhmm in ("09:20", "11:00", "13:30", "15:20"):
        price = round(opened * rng.uniform(0.9, 1.25), 2)
        high, low = max(high, price), min(low, price)
        world.now = at(day_, hhmm)
        world.quote("TEST", price, high=high, low=low, opened=opened)
        world.paper.refresh_quotes()
        compared += compare(world)
    world.go(at(day_, "17:00"))  # after the close, without an official candle
    compared += compare(world)
    world.api.charts[("TEST", D1)].append(d1(day_, opened, high, low, price))
    world.go(at(day_, "18:00"))
    compared += compare(world)
    world.go(at(day_ + 1, "09:05"))
    compare(world)
    assert compared or not world.port() and not world.port(1)


def test_exit_counts_a_new_high_of_today(tmp_path):
    """The review's case: highest so far 118, today 124.90, and 105 is not safe any more."""
    world = bought(tmp_path, 100, (101, 118, 100.5, 117), now=at(4, "08:00"))
    world.now = at(4, "15:20")
    world.quote("TEST", 105, high=124.90, low=104, opened=117)
    world.paper.refresh_quotes()
    assert compare(world) == 2
    text = rules(told(world))["Trail"][0]
    assert text == (
        "Sell if a day closes below 106.17, 15% under the highest high of 124.90, reached today, "
        "provisional.")
    assert rules(told(world))["Stop moves up"][2] == "Done on 06 Aug 2025"


def test_exit_says_that_today_touched_the_raise_and_both_targets(tmp_path):
    world = bought(tmp_path, 100, now=at(3, "08:00"))
    world.now = at(3, "11:00")
    world.quote("TEST", 130, high=151, low=101, opened=102)
    world.paper.refresh_quotes()
    found = rules(told(world))
    for name in ("Stop moves up", "First profit", "Second profit"):
        assert found[name][1:] == ("waiting", "Touched today, provisional"), name


def test_at_check_prices_no_price_of_today_counts(tmp_path):
    world = bought(tmp_path, 100, (100, 101, 99, 100), now=at(4, "08:00"))
    world.api.charts[("TEST", D1)].append(d1(4, 140, 141, 139, 140))
    world.go(at(5, "09:00"))
    world.now = at(5, "11:00")
    world.quote("TEST", 150, high=160, low=139, opened=140)
    world.paper.refresh_quotes()
    assert world.port()["TEST"]["status"] == "CHECK PRICES"
    assert compare(world) == 2
    for hold in (0, 1):
        assert figure(world.port(hold)["TEST"]["highest"]) == "101.00"
        assert "provisional" not in rules(told(world), hold)["Trail"][0]
