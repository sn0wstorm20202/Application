"""The second round of fixes: what a fault put into a copy of the code could still do unnoticed, and
catching up with candles that are corrected in the morning and prices that jump."""

import random
from datetime import datetime, time, timedelta
from decimal import Decimal

import pytest

from helpers import D1, M15, at, d1, day, m15
from scanner import history
from test_paper import World, bought, candles, match, no_waiting, rescale  # noqa: F401
from test_paper_hardening import REAL_SAVE, full_disk

NOT_HIT = "If there is none, your stop was not hit."
HIT = "If there is none, your stop was hit."
HELD = (100, (100, 110, 99, 105))  # days 2 and 3: stop 90


def add(world, n, *prices):
    world.api.charts[("TEST", D1)].append(d1(n, *prices))


def row(world, hold=0):
    return world.port(hold)["TEST"]


def closed(world):
    return world.saved()["trades"]["TEST"]["closed"]


def unclean(world):
    """INDmoney changes every old price by something that is no split or bonus."""
    rescale(world.api, "TEST", Decimal("0.8437"))


# The buy day, at a time at which a sale can be saved


def test_a_low_before_the_buy_is_not_saved_after_0900_either(tmp_path):
    """The first round's test of this looks at 08:00, when no sale of yesterday is saved anyway."""
    world = World(tmp_path, candles((99, 103, 85, 101)), at(2, "11:30"))
    world.round(match(hhmm="11:15"), intraday=[m15(2, "11:15", 100, 103, 98, 101)])
    world.go()
    world.go(at(3, "09:00"))
    assert closed(world) == {} and world.groups()["CLOSED"] == {}


def test_a_late_trade_added_by_hand_keeps_what_the_scan_saw(tmp_path):
    world = World(tmp_path, candles(100, symbol="LATE"), at(2, "11:00"))
    world.round(match("LATE", breakout_day=11, hhmm="09:30"),
                intraday=[m15(2, "09:30", 100, 103, 98, 101)])
    assert world.paper.add(1, "LATE") == ""
    assert world.saved()["trades"]["LATE"]["after_buy"] == ["103", "98"]


# Reading again


def test_a_kept_file_without_the_time_it_was_read_is_read_again(tmp_path):
    world = bought(tmp_path, *HELD, now=at(4, "08:00"))
    add(world, 4, 105, 106, 101, 104)
    world.go(at(5, "00:05"))
    for path in (world.folder / "paper" / "candles").glob("*.json"):
        kept = history.load(path)
        kept.pop("checked", None)
        history.save(path, kept)
    world.api.charts[("TEST", D1)][-1] = d1(4, 105, 106, 89, 104)  # corrected: the stop was hit
    world.restart()
    world.round()
    world.go(at(5, "09:05"))
    assert closed(world)["Shorter hold"]["reason"] == "stop"


@pytest.mark.parametrize("wrong", [(100, 101, 84, 85), (100, 130, 99, 100)])
def test_a_wrong_buy_day_candle_of_the_night_is_forgotten(tmp_path, wrong):
    world = bought(tmp_path, wrong, now=at(3, "00:05"))
    world.api.charts[("TEST", D1)][0] = d1(2, 100, 101, 99, 100)
    world.go(at(3, "09:00"))
    assert not row(world)["status"].startswith("CHECK PRICES")


def test_a_sale_read_in_time_is_saved_from_the_kept_files(tmp_path, monkeypatch):
    """The disk was full at 09:00. After a restart without a token the sale is saved all the same."""
    world = bought(tmp_path, *HELD, now=at(4, "08:00"))
    add(world, 4, 105, 106, 80, 85)
    monkeypatch.setattr(history, "save", full_disk)
    world.go(at(5, "09:00"))
    monkeypatch.setattr(history, "save", REAL_SAVE)
    world.api.answers = [(403, b'{"message": "no"}')] * 100
    world.restart()
    world.round()
    world.go(at(5, "09:30"))
    assert closed(world)["Shorter hold"]["reason"] == "stop"


def test_old_prices_in_doubt_are_not_asked_for_at_every_pass(tmp_path):
    world = bought(tmp_path, *HELD, now=at(4, "08:00"))
    unclean(world)
    world.go(at(4, "08:30"))
    world.go(at(5, "09:00"))
    asked = len(world.api.urls)
    for minute in ("09:01", "09:02", "09:30"):
        world.now = at(5, minute)
        world.paper.follow()
    assert len(world.api.urls) == asked


# The quote that stands in


