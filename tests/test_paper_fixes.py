"""The fixes of the second round: the quote that stands in, candles read again after 09:00, the buy
day, the 18% rule, the text at CHECK PRICES and the words for a level."""

import json
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal

import pytest

from helpers import D1, H1, M15, at, d1, m15
from scanner import backtest, history, paper
from test_paper import World, bought, candles, match, no_waiting, rescale  # noqa: F401
from test_paper_web import monitor, two_states

SHORT_NAME, LONG_NAME = "Shorter hold", "Longer hold"
HELD = (100, (100, 110, 99, 105))  # days 2 and 3: stop 90, trail level 93.50


def daily_urls(world, since=0):
    return [url for url in world.api.urls[since:] if "historical/1day" in url]


def add_day(world, n, *prices, symbol="TEST"):
    world.api.charts[(symbol, D1)].append(d1(n, *prices))


def row(world, symbol="TEST", hold=0):
    return world.port(hold)[symbol]


def closed(world, symbol="TEST"):
    return world.saved()["trades"][symbol]["closed"]


# A: the quote stands in


def stood_in(tmp_path, price=60, high=106, low=59, opened=104):
    """Day 4 has no candle on the chart; the quote says far under stop and trail."""
    world = bought(tmp_path, *HELD, now=at(4, "08:00"))
    world.quote("TEST", price, high=high, low=low, opened=opened)
    world.go(at(4, "15:45"))
    return world


def test_a_quote_that_stands_in_sells_nothing(tmp_path):
    world = stood_in(tmp_path, price=89, low=88)
    found = row(world)
    assert found["status"] == "STOP TOUCHED TODAY, provisional (live quote)"
    assert found["price_text"] == (
        "LAST QUOTE of 07 Aug 2025, provisional, official close awaited")
    assert (found["price"], found["price_old"], found["days"]) == ("89.00", False, "2")
    assert any("decide nothing" in note for note in found["notes"])
    assert world.groups()["CLOSED"] == {} and closed(world) == {}


def test_the_official_candle_replaces_the_quote(tmp_path):
    world = stood_in(tmp_path, price=93, low=92)
    asked = len(world.api.urls)
    world.go(at(4, "15:59"))
    assert daily_urls(world, asked) == []
    world.go(at(4, "16:00"))
    assert len(daily_urls(world, asked)) >= 1
    assert row(world)["status"].endswith("provisional (live quote)")
    add_day(world, 4, 105, 106, 101, 104)
    world.go(at(4, "16:15"))
    found = row(world)
    assert (found["price_text"], found["status"]) == ("CLOSE of 07 Aug 2025", "HOLD")


def test_a_failed_request_keeps_the_stand_in(tmp_path):
    world = stood_in(tmp_path, price=104, low=101)
    api = world.api

    def failing(url, token):
        return (500, b"{}") if "historical/1day" in url else api(url, token)

    failing.nse, failing.urls = api.nse, api.urls
    world.api = failing
    world.go(at(4, "16:00"))
    assert row(world)["price_text"].startswith("LAST QUOTE")


def test_one_share_fails_while_others_of_the_batch_are_served(tmp_path):
    charts_ = candles(*HELD) | candles(*HELD, symbol="OTHER") | candles(*HELD, symbol="BAD")
    world = World(tmp_path, charts_, at(2, "14:00"))
    world.round(match(), match("OTHER"), match("BAD"))
    world.go(at(4, "08:00"))
    add_day(world, 4, 105, 108, 104, 107)
    world.api.unserved = {"BAD"}
    for symbol in ("TEST", "OTHER", "BAD"):
        world.quote(symbol, 103, high=108, low=102, opened=105)
    world.go(at(4, "15:45"))
    assert row(world)["price"] == "107.00"
    assert row(world, "OTHER")["price_text"].startswith("LAST QUOTE")
    assert row(world, "BAD")["price_text"] == "PRICE OLD, close of 06 Aug 2025"


@pytest.mark.parametrize("hhmmss, text, old", [
    ("15:28:59", "PRICE OLD 15:28:59", True),
    ("15:29:00", "LAST PRICE 15:29:00, official close awaited", False)])
