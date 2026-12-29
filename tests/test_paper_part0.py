"""Part 0 fixes: a stop raised on a day never read, "not hit" without today's price, a jump seen
after a restart between 15:30 and today's candle, and how often the book is written."""

import random
from datetime import date
from decimal import Decimal

import pytest

from helpers import D1, at, d1
from scanner import history
from test_paper import World, bought, candles, match, no_waiting, rescale  # noqa: F401
from test_paper_third import (CLEANLESS, HELD, HIT, NOT_HIT, REFUSED, UNKNOWN, add, given,
                              restart, text)

RAISED = "Stop price 101.00 (raised). Check for a bonus or split. "
FIRST = "Stop price 90.00 (first). Check for a bonus or split. "
EITHER = ("Stop price 90.00 (first), or 101.00 if it was raised before the change. "
          "Check for a bonus or split. ")
NO_PRICE = "No price of today can be had, so a jump of today cannot be seen."


def both(world):
    return [world.port(hold)["TEST"] for hold in (0, 1)]


def unread_day(tmp_path, day4, day5=(99, 100, 95, 96), ratio=CLEANLESS):
    """Day 4 is not read before INDmoney rescales the old prices; `day4` is as it gives it then."""
    world = bought(tmp_path, *HELD, now=at(4, "08:00"))
    rescale(world.api, "TEST", ratio)
    add(world, 4, *day4)
    add(world, 5, *day5)
    restart(world, at(6, "09:00"))
    return world


# A raise on a day never read


@pytest.mark.parametrize("day4, day5, said", [
    # Over 120 in both readings, so the stop is 101. An unread day 5 is "hit" only if it was
    # under it in both.
    ((121, 124, 119, 122), (80, 100, 79, 90), RAISED + HIT),
    ((121, 124, 119, 122), (99, 100, 95, 96), RAISED + UNKNOWN),
    ((121, 124, 119, 122), (105, 108, 103, 106), RAISED + NOT_HIT),
    # Over 120 only if day 4 was rescaled.
    ((95, 103, 94, 100), (99, 100, 95, 96), EITHER + UNKNOWN),
    ((95, 103, 94, 100), (105, 108, 103, 106), EITHER + UNKNOWN),
    # In neither reading.
    ((95, 100, 94, 96), (99, 100, 95, 96), FIRST + NOT_HIT),
    # Under the first stop on a day that was traded after the change for certain.
    ((95, 103, 94, 100), (99, 100, 85, 96), EITHER + UNKNOWN),
])
def test_a_raise_on_a_day_never_read(tmp_path, day4, day5, said):
    world = unread_day(tmp_path, day4, day5)
    found = [row["check"] for row in both(world)]
    assert all(t.startswith(said) for t in found), found
    restart(world, at(6, "09:05"))
    assert [row["check"] for row in both(world)] == found


def test_a_raise_on_a_day_seen_after_the_change(tmp_path):
    world = bought(tmp_path, *HELD, now=at(4, "08:00"))
    rescale(world.api, "TEST", CLEANLESS)
    world.go(at(4, "09:05"))
    add(world, 4, 115, 122, 114, 118)
    add(world, 5, 105, 106, 100, 102)
    world.go(at(6, "09:00"))
    assert all(row["check"].startswith(RAISED + HIT) for row in both(world))


def test_a_stop_reached_before_a_missing_day_stays_hit(tmp_path):
    world = bought(tmp_path, *HELD, now=at(4, "08:00"))
    rescale(world.api, "TEST", CLEANLESS)
    world.go(at(4, "09:05"))
    add(world, 4, 92, 93, 88, 92)
    add(world, 6, 95, 97, 94, 96)  # nothing of day 5
    world.go(at(7, "09:00"))
    assert all(row["check"].startswith(FIRST + HIT) for row in both(world))


# No price of today


def test_not_hit_needs_a_price_of_this_share_today(tmp_path):
    charts_ = candles(*HELD) | candles(*HELD, symbol="OTHER")
    world = World(tmp_path, charts_, at(2, "14:00"))
    world.round(match(), match("OTHER"))
    world.go(at(4, "08:00"))
    rescale(world.api, "TEST", CLEANLESS)
    world.go(at(4, "09:05"))
    add(world, 4, 95, 97, 94, 96)
    world.go(at(5, "09:00"))
    assert all(NOT_HIT in row["check"] for row in both(world))  # before the opening
    world.quote("OTHER", 105, opened=104)
    world.go(at(5, "11:00"))
    assert all(UNKNOWN in row["check"] for row in both(world))
    world.quote("TEST", 95, high=98, low=94, opened=95)
    world.go(at(5, "11:01"))
    assert all(NOT_HIT in row["check"] for row in both(world))
    del world.api.quotes["NSE_1"]
    world.go(at(5, "11:02"))
    assert all(UNKNOWN in row["check"] for row in both(world))


