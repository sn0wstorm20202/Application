"""The Part 0 fixes: what a fault put into a copy of the code could still do unnoticed, and one
defect that FAILS on the code as it was tested; see .pipeline/test-results-4.md."""

from datetime import timedelta

from helpers import at
from test_paper import bought, no_waiting, rescale  # noqa: F401
from test_paper_third import CLEANLESS, HELD, HIT, NOT_HIT, REFUSED, add, restart, text


def seen_change(tmp_path):
    world = bought(tmp_path, *HELD, now=at(4, "08:00"))
    rescale(world.api, "TEST", CLEANLESS)
    world.go(at(4, "09:05"))
    return world


def test_a_certain_day_far_under_every_possible_stop_is_hit(tmp_path):
    """FAILS. Day 4 was not read before the change, so the stop is 90 or 101. Day 5, seen as it
    was traded, falls to 70: under both."""
    world = bought(tmp_path, *HELD, now=at(4, "08:00"))
    rescale(world.api, "TEST", CLEANLESS)
    add(world, 4, 95, 103, 94, 100)
    world.go(at(5, "09:05"))
    add(world, 5, 72, 75, 70, 71)
    world.go(at(6, "09:00"))
    for hold in (0, 1):
        assert HIT in text(world, hold), text(world, hold)


def test_no_not_hit_in_market_hours_before_a_quote_of_today(tmp_path):
    world = seen_change(tmp_path)
    world.restart()
    world.round()
    world.now = at(4, "11:00")
    world.paper.follow()  # no quote refresh yet
    assert NOT_HIT not in text(world)


def test_the_request_after_the_close_is_made_once(tmp_path):
    world = bought(tmp_path, *HELD, now=at(4, "08:00"))  # no quote of TEST to be had
    restart(world, at(4, "15:33"))
    asked = sum("quotes" in url for url in world.api.urls)
    assert asked == 1
    for number in range(1, 12):
        world.now = at(4, "15:33") + timedelta(seconds=61 * number)
        world.paper.refresh_quotes()
    assert sum("quotes" in url for url in world.api.urls) == asked


def test_the_late_quote_leaves_no_doubt_about_another_close_of_yesterday(tmp_path):
    world = bought(tmp_path, *HELD, now=at(4, "08:00"))
    world.quote("TEST", 95, high=96, low=94, opened=95, prev=95)  # saved close: 105
    restart(world, at(4, "15:33"))
    notes = world.port()["TEST"]["notes"]
    assert not any("different scales" in note for note in notes), notes
    add(world, 4, 95, 96, 94, 95)
    world.go(at(4, "15:45"))
    assert world.port()["TEST"]["price_text"].startswith("CLOSE of ")


def test_a_price_back_inside_the_range_that_would_sell_is_saved(tmp_path):
    """Same high and low as saved, but the last price is now under the trail level."""
    world = seen_change(tmp_path)
    world.quote("TEST", 115, high=118, low=96, opened=100)
    world.go(at(4, "11:00"))
    world.quote("TEST", 96, high=118, low=96, opened=100)
    world.go(at(4, "11:01"))
    before = text(world)
    assert world.saved()["trades"]["TEST"]["changed"]["raw"][-1][4] == "96"
    world.api.answers = [REFUSED] * 100
    restart(world, at(4, "11:02"))
    assert ("Another rule would sell" in text(world)) == ("Another rule would sell" in before)
