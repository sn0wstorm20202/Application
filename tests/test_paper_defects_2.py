"""Defects found when the second round was tested. Each FAILS on the code as it was tested; see
.pipeline/test-results.md. They describe what should happen."""

from decimal import Decimal

import pytest

from helpers import D1, at, d1
from test_paper import bought, no_waiting, rescale  # noqa: F401

REFUSED = (403, b'{"message": "no"}')


def restarted(world, now):
    world.restart()
    world.round()
    world.go(now)
    return world.port()["TEST"]["check"]


def test_after_a_restart_a_stop_hit_since_the_change_is_still_hit(tmp_path):
    """Old prices changed by no clear ratio. On day 4 the share fell to 70, far under the stop of
    90. The running app says "was hit"; the same app started again says "was not hit"."""
    world = bought(tmp_path, 100, (100, 110, 99, 105), now=at(4, "09:00"))
    rescale(world.api, "TEST", Decimal("0.8437"))
    world.api.charts[("TEST", D1)] += [d1(4, 88, 89, 70, 86), d1(5, 95, 99, 94, 98)]
    world.go(at(6, "09:00"))
    assert "your stop was hit" in world.port()["TEST"]["check"]
    text = restarted(world, at(6, "09:05"))
    assert "your stop was not hit" not in text, text


def test_after_a_restart_a_raised_stop_is_not_called_not_hit(tmp_path):
    """The stop was raised to 101 and the share is at 95. After a restart the text gives 90 and
    says "was not hit"."""
    world = bought(tmp_path, 100, (101, 121, 100.5, 118), now=at(4, "09:00"))
    rescale(world.api, "TEST", Decimal("0.8437"))
    world.api.charts[("TEST", D1)].append(d1(4, 99, 100, 95, 96))
    world.go(at(5, "09:00"))
    assert "Stop price 101.00 (raised)" in world.port()["TEST"]["check"]
    text = restarted(world, at(5, "09:05"))
    assert "your stop was not hit" not in text, text


def test_days_rescaled_before_the_app_saw_them_are_not_a_hit(tmp_path):
    """The app did not run on days 4 and 5, when the share never traded under 105. INDmoney has
    since rescaled them by 0.8437, to 88.6, and the text says the stop of 90 was hit."""
    world = bought(tmp_path, 100, (108, 112, 106, 110), now=at(4, "09:00"))
    world.api.charts[("TEST", D1)] += [d1(4, 110, 112, 105, 110), d1(5, 110, 111, 105, 109)]
    rescale(world.api, "TEST", Decimal("0.8437"))
    world.api.charts[("TEST", D1)].append(d1(6, 95, 97, 94, 96))
    text = restarted(world, at(7, "09:00"))
    assert "your stop was hit" not in text, text


@pytest.mark.parametrize("hhmm", ["15:31", "16:29"])
def test_yesterdays_close_is_old_after_the_close_with_an_ended_token(tmp_path, hhmm):
    """The token ended at 07:00, so no price of today was ever had. Until 15:30 the row says PRICE
    OLD, and from 16:30 again; between them it says CLOSE of yesterday."""
    world = bought(tmp_path, 100, (100, 110, 99, 105), now=at(4, "07:05"))
    world.api.answers = [REFUSED] * 2000
    world.go(at(4, "12:00"))
    assert world.port()["TEST"]["price_old"]
    world.go(at(4, hhmm))
    found = world.port()["TEST"]
    assert found["price_old"], found["price_text"]