def test_how_late_the_last_price_must_be(tmp_path, hhmmss, text, old):
    world = bought(tmp_path, *HELD, now=at(4, "08:00"))
    world.quote("TEST", 104, high=106, low=103, opened=105)
    world.now = at(4, hhmmss[:5]).replace(second=int(hhmmss[6:]))
    world.paper.refresh_quotes()
    world.now = at(4, "15:31")
    found = row(world)
    assert (found["price_text"], found["price_old"]) == (text, old)


# B: read again after 09:00


def test_an_app_that_runs_over_midnight_reads_again(tmp_path):
    world = bought(tmp_path, *HELD, now=at(4, "08:00"))
    add_day(world, 4, 105, 106, 89, 104)
    world.go(at(5, "00:00") + timedelta(seconds=30))
    found = world.groups()["CLOSED"]["TEST"]
    assert any(n == "Not final: the daily candle is read again after 09:00 on 08 Aug 2025."
               for n in found["notes"])
    assert closed(world) == {}
    asked = len(world.api.urls)
    world.go(at(5, "08:59"))
    assert daily_urls(world, asked) == []
    world.go(at(5, "09:00"))
    assert len(daily_urls(world, asked)) == 1
    assert set(closed(world)) == {SHORT_NAME, LONG_NAME}
    asked = len(world.api.urls)
    world.go(at(5, "12:00"))
    assert daily_urls(world, asked) == []


def test_a_restart_after_0900_reads_a_file_of_the_night_again(tmp_path):
    world = bought(tmp_path, *HELD, now=at(4, "08:00"))
    add_day(world, 4, 105, 106, 89, 104)
    world.go(at(5, "00:00") + timedelta(seconds=30))
    world.api.charts[("TEST", D1)][-1] = d1(4, 105, 106, 101, 104)
    world.restart()
    world.round()
    world.go(at(5, "09:30"))
    assert closed(world) == {} and list(world.port()) == ["TEST"]


def test_a_false_sell_is_gone_after_0900(tmp_path):
    world = bought(tmp_path, *HELD, now=at(4, "08:00"))
    add_day(world, 4, 105, 106, 91, 92)  # under the level of 93.50
    world.go(at(5, "00:10"))
    assert row(world)["status"] == "SELL AT NEXT OPEN: 15% trail"
    world.api.charts[("TEST", D1)][-1] = d1(4, 105, 106, 101, 104)
    world.go(at(5, "09:00"))
    assert row(world)["status"] == "HOLD"


def test_an_app_opened_only_at_0800_saves_a_day_later(tmp_path):
    world = bought(tmp_path, *HELD, now=at(4, "08:00"))
    add_day(world, 4, 105, 106, 89, 104)
    for n, saved in ((5, False), (6, True)):
        world.restart()
        world.round()
        world.go(at(n, "08:00"))
        assert bool(closed(world)) is saved, n


def test_the_filling_in_leaves_a_sale_of_yesterday_to_the_next_load(tmp_path):
    from test_backtest import charts

    found = charts(after=[d1(3, 1000, 1010, 880, 890)])
    rows = ("TEST,Test Ltd,2025-08-04,mainboard,112.4",)
    world = World(tmp_path, found, at(4, "00:10"), rows=rows)
    world.round()
    world.paper._fill()
    assert closed(world) == {} and world.saved()["trades"]["TEST"]["witness"]
    world.api.charts[("TEST", D1)] = [
        c if c.start.date() != at(3, "09:15").date() else d1(3, 1000, 1010, 990, 1000)
        for c in world.api.charts[("TEST", D1)]]
    for name in (world.folder / "backtest" / "candles").glob("TEST_*"):
        name.unlink()
    world.go(at(4, "09:00"))
    assert closed(world) == {} and list(world.port()) == ["TEST"]


def test_a_corrected_buy_day_candle_is_no_check_prices(tmp_path):
    world = bought(tmp_path, (100, 101, 99, 70), now=at(3, "00:10"))
    assert world.saved()["trades"]["TEST"]["witness"] is None
    world.api.charts[("TEST", D1)][0] = d1(2, 100, 101, 99, 100)
    world.go(at(3, "09:00"))
    assert row(world)["status"] == "HOLD"
    assert world.saved()["trades"]["TEST"]["witness"] == ["100.00", "101.00", "99.00", "100.00"]


