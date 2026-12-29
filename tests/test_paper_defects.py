"""Ways in which the paper trades mislead someone who trades by them. Each of these FAILS on the
code as it was tested; see .pipeline/test-results.md. They describe what should happen."""

import json
import shutil
from datetime import timedelta

import pytest

from helpers import D1, at, d1, m15
from test_paper import World, bought, candles, match, no_waiting  # noqa: F401
from test_paper_web import page, two_states

REFUSED = (403, json.dumps({"message": "no"}).encode())


@pytest.mark.parametrize("hhmm", ["15:31", "16:00", "16:29"])
def test_a_price_from_the_morning_is_old_after_the_close(tmp_path, hhmm):
    """The token ended at 10:00. The user: "If the token has ended or a price is missing, keep the
    last known price, show its time and say PRICE OLD"."""
    world = bought(tmp_path, 100, (100, 110, 99, 105), now=at(4, "09:30"))
    world.quote("TEST", 104, high=106, low=103, opened=105)
    world.go(at(4, "10:00"))
    world.api.answers = [REFUSED] * 500
    world.go(at(4, "10:01"))
    world.go(at(4, hhmm))
    row = world.port()["TEST"]
    assert row["price_old"] and row["price_text"].startswith("PRICE OLD"), row["price_text"]


def test_a_quote_is_not_shown_as_the_close_when_the_chart_request_fails(tmp_path):
    """At 15:45 the request for the daily candle fails once. The quote stands in for it, is never
    replaced that day, and can say SELL AT NEXT OPEN although the share closed above the level."""
    world = bought(tmp_path, 100, (100, 110, 99, 105), now=at(4, "08:00"))
    world.api.charts[("TEST", D1)].append(d1(4, 105, 106, 101, 104))  # closed at 104: held
    world.quote("TEST", 93, high=106, low=92, opened=105)
    api = world.api

    def no_daily_chart(url, token):
        if "historical/1day" in url:
            return 500, b"{}"
        return api(url, token)

    no_daily_chart.nse, no_daily_chart.urls = api.nse, api.urls
    world.api = no_daily_chart
    world.restart()
    world.round()
    world.go(at(4, "15:45"))
    world.api = api  # INDmoney answers again
    world.paper._make_feed = world.new()._make_feed
    world.go(at(4, "18:00"))
    row = world.port()["TEST"]
    assert not row["status"].startswith("SELL AT NEXT OPEN"), (row["status"], row["price_text"])


def test_a_candle_corrected_the_next_morning_leaves_no_sale_behind(tmp_path):
    """Just after midnight the last day's candle shows a low below the stop. By 09:00 INDmoney has
    corrected it. The sale was already saved for good."""
    world = bought(tmp_path, 100, (100, 110, 99, 105), now=at(4, "08:00"))
    world.api.charts[("TEST", D1)].append(d1(4, 105, 106, 89, 104))
    world.go(at(5, "00:00") + timedelta(seconds=30))
    world.api.charts[("TEST", D1)][-1] = d1(4, 105, 106, 101, 104)
    world.go(at(5, "09:30"))
    world.go(at(6, "09:30"))
    assert world.saved()["trades"]["TEST"]["closed"] == {}


def test_a_low_before_the_buy_never_sells_when_the_intraday_candles_are_gone(tmp_path):
    """Bought at 11:15 after a morning low of 85. The next day INDmoney gives no 15-minute candle of
    the buy day, and the whole day's low closes the trade for good."""
    world = World(tmp_path, candles((99, 103, 85, 101)), at(2, "11:30"))
    world.round(match(hhmm="11:15"), intraday=[m15(2, "11:15", 100, 103, 98, 101)])
    world.go()
    world.go(at(3, "08:00"))
    assert world.saved()["trades"]["TEST"]["closed"] == {}


def test_a_stop_touched_today_stays_when_a_later_round_has_no_candles(tmp_path):
    world = World(tmp_path, candles(100), at(2, "10:00"))
    world.round(match(hhmm="09:30"), intraday=[m15(2, "09:30", 100, 103, 89, 101)])
    world.quote("TEST", 101, high=140, low=80, opened=99)
    world.go()
    assert world.port()["TEST"]["status"] == "STOP TOUCHED TODAY, provisional"
    world.round(match(hhmm="09:30"), intraday=[])  # this company's candle request failed
    world.go(at(2, "10:01"))
    assert world.port()["TEST"]["status"] == "STOP TOUCHED TODAY, provisional"


@pytest.mark.skipif(not shutil.which("node"), reason="Node.js is needed to run the page script")
def test_a_refused_add_does_not_hide_later_messages(tmp_path):
    first, _ = two_states(tmp_path)
    later = "INDmoney refused the access token."
    seen = page(first, refuse=True, message_later=later)
    assert later in seen["after_refused_add"]["text"]
