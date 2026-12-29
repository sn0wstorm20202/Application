"""The second review: no unread day is hidden by the evening candle, no candle in doubt is kept,
and a day NSE was closed that the holiday file lacks is told apart from a missing candle."""

import pytest

from helpers import D1, at, d1
from test_paper import World, bought, candles, match, no_waiting, rescale  # noqa: F401
from test_paper_review import no_candles
from test_paper_third import CLEANLESS, HELD, HIT, NOT_HIT, REFUSED, restart

SYMBOLS = ("TEST", "OTHER")
CLOSED_DAY = "07 Aug 2025"  # day 4, with no candle anywhere


def add(world, n, *prices, symbol="TEST"):
    world.api.charts[(symbol, D1)].append(d1(n, *prices))


def rows(world, symbol="TEST"):
    return [world.port(hold)[symbol] for hold in (0, 1)]


def saved(world, symbol="TEST"):
    return world.saved()["trades"][symbol]


# 1. A day that was not read stays unread


def unread_then_evening(tmp_path, day4):
    """The app is closed over day 4. On day 5 the older candles fail but today's can be had."""
    world = bought(tmp_path, *HELD, now=at(4, "08:00"))
    add(world, 4, *day4)
    api = world.api

    def only_today(url, token):
        first = int(url.split("start_time=")[1].split("&")[0]) if "start_time" in url else None
        older = first is not None and first < at(5, "00:00").timestamp() * 1000
        return (500, b"{}") if "historical" in url and older else api(url, token)

    only_today.nse, only_today.urls = api.nse, api.urls
    only_today.charts, only_today.quotes, only_today.symbols = (
        api.charts, api.quotes, api.symbols)
    world.api = only_today
    world.restart()
    world.round()
    add(world, 5, 100, 102, 99, 101)
    world.go(at(5, "15:46"))
    assert all(r["status"].startswith("HOLD, CANDLE OF 07 Aug MISSING") for r in rows(world))
    assert saved(world)["evening"][0] == "2025-08-08"
    world.api = api
    rescale(world.api, "TEST", CLEANLESS)
    world.restart()
    world.round()
    return world


@pytest.mark.parametrize("day4, stops, said", [
    ((95, 97, 80, 85), "Stop price 90.00 (first).", HIT),
    ((112, 122, 111, 118), "Stop price 90.00 (first), or 101.00", None),
])
def test_the_evening_candle_hides_no_unread_day(tmp_path, day4, stops, said):
    world = unread_then_evening(tmp_path, day4)
    world.go(at(6, "09:00"))
    found = [r["check"] for r in rows(world)]
    for text in found:
        assert text.startswith(stops) and NOT_HIT not in text, text
        assert said is None or said in text, text
    assert [d[0] for d in saved(world)["changed"]["good"]] == ["2025-08-05", "2025-08-06"]
    restart(world, at(6, "09:05"))
    assert [r["check"] for r in rows(world)] == found


def test_a_hole_in_the_loaded_chart_is_not_taken_for_not_hit(tmp_path):
    world = bought(tmp_path, *HELD, now=at(4, "08:00"))
    add(world, 5, 95, 97, 94, 96)  # INDmoney has nothing of day 4
    world.go(at(6, "09:00"))
    rescale(world.api, "TEST", CLEANLESS)
    restart(world, at(7, "09:00"))
    for row in rows(world):
        assert row["status"] == "CHECK PRICES" and NOT_HIT not in row["check"], row["check"]


def test_a_hole_before_a_jump_is_not_taken_for_not_hit(tmp_path):
    world = bought(tmp_path, *HELD, now=at(4, "08:00"))
    add(world, 5, 95, 97, 94, 96)
    add(world, 6, 70, 97, 70, 96)  # a jump down, on the day after the unread one
    world.go(at(7, "09:00"))
    for row in rows(world):
        assert NOT_HIT not in row["check"], row["check"]


# 2. A candle in doubt is not kept


@pytest.mark.parametrize("restarted", [False, True])
@pytest.mark.parametrize("hhmm", ["15:46", "16:30"])
def test_a_candle_of_another_scale_is_not_kept(tmp_path, restarted, hhmm):
    world = bought(tmp_path, *HELD, now=at(4, "09:00"))
    add(world, 4, 90, 91, 89, 90)  # a 1:6 bonus: 14% down, no jump
    world.quote("TEST", 90, high=91, low=89, opened=90, prev=90)
    world.go(at(4, "10:00"))
    if restarted:
        world.restart()
        world.round()
    world.go(at(4, hhmm))
    world.go(at(4, "17:00"))
    assert saved(world)["evening"] is None
    api = no_candles(world)
    api.quotes = world.api.quotes
    for now in (at(5, "08:30"), at(5, "10:00")):
        if restarted:
            world.restart()
            world.round()
        world.go(now)
        assert world.groups()["CLOSED"] == {}
        assert all("CANDLE OF 07 Aug MISSING" in r["status"] for r in rows(world))


# 3. A day NSE was closed, missing in the holiday file


def shares(tmp_path, *symbols, day2=100, day3=(100, 110, 92, 93)):
    """Bought on day 2 and held through day 3, which puts the shorter hold up for sale."""
    charts = {}
    for symbol in symbols:
        charts |= candles(day2, day3, symbol=symbol)
    world = World(tmp_path, charts, at(2, "14:00"))
    world.round(*(match(symbol) for symbol in symbols))
    world.go(at(4, "09:00"))
    return world