# A jump, seen after a start between 15:30 and today's candle


def jumped_day(tmp_path, quote=True, price=71):
    world = bought(tmp_path, *HELD, now=at(4, "09:00"))
    if quote:
        world.quote("TEST", price, high=price + 1, low=price - 2, opened=price - 1)
    world.go(at(4, "11:00"))
    return world


def quote_requests(world):
    return [url for url in world.api.urls if "quotes" in url]


@pytest.mark.parametrize("hhmm", ["15:31", "15:44"])
def test_a_jump_shows_after_a_restart_after_the_close(tmp_path, hhmm):
    world = jumped_day(tmp_path)
    before = world.saved()
    asked = len(quote_requests(world))
    restart(world, at(4, hhmm))
    for row in both(world):
        assert (row["status"], row["price"], row["price_text"]) == (
            "CHECK PRICES", "105.00", "PRICE OLD, close of 06 Aug 2025")
        assert row["check"].startswith(FIRST + HIT)
    for again in (hhmm, "15:44"):  # from 15:45 the stand-in may ask for a quote too
        world.go(at(4, again))
    assert len(quote_requests(world)) == asked + 1
    assert world.saved() == before


@pytest.mark.parametrize("hhmm", ["15:31", "15:44"])
def test_without_a_price_after_the_restart_the_note_says_so(tmp_path, hhmm):
    world = jumped_day(tmp_path, quote=False)
    restart(world, at(4, hhmm))
    for row in both(world):
        assert (row["status"], row["price_text"]) == (
            "HOLD, PRICE OLD", "PRICE OLD, close of 06 Aug 2025")
        assert NO_PRICE in row["notes"]


def test_an_ended_token_after_the_restart(tmp_path):
    world = jumped_day(tmp_path)
    world.api.answers = [REFUSED] * 500
    restart(world, at(4, "15:35"))
    assert all(NO_PRICE in row["notes"] for row in both(world))


@pytest.mark.parametrize("hhmm", ["15:31", "15:44"])
def test_the_late_quote_decides_nothing_but_the_jump(tmp_path, hhmm):
    world = jumped_day(tmp_path, price=92)  # under the stop by its low, no jump
    restart(world, at(4, hhmm))
    for row in both(world):
        assert (row["status"], row["price"], row["price_text"]) == (
            "HOLD, PRICE OLD", "105.00", "PRICE OLD, close of 06 Aug 2025")
        assert NO_PRICE not in row["notes"]


def test_yesterdays_figures_after_a_restart_are_no_jump(tmp_path):
    world = jumped_day(tmp_path, quote=False)
    world.quote("TEST", 105, high=110, low=99, opened=100, prev=50)
    restart(world, at(4, "15:35"))
    assert all(row["status"] == "HOLD, PRICE OLD" for row in both(world))


def test_no_late_request_on_a_holiday_or_in_an_app_started_before_the_opening(tmp_path):
    world = jumped_day(tmp_path, quote=False)
    asked = len(quote_requests(world))
    world.restart()
    world.round()
    world.go(at(4, "09:00"))
    world.go(at(4, "15:35"))
    assert len(quote_requests(world)) == asked
    world.holidays, world.market_open = {at(4, "09:00").date()}, False
    restart(world, at(4, "15:35"))
    assert len(quote_requests(world)) == asked


def test_a_quote_taken_before_the_candles_still_shows_the_jump(tmp_path):
    world = jumped_day(tmp_path)
    world.restart()
    world.round()
    world.paper.refresh_quotes()
    world.paper.follow()
    assert all(row["status"] == "CHECK PRICES" for row in both(world))


# The book file


def count_saves(monkeypatch):
    saved, real = [], history.save

    def counted(path, data):
        if path.name == "ipo-breakout.json":
            saved.append(1)
        real(path, data)

    monkeypatch.setattr(history, "save", counted)
    return saved