def test_the_requests_of_a_day(tmp_path):
    world = bought(tmp_path, *HELD, now=at(4, "09:00"))
    add_day(world, 4, 105, 108, 104, 107)
    asked = len(world.api.urls)
    for hhmm in ("00:05", "08:00", "09:00", "09:30", "12:00", "15:44"):
        world.go(at(5, hhmm))
    assert len(daily_urls(world, asked)) == 2  # the new day, and again from 09:00


# C: the buy day


def late_buy(tmp_path, after=(98, 103), bar=(99, 103, 85, 101), now=at(2, "11:30")):
    """Bought at 11:15 at 100 after a morning low of 85."""
    world = World(tmp_path, candles(bar), now)
    intraday = [] if after is None else [m15(2, "11:15", 100, after[1], after[0], 101)]
    world.round(match(hhmm="11:15"), intraday=intraday)
    return world


def test_what_was_seen_after_the_buy_is_kept(tmp_path):
    world = late_buy(tmp_path)
    assert world.saved()["trades"]["TEST"]["after_buy"] == ["103", "98"]
    world.round(match(hhmm="11:15"), intraday=[m15(2, "11:30", 100, 102, 99, 101)])
    world.round(match(hhmm="11:15"), intraday=[])
    assert world.saved()["trades"]["TEST"]["after_buy"] == ["103", "98"]  # never narrowed
    world.restart()
    world.round()
    world.go(at(3, "09:00"))
    found = row(world)
    assert found["highest"] == "103.00, 05 Aug 2025" and closed(world) == {}
    assert any("the prices the app saw that day count" in note for note in found["notes"])


def test_after_buy_after_a_split_and_in_an_old_file(tmp_path):
    world = late_buy(tmp_path)
    world.go(at(3, "09:00"))
    rescale(world.api, "TEST", Decimal("0.5"))
    add_day(world, 3, 50, 50.5, 49.5, 50)
    world.go(at(4, "09:00"))
    assert row(world)["highest"] == "51.50, 05 Aug 2025" and closed(world) == {}

    data = history.load(world.path())
    del data["trades"]["TEST"]["after_buy"]
    history.save(world.path(), data)
    world.restart()
    world.round()
    world.go(at(5, "09:00"))
    assert world.state()["error"] is None and list(world.port()) == ["TEST"]
    data["trades"]["TEST"]["after_buy"] = ["1"]
    history.save(world.path(), data)
    world.restart()
    assert "is damaged" in world.state()["error"]


@pytest.mark.parametrize("day, note", [
    (11, "its high and low are not counted"), (12, "its whole range counts")])
def test_no_price_after_the_buy_at_9_and_10_trading_days(tmp_path, day, note):
    bars = [(99, 103, 85, 101)] + [(101, 102, 100, 101)] * (day - 3)
    world = World(tmp_path, candles(*bars), at(day, "09:00"))
    history.save(world.path(), {"version": 1, "filled_through": None, "unfilled": [], "trades": {}})
    world.restart()
    world.now = at(2, "14:00")
    world.round(match(hhmm="11:15"))
    world.now = at(day, "09:00")
    world.round()
    world.paper._follow_candles()
    rows = world.groups()["CLOSED"] | world.groups()["OPEN"]
    assert any(note in n for n in rows["TEST"]["notes"]), rows["TEST"]["notes"]
    assert (rows["TEST"]["status"] == "CLOSED") is (day == 12)


def test_a_close_under_the_stop_sells_on_a_buy_day_without_prices(tmp_path):
    world = late_buy(tmp_path, after=None, bar=(99, 103, 85, 89))
    world.go(at(3, "09:00"))
    assert closed(world)[SHORT_NAME]["reason"] == "stop"
    assert "are not counted" in closed(world)[SHORT_NAME]["note"]


# D: the 18% rule


def test_backtest_jump_at_20_per_cent_says_nothing():
    days = [d1(2, 100, 101, 99, 100), d1(3, 80, 81, 79, 80)]
    bought_ = paper.SimpleNamespace(entry_at=at(2, "09:15"))
    ended = [backtest.Exit("open", None, 1, Decimal(0))]
    assert backtest._jump(bought_, ended, days) == ""
    assert "jumped -20%" in backtest._jump(bought_, ended, days, paper._jumps)


