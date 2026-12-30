"""The paper trades: borders, money totals, saving, splits, prices and catching up.

Each test here failed to be noticed by the first tests when a fault was put into a copy of the code,
or covers a way the app could mislead that they left open."""

import json
import random
import threading
import time
from decimal import Decimal

import pytest

from helpers import D1, DAYS, H1, M15, at, d1, day, m15
from scanner import history
from scanner.history import PaperFeed
from scanner.market import Company
from test_paper import (World, bought, candles, filled, match, no_waiting, rescale,  # noqa: F401
                        without_times)
from test_paper_web import page, two_states


REAL_SAVE = history.save


def full_disk(path, data):
    """The book cannot be saved; the candle files still can."""
    if path.name == "ipo-breakout.json":
        raise OSError("full")
    REAL_SAVE(path, data)


def saved_trade(world, symbol="TEST"):
    return world.saved()["trades"][symbol]


# What is kept


def test_a_later_scan_on_a_later_day_does_not_change_the_buy(tmp_path):
    """On a later day the book is saved again, and must be saved with the first buy."""
    world = bought(tmp_path, 100)
    first = saved_trade(world)
    world.restart()
    world.now = at(5, "11:00")
    world.round(match(price="105", stop="94.5"), match("NEW", n=4, hhmm="09:15"))
    assert "NEW" in world.saved()["trades"]  # so it was saved again
    again = saved_trade(world)
    for name in ("buy_at", "buy_price", "first_stop", "shares", "origin", "saved_at"):
        assert again[name] == first[name], name


def test_the_filling_in_leaves_a_trade_of_the_scan_as_it_is(tmp_path):
    world = World(tmp_path, {}, at(2, "14:00"))
    world = filled(tmp_path / "w")  # only to have the charts and the history file
    other = World(tmp_path / "v", world.api.charts, at(2, "14:00"),
                  rows=("TEST,Test Ltd,2025-08-04,mainboard,112.4",))
    other.round(match(price="1001", stop="900", hhmm="09:30"))
    other.go(at(3, "08:00"))
    trade = saved_trade(other)
    assert (trade["buy_price"], trade["origin"]) == ("1001", "LIVE")


@pytest.mark.parametrize("field, value", [
    ("version", 3), ("buy_price", "NaN"), ("buy_price", "-1"), ("buy_price", "0"),
    ("first_stop", "Infinity"), ("shares", -1), ("saved_at", "2025-08-05T14:00:00")])
def test_a_whole_file_with_one_wrong_value_is_damaged(tmp_path, field, value):
    world = bought(tmp_path, 100)
    data = history.load(world.path())
    if field == "version":  # everything else as this version writes it
        data[field] = value
    else:
        data["trades"]["TEST"][field] = value
    history.save(world.path(), data)
    before = world.path().read_bytes()
    world.restart()
    world.round(match(), match("OTHER"))
    world.go(at(5, "08:00"))
    assert "is damaged or cannot be read" in world.state()["error"]
    assert world.path().read_bytes() == before


def test_a_split_is_not_used_while_its_factor_cannot_be_saved(tmp_path, monkeypatch):
    world = bought(tmp_path, 100, (100, 110, 99, 105))
    rescale(world.api, "TEST", Decimal("0.5"))
    world.api.charts[("TEST", D1)].append(d1(4, 52.5, 53, 52, 52.5))
    monkeypatch.setattr(history, "save", full_disk)
    world.go(at(5, "08:00"))
    row = world.port()["TEST"]  # half the price and the old factor would look like a stop
    assert row["price"] == "105.00" and world.groups()["CLOSED"] == {}
    monkeypatch.setattr(history, "save", REAL_SAVE)
    world.go(at(5, "08:01"))
    assert world.port()["TEST"]["buy"] == "50.00" and world.groups()["CLOSED"] == {}


def test_nothing_is_saved_as_sold_while_the_prices_are_in_doubt(tmp_path, monkeypatch):
    """A sale that could not be saved, then old prices that no longer fit."""
    world = bought(tmp_path, 100)
    world.go(at(3, "09:00"))  # the witness is saved while the disk still has room
    world.api.charts[("TEST", D1)].append(d1(3, 100, 101, 80, 85))
    monkeypatch.setattr(history, "save", full_disk)
    world.go(at(4, "09:00"))
    assert list(world.groups()["CLOSED"]) == ["TEST"]  # so the sale was there to be saved
    assert saved_trade(world)["closed"] == {}
    rescale(world.api, "TEST", Decimal("0.8437"))
    world.go(at(5, "09:00"))  # seen to be unclean while the disk is still full
    monkeypatch.setattr(history, "save", REAL_SAVE)
    world.go(at(5, "09:01"))
    assert saved_trade(world)["closed"] == {}


