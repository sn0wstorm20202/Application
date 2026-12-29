"""The review's findings: a late candle never withdraws a sale or looks current, two copies never
overwrite each other, the evening candle is kept, and the review's notes."""

import threading
from datetime import timedelta

import pytest

from helpers import D1, at, d1
from scanner import history, paper
from test_paper import World, bought, candles, match, no_waiting, rescale  # noqa: F401
from test_paper_third import CLEANLESS, HIT, NOT_HIT, restart

HELD = (100, (100, 110, 99, 105))  # days 2 and 3: stop 90, trail level 93.50
MISSING = ", CANDLE OF 07 Aug MISSING"
STOPPED = (105, 106, 80, 85)
TRAILED = (105, 106, 92, 93)


def add(world, n, *prices):
    world.api.charts[("TEST", D1)].append(d1(n, *prices))


def row(world, hold=0):
    return world.port(hold)["TEST"]


def saved(world):
    return world.saved()["trades"]["TEST"]


def no_candles(world):
    """Quotes still work; every daily chart request fails."""
    api = world.api

    def failing(url, token):
        return (500, b"{}") if "historical/1day" in url else api(url, token)

    failing.nse, failing.urls = api.nse, api.urls
    failing.charts, failing.quotes, failing.symbols = api.charts, api.quotes, api.symbols
    failing.real = api
    world.api = failing
    return api


def evening(tmp_path, day4):
    """The app ran on day 4 and had its candle at 15:45."""
    world = bought(tmp_path, *HELD, now=at(4, "08:00"))
    add(world, 4, *day4)
    world.go(at(4, "15:45"))
    return world


def totals(world, hold=0):
    return dict(world.hold(hold)["portfolio"]["totals"])


# Finding 1, cases a to c: what was confirmed stays


@pytest.mark.parametrize("how", ["request fails", "chart lacks the day", "after a restart"])
def test_a_stop_of_yesterday_stays(tmp_path, how):
    world = evening(tmp_path, STOPPED)
    if how == "chart lacks the day":
        del world.api.charts[("TEST", D1)][-1]
    else:
        api = no_candles(world)
        api.quotes = world.api.quotes
    if how == "after a restart":
        world.restart()
        world.round()
    world.go(at(5, "09:00"))
    world.quote("TEST", 105, high=106, low=104, opened=104)
    world.go(at(5, "10:00"))
    for hold in (0, 1):
        assert world.port(hold) == {}
        found = world.groups(hold)["CLOSED"]["TEST"]
        assert (found["status"], found["tone"]) == ("CLOSED, not final", "wait")
    assert saved(world)["closed"] == {}  # never made final from the evening candle


@pytest.mark.parametrize("after_restart", [False, True])
def test_a_confirmed_sell_stays_before_the_open(tmp_path, after_restart):
    world = evening(tmp_path, TRAILED)
    no_candles(world)
    if after_restart:
        world.restart()
        world.round()
    world.go(at(5, "09:00"))
    world.quote("TEST", 105, high=106, low=104, opened=104)
    world.go(at(5, "09:20"))
    assert row(world)["status"] == "SELL AT NEXT OPEN: 15% trail, opened at 104.00, provisional"
    assert row(world, 1)["status"].startswith("HOLD")  # the 25% trail has not been reached
    assert "MISSING" not in row(world, 1)["status"]


def test_the_evening_candle_goes_when_the_chart_has_the_day(tmp_path):
    world = evening(tmp_path, STOPPED)
    assert saved(world)["evening"][:5] == ["2025-08-07", "105.00", "106.00", "80.00", "85.00"]
    world.go(at(5, "00:05"))
    assert saved(world)["evening"] is None and saved(world)["closed"] == {}
    world.go(at(5, "09:00"))
    assert saved(world)["closed"]["Shorter hold"]["reason"] == "stop"


def test_the_morning_candle_still_decides(tmp_path):
    world = evening(tmp_path, STOPPED)
    world.api.charts[("TEST", D1)][-1] = d1(4, 105, 106, 101, 104)  # corrected
    world.go(at(5, "09:00"))
    assert saved(world)["closed"] == {} and row(world)["status"] == "HOLD"


def test_a_quote_that_stands_in_is_not_saved_as_the_evening_candle(tmp_path):
    world = bought(tmp_path, *HELD, now=at(4, "08:00"))
    world.quote("TEST", 89, high=106, low=88, opened=104)
    world.go(at(4, "15:45"))
    assert saved(world).get("evening") is None


def test_a_file_without_the_key_and_a_wrong_value(tmp_path):
    world = evening(tmp_path, STOPPED)
    data = history.load(world.path())
    del data["trades"]["TEST"]["evening"]
    history.save(world.path(), data)
    restart(world, at(4, "16:00"))
    assert world.state()["error"] is None
    data = history.load(world.path())
    data["trades"]["TEST"]["evening"] = ["2025-08-07", "1"]
    history.save(world.path(), data)
    world.restart()
    assert "is damaged" in world.state()["error"]


