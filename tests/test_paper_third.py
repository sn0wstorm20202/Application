"""The third round: CHECK PRICES after a restart, which days may be compared with the stop, PRICE
OLD without a price of today, and CLOSED, not final."""

import json
import random
import shutil
from datetime import date
from decimal import Decimal

import pytest

from helpers import D1, at, d1
from scanner import history, paper
from test_paper import World, bought, candles, match, no_waiting, rescale  # noqa: F401
from test_paper_web import monitor, page

HIT = "If there is none, your stop was hit."
NOT_HIT = "If there is none, your stop was not hit."
UNKNOWN = ("The app cannot tell if the stop was hit, so compare the price with your stop "
           "yourself.")
ASK = "Stop price 90.00 (first). Check for a bonus or split. "
HELD = (100, (100, 110, 99, 105))  # days 2 and 3: stop 90
CLEANLESS = Decimal("0.8437")
REFUSED = (403, b'{"message": "no"}')


def add(world, n, *prices):
    world.api.charts[("TEST", D1)].append(d1(n, *prices))


def row(world, hold=0):
    return world.port(hold)["TEST"]


def text(world, hold=0):
    return row(world, hold)["check"]


def record(world):
    return world.saved()["trades"]["TEST"].get("changed")


def restart(world, now):
    world.restart()
    world.round()
    world.go(now)


# Which days count


def price(low, day=5):
    return paper.Price(date(2025, 8, day), Decimal(100), Decimal(101), Decimal(low), Decimal(100))


@pytest.mark.parametrize("certain, either, ratio, known, said", [
    (["90"], [], "0.5", False, "hit"),
    (["90.01"], [], None, True, "not hit"),
    (["90.01"], [], None, False, None),
    ([], ["45"], "0.5", False, "hit"),  # 45 and 90
    ([], ["89"], "0.5", True, None),  # 89 and 178
    ([], ["200"], "0.5", True, "not hit"),
    ([], ["200"], None, True, None),
    ([], ["89"], None, True, None),
    (["89"], ["200"], None, True, "hit"),
    ([], ["75.93"], "0.8437", True, "hit"),  # 90, rounded to paise on the new scale
    ([], ["75.95"], "0.8437", True, None),
])
def test_each_row_of_the_rule(certain, either, ratio, known, said):
    assert paper._verdict(
        Decimal(90), [price(v) for v in certain], [price(v) for v in either],
        None if ratio is None else Decimal(ratio), known) == said


# The same after a restart


def changed_world(tmp_path, today=(92, 93, 88, 92), bars=HELD, seen=True):
    """INDmoney changes the old prices on day 4; then day 4 trades as `today`."""
    world = bought(tmp_path, *bars, now=at(4, "08:00"))
    rescale(world.api, "TEST", CLEANLESS)
    if seen:
        world.go(at(4, "09:05"))
    add(world, 4, *today)
    world.go(at(5, "09:00"))
    return world


@pytest.mark.parametrize("today, said", [((95, 97, 88, 96), HIT), ((95, 97, 91, 96), NOT_HIT)])
@pytest.mark.parametrize("later", [(5, "09:05"), (8, "09:05")])
def test_the_same_text_after_a_restart(tmp_path, today, said, later):
    world = changed_world(tmp_path, today)
    for n in (5, 6, 7)[:later[0] - 5]:
        add(world, n, 95, 97, 94, 96)
    world.go(at(*later))
    before = [world.port(hold)["TEST"] for hold in (0, 1)]
    assert before[0]["check"] == ASK + said == before[1]["check"]
    restart(world, at(*later))
    assert [world.port(hold)["TEST"] for hold in (0, 1)] == before
    assert world.groups()["OPEN"]["TEST"]["check"] == ASK + said


def test_a_raised_stop_after_a_restart(tmp_path):
    world = changed_world(
        tmp_path, (103, 104, 102, 103), bars=(100, (101, 121, 100.5, 118)))
    said = "Stop price 101.00 (raised). Check for a bonus or split. " + NOT_HIT
    assert text(world).startswith(said)
    before = text(world), text(world, 1)
    restart(world, at(5, "09:05"))
    assert (text(world), text(world, 1)) == before


def test_days_the_app_did_not_see_are_not_guessed(tmp_path):
    world = changed_world(tmp_path, seen=False)  # 88 on the new scale, or 104
    assert text(world) == ASK + UNKNOWN
    restart(world, at(5, "09:05"))
    assert text(world) == ASK + UNKNOWN