@pytest.mark.parametrize("opened, check", [
    ("82.01", False), ("82", True), ("75", True), ("135", False), ("136", True)])
@pytest.mark.parametrize("how", ["quote", "candle"])
def test_the_limits_of_a_jump(tmp_path, opened, check, how):
    world = bought(tmp_path, 100, (100, 101, 99, 100), now=at(4, "09:00"))
    price = float(opened)
    if how == "quote":
        world.quote("TEST", price, high=price + 1, low=price - 1, opened=price)
        world.go(at(4, "11:00"))
    else:
        add_day(world, 4, price, price + 1, price - 1, price)
        world.go(at(5, "09:00"))
    rows = world.groups()["OPEN"] | world.groups()["CLOSED"]
    assert (rows["TEST"]["status"] == "CHECK PRICES") is check, rows["TEST"]["status"]


@pytest.mark.parametrize("today, check", [(13, True), (14, False)])
def test_a_jump_is_young_for_10_trading_days(tmp_path, today, check):
    bars = [100, (100, 101, 99, 100)] + [(80, 81, 79, 80)] * (today - 4)
    world = bought(tmp_path, *bars[:2], now=at(4, "09:00"))
    world.api.charts[("TEST", D1)] += candles(*bars[2:], first=4)[("TEST", D1)]
    world.go(at(today, "09:00"))
    rows = world.groups()["OPEN"] | world.groups()["CLOSED"]
    assert (rows["TEST"]["status"] == "CHECK PRICES") is check
    if not check:  # the rules on the prices as they are, with the note
        assert any("jumped -20% overnight" in n for n in rows["TEST"]["notes"])


@pytest.mark.parametrize("at_time", ["11:00", "17:00"])
def test_a_rescaling_on_the_day_clears_the_row(tmp_path, at_time):
    world = bought(tmp_path, 100, (100, 101, 99, 100), now=at(4, "09:00"))
    world.quote("TEST", 50, high=51, low=49, opened=50)
    world.go(at(4, "09:30"))
    assert row(world)["status"] == "CHECK PRICES"
    rescale(world.api, "TEST", Decimal("0.5"))
    world.go(at(4, at_time))
    assert row(world)["buy"] == "50.00" and row(world)["check"] is None


def test_a_fall_on_the_buy_day_is_no_jump(tmp_path):
    world = bought(tmp_path, (100, 101, 70, 75), now=at(3, "09:00"), stop="60")
    assert row(world)["status"] != "CHECK PRICES" and row(world)["check"] is None


# E: the text at CHECK PRICES

ASK = "Check for a bonus or split. If there is none, your stop "
HIT, NOT_HIT = ASK + "was hit.", ASK + "was not hit."


def jumped(tmp_path, today, bars=HELD, stop="90"):
    """The daily candles `bars`, then the candle `today` on the next day."""
    world = bought(tmp_path, *bars, now=at(2 + len(bars), "09:00"), stop=stop)
    add_day(world, 2 + len(bars), *today)
    world.go(at(3 + len(bars), "09:00"))
    return world


@pytest.mark.parametrize("low, said", [(50, HIT), (90, HIT), (90.05, NOT_HIT)])
def test_hit_from_the_stop_down(tmp_path, low, said):
    world = jumped(tmp_path, (90.05, 91, low, 90.5), bars=(100, (100, 111, 99, 110)))
    found = row(world)
    assert found["status"] == "CHECK PRICES"
    assert found["check"].startswith("Stop price 90.00 (first). " + said)


def test_far_in_profit_not_hit_but_another_rule(tmp_path):
    bars = (100, (101, 119, 101, 118), (118, 149, 117, 148))
    world = jumped(tmp_path, (121, 122, 120, 121), bars=bars)
    for hold in (0, 1):
        found = row(world, hold=hold)
        setups = world.groups(hold)["OPEN"]["TEST"]
        assert setups["check"] == found["check"] and found["status"] == "CHECK PRICES"
        # 121 is under 85% of the high of 149, not under 75% of it.
        other = " Another rule would sell: 15% trail." if hold == 0 else ""
        assert found["check"] == "Stop price 101.00 (raised). " + NOT_HIT + other