def test_at_check_prices_the_evening_candle_is_known(tmp_path):
    """Day 4 was seen in the evening, on the old scale: no reading of it is needed."""
    world = evening(tmp_path, (95, 103, 94, 100))
    rescale(world.api, "TEST", CLEANLESS)
    restart(world, at(5, "09:00"))
    for hold in (0, 1):
        found = row(world, hold)
        assert found["status"] == "CHECK PRICES"
        assert found["check"].startswith("Stop price 90.00 (first). ") and NOT_HIT in found["check"]
    assert saved(world)["evening"] is None
    assert saved(world)["changed"]["good"][-1][0] == "2025-08-07"


# Cases d to f: a missing candle is in the status, and the row is not counted


def test_a_day_the_app_was_not_there_for(tmp_path):
    world = bought(tmp_path, *HELD, now=at(4, "08:00"))
    add(world, 4, *STOPPED)
    no_candles(world)
    world.restart()
    world.round()
    world.go(at(5, "09:00"))
    world.quote("TEST", 105, high=106, low=104, opened=104)
    world.go(at(5, "10:00"))
    for hold in (0, 1):
        found = row(world, hold)
        assert (found["status"], found["tone"]) == ("HOLD" + MISSING, "wait")
        assert found["pnl"] == "+4,500.00"  # still shown in the row
        assert totals(world, hold)["TOTAL P&L"] == "+0.00"
        assert totals(world, hold)["LEFT OUT (CANDLE MISSING)"] == "1"
        assert world.hold(hold)["setups"]["totals"][0]["pnl"] == (
            "+0.00 (1 left out, CANDLE MISSING)")


def test_the_first_load_of_a_new_trade_fails(tmp_path):
    world = World(tmp_path, candles((100, 101, 80, 85)), at(2, "14:00"))
    world.round(match())
    no_candles(world)
    world.go(at(3, "09:00"))
    world.quote("TEST", 105, high=106, low=104, opened=104)
    world.go(at(3, "10:00"))
    for hold in (0, 1):
        assert row(world, hold)["status"].endswith(", CANDLE OF 05 Aug MISSING")
        assert totals(world, hold)["LEFT OUT (CANDLE MISSING)"] == "1"


def test_a_bonus_that_cannot_be_seen_yet_is_not_counted(tmp_path):
    world = bought(tmp_path, *HELD, now=at(4, "08:00"))
    no_candles(world)
    world.restart()
    world.round()
    world.go(at(5, "09:00"))
    world.quote("TEST", 52, high=53, low=51, opened=52)
    world.go(at(5, "10:00"))
    for hold in (0, 1):
        found = row(world, hold)
        assert found["status"] == "STOP TOUCHED TODAY, provisional" + MISSING
        assert found["tone"] == "warn"
        assert totals(world, hold)["OPEN P&L"] == "+0.00"


@pytest.mark.parametrize("price, high, low, start", [
    (95, 96, 94, "NEAR "), (90.5, 93, 90.2, "BELOW TRAIL LEVEL"),
    (126, 127, 108, "TARGET TOUCHED TODAY")])
def test_the_other_statuses_say_it_too(tmp_path, price, high, low, start):
    world = bought(tmp_path, *HELD, now=at(4, "08:00"))
    no_candles(world)
    world.restart()
    world.round()
    world.go(at(5, "09:00"))
    world.quote("TEST", price, high=high, low=low, opened=104)
    world.go(at(5, "10:00"))
    found = row(world)
    assert found["status"].startswith(start) and found["status"].endswith(MISSING), found["status"]
    assert found["tone"] == "wait"


@pytest.mark.parametrize("hhmm, minutes", [("10:00", 2), ("16:00", 15)])
def test_how_soon_a_failed_share_is_asked_again(tmp_path, hhmm, minutes):
    world = bought(tmp_path, *HELD, now=at(4, "08:00"))
    add(world, 4, 105, 106, 101, 104)
    api = no_candles(world)

    def asked():
        return sum("historical" in url for url in api.urls)

    world.now = at(5, hhmm)
    world.paper.follow()
    first = world.paper._tracks["ipo-breakout", "TEST"].failed_at
    world.now = first + timedelta(minutes=minutes) - timedelta(seconds=1)
    world.paper.follow()
    assert world.paper._tracks["ipo-breakout", "TEST"].failed_at == first
    world.now = first + timedelta(minutes=minutes)
    world.paper.follow()
    assert world.paper._tracks["ipo-breakout", "TEST"].failed_at == world.now


# Finding 2: two copies on one folder


def two_copies(tmp_path, now=at(2, "11:00")):
    charts_ = candles(100, symbol="LATE") | candles(100, symbol="MORE")
    first = World(tmp_path, charts_, now)
    second = World(tmp_path, charts_, now)
    lates = [match("LATE", breakout_day=11), match("MORE", breakout_day=12)]
    for world in (first, second):
        world.round(*lates)
    return first, second


def on_disk(world):
    return sorted(history.load(world.path())["trades"])