def test_the_buy_day_candle_gone_means_check_prices(tmp_path):
    world = bought(tmp_path, 100, (100, 110, 99, 105))
    world.api.charts[("TEST", D1)] = [d1(3, 100, 110, 99, 105), d1(4, 105, 106, 104, 105)]
    for path in (world.folder / "paper" / "candles").glob("TEST_*"):
        path.unlink()
    world.restart()
    world.round()
    world.go(at(5, "08:00"))
    row = world.port()["TEST"]
    assert row["status"] == "CHECK PRICES"
    assert any("no longer gives the daily candle of the buy day" in n for n in row["notes"])


def test_a_sale_after_a_split_gives_the_money_of_no_split(tmp_path):
    plain = bought(tmp_path / "plain", 100, (100, 101, 99, 100))
    split = bought(tmp_path / "split", 100, (100, 101, 99, 100))
    rescale(split.api, "TEST", Decimal("0.5"))
    plain.api.charts[("TEST", D1)].append(d1(4, 95, 96, 80, 85))
    split.api.charts[("TEST", D1)].append(d1(4, 47.5, 48, 40, 42.5))
    for world in (plain, split):
        world.go(at(5, "09:00"))
    assert saved_trade(plain)["closed"] != {}  # else nothing would be compared below
    rows = [w.groups()["CLOSED"]["TEST"] for w in (plain, split)]
    assert rows[0]["pnl"] == rows[1]["pnl"] == "-10,500.00"
    assert saved_trade(split)["closed"] == saved_trade(plain)["closed"]


# Today, and prices


def test_nothing_of_today_is_asked_before_1545(tmp_path):
    world = bought(tmp_path, 100, now=at(3, "08:00"))
    world.quote("TEST", 80, high=106, low=79, opened=100)
    world.api.charts[("TEST", D1)].append(d1(3, 100, 106, 79, 80))
    asked = len(world.api.urls)
    world.paper.follow()
    world.now = at(3, "15:44")
    world.paper.follow()
    assert not any("historical/1day" in url and "&" in url and "NSE_1" in url
                   for url in world.api.urls[asked:][1:])
    assert world.groups()["CLOSED"] == {} and world.port()["TEST"]["price"] == "100.00"
    assert saved_trade(world)["closed"] == {}


def test_no_official_candle_on_the_buy_day_without_prices_after_the_buy(tmp_path):
    """Started after the close: the day's low may be from before the buy."""
    world = World(tmp_path, candles((99, 103, 85, 101)), at(2, "15:50"))
    world.round(match(hhmm="11:15"))  # no intraday candle in memory
    world.go()
    assert world.groups()["CLOSED"] == {} and list(world.port()) == ["TEST"]


def test_a_holiday_missing_from_the_file_is_not_a_trading_day(tmp_path):
    world = bought(tmp_path, 100, now=at(3, "08:00"))
    world.quote("TEST", 100, high=101, low=99, opened=100)  # still the figures of day 2
    world.go(at(3, "15:45"))
    assert world.port()["TEST"]["price_text"] != "CLOSE of 06 Aug 2025"


def test_a_missed_share_is_old_at_once_and_a_price_is_old_after_60_seconds(tmp_path):
    world = bought(tmp_path, 100, now=at(3, "08:00"))
    world.quote("TEST", 104, opened=101)
    world.go(at(3, "11:00"))
    world.now = at(3, "11:01")
    assert world.port()["TEST"]["price_text"] == "LIVE 11:00:00"
    world.now = at(3, "11:01").replace(second=1)
    assert world.port()["TEST"]["price_text"] == "PRICE OLD 11:00:00"
    world.go(at(3, "11:05"))
    del world.api.quotes["NSE_1"]
    world.now = at(3, "11:05").replace(second=15)
    world.paper.refresh_quotes()
    assert world.port()["TEST"]["price_text"] == "PRICE OLD 11:05:00"


def test_an_ended_token_marks_the_price_old_at_once(tmp_path):
    world = bought(tmp_path, 100, now=at(3, "08:00"))
    world.quote("TEST", 104, opened=101)
    world.go(at(3, "11:00"))
    world.api.answers = [(403, b'{"message": "no"}')]
    world.now = at(3, "11:00").replace(second=15)
    world.paper.refresh_quotes()
    assert world.port()["TEST"]["price_text"] == "PRICE OLD 11:00:00"