def test_closed_for_days_around_the_change(tmp_path):
    world = bought(tmp_path, *HELD, now=at(4, "08:00"))
    rescale(world.api, "TEST", CLEANLESS)
    add(world, 4, 75, 76, 70, 75)  # under the stop on either scale
    add(world, 5, 95, 97, 94, 96)
    add(world, 6, 95, 97, 94, 96)
    restart(world, at(7, "09:00"))
    assert text(world) == ASK + HIT


def test_a_day_that_is_missing_is_not_taken_for_not_hit(tmp_path):
    world = changed_world(tmp_path, (95, 97, 91, 96))
    add(world, 6, 95, 97, 94, 96)  # nothing of day 5
    world.go(at(7, "09:00"))
    assert text(world) == (  # day 5 could have raised the stop
        "Stop price 90.00 (first), or 101.00 if it was raised before the change. "
        "Check for a bonus or split. " + UNKNOWN)


def test_today_after_the_close_without_a_price_is_not_known(tmp_path):
    world = changed_world(tmp_path, (95, 97, 91, 96))
    world.go(at(5, "09:05"))
    assert text(world) == ASK + NOT_HIT
    world.api.answers = [REFUSED] * 500
    world.go(at(5, "11:00"))
    assert text(world) == ASK + UNKNOWN  # the market is open and the token has ended


def test_prices_that_fit_again_remove_what_was_saved(tmp_path):
    world = bought(tmp_path, *HELD, now=at(4, "08:00"))
    good = list(world.api.charts[("TEST", D1)])
    rescale(world.api, "TEST", CLEANLESS)
    world.go(at(4, "09:05"))
    assert record(world)["since"] == "2025-08-07"
    world.api.charts[("TEST", D1)] = good + [d1(4, 105, 106, 104, 105)]
    restart(world, at(5, "09:00"))
    assert record(world) is None and row(world)["status"] == "HOLD"


def test_nothing_is_saved_again_while_nothing_changes(tmp_path, monkeypatch):
    world = changed_world(tmp_path)
    saved = []
    real = history.save

    def counted(path, data):
        if path.name == "ipo-breakout.json":
            saved.append(1)
        real(path, data)

    monkeypatch.setattr(history, "save", counted)
    for hhmm in ("09:05", "10:00", "10:01", "11:00", "12:00"):
        world.go(at(5, hhmm))
    assert saved == []


def test_a_book_without_the_key_and_a_wrong_value(tmp_path):
    world = changed_world(tmp_path)
    data = history.load(world.path())
    del data["trades"]["TEST"]["changed"]
    history.save(world.path(), data)
    restart(world, at(5, "09:05"))
    assert world.state()["error"] is None and row(world)["status"] == "CHECK PRICES"
    assert record(world)  # saved anew, without the state from before
    data = history.load(world.path())
    data["trades"]["TEST"]["changed"]["raw"] = [["2025-08-07", "1", "1", "1", "1", 0, 1]]
    history.save(world.path(), data)
    before = world.path().read_bytes()
    restart(world, at(5, "09:06"))
    assert "is damaged" in world.state()["error"] and world.path().read_bytes() == before


# Random histories: the app that keeps running and the one that is started every day


def history_of(rng):
    """Days 4 on as traded. From the ex-day on the older ones are given on another scale."""
    days, last = {}, 105.0
    for n in range(4, rng.randint(6, 16)):
        opened = round(min(110, max(86, last * (1 + rng.uniform(-0.05, 0.05)))), 2)
        close = round(min(112, max(84, opened * (1 + rng.uniform(-0.05, 0.05)))), 2)
        low = round(min(opened, close) * (1 - rng.uniform(0, 0.03)), 2)
        high = round(max(opened, close) * (1 + rng.uniform(0, 0.03)), 2)
        days[n] = (opened, high, low, close)
        last = close
    ex = rng.randrange(4, max(days) + 1)
    return days, ex, rng.choice([CLEANLESS, Decimal("0.9273"), Decimal("1.1731")])


def given(n, bar, ex, ratio, now):
    """The candle of day `n` as INDmoney gives it on day `now`."""
    scale = ratio if now >= ex and n < ex else Decimal(1)
    return d1(n, *[(Decimal(str(v)) * scale).quantize(Decimal("0.01")) for v in bar])


