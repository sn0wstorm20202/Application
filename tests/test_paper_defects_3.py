"""Defects found when the third round was tested. Each FAILS on the code as it was tested; see
.pipeline/test-results.md. They describe what should happen."""

from decimal import Decimal

from helpers import D1, at, d1
from test_paper import World, bought, candles, match, no_waiting, rescale  # noqa: F401

HELD = (100, (100, 110, 99, 105))  # days 2 and 3: stop 90
NO_RATIO = Decimal("0.8437")


def raised_on_a_day_never_read(tmp_path):
    """Day 4 reaches +22%, so the stop is 101 from day 5 on. The app last ran before day 4 was
    over and next after INDmoney had rescaled the old prices."""
    world = bought(tmp_path, *HELD, now=at(4, "08:00"))
    world.api.charts[("TEST", D1)].append(d1(4, 112, 122, 111, 118))
    rescale(world.api, "TEST", NO_RATIO)
    world.api.charts[("TEST", D1)].append(d1(5, 99, 100, 95, 96))
    world.restart()
    world.round()
    world.go(at(6, "09:00"))
    return [world.port(hold)["TEST"]["check"] for hold in (0, 1)]


def test_a_stop_raised_on_a_day_never_read_is_not_called_not_hit(tmp_path):
    """The price fell to 95, under the raised stop of 101. The row says "was not hit"."""
    for text in raised_on_a_day_never_read(tmp_path):
        assert "your stop was not hit" not in text, text


def test_the_first_stop_is_not_given_after_a_raise_on_a_day_never_read(tmp_path):
    """The row says "Stop price 90.00 (first)" with no doubt about it."""
    for text in raised_on_a_day_never_read(tmp_path):
        assert not text.startswith("Stop price 90.00 (first)."), text


def test_a_share_without_a_quote_today_is_not_called_not_hit(tmp_path):
    """The market is open and the quote answer has the other share only. Today's price of this one
    is not known, as the row's own PRICE OLD says."""
    charts_ = candles(*HELD) | candles(*HELD, symbol="OTHER")
    world = World(tmp_path, charts_, at(2, "14:00"))
    world.round(match(), match("OTHER"))
    world.go(at(4, "08:00"))
    rescale(world.api, "TEST", NO_RATIO)
    world.go(at(4, "09:05"))
    world.api.charts[("TEST", D1)].append(d1(4, 95, 97, 94, 96))
    world.go(at(5, "09:00"))
    world.quote("OTHER", 105, opened=104)
    world.go(at(5, "11:00"))
    row = world.port()["TEST"]
    assert row["price_old"]
    assert "your stop was not hit" not in row["check"], row["check"]