@pytest.mark.parametrize("hhmm", ["08:00", "09:15", "15:45"])
def test_yesterdays_quote_is_never_shown_today(tmp_path, hhmm):
    world = bought(tmp_path, 100, now=at(3, "08:00"))
    world.quote("TEST", 104, opened=101)
    world.go(at(3, "11:00"))
    world.now = at(4, hhmm)
    row = world.port()["TEST"]
    assert "11:00" not in row["price_text"] and row["price"] != "104.00"


def test_a_quote_of_zero_is_no_price(tmp_path):
    world = bought(tmp_path, 100, now=at(3, "08:00"))
    world.quote("TEST", 104, opened=101)
    world.api.quotes["NSE_1"]["live_price"] = 0
    world.go(at(3, "11:00"))
    row = world.port()["TEST"]
    assert row["price"] == "100.00" and row["price_old"]


def test_a_missing_daily_candle_is_named(tmp_path):
    world = bought(tmp_path, 100)
    world.go(at(5, "08:00"))  # no candle of 6 or 7 August
    notes = world.port()["TEST"]["notes"]
    assert "The daily candle of 07 Aug 2025 is missing, so the status may be old." in notes


def test_a_kept_file_of_another_buy_day_is_not_used(tmp_path):
    world = bought(tmp_path, 100, (100, 110, 99, 105))
    feed = PaperFeed(world.folder / "paper", world.now, token="none")
    other = Company("TEST", "Test Ltd", day(3), "mainboard", None)
    assert all(chart == [] for chart in feed.kept(other).values())


def test_days_held_count_today_in_market_hours(tmp_path):
    world = bought(tmp_path, 100, (100, 110, 99, 105))
    assert world.port()["TEST"]["days"] == "1"
    world.now = at(4, "09:14")
    assert world.port()["TEST"]["days"] == "1"
    world.now = at(4, "09:15")
    row = world.port()["TEST"]
    assert (row["days"], row["days_left"]) == ("2", "118")


def test_a_stop_raised_today_says_from_when(tmp_path):
    world = bought(tmp_path, 100, now=at(3, "08:00"))
    world.api.charts[("TEST", D1)].append(d1(3, 101, 121, 100, 115))
    world.go(at(3, "15:45"))
    assert world.port()["TEST"]["stop"].endswith(", from the next trading day")
    world.go(at(4, "08:00"))
    assert not world.port()["TEST"]["stop"].endswith(", from the next trading day")


# Exactly on a border


def live(tmp_path, price, high=None, low=None, bars=(100, (100, 110, 99, 105))):
    """Bought at 100 with the stop at 90; trail level 93.50, target 125."""
    world = bought(tmp_path, *bars, now=at(4, "08:00"))
    world.quote("TEST", price, high=high or price, low=low or price, opened=105)
    world.go(at(4, "11:00"))
    return world.port()["TEST"]["status"]


@pytest.mark.parametrize("price, high, low, status", [
    (96, 105, 90, "STOP TOUCHED TODAY, provisional"),
    (96, 105, 90.05, "NEAR trail level 2.67%"),
    (93.5, 105, 92, "NEAR trail level 0.00%"),
    (93.45, 105, 92, "BELOW TRAIL LEVEL, sold only if today's close is below 93.50"),
    (120, 125, 104, "TARGET TOUCHED TODAY, provisional"),
])
def test_a_price_exactly_on_a_level(tmp_path, price, high, low, status):
    assert live(tmp_path, price, high, low) == status


def test_exactly_three_per_cent_is_near(tmp_path):
    bars = (100, (100, 101, 99, 100))  # the trail level is 85.85, so only the stop is near
    assert live(tmp_path / "at", 92.7, bars=bars) == "NEAR stop 3.00%"
    assert live(tmp_path / "over", 92.71, bars=bars) == "HOLD"


# Order and totals


def test_the_nearest_comes_first_and_the_newest_setup_first(tmp_path):
    charts_ = candles(100, (100, 101, 99, 100), symbol="AAA") | candles(
        100, (100, 101, 99, 100), symbol="BBB")
    world = World(tmp_path, charts_, at(2, "14:00"))
    world.round(match("AAA"))
    world.now = at(3, "11:00")
    world.round(match("BBB", n=3))
    world.go(at(4, "08:00"))
    world.quote("AAA", 92, high=93, low=91.5, opened=93)
    world.quote("BBB", 90.5, high=93, low=90.4, opened=93)
    world.go(at(4, "11:00"))
    assert [row["symbol"] for row in world.hold()["portfolio"]["rows"]] == ["BBB", "AAA"]
    assert list(world.groups()["OPEN"]) == ["BBB", "AAA"]