def test_an_hour_of_moving_quotes_writes_the_book_only_for_new_extremes(tmp_path, monkeypatch):
    world = bought(tmp_path, *HELD, now=at(4, "08:00"))
    rescale(world.api, "TEST", CLEANLESS)
    world.go(at(4, "09:05"))
    saved = count_saves(monkeypatch)
    rng = random.Random(1)
    world.quote("TEST", 95, high=98, low=92, opened=95)
    for step in range(240):
        world.quote("TEST", round(rng.uniform(94, 97), 2), high=98, low=92, opened=95)
        world.now = at(4, "11:00").replace(minute=step // 4, second=15 * (step % 4))
        world.paper.refresh_quotes()
    assert len(saved) <= 1, len(saved)
    world.quote("TEST", 89, high=98, low=89, opened=95)  # a new lowest price
    world.go(at(4, "12:00"))
    assert len(saved) == 2
    before = [row["check"] for row in both(world)]
    restart(world, at(4, "12:00"))
    assert [row["check"] for row in both(world)] == before


def test_a_last_price_that_changes_what_would_sell_is_saved(tmp_path, monkeypatch):
    world = bought(tmp_path, *HELD, now=at(4, "08:00"))
    rescale(world.api, "TEST", CLEANLESS)
    world.go(at(4, "09:05"))
    world.quote("TEST", 100, high=108, low=92, opened=95)
    world.go(at(4, "11:00"))
    assert "Another rule" not in text(world)
    world.quote("TEST", 92.5, high=108, low=92, opened=95)  # under the 15% trail of 110
    world.go(at(4, "11:01"))
    assert "Another rule would sell: 15% trail." in text(world)
    before = text(world)
    restart(world, at(4, "11:01"))
    assert text(world) == before


# Random histories with raises: the text, the stop it names, and a restart


def walk(rng):
    """Days 4 on as traded. Closes stay where the 25% trail cannot sell; highs stay under +25%."""
    days, last = {}, 105.0
    for n in range(4, rng.randint(6, 13)):
        opened = round(min(116, max(96, last * (1 + rng.uniform(-0.08, 0.08)))), 2)
        close = round(min(116, max(96, opened * (1 + rng.uniform(-0.08, 0.08)))), 2)
        low = round(min(opened, close) * (1 - rng.uniform(0, 0.1)), 2)
        high = round(min(124, max(opened, close) * (1 + rng.uniform(0, 0.1))), 2)
        days[n] = (opened, high, low, close)
        last = close
    ex = rng.randrange(4, max(days) + 1)
    return days, ex, rng.choice([CLEANLESS, Decimal("0.9273"), Decimal("1.1731")])


def truth(days, now):
    """(whether the stop was hit, the stop) on the prices as traded, up to before `now`."""
    stop = 90
    for n, (_, high, low, _) in sorted(days.items()):
        if n >= now:
            break
        if low <= stop:
            return True, stop
        if high >= 120:
            stop = 101
    return False, stop


@pytest.mark.parametrize("seed", range(60))
def test_random_histories_with_raised_stops(tmp_path, seed):
    rng = random.Random(seed)
    days, ex, ratio = walk(rng)
    looks = sorted(rng.sample(range(4, max(days) + 2), rng.randint(2, max(days) - 2)))
    worlds = [bought(tmp_path / name, *HELD, now=at(4, "08:00")) for name in ("every", "again")]
    old = list(worlds[0].api.charts[("TEST", D1)])
    for now in looks:
        chart = [given(n, c, ex, ratio, now) for n, c in zip((2, 3), [
            (100, 101, 99, 100), (100, 110, 99, 105)])]
        chart += [given(n, days[n], ex, ratio, now) for n in days if n < now]
        for world in worlds:
            world.api.charts[("TEST", D1)] = list(chart) if now >= ex else old + chart[2:]
        worlds[1].restart()
        worlds[1].round()
        for world in worlds:
            world.go(at(now, "09:05"))
        here, there = [
            [world.port(h).get("TEST", {}).get("check") for h in (0, 1)] for world in worlds]
        assert here == there, (seed, now)
        hit, stop = truth(days, now)
        said = here[1]  # the longer hold: its trail sells nothing here
        if said is None:
            continue
        assert not (HIT in said and not hit), (seed, now, said)
        assert not (NOT_HIT in said and hit), (seed, now, said)
        if "if it was raised" not in said:
            assert said.startswith(f"Stop price {stop}.00 ("), (seed, now, stop, said)