def test_a_copy_never_writes_over_the_other(tmp_path):
    first, second = two_copies(tmp_path)
    assert second.paper.add(1, "LATE") == ""
    before = second.path().read_bytes()
    assert first.paper.add(1, "MORE") == paper.OTHER_COPY
    first.round(match("MORE", breakout_day=2))  # a signal of the scan, neither
    first.go()
    assert first.path().read_bytes() == before and first.state()["error"] == paper.OTHER_COPY
    assert first.port() == {}
    first.restart()  # it reads the file as it is now
    first.round(match("MORE", breakout_day=12))
    assert first.paper.add(1, "MORE") == "" and on_disk(first) == ["LATE", "MORE"]


def test_the_other_copy_is_said_without_a_save(tmp_path):
    first, second = two_copies(tmp_path)
    assert second.paper.add(1, "LATE") == ""
    first.paper.follow()
    assert first.state()["error"] == paper.OTHER_COPY


@pytest.mark.parametrize("round_", range(10))
def test_two_copies_saving_at_the_same_moment(tmp_path, round_):
    first, second = two_copies(tmp_path)
    start, answers = threading.Barrier(2), {}

    def add(world, symbol):
        start.wait(5)
        answers[symbol] = world.paper.add(1, symbol)

    threads = [threading.Thread(target=add, args=(first, "LATE")),
               threading.Thread(target=add, args=(second, "MORE"))]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(20)
    won = [symbol for symbol, answer in answers.items() if answer == ""]
    assert len(won) == 1 and sorted(answers.values()) == ["", paper.OTHER_COPY], answers
    assert on_disk(first) == won


def test_a_locked_folder_is_a_failed_save_and_the_lock_does_not_stay(tmp_path, monkeypatch):
    first, _ = two_copies(tmp_path)
    monkeypatch.setattr(paper, "LOCK_WAIT", 0.1)
    with paper._folder_lock(first.folder / "paper"):
        assert first.paper.add(1, "LATE").startswith("The paper trades could not be saved")
    assert (first.folder / "paper" / "book.lock").exists()  # the file stays, the lock does not
    assert first.paper.add(1, "LATE") == ""


def test_a_book_gone_beside_its_candles_is_said(tmp_path):
    world = bought(tmp_path, *HELD, now=at(4, "08:00"))
    world.path().unlink()
    world.restart()
    assert "is missing although candles of paper trades are kept" in world.state()["message"]
    assert "is missing" not in World(tmp_path / "new", candles(100), at(2, "11:00")).state()["message"]


# The notes


def test_locked_below_the_stop(tmp_path):
    world = bought(tmp_path, 100, (100, 101, 93, 94), now=at(4, "08:00"))
    add(world, 4, 89.3, 89.3, 89.3, 89.3)
    for now in (at(4, "15:45"), at(5, "09:00")):
        world.go(now)
        for hold in (0, 1):
            found = row(world, hold)
            assert found["status"].startswith("BELOW STOP, locked, not sold"), found["status"]
            assert found["tone"] == "warn"


def test_a_sale_whose_open_has_passed(tmp_path):
    world = evening(tmp_path, TRAILED)
    world.go(at(5, "09:00"))
    world.quote("TEST", 92, high=93, low=91, opened=92)  # the market opened that day
    world.go(at(5, "11:00"))
    world.now = at(5, "15:29")
    assert row(world)["status"].startswith("SELL AT NEXT OPEN: 15% trail")
    world.now = at(5, "15:30")
    assert row(world)["status"].startswith("SELL WAS DUE ON 08 Aug: 15% trail")


def test_a_sale_of_the_trail_before_the_stop_is_named(tmp_path):
    world = bought(tmp_path, *HELD, now=at(4, "08:00"))
    rescale(world.api, "TEST", CLEANLESS)
    world.go(at(4, "09:05"))  # seen, so the days from here on are as they were traded
    add(world, 4, 92, 93, 91, 92)  # under the 15% trail: sold at the next open
    add(world, 5, 92, 93, 91, 92)
    add(world, 6, 80, 81, 79, 80)  # and only then under the stop
    world.go(at(7, "09:00"))
    said = row(world)["check"]
    assert HIT in said, said
    assert said.endswith("Before the stop was reached another rule had sold: 15% trail.")
    assert "another rule" not in row(world, 1)["check"]  # the 25% trail had not


def test_a_share_the_list_does_not_have_is_not_asked_for_at_every_refresh(tmp_path, monkeypatch):
    world = World(tmp_path, candles(100), at(2, "11:00"))
    world.round(match("GONE"))
    tried = []
    from scanner.indmoney import IndmoneyFeed

    real = IndmoneyFeed._scrip_code

    def counted(feed, symbol):
        tried.append(symbol)
        return real(feed, symbol)

    monkeypatch.setattr(IndmoneyFeed, "_scrip_code", counted)
    for minute in range(0, 29):
        world.now = at(2, "11:00") + timedelta(minutes=minute)
        world.paper.refresh_quotes()
    assert tried == ["GONE"]
    world.now = at(2, "11:30")
    world.paper.refresh_quotes()
    assert tried == ["GONE", "GONE"]