def test_totals_after_a_part_sale_and_of_the_closed(tmp_path):
    charts_ = candles(100, (101, 130, 100.5, 128)) | candles(
        100, (105, 110, 92, 93), (100.2, 100.3, 100.1, 100.2), symbol="SMALL")
    charts_[("TEST", D1)].append(d1(4, 128, 129, 127, 128))  # else its day 4 is missing
    world = World(tmp_path, charts_, at(2, "14:00"))
    world.round(match(), match("SMALL"))
    world.go(at(5, "08:00"))
    totals = dict(world.hold()["portfolio"]["totals"])
    assert (totals["MONEY STILL IN"], totals["BOOKED P&L"], totals["OPEN P&L"],
            totals["VALUE NOW"], totals["TOTAL P&L"]) == (
        "50,000.00", "+12,500.00", "+14,000.00", "64,000.00", "+26,000.00")
    assert world.groups()["CLOSED"]["SMALL"]["pnl"] == "-300.00"  # +0.2%, less 0.5% costs
    assert world.hold()["setups"]["totals"][0]["win_rate"] == "0.0%"


# The filling-in


def test_a_company_that_could_not_be_judged_is_named(tmp_path):
    charts_ = candles(100, 101, symbol="LATEDATA", first=3)  # nothing on its listing date
    world = filled(tmp_path, found=charts_, rows=(
        "LATEDATA,Late Data Ltd,2025-08-04,mainboard,112.4",))
    assert world.saved()["unfilled"] == ["LATEDATA"]
    assert "LATEDATA" in world.state()["labels"][-1]


def test_one_faulty_answer_does_not_lose_a_buy(tmp_path):
    world = filled(tmp_path / "good")
    faulty = World(tmp_path / "bad", world.api.charts, world.now,
                   rows=("TEST,Test Ltd,2025-08-04,mainboard,112.4",))
    given = []
    buy_day = int(at(2, "09:15").timestamp())

    def once(found):
        daily = len(found) > 2 and found[1]["ts"] - found[0]["ts"] == 86400
        if daily and not given:
            given.append(True)  # the first daily answer: without the buy day
            return [row for row in found if row["ts"] != buy_day]
        return found

    faulty.api.edit = once
    faulty.round()
    faulty.go()
    assert given and list(faulty.saved()["trades"]) == ["TEST"]


def test_a_trade_added_by_a_scan_during_the_filling_in_stays(tmp_path):
    first = filled(tmp_path / "first")
    world = World(tmp_path / "second", first.api.charts, first.now,
                  rows=("TEST,Test Ltd,2025-08-04,mainboard,112.4",))
    api, scanned = world.api, []

    def scan_meanwhile(url, token):
        if "historical" in url and not scanned:
            scanned.append(True)
            world.round(match(price="1001", stop="900", hhmm="09:30"))
        return api(url, token)

    scan_meanwhile.nse, scan_meanwhile.urls = api.nse, api.urls
    world.api = scan_meanwhile
    world.restart()
    world.round()
    world.paper.follow()
    assert scanned and saved_trade(world)["buy_price"] == "1001"


def test_a_failed_company_is_not_asked_again_at_once(tmp_path):
    world = World(tmp_path, candles(100), at(2, "14:00"))
    world.round(match())
    world.api.unserved = {"TEST"}
    world.go(at(3, "08:00"))
    asked = len(world.api.urls)
    world.go(at(3, "08:14"))
    assert len(world.api.urls) == asked
    world.go(at(3, "08:15"))
    assert len(world.api.urls) > asked


# Catching up after random closed days


def walk(rng, count):
    """A share that climbs on the whole, so that targets, raised stops and trails all happen."""
    last, bars = 100.0, []
    for number in range(count):
        opened = round(last * (1 + rng.uniform(-0.02, 0.025)), 2) if number else 100.0
        close = round(opened * (1 + rng.uniform(-0.04, 0.05)), 2)
        high = round(max(opened, close) * (1 + rng.uniform(0, 0.02)), 2)
        low = round(min(opened, close) * (1 - rng.uniform(0, 0.02)), 2)
        bars.append((opened, high, low, close))
        last = close
    bars[0] = (100, 103, 99, 101)
    return bars