def test_a_rise(tmp_path):
    world = jumped(tmp_path, (150, 151, 149, 150), bars=(100, (100, 101, 99, 100)))
    assert row(world)["check"] == (
        "Stop price 90.00 (first). " + NOT_HIT + " Another rule would sell: targets.")


def test_a_locked_day_under_the_stop_is_hit(tmp_path):
    world = jumped(tmp_path, (50, 50, 50, 50))
    assert row(world)["check"].startswith("Stop price 90.00 (first). " + HIT)


def test_a_sale_already_due(tmp_path):
    world = jumped(tmp_path, (60, 61, 59, 60), bars=(100, (100, 110, 92, 93)))
    assert row(world)["check"] == (
        "Stop price 90.00 (first). " + HIT + " A sale was already due before that: 15% trail.")


@pytest.mark.parametrize("low, opened, text", [
    (49, 50, "Stop price 90.00 (first). " + HIT + " Provisional, from the live quote."),
    (131, 140, "Stop price 90.00 (first). " + NOT_HIT
     + " Another rule would sell: 15% trail. Provisional, from the live quote."),
])
def test_only_the_live_quote_says_so(tmp_path, low, opened, text):
    world = bought(tmp_path, 100, (100, 101, 99, 100), now=at(4, "09:00"))
    if low == 49:
        world.quote("TEST", 50, high=51, low=49, opened=50)
    else:  # up 40% at the open, then far under that high
        world.quote("TEST", 101, high=150, low=99, opened=opened)
    world.go(at(4, "11:00"))
    found = row(world)
    assert found["status"] == "CHECK PRICES"
    if low == 49:
        assert found["check"] == text
    else:
        assert found["check"].startswith("Stop price 90.00 (first). " + NOT_HIT)
        assert found["check"].endswith("Provisional, from the live quote.")


def test_old_prices_that_changed(tmp_path):
    world = bought(tmp_path, *HELD)
    rescale(world.api, "TEST", Decimal("0.8437"))
    world.go(at(4, "09:05"))  # seen now, so the days from here on are certain
    add_day(world, 4, 85, 86, 80, 85)
    world.go(at(5, "09:00"))
    assert row(world)["check"] == "Stop price 90.00 (first). " + HIT


def test_old_prices_that_changed_and_a_restart(tmp_path):
    world = bought(tmp_path, *HELD)
    rescale(world.api, "TEST", Decimal("0.8437"))
    add_day(world, 4, 100, 101, 95, 100)
    world.go(at(5, "09:00"))
    world.restart()
    world.round()
    world.go(at(5, "09:05"))  # before the market opens, so no price of today is needed
    assert row(world)["check"] == "Stop price 90.00 (first). " + NOT_HIT


def test_a_sale_that_was_not_saved_and_then_changed_prices(tmp_path, monkeypatch):
    real = history.save

    def full_disk(path, data):  # the book cannot be saved, the candle files still can
        if path.name == "ipo-breakout.json":
            raise OSError("full")
        real(path, data)

    world = bought(tmp_path, 100, now=at(3, "09:00"))  # the witness is saved
    add_day(world, 3, 100, 101, 80, 85)
    monkeypatch.setattr(history, "save", full_disk)
    world.go(at(4, "09:00"))
    assert list(world.groups()["CLOSED"]) == ["TEST"] and closed(world) == {}
    rescale(world.api, "TEST", Decimal("0.8437"))
    world.go(at(5, "09:00"))
    assert world.groups()["CLOSED"] == {}
    found = row(world)
    assert found["status"] == "CHECK PRICES" and found["sales"] == []
    assert found["check"] == "Stop price 90.00 (first). " + HIT


def test_the_rows_of_a_trade_without_a_check_say_null(tmp_path):
    first, _ = two_states(tmp_path)
    hold = first["papers"][0]["holds"][0]
    rows = hold["portfolio"]["rows"] + hold["setups"]["groups"][1]["rows"]
    assert rows and all(r["check"] is None for r in rows)
    assert all("check" not in r for r in hold["setups"]["groups"][0]["rows"])


# F: the words for a level


@pytest.mark.parametrize("price, level, words", [
    ("110", "100", "price 10.00% above"), ("100", "100", "price 0.00% above"),
    ("50", "90", "price 44.44% below")])
def test_where_the_price_stands(price, level, words):
    assert paper._distance(Decimal(price), Decimal(level)) == words