def test_a_row_of_today_that_cannot_be_used_does_not_bring_the_quote(tmp_path):
    world = bought(tmp_path, *HELD, now=at(4, "08:00"))
    add(world, 4, 105, 106, 101, 104)
    stamp = int(at(4, "09:15").timestamp())
    world.api.edit = lambda rows: [
        {**r, "o": 0} if r["ts"] == stamp else r for r in rows]
    world.quote("TEST", 93, high=106, low=92, opened=105)
    world.go(at(4, "15:45"))
    assert "LAST QUOTE" not in row(world)["price_text"]


def test_yesterdays_figures_never_stand_in(tmp_path):
    """A holiday that the file does not know: the quote still gives day 3."""
    world = bought(tmp_path, *HELD, now=at(4, "08:00"))
    world.quote("TEST", 105, high=110, low=99, opened=100)
    world.go(at(4, "15:45"))
    assert "LAST QUOTE" not in row(world)["price_text"]


def test_a_stand_in_is_gone_the_next_day(tmp_path):
    world = bought(tmp_path, *HELD, now=at(4, "08:00"))
    world.quote("TEST", 89, high=106, low=88, opened=104)
    world.go(at(4, "15:45"))
    assert "LAST QUOTE" in row(world)["price_text"]
    world.now = at(5, "15:50")
    assert "LAST QUOTE" not in row(world)["price_text"]
    assert "STOP TOUCHED" not in row(world)["status"]


def test_a_stand_in_on_the_buy_day_counts_nothing_from_before_the_buy(tmp_path):
    world = World(tmp_path, candles(), at(2, "14:00"))
    world.api.charts[("TEST", D1)] = []
    world.api.symbols = ["TEST"]
    world.api.rows = ["NSE,E,1,TEST,EQ"]
    world.round(match(hhmm="11:15"), intraday=[m15(2, "11:15", 100, 103, 98, 101)])
    world.quote("TEST", 101, high=103, low=80, opened=99)  # 80 was before the buy
    world.go(at(2, "15:45"))
    assert "LAST QUOTE" in row(world)["price_text"]
    assert "STOP TOUCHED" not in row(world)["status"]


def test_a_jump_that_only_the_stand_in_shows(tmp_path):
    world = bought(tmp_path, *HELD, now=at(4, "08:00"))
    world.quote("TEST", 71, high=72, low=70, opened=71)
    world.go(at(4, "15:45"))
    assert row(world)["status"] == "CHECK PRICES" and HIT in row(world)["check"]


# The 18% rule


def test_after_a_jump_in_the_quote_the_official_candle_is_used(tmp_path):
    world = bought(tmp_path, *HELD, now=at(4, "09:00"))
    world.quote("TEST", 81, high=82, low=79, opened=80)
    world.go(at(4, "11:00"))
    add(world, 4, 80, 82, 79, 81)
    world.go(at(4, "15:45"))
    found = row(world)
    assert (found["status"], found["price"], found["price_text"]) == (
        "CHECK PRICES", "81.00", "CLOSE of 07 Aug 2025")
    assert HIT in found["check"] and "Provisional" not in found["check"]


def test_another_close_of_yesterday_keeps_todays_candle_out(tmp_path):
    world = bought(tmp_path, *HELD, now=at(4, "09:00"))
    world.quote("TEST", 95, high=96, low=94, opened=95, prev=95)  # saved: 105
    world.go(at(4, "11:00"))
    add(world, 4, 95, 96, 85, 86)
    world.go(at(4, "15:45"))
    assert world.groups()["CLOSED"] == {} and row(world)["price_text"].endswith("of 06 Aug 2025")


def test_an_old_fall_of_20_per_cent_is_noted(tmp_path):
    bars = [100, (100, 101, 99, 100), (80, 85, 79, 84)] + [(84, 85, 83, 84)] * 12
    world = bought(tmp_path, *bars[:2], stop="70")
    world.api.charts[("TEST", D1)] += candles(*bars[2:], first=4)[("TEST", D1)]
    world.go(at(17, "09:00"))
    notes = row(world, hold=1)["notes"]  # the 25% trail still holds it
    assert any("Price jumped -20% overnight" in note for note in notes), notes


# The text at CHECK PRICES


def test_old_prices_that_changed_count_only_from_the_change_on(tmp_path):
    """The buy day's low is 83 on the new scale, but it was 99 when it was traded."""
    world = bought(tmp_path, *HELD, now=at(4, "08:00"))
    unclean(world)
    add(world, 4, 95, 97, 94, 96)
    world.go(at(5, "09:00"))
    assert NOT_HIT in row(world)["check"]


def test_every_day_since_the_change_counts(tmp_path):
    world = bought(tmp_path, *HELD, now=at(4, "08:00"))
    unclean(world)
    world.go(at(4, "09:05"))  # seen now, so the days from here on are certain
    add(world, 4, 92, 93, 88, 92)
    add(world, 5, 95, 97, 94, 96)
    world.go(at(6, "09:00"))
    assert HIT in row(world)["check"]


