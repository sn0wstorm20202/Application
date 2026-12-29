"""The third round: what a fault put into a copy of the code could still do unnoticed."""

from datetime import date
from decimal import Decimal

import pytest

from helpers import D1, at, d1, m15
from scanner import history, paper
from test_paper import World, bought, candles, match, no_waiting, rescale  # noqa: F401
from test_paper_hardening import REAL_SAVE, full_disk
from test_paper_third import HIT, NOT_HIT, REFUSED, UNKNOWN, price

HELD = (100, (100, 110, 99, 105))  # days 2 and 3: stop 90
NO_RATIO = Decimal("0.8437")


def add(world, n, *prices):
    world.api.charts[("TEST", D1)].append(d1(n, *prices))


def text(world, hold=0):
    return world.port(hold)["TEST"]["check"]


def record(world):
    return world.saved()["trades"]["TEST"]["changed"]


def restart(world, now):
    world.restart()
    world.round()
    world.go(now)


def seen_change(tmp_path, ratio=NO_RATIO):
    """The app sees the change on day 4 at 09:05: nothing is unread."""
    world = bought(tmp_path, *HELD, now=at(4, "08:00"))
    rescale(world.api, "TEST", ratio)
    world.go(at(4, "09:05"))
    return world


def change_again(world):
    rescale(world.api, "TEST", Decimal("0.9"))


# A second change


def test_after_a_second_change_nothing_is_added_and_not_hit_is_not_said(tmp_path):
    world = seen_change(tmp_path)
    add(world, 4, 95, 97, 94, 96)
    world.go(at(5, "09:00"))
    before = record(world)["raw"]
    change_again(world)  # day 4 is given as 84.6 now
    world.go(at(5, "10:00"))
    world.go(at(5, "11:00"))
    world.quote("TEST", 60, high=61, low=59, opened=60)
    world.go(at(5, "11:05"))
    assert record(world)["mixed"] is True and record(world)["raw"] == before
    assert HIT not in text(world)
    restart(world, at(5, "11:06"))
    assert record(world)["mixed"] is True and record(world)["raw"] == before


def test_not_hit_is_not_said_from_the_moment_of_a_second_change(tmp_path):
    world = seen_change(tmp_path)
    add(world, 4, 95, 97, 94, 96)
    world.go(at(5, "09:00"))
    assert NOT_HIT in text(world)
    change_again(world)
    add(world, 5, 90, 91, 89, 90)
    world.go(at(6, "09:00"))
    assert UNKNOWN in text(world)


# How sure a day is


def test_a_quote_of_the_morning_does_not_say_how_the_day_ended(tmp_path):
    world = seen_change(tmp_path)
    world.quote("TEST", 95, high=97, low=94, opened=94)
    world.go(at(4, "11:00"))
    assert NOT_HIT in text(world)
    world.api.answers = [REFUSED] * 500
    world.go(at(4, "11:01"))
    for hhmm in ("15:35", "16:00"):
        world.now = at(4, hhmm)
        assert UNKNOWN in text(world), hhmm


def test_a_past_day_known_from_a_quote_only_is_never_not_hit(tmp_path):
    world = seen_change(tmp_path)
    world.quote("TEST", 95, high=97, low=94, opened=94)
    world.go(at(4, "15:29"))
    world.go(at(5, "09:00"))  # no candle of day 4
    assert UNKNOWN in text(world)


def test_a_stop_seen_by_the_stand_in_is_still_hit_after_a_restart_without_a_token(tmp_path):
    world = seen_change(tmp_path)
    world.quote("TEST", 92, high=93, low=88, opened=92)
    world.go(at(4, "15:45"))
    assert HIT in text(world)
    world.api.answers = [REFUSED] * 500
    restart(world, at(4, "16:00"))
    assert HIT in text(world)


def test_figures_of_the_day_before_are_not_saved_as_today(tmp_path):
    """Day 4 was never read: 88 on the new scale, or 104. The quote at 09:16 still gives it."""
    world = bought(tmp_path, *HELD, now=at(4, "08:00"))
    rescale(world.api, "TEST", NO_RATIO)
    add(world, 4, 92, 93, 88, 92)
    world.go(at(5, "09:05"))
    world.quote("TEST", 92, high=93, low=88, opened=92)
    world.go(at(5, "09:16"))
    assert UNKNOWN in text(world)
    assert [day[0] for day in record(world)["raw"]][-1] == "2025-08-07"


def test_what_the_record_holds_of_a_day(tmp_path):
    quoted = lambda low, whole: paper.Price(
        date(2025, 8, 7), Decimal(95), Decimal(97), Decimal(low), Decimal(96), True, whole)
    start = paper.Changed(date(2025, 8, 7), "", (), None)
    both = paper._merged(paper._merged(start, quoted("88", True)), quoted("94", False))
    assert (both.raw[0].low, both.raw[0].whole) == (Decimal(88), True)
    candle = price("91", 7)
    assert paper._merged(paper._merged(start, candle), quoted("80", True)).raw == (candle,)