def quotes_of_yesterday(world, symbols):
    for symbol in symbols:
        world.quote(symbol, 93, high=110, low=92, opened=100)


@pytest.mark.parametrize("symbols", [SYMBOLS, ("TEST",)])
def test_on_the_closed_day_itself_no_sale_is_said_to_be_due(tmp_path, symbols):
    world = shares(tmp_path, *symbols)
    quotes_of_yesterday(world, symbols)
    for hhmm in ("10:00", "15:30", "17:00"):
        world.go(at(4, hhmm))
        assert rows(world)[0]["status"].startswith("SELL AT NEXT OPEN: 15% trail"), hhmm
        assert "If NSE is closed today, add it to nse_holidays.csv." in world.state()["message"]
        assert all("MISSING" not in r["status"] for r in rows(world))


def test_the_morning_after_it_is_said_once(tmp_path):
    world = shares(tmp_path, *SYMBOLS)
    world.go(at(5, "09:05"))
    message = world.state()["message"]
    assert message.count("If NSE was closed, add it to nse_holidays.csv.") == 1
    assert f"No share followed has a daily candle of {CLOSED_DAY}" in message
    for symbol in SYMBOLS:
        shorter, longer = rows(world, symbol)
        assert shorter["status"].startswith("SELL AT NEXT OPEN")
        assert "MISSING" not in shorter["status"] + longer["status"]
    world.quote("TEST", 96.5, high=97, low=96, opened=96.5)
    world.go(at(5, "09:20"))
    assert rows(world)[0]["status"] == (
        "SELL AT NEXT OPEN: 15% trail, opened at 96.50, provisional")


def test_with_a_later_candle_the_day_counts_as_closed(tmp_path):
    world = shares(tmp_path, *SYMBOLS, day3=(100, 110, 99, 105))
    for symbol in SYMBOLS:
        add(world, 5, 105, 106, 104, 105, symbol=symbol)
    world.go(at(6, "09:00"))
    asked = len(world.api.urls)
    for hhmm in ("10:00", "11:00", "12:00", "13:00"):
        world.go(at(6, hhmm))
    assert not any("historical" in url for url in world.api.urls[asked:])  # no request loop
    assert "so it is taken as a day NSE was closed. If NSE was closed, add it" in (
        world.state()["message"])
    for hold in (0, 1):
        view = world.hold(hold)
        assert len(view["portfolio"]["rows"]) == 2
        for row in view["portfolio"]["rows"]:
            assert "MISSING" not in row["status"]
        assert not any("LEFT OUT" in name for name, _ in view["portfolio"]["totals"])
        assert dict(view["portfolio"]["totals"])["OPEN P&L"] == "+10,000.00"
    assert rows(world)[0]["days"] == "3"  # days 3 and 5, and today; the closed day is none


def test_the_scan_is_a_second_witness(tmp_path):
    world = shares(tmp_path, "TEST", day3=(100, 110, 99, 105))
    add(world, 5, 105, 106, 104, 105)
    other = candles(100, (100, 110, 99, 105), symbol="SEEN")[("SEEN", D1)] + [
        d1(5, 105, 106, 104, 105)]
    world.now = at(6, "09:00")
    feed = type("Feed", (), {"_charts": {("SEEN", D1): other},
                             "get_candles": lambda self, company, tf: []})()
    from scanner import report

    world.paper.after_round(
        world.inputs(), report.Scan(world.now, feed, [], [], True, ""))
    world.go()
    assert all("MISSING" not in r["status"] for r in rows(world))


def test_one_share_alone_keeps_the_mark_and_the_message(tmp_path):
    world = shares(tmp_path, "TEST", day3=(100, 110, 99, 105))
    add(world, 5, 105, 106, 104, 105)
    world.go(at(6, "09:00"))
    assert all("CANDLE OF 07 Aug MISSING" in r["status"] for r in rows(world))
    assert "If NSE was closed, add it to nse_holidays.csv." in world.state()["message"]


def test_a_candle_that_one_share_lacks_is_still_missing(tmp_path):
    world = shares(tmp_path, *SYMBOLS, day3=(100, 110, 99, 105))
    add(world, 4, 105, 106, 104, 105, symbol="OTHER")
    add(world, 5, 105, 106, 104, 105)
    add(world, 5, 105, 106, 104, 105, symbol="OTHER")
    world.go(at(6, "09:00"))
    assert all("CANDLE OF 07 Aug MISSING" in r["status"] for r in rows(world))
    assert world.state()["message"] == ""


def test_failed_requests_are_no_sign_of_a_closed_day(tmp_path):
    world = shares(tmp_path, *SYMBOLS, day3=(100, 110, 99, 105))
    for symbol in SYMBOLS:
        add(world, 4, 105, 106, 80, 85, symbol=symbol)
    no_candles(world)
    world.restart()
    world.round()
    world.go(at(5, "09:00"))
    for symbol in SYMBOLS:
        assert all("CANDLE OF 07 Aug MISSING" in r["status"] for r in rows(world, symbol))
    assert "NSE was closed" not in world.state()["message"]