@pytest.mark.parametrize("low, said", [(89, HIT), (91, NOT_HIT)])
def test_todays_candle_counts_when_old_prices_changed(tmp_path, low, said):
    world = bought(tmp_path, *HELD, now=at(4, "08:00"))
    unclean(world)
    world.go(at(4, "09:05"))
    add(world, 4, 92, 93, low, 92)
    world.go(at(4, "15:45"))
    assert said in row(world)["check"] and "Provisional" not in row(world)["check"]


def test_the_candle_of_today_replaces_the_quote_in_the_text(tmp_path):
    world = bought(tmp_path, *HELD, now=at(4, "08:00"))
    unclean(world)
    world.go(at(4, "09:05"))
    world.quote("TEST", 92, high=93, low=89, opened=92)
    world.go(at(4, "11:00"))
    assert HIT in row(world)["check"] and "Provisional" in row(world)["check"]
    add(world, 4, 92, 93, 91, 92)
    world.go(at(4, "15:45"))
    assert NOT_HIT in row(world)["check"]


def test_a_low_before_the_buy_is_not_a_hit_after_a_restart(tmp_path):
    world = World(tmp_path, candles((99, 103, 85, 101)), at(2, "11:30"))
    world.round(match(hhmm="11:15"), intraday=[m15(2, "11:15", 100, 103, 98, 101)])
    world.go()
    unclean(world)
    world.restart()
    world.round()
    world.go(at(3, "09:00"))
    assert NOT_HIT in row(world)["check"]


# Catching up, with candles of the night that are corrected and prices that jump


def walk(rng, count):
    last, bars = 100.0, []
    for number in range(count):
        gap = rng.uniform(-0.02, 0.025)
        if number > 1 and rng.random() < 0.05:
            gap = rng.choice([rng.uniform(-0.45, -0.18), rng.uniform(-0.17, -0.12),
                              rng.uniform(0.36, 0.6)])
        opened = round(last * (1 + gap), 2) if number else 100.0
        close = round(opened * (1 + rng.uniform(-0.04, 0.05)), 2)
        high = round(max(opened, close) * (1 + rng.uniform(0, 0.02)), 2)
        low = round(min(opened, close) * (1 - rng.uniform(0, 0.02)), 2)
        bars.append((opened, high, low, close))
        last = close
    bars[0] = (100, 103, 99, 101)
    return bars


def wrong(rng, bar):
    opened, high, low, close = bar
    which = rng.choice(["low", "close", "high"])
    if which == "low":
        return opened, high, round(low * 0.85, 2), close
    if which == "high":
        return opened, round(high * 1.3, 2), low, close
    other = round(close * rng.choice([0.85, 1.12]), 2)
    return opened, max(high, other), min(low, other), other


def put(world, number, bar):
    chart = world.api.charts[("TEST", D1)]
    chart[:] = sorted([c for c in chart if c.start.date() != day(number)] + [d1(number, *bar)],
                      key=lambda c: c.start)


def check_saved(world):
    """Nothing is saved as sold before 09:00 of the day after the sale."""
    for hold in closed(world).values():
        sold = datetime.fromisoformat(hold["day"]).date()
        assert world.now >= datetime.combine(
            sold + timedelta(days=1), time(9), world.now.tzinfo), (hold["day"], world.now)


def seen(world):
    holds = []
    for hold in (0, 1):
        port = {s: {**r, "notes": None} for s, r in world.port(hold).items()}
        done = {s: (r["pnl"], r["exit"]) for s, r in world.groups(hold)["CLOSED"].items()}
        holds.append((port, done))
    return holds, {n: (c["reason"], c["day"], c["sales"]) for n, c in closed(world).items()}


@pytest.mark.parametrize("seed", [4, 43, 84, 95, 125, 127])
def test_corrections_and_jumps_give_the_same_as_one_look_at_the_end(tmp_path, seed):
    rng = random.Random(seed)
    bars = walk(rng, rng.randint(12, 45))
    every, late = [bought(tmp_path / name, bars[0]) for name in ("every", "late")]
    for k in range(1, len(bars)):
        number = 2 + k
        put(every, number, wrong(rng, bars[k]) if rng.random() < 0.3 else bars[k])
        every.go(at(number, "15:45"))
        check_saved(every)
        if (day(number + 1) - day(number)).days > 1:
            put(every, number, bars[k])  # corrected on the next calendar morning
        every.go(at(number + 1, "00:05"))
        check_saved(every)
        put(every, number, bars[k])
        put(late, number, bars[k])
        every.go(at(number + 1, "09:05"))
        check_saved(every)
    for world in (every, late):
        world.now = at(2 + len(bars), "09:30")
    late.restart()
    for world in (every, late):
        world.round()
        world.go()
    assert seen(late) == seen(every)