@pytest.mark.parametrize("seed", range(8))
def test_random_closed_days_give_the_same_as_running(tmp_path, seed):
    rng = random.Random(seed)
    bars = walk(rng, rng.randint(15, 60))
    count = len(bars)
    split = rng.randrange(2, count) if seed % 2 else None  # worked in while the app may be off
    worlds = [bought(tmp_path / name, bars[0]) for name in ("every", "idle")]
    starts = {*rng.sample(range(2, count), 3), count - 1}
    every, idle = worlds
    for number in range(1, count):
        for world in worlds:
            if number == split:
                rescale(world.api, "TEST", Decimal("0.5"))
            scale = Decimal("0.5") if split and number >= split else 1
            world.api.charts[("TEST", D1)].append(d1(
                2 + number, *[(Decimal(str(v)) * scale).quantize(Decimal("0.01"))
                              for v in bars[number]]))
        every.now = at(3 + number, "08:00")
        every.round()
        every.go()
        if number in starts:
            idle.restart()
            idle.now = every.now
            idle.round()
            idle.go()
            for hold in (0, 1):
                # A note names the day on which the split was seen, which may differ.
                here, there = ({s: {**row, "notes": len(row["notes"])} for s, row in w.port(hold).items()}
                               for w in (idle, every))
                assert here == there, (seed, number)
                assert idle.groups(hold)["CLOSED"].keys() == every.groups(hold)["CLOSED"].keys()
                for symbol, row in idle.groups(hold)["CLOSED"].items():
                    other = every.groups(hold)["CLOSED"][symbol]
                    assert (row["pnl"], row["exit"]) == (other["pnl"], other["exit"])
            if split is None:
                assert without_times(idle.saved()) == without_times(every.saved())


# Threads


def test_scan_threads_views_and_add_at_once(tmp_path):
    """No deadlock, nothing twice, and no request while the lock is held."""
    mains = [f"S{i}" for i in range(6)]
    lates = [f"L{i}" for i in range(6)]
    charts_ = {}
    for symbol in mains + lates:
        charts_ |= candles(100, 100, 100, symbol=symbol)
    world = World(tmp_path, charts_, at(2, "11:00"))
    for symbol in mains + lates:
        world.quote(symbol, 101, high=102, low=99, opened=100)
    api, held = world.api, []

    def fetch(url, token):
        if world.paper._lock._is_owned():
            held.append(url)
        time.sleep(0.001)
        return api(url, token)

    fetch.nse, fetch.urls = api.nse, api.urls
    world.api = fetch
    world.restart()
    signals = [match(s) for s in mains] + [match(s, breakout_day=11) for s in lates]
    world.round(*signals)
    errors, answers, stop = [], [], threading.Event()

    def forever(work):
        while not stop.is_set():
            try:
                work()
            except Exception as error:
                errors.append(repr(error))
                return

    def adds():
        for symbol in lates:
            answers.append(world.paper.add(1, symbol))

    loops = [threading.Thread(target=forever, args=(work,), daemon=True) for work in (
        lambda: world.round(*signals), world.paper.follow, world.paper.refresh_quotes,
        world.paper.state)]
    adders = [threading.Thread(target=adds, daemon=True) for _ in range(4)]
    for thread in loops + adders:
        thread.start()
    for thread in adders:
        thread.join(20)
    world.now = at(4, "11:00")
    time.sleep(0.5)
    stop.set()
    for thread in loops:
        thread.join(20)
    assert not any(thread.is_alive() for thread in loops + adders)
    assert errors == [] and held == []
    assert answers.count("") == len(lates)
    assert sorted(world.saved()["trades"]) == sorted(mains + lates)


# The page


def test_the_page_colours_notes_and_old_prices(tmp_path):
    first, later = two_states(tmp_path)
    row = later["papers"][0]["holds"][0]["portfolio"]["rows"][0]
    row["price_old"], row["price_text"] = True, "PRICE OLD 10:00:00"
    row["pnl"] = "-1.00"
    row["notes"] = ["A note of this trade."]
    first["papers"][0]["holds"][0]["portfolio"]["rows"][0]["notes"] = row["notes"]
    seen = page(later, row="1 TEST", later=later)
    portfolio = seen["portfolio"]
    assert "PRICE OLD 10:00:00=warn" in portfolio["classes"]
    assert "-1.00=num negative" in portfolio["classes"]
    assert "A note of this trade." in portfolio["portfolio"]
    assert any(c.startswith("LATE, NOT ADDED") and c.endswith("wrap wait")
               for c in seen["setups"]["classes"])