@pytest.mark.parametrize("either, ratio, said", [
    ("100", "1.1731", None),  # as traded it may have been 85
    ("105.583", "1.1731", None),  # 90.0034: within what rounding to paise can do
    ("105.7", "1.1731", "not hit"),
    ("91", "0.8437", "not hit"),
])
def test_not_hit_needs_both_readings_and_a_margin(either, ratio, said):
    assert paper._verdict(
        Decimal(90), [], [price(either)], Decimal(ratio), True) == said


def test_buy_day_prices_that_did_not_change_alike_give_no_ratio(tmp_path):
    """One wrong candle of the buy day. Day 4 was never read and is under 90 in no reading that
    the wrong candle allows, but the app cannot know which candle is wrong."""
    world = bought(tmp_path, *HELD, now=at(4, "08:00"))
    world.api.charts[("TEST", D1)][0] = d1(2, 100, 101, 70, 100)
    add(world, 4, 95, 97, 94, 96)
    world.go(at(5, "09:00"))
    assert UNKNOWN in text(world)


def test_another_rule_is_named_beside_cannot_tell(tmp_path):
    world = bought(tmp_path, *HELD, now=at(4, "08:00"))
    rescale(world.api, "TEST", NO_RATIO)
    add(world, 4, 92, 93, 88, 92)  # cannot tell
    world.go(at(5, "09:05"))
    add(world, 5, 120, 160, 119, 155)  # both targets
    world.go(at(6, "09:00"))
    assert UNKNOWN in text(world) and "Another rule would sell: targets." in text(world)


# Nothing from before the change: the first load after the buy already does not fit


def first_load_unfit(tmp_path, hhmm="09:15", high=103, low=98, bar=(100, 101, 99, 100)):
    world = World(tmp_path, candles(bar), at(2, "12:00"))
    world.round(match(hhmm=hhmm), intraday=[m15(2, hhmm, 100, high, low, 101)])
    rescale(world.api, "TEST", NO_RATIO)
    world.go(at(3, "09:00"))
    restart(world, at(3, "09:05"))
    return world


def test_without_the_days_before_the_stop_is_called_unknown(tmp_path):
    world = first_load_unfit(tmp_path, high=121)  # raised on the buy day
    assert text(world).startswith("Stop price 101.00 (raised).")  # the scan saw 121
    assert NOT_HIT not in text(world)


def test_a_buy_at_the_open_whose_day_the_scan_saw(tmp_path):
    """The buy day given again reads 83.5, under the stop, but the scan saw 98."""
    world = first_load_unfit(tmp_path)
    assert HIT not in text(world) and NOT_HIT in text(world)


def test_a_low_before_the_buy_is_no_hit_when_nothing_is_known_from_before(tmp_path):
    world = first_load_unfit(tmp_path, hhmm="11:15", bar=(99, 103, 60, 101))
    assert HIT not in text(world)


def test_without_the_days_before_and_without_the_scan_nothing_is_certain(tmp_path):
    world = World(tmp_path, candles((100, 101, 99, 100)), at(2, "12:00"))
    world.round(match())  # the scan held no intraday candle
    rescale(world.api, "TEST", NO_RATIO)
    world.go(at(3, "09:00"))
    restart(world, at(3, "09:05"))
    assert "a raised stop is not known" in text(world) and NOT_HIT not in text(world)


def test_not_hit_is_not_said_in_the_minute_of_a_second_change(tmp_path):
    """Every day so far is there, so only the second change itself leaves the app unsure."""
    world = seen_change(tmp_path)
    add(world, 4, 95, 97, 94, 96)
    world.go(at(5, "00:05"))
    change_again(world)
    world.go(at(5, "09:00"))
    assert record(world)["mixed"] is True and UNKNOWN in text(world)


# The record through a restart


def test_the_check_stays_without_kept_files_and_without_a_token(tmp_path):
    world = seen_change(tmp_path)
    add(world, 4, 95, 97, 94, 96)
    world.go(at(5, "09:00"))
    before = text(world)
    for path in (world.folder / "paper" / "candles").glob("*.json"):
        path.unlink()
    world.api.answers = [REFUSED] * 500
    restart(world, at(5, "09:05"))
    assert world.port()["TEST"]["status"] == "CHECK PRICES"
    assert text(world).split(". ")[0] == before.split(". ")[0]


def test_a_mark_of_the_record_that_is_no_mark_is_damaged(tmp_path):
    world = seen_change(tmp_path)
    data = history.load(world.path())
    data["trades"]["TEST"]["changed"]["mixed"] = "no"
    history.save(world.path(), data)
    before = world.path().read_bytes()
    restart(world, at(5, "09:00"))
    assert "is damaged" in world.state()["error"] and world.path().read_bytes() == before


def test_a_sale_read_in_time_is_closed_even_if_it_could_not_be_saved(tmp_path, monkeypatch):
    world = bought(tmp_path, *HELD, now=at(4, "08:00"))
    add(world, 4, 105, 106, 80, 85)
    monkeypatch.setattr(history, "save", full_disk)
    world.go(at(5, "09:00"))
    monkeypatch.setattr(history, "save", REAL_SAVE)
    assert world.groups()["CLOSED"]["TEST"]["status"] == "CLOSED"