@pytest.mark.parametrize("seed", range(60))
def test_random_histories(tmp_path, seed):
    rng = random.Random(seed)
    days, ex, ratio = history_of(rng)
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
        hit = any(bar[2] <= 90 for n, bar in days.items() if n < now)
        for said in filter(None, here):
            assert not (HIT in said and not hit), (seed, now, said)
            assert not (NOT_HIT in said and hit), (seed, now, said)


# A young jump needs nothing saved


def test_a_young_jump_in_the_candles_looks_the_same_after_a_restart(tmp_path):
    world = bought(tmp_path, *HELD, now=at(4, "08:00"))
    add(world, 4, 70, 72, 69, 71)
    world.go(at(5, "09:00"))
    before = row(world)
    restart(world, at(5, "09:00"))
    assert row(world) == before and record(world) is None


@pytest.mark.parametrize("hhmm", ["11:00", "17:00"])
def test_a_jump_in_the_quote_looks_the_same_after_a_restart(tmp_path, hhmm):
    """By day the quote is asked again; after the close today's candle shows the jump."""
    world = bought(tmp_path, *HELD, now=at(4, "09:00"))
    world.quote("TEST", 71, high=72, low=69, opened=70)
    world.go(at(4, "11:00"))
    if hhmm == "17:00":
        add(world, 4, 70, 72, 69, 71)
        world.go(at(4, "17:00"))
    before = text(world)
    restart(world, at(4, hhmm))
    assert text(world) == before and before.startswith(ASK + HIT)


# No price of today


@pytest.mark.parametrize("hhmm, old", [
    ("09:14", False), ("09:15", True), ("12:00", True), ("15:29", True), ("15:30", True),
    ("15:45", True), ("16:29", True), ("16:30", True)])
def test_yesterdays_close_from_the_opening_on(tmp_path, hhmm, old):
    world = bought(tmp_path, *HELD, now=at(4, "07:05"))
    world.api.answers = [REFUSED] * 2000
    restart(world, at(4, hhmm))
    found = row(world)
    words = "PRICE OLD, close" if old else "CLOSE"
    assert found["price_text"] == f"{words} of 06 Aug 2025"
    assert found["price_old"] is old and found["status"].endswith(", PRICE OLD") is old


def test_a_holiday_is_no_lack_of_a_price(tmp_path):
    world = bought(tmp_path, *HELD, now=at(4, "09:00"))
    world.holidays, world.market_open = {at(4, "09:00").date()}, False
    world.round()
    world.now = at(4, "15:45")
    assert row(world)["price_text"] == "CLOSE of 06 Aug 2025"


# Sold, not yet final


def test_closed_not_final_until_the_candle_is_read_again(tmp_path):
    world = bought(tmp_path, *HELD, now=at(4, "08:00"))
    add(world, 4, 105, 106, 80, 85)
    for now in (at(4, "15:45"), at(5, "08:59")):
        world.go(now)
        found = world.groups()["CLOSED"]["TEST"]
        assert (found["status"], found["tone"]) == ("CLOSED, not final", "wait")
        assert any(note.startswith("Not final") for note in found["notes"])
    assert world.hold()["setups"]["totals"][0]["closed"] == "1"
    world.go(at(5, "09:00"))
    found = world.groups()["CLOSED"]["TEST"]
    assert (found["status"], found["tone"]) == ("CLOSED", "out")


@pytest.mark.skipif(not shutil.which("node"), reason="Node.js is needed to run the page script")
def test_the_page_shows_the_new_words_in_both_views(tmp_path):
    charts_ = candles(*HELD) | candles(100, (100, 101, 99, 100), symbol="SOLD")
    world = World(tmp_path, charts_, at(2, "14:00"))
    world.round(match(), match("SOLD"))
    world.go(at(4, "08:00"))
    rescale(world.api, "TEST", CLEANLESS)
    add(world, 4, 92, 93, 88, 92)
    world.api.charts[("SOLD", D1)].append(d1(4, 100, 101, 80, 85))  # sold yesterday
    world.go(at(5, "08:00"))
    state = monitor(world, match("LATE", breakout_day=11, n=5)).state()
    seen = page(state, row="1 TEST", later=state)
    assert UNKNOWN in seen["setups"]["setups"] and UNKNOWN in seen["portfolio"]["portfolio"]
    assert "CHECK PRICES" in seen["portfolio"]["portfolio"]
    assert "CLOSED, not final=verdict wrap wait" in json.dumps(seen["setups"]["classes"])
    assert "CLOSED, not final" not in seen["portfolio"]["portfolio"]  # it is no open trade
