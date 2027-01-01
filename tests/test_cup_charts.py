"""1 HOUR and 15 MIN: the limiter, the requests, the checks of the stored candles, gaps, the
morning list and the chart update. Small synthetic markets, no internet, no token."""

from __future__ import annotations

import json
import threading
from datetime import date, datetime, timedelta

import numpy as np
import pytest
from cup_helpers import (
    HANDLE, RIM, FakeCandles, Short, World, bars, bonus, cup, day_file, make_store, market, narrow, number, paise,
    rows, setup, signal_today, snapshot, split_day, steady, stocks, weekdays,
)

from scanner import history, indmoney
from scanner.cup import books, candles, files, jobs, ledger, nse, store
from scanner.cup import cup_handle_rules as R
from scanner.cup.feed import NO_CANDLES, CupFeed
from scanner.feed import FeedDown
from scanner.indmoney import LAST, IndmoneyFeed, Limiter
from scanner.market import IST, Timeframe

M15 = Timeframe.M15
END = date(2026, 6, 30)


@pytest.fixture(autouse=True)
def no_waiting(monkeypatch):
    monkeypatch.setattr(indmoney, "LIMITER", Limiter())
    monkeypatch.setattr(indmoney, "SECONDS_BETWEEN_CALLS", 0.0)


# ---------------------------------------------------------------- the limiter


class Held:
    """The first `sleep` of the limiter waits until it is let go, so the lock stays taken."""

    def __init__(self, monkeypatch):
        self.asleep, self.go = threading.Event(), threading.Event()
        monkeypatch.setattr(indmoney.clock, "sleep", self.sleep)

    def sleep(self, seconds):
        if not self.asleep.is_set():
            self.asleep.set()
            assert self.go.wait(5)


def start(limiter: Limiter, name: str, order: list, background=False) -> threading.Thread:
    def work():
        limiter.wait(background)
        order.append(name)

    thread = threading.Thread(target=work, daemon=True)
    thread.start()
    return thread


def waits_for(condition) -> None:
    """Until the other threads got where they wait."""
    done = threading.Event()
    for _ in range(500):
        if condition():
            return
        done.wait(0.01)
    raise AssertionError("never happened")


def test_a_last_request_never_goes_before_a_waiting_one(monkeypatch):
    held, limiter, order = Held(monkeypatch), Limiter(), []
    first = start(limiter, "ipo 1", order)
    assert held.asleep.wait(5)  # it has its turn and the lock
    last = start(limiter, "cup", order, LAST)
    second = start(limiter, "ipo 2", order)
    waits_for(lambda: limiter._waiting == 1)
    held.go.set()
    for thread in (first, second, last):
        thread.join(5)
    assert order == ["ipo 1", "ipo 2", "cup"]


def test_a_last_request_gives_its_turn_back(monkeypatch):
    """It has the lock and waits for the spacing when an IPO request comes."""
    held, limiter, order = Held(monkeypatch), Limiter(), []
    last = start(limiter, "cup", order, LAST)
    assert held.asleep.wait(5)
    ipo = start(limiter, "ipo", order)
    waits_for(lambda: limiter._waiting == 1)
    held.go.set()
    for thread in (last, ipo):
        thread.join(5)
    assert order == ["ipo", "cup"] and limiter._waiting == 0


def test_last_and_background_wait_for_a_live_scan_and_others_do_not():
    limiter, order = Limiter(), []
    with limiter.live_scan():
        last = start(limiter, "cup", order, LAST)
        back = start(limiter, "backtest", order, True)
        start(limiter, "ipo", order).join(5)
        assert order == ["ipo"]
        last.join(0.1)
        assert last.is_alive() and back.is_alive()
    last.join(5), back.join(5)
    assert sorted(order) == ["backtest", "cup", "ipo"]


def test_a_request_that_fails_while_waiting_is_counted_out(monkeypatch):
    limiter = Limiter()

    def broken(seconds):
        raise KeyboardInterrupt

    monkeypatch.setattr(indmoney.clock, "sleep", broken)
    with pytest.raises(KeyboardInterrupt):
        limiter.wait()
    assert limiter._waiting == 0


# ---------------------------------------------------------------- the requests


def at(day: date, hhmm: str) -> datetime:
    hour, minute = map(int, hhmm.split(":"))
    return datetime(day.year, day.month, day.day, hour, minute, tzinfo=IST)


def test_a_batch_of_five_with_null_errors_and_unknown(tmp_path):
    names = ["A", "B", "C", "D"]
    slots = files.slots(number(END))
    api = FakeCandles(names, {("A", "15minute"): [
        [slots[0], 1000, 1100, 900, 1050], [slots[1], 1050, 1050, 1050, 1050, 0],
        [slots[2], 1050, 1200, 1000, 1150]]})
    api.unserved, api.empty = {"B"}, {"C"}
    feed = CupFeed(tmp_path, at(END, "12:00"), fetch=api, token="t")
    found = feed.batch(M15, ["A", "B", "C", "D", "GONE"], at(END, "00:00"), at(END, "12:00"))
    assert found["A"] == [[slots[0], 1000, 1100, 900, 1050], [slots[2], 1050, 1200, 1000, 1150]]
    assert feed.untraded_of("A", M15) == {slots[1]}  # not a flat candle: as measured on the pack
    assert (found["B"], found["C"], found["D"]) == (NO_CANDLES, NO_CANDLES, [])
    assert "not in INDmoney's NSE list" in found["GONE"]
    (asked,) = api.asked("/15minute")
    assert asked["scrip-codes"] == "NSE_1,NSE_2,NSE_3,NSE_4"
    with pytest.raises(ValueError):
        feed.batch(M15, ["A"] * 6, at(END, "00:00"), at(END, "12:00"))
    with pytest.raises(ValueError):
        feed.batch(M15, ["A"], at(END - timedelta(days=8), "00:00"), at(END, "12:00"))


def test_an_unknown_symbol_is_not_looked_up_again_for_30_minutes(tmp_path):
    api, unknown = FakeCandles(["A"]), {}
    looked = []

    def look(minutes: int) -> None:
        now = at(END, "10:00") + timedelta(minutes=minutes)
        feed = CupFeed(tmp_path, now, fetch=api, token="t", unknown=unknown)
        scrip = feed._scrip_code
        feed._scrip_code = lambda symbol: looked.append(minutes) or scrip(symbol)
        with pytest.raises(ValueError):
            feed.code("GONE")

    for minutes in (0, 10, 29, 31):
        look(minutes)
    assert looked == [0, 31]


def test_a_request_that_is_refused_is_feed_down(tmp_path):
    api = FakeCandles(["A"])
    feed = CupFeed(tmp_path, at(END, "10:00"), fetch=api, token="secret")
    feed.code("A")
    api.refuse = True
    with pytest.raises(FeedDown) as down:
        feed.batch(M15, ["A"], at(END, "00:00"), at(END, "10:00"))
    assert "secret" not in str(down.value)


# ---------------------------------------------------------------- the check against NSE


def one_day(candle=(100.0, 110.0, 90.0, 105.0), steps=()):
    """A market of one stock whose last day is this candle, and the stock."""
    days = weekdays(300, END)
    m = market({"X": [*steady(299, 100.0), candle]}, days)
    s = m.stocks["X"]
    if steps:
        s.steps = list(steps)
        s.adjust()
        R.prepare(m)
    return m, s, number(days[-1])


def day_rows(day: int, high=11000, low=9000, missing=()) -> list:
    slots = files.slots(day)
    out = [[t, 10000, 10000, 10000, 10000] for t in slots]
    out[3][2], out[7][3] = high, low
    return [r for i, r in enumerate(out) if i not in missing]


@pytest.mark.parametrize("high,second,verdict", [
    (11054, False, "add"),  # 0.49% off
    (11060, False, "again"), (11060, True, "check"),  # 0.55% off
    (11540, True, "check"), (11560, True, "gap"),  # 4.9% and 5.1%
])
def test_the_scale_check(high, second, verdict):
    m, s, day = one_day()
    assert candles.check_day(m, s, day, day_rows(day, high), [], second)[0] == verdict


def test_missing_slots_had_no_trades_if_the_day_fits():
    m, s, day = one_day()
    assert candles.check_day(m, s, day, day_rows(day, missing=(20, 21)), [], False)[0] == "add"
    off = day_rows(day, 11200, missing=(20,))
    assert candles.check_day(m, s, day, off, [], True)[0] == "gap"
    known = [files.slots(day)[20]]
    assert candles.check_day(m, s, day, off, known, True)[0] == "check"


def test_no_row_of_nse_and_no_candles():
    m, s, day = one_day()
    assert candles.check_day(m, s, day + 1, [], [], False)[0] == "none"
    assert candles.check_day(m, s, day, [], [], False)[0] == "again"
    assert candles.check_day(m, s, day, [], [], True)[0] == "gap"


@pytest.mark.parametrize("scale", [1.0, 0.5])
def test_a_split_inside_the_fetched_days(scale):
    """The day was traded before a 1:1 bonus: INDmoney gives it raw or already rescaled."""
    m, s, _ = one_day(steps=[(300, 0.5)])  # prices before row 300 are halved
    m2 = R.Market(np.append(m.days, 20260701), np.append(m.nifty50, 1), np.append(m.nifty500, 1),
                  m.stocks)
    day = int(m.days[-1])
    given = [[t, *(int(x * scale) for x in rest)] for t, *rest in day_rows(day)]
    verdict, _, p = candles.check_day(m2, s, day, given, [], False)
    assert verdict == "add" and (p[1].max(), p[2].min()) == (5500, 4500)


# ---------------------------------------------------------------- the stored candles


def kept(days: list[date], names=("X",)) -> dict:
    return {n: bars(days, steady(25 * len(days), 100.0), 15) for n in names}


def test_never_across_a_gap():
    m, s = flat_market(weekdays(300, END))
    days = weekdays(10, END)
    stored = {"quarter": kept(days[:7])}
    new = (np.array(files.slots(number(days[9]))), paise([(100.0,) * 4] * 25))
    assert candles.add_day(m, s, stored, "X", number(days[9]), *new, set()) == set()
    assert candles.reaches(m, s, stored["quarter"], "X", number(days[7]), set())
    assert not candles.reaches(m, s, stored["quarter"], "X", number(days[8]), set())
    quiet = {number(days[7]), number(days[8])}
    assert candles.add_day(m, s, stored, "X", number(days[9]), *new, quiet) == {"quarter"}


def history_rows(days: list[date], missing=(), off=(), scale=100.0) -> list:
    out = []
    for i, day in enumerate(days):
        if i in missing:
            continue
        for slot in files.slots(number(day)):
            price = int(100 * scale * (1.5 if i in off else 1))
            out.append([slot, price, price + 20, price - 20, price])
    return out


def flat_market(days: list[date]) -> tuple:
    """`days` are the last ones of a market whose close is always 100."""
    days = weekdays(300, days[-1])
    m = market({"X": [(100.0, 100.2, 99.8, 100.0)] * len(days)}, days)
    return m, m.stocks["X"]


def dates(found: tuple) -> list[int]:
    return sorted(set((found[0] // 10000).tolist()))


def only(m: R.Market, days: list[date]) -> R.Market:
    """The market with only these last days of its stock."""
    s = m.stocks["X"]
    s.day, s.raw = s.day[-len(days):], s.raw[:, -len(days):]
    s.steps = []
    s.adjust()
    return m


def test_the_history_of_a_new_stock():
    days = weekdays(10, END)
    m, s = flat_market(days)
    only(m, days)
    upto = number(days[8])  # the last stored candle day
    found = candles.merge_history(m, s, None, history_rows(days), upto, 90, set())
    assert dates(found) == [number(d) for d in days[:9]] and len(found[0]) == 225
    cut = candles.merge_history(m, s, None, history_rows(days, off=(3,)), upto, 90, set())
    assert dates(cut) == [number(d) for d in days[4:9]]  # everything before the bad day
    hole = candles.merge_history(m, s, None, history_rows(days, missing=(5,)), upto, 90, set())
    assert dates(hole) == [number(d) for d in days[6:9]]
    assert candles.merge_history(m, s, None, [], upto, 90, set()) is None


def test_the_history_of_a_stock_that_was_not_followed():
    days = weekdays(10, END)
    m, s = flat_market(days)
    only(m, days)
    stored = bars(days[:4], [(100.0,) * 4] * 100, 15)
    upto = number(days[9])
    found = candles.merge_history(m, s, stored, history_rows(days[3:]), upto, 90, set())
    assert dates(found) == [number(d) for d in days] and len(found[0]) == 250
    gap = candles.merge_history(m, s, stored, history_rows(days[3:], missing=(3,)), upto, 90,
                                set())
    assert dates(gap) == [number(d) for d in days[:6]]  # stops before the missing day
    old = candles.merge_history(m, s, stored, history_rows(days[6:]), upto, 3, set())
    assert dates(old) == [number(d) for d in days[6:]]  # too long ago: replaced


def evening(world: World, i: int, hhmm: str = "20:10") -> None:
    assert world.run(i, hhmm) == 0


def wanted(world: World) -> dict:
    return world.json("wanted.json")


def last_candles(world: World, symbol: str) -> int:
    stored = store.load_candles(world.folder, world.state()["quarter"])
    return int(stored[symbol][0][-1]) // 10000


def off(found: list, factor: float) -> list:
    """The day's high further away, as a bad answer of INDmoney."""
    return [[r[0], r[1], int(r[2] * factor), r[3], r[4]] for r in found]


def test_second_question_then_check_prices_or_gap(tmp_path):
    world = Short(tmp_path, [signal_today(), signal_today()])
    i = RIM
    evening(world, i - 1)
    assert wanted(world)["days"] == [] and wanted(world)["history"] == {}
    day = world.days[i]
    found = {n: rows(day, world.quarters(n, i)) for n in world.stocks}
    bad = {"CUPCO": found["CUPCO"], "AAA": off(found["AAA"], 1.02),
           "BBB": off(found["BBB"], 1.2)}
    day_file(world.folder, day, bad, complete=True)
    evening(world, i)
    assert wanted(world)["again"] == {str(number(day)): ["AAA", "BBB"]}
    assert world.state()["candles_through"] == number(day)
    assert [last_candles(world, n) for n in ("CUPCO", "AAA")] == [
        number(day), number(world.days[i - 1])]
    assert not files.new_day(world.folder, number(day)).exists()
    day_file(world.folder, day, {n: bad[n] for n in ("AAA", "BBB")},
             name=f"{number(day)}-again.json")
    evening(world, i, "20:30")
    assert wanted(world)["again"] == {}
    assert last_candles(world, "AAA") == number(day)
    assert last_candles(world, "BBB") == number(world.days[i - 1])  # more than 5%: a gap
    assert wanted(world)["history"]["BBB"] == {"quarter": number(world.days[i - 1]),
                                              "hour": number(world.days[i - 1])}
    status = world.json("status.json")
    assert any("CHECK PRICES: the 15-minute candles of 1 stock(s)" in p and "AAA" in p
               for p in status["problems"])
    assert not list((world.folder / "new").glob("*.json"))


def test_missing_candle_days_wait_and_are_named(tmp_path):
    world = Short(tmp_path, [signal_today(), signal_today()])
    evening(world, RIM - 1)
    evening(world, RIM + 1)  # two price days, no candles
    assert wanted(world)["days"] == [number(world.days[RIM]), number(world.days[RIM + 1])]
    assert world.json("status.json")["charts_waiting"] == (
        f"CHARTS WAITING: 15-minute candles of {world.days[RIM]:%d %b %Y} are missing")
    world.file(RIM + 1, complete=True)  # the later day alone is not used
    before = snapshot(world.folder)
    evening(world, RIM + 1, "21:00")
    assert snapshot(world.folder) == before
    world.file(RIM, complete=True)
    evening(world, RIM + 1, "21:30")
    assert wanted(world)["days"] == []
    assert world.state()["candles_through"] == number(world.days[RIM + 1])
    assert last_candles(world, "AAA") == number(world.days[RIM + 1])


def test_the_history_of_the_app_is_added_and_deleted(tmp_path):
    world = Short(tmp_path, [signal_today()])
    evening(world, RIM - 1)
    stored = store.load_candles(world.folder, world.state()["quarter"])
    full = {k: v for k, v in stored.items()}
    del stored["AAA"]
    store.save_candles(stored, world.folder, world.state()["quarter"])
    path = files.history_file(world.folder, "AAA")
    found = [[int(t), *map(int, p)] for t, p in zip(full["AAA"][0], full["AAA"][1].T)]
    off_scale = history.load(files.store(world.folder))
    assert off_scale["quarter"]
    files.write(path, files.dump({"symbol": "AAA", "quarter": found, "hour": []}))
    evening(world, RIM - 1, "21:00")
    assert not path.exists()
    assert "AAA" in store.load_candles(world.folder, world.state()["quarter"])


def test_a_day_without_any_candle_outside_the_week_is_no_gap(tmp_path):
    """A session outside 09:15 to 15:30, as on Diwali, has no candles at INDmoney."""
    daily = stocks(setup()[:302])
    saturday = date(2026, 6, 27)
    world = World(tmp_path, daily, 300, quarter={
        n: bars(weekdays(302, END)[:300], c[:200], 15) for n, c in daily.items()})
    world.days = weekdays(300, date(2026, 6, 26)) + [saturday, date(2026, 6, 29)]
    make_store(world.folder, market({n: c[:300] for n, c in daily.items()}, world.days[:300]),
               quarter={n: bars(world.days[:300], c[:200], 15) for n, c in daily.items()})
    world.nse.days.clear()
    world.serve(300), world.serve(301)
    evening(world, 299)
    for i in (300, 301):
        found = {n: [] if i == 300 else rows(world.days[i], split_day(world.candle(n, i)))
                 for n in daily}
        day_file(world.folder, world.days[i], found, complete=True)
    evening(world, 301)
    state = world.state()
    assert state["no_candles"] == [number(saturday)]
    assert state["candles_through"] == number(world.days[301])
    assert last_candles(world, "AAA") == number(world.days[301])


# ---------------------------------------------------------------- the morning list


def test_the_morning_list(tmp_path):
    day = date(2026, 7, 1)
    rows_ = [bonus("AAA", day), bonus("BBB", day + timedelta(days=1)),
             bonus("CCC", day, "Dividend - Rs 5 Per Share")]
    asked = []

    def get(url):
        asked.append(url)
        return 200, json.dumps(rows_).encode()

    folder = tmp_path / "cup"
    assert jobs.morning(folder, lambda: at(day, "08:00"), get) == 0
    assert asked == [nse.actions_url(number(day))]
    assert files.read_json(files.ex_today(folder)) == {
        "day": number(day), "symbols": {"AAA": "Bonus 1:1"}}
    before = files.ex_today(folder).read_bytes()
    for answer in ((404, b""), (200, b"<html>")):
        assert jobs.morning(folder, lambda: at(day, "09:00"), lambda url: answer) == 0
    assert files.ex_today(folder).read_bytes() == before


# ---------------------------------------------------------------- the update


@pytest.fixture(scope="module")
def ready(tmp_path_factory):
    """A short world after the evening of yesterday, copied by each test."""
    world = Short(tmp_path_factory.mktemp("short"), [signal_today(), signal_today()])
    assert world.run(RIM - 1) == 0
    return world


@pytest.fixture
def world(ready, tmp_path):
    import copy
    import shutil

    found = copy.copy(ready)
    found.data, found.folder = tmp_path, tmp_path / "cup"
    shutil.copytree(ready.folder, found.folder)
    return found


def trade(world: World, chart="QUARTER") -> dict:
    return world.trade("FINAL", chart)


def test_an_update_saves_the_signal_and_a_second_run_changes_nothing(world):
    slots = files.slots(number(world.today))
    world.file(RIM, 3)
    assert world.update(RIM, 2) == 0
    found = trade(world)
    assert (found["signal"], found["state"], found["mark"]) == (slots[2], "waiting", "LIVE")
    events = [e for e in world.events() if e["of"].startswith("FINAL|QUARTER")]
    assert [e["kind"] for e in events][-1] == "signal" and events[-1]["mark"] == "LIVE"
    before = snapshot(world.folder)
    assert world.update(RIM, 2) == 0
    assert snapshot(world.folder) == before
    world.file(RIM, 4)
    assert world.update(RIM, 3) == 0
    found = trade(world)
    assert (found["buy"], found["state"], found["mark"]) == (slots[3], "open", "LIVE")
    view = world.view("final-quarter-live")
    assert view["head"].startswith(f"CANDLES UP TO {world.today:%d %b %Y}, 10:15")
    levels = world.view("final-quarter-levels")["rows"]
    assert [r["kind"] for r in levels.values()] == ["open"]
    assert world.json("views/summary.json")["FINAL-QUARTER"]["upto"] == (
        f"{world.today:%d %b %Y}, 10:15")


def test_an_update_creates_no_book(world):
    files.book(world.folder, "FINAL", "QUARTER").unlink()
    world.file(RIM, 3)
    assert world.update(RIM, 2) == 0
    assert not files.book(world.folder, "FINAL", "QUARTER").exists()
    assert files.book(world.folder, "RAW", "QUARTER").exists()


def test_a_candle_is_only_used_once_it_is_over(world):
    world.file(RIM, 10)
    assert world.update(RIM, 1) == 0  # the file has more than was finished
    assert world.book("FINAL", "QUARTER")["trades"] == {}
    assert world.view("final-quarter-live")["head"].startswith(
        f"CANDLES UP TO {world.today:%d %b %Y}, 09:45")


def test_an_hour_without_all_its_quarters_is_not_used(world):
    world.file(RIM, 12, gaps={"AAA": (5, 6)})
    assert world.update(RIM, 11) == 0
    assert world.book("FINAL", "HOUR")["through"] % 10000 == 1115
    built = jobs._whole_hours(
        R.hours({"X": (np.array(files.slots(20260630)[:5]), paise([(1.0,) * 4] * 5))}),
        {"X": None}, {"X": files.slots(20260630)[5]}, files.slots(20260630)[24])
    assert [int(t) % 10000 for t in built["X"][0]] == [915]


def test_a_split_today_leaves_the_stock_out_until_the_evening(world):
    files.write(files.ex_today(world.folder), files.dump(
        {"day": number(world.today), "symbols": {"CUPCO": "Bonus 1:1"}}))
    world.file(RIM, 3)
    assert world.update(RIM, 2) == 0
    assert world.book("FINAL", "QUARTER")["trades"] == {}
    assert world.json("status.json")["update_problems"] == [
        "1 stock(s) are left out of the 1 HOUR and 15 MIN lists: CUPCO (a split or bonus "
        "today)."]


def test_without_the_list_of_splits_a_far_open_leaves_the_stock_out(world):
    found = {n: rows(world.today, world.quarters(n, RIM)[:3]) for n in world.stocks}
    found["CUPCO"] = rows(world.today, [tuple(x / 2 for x in c)
                                        for c in world.quarters("CUPCO", RIM)[:3]])
    day_file(world.folder, world.today, found)
    assert world.update(RIM, 2) == 0
    assert "CUPCO (today's open is far from the last close)" in world.json(
        "status.json")["update_problems"][1]


def test_charts_wait_for_the_prices_and_the_candles_of_earlier_days(world):
    world.file(RIM + 1, 3)
    before = snapshot(world.folder)
    assert world.update(RIM + 1, 2) == 0
    assert world.json("status.json")["charts_waiting"] == (
        f"CHARTS WAITING: daily prices of {world.today:%d %b %Y} are missing")
    assert snapshot(world.folder) == before
    assert world.run(RIM) == 0  # the prices of today, but no candles of it
    before = snapshot(world.folder)
    assert world.update(RIM + 1, 2) == 0
    assert world.json("status.json")["charts_waiting"] == (
        f"CHARTS WAITING: 15-minute candles of {world.today:%d %b %Y} are missing")
    assert snapshot(world.folder) == before


def test_a_signal_on_the_15_15_candle_is_bought_the_next_morning(tmp_path):
    # the cup completes today, so that the handle is short enough at the last candle
    first = (narrow(cup())[-22:] + narrow(HANDLE))
    second = [(c[0] + .1, c[1] + .1, c[2] + .1, c[3] + .1) for c in signal_today()]
    world = Short(tmp_path, [first, second], held_back=22)
    assert world.run(RIM - 1) == 0
    world.file(RIM, 25)
    assert world.update(RIM, 24) == 0
    found = trade(world)
    assert (found["signal"] % 10000, found["state"], found["mark"]) == (1515, "waiting", "LIVE")
    world.file(RIM, 25, complete=True)
    assert world.run(RIM) == 0
    assert trade(world)["state"] == "waiting"
    world.file(RIM + 1, 1)
    assert world.update(RIM + 1, 0) == 0
    found = trade(world)
    assert (found["buy"], found["price"]) == (
        files.slots(number(world.days[RIM + 1]))[0], second[0][0])
    assert found["mark"] == "LIVE" and found["check"] == ""


def test_the_quick_file_keeps_the_ipo_and_paper_folders_as_they_are(world):
    for name in ("paper", "live", "backtest", "event_candles"):
        folder = world.data / name
        folder.mkdir()
        (folder / "kept.json").write_text("{}", "utf-8")
    before = {p: p.read_bytes() for p in world.data.rglob("*") if "cup" not in p.parts
              and p.is_file()}
    world.file(RIM, 3)
    assert world.update(RIM, 2) == 0
    assert world.run(RIM) == 0
    assert {p: p.read_bytes() for p in world.data.rglob("*") if "cup" not in p.parts
            and p.is_file()} == before


# ---------------------------------------------------------------- the account with late data


def record(sell=None, sold=None, buy=0, price=100.0, score=1.0, ident="X") -> dict:
    return {"id": ident, "buy": buy, "price": price, "sell": sell, "sold": sold, "score": score,
            "last": price}


def test_a_late_sale_and_a_late_buy_in_the_account():
    days = weekdays(5, END)
    times = [number(d) * 10000 + h for d in days for h in (915, 930)]
    m = R.Market(np.array(times), np.ones(10), np.ones(10), {})
    account = {"through": times[0] - 1, "cash": books.CAPITAL, "value": books.CAPITAL,
               "held": {}, "taken": {}, "left": {}}
    trades = {"a": record(buy=times[1])}
    ledger.advance(account, m, trades)
    assert account["taken"] == {"a": 1000} and account["cash"] == 700_000
    trades["a"].update(sell=times[5], sold=110.0)  # known only now
    trades["b"] = record(buy=times[-1], ident="Y")  # the same day as the last step
    trades["c"] = record(buy=times[3], ident="Z")  # days ago
    ledger.advance(account, m, trades)
    assert list(account["held"]) == ["b"]
    assert account["left"] == {"c": ledger.TOO_LATE}
    assert account["cash"] == pytest.approx(
        700_000 + 1000 * 110 - R.COST * 1000 * 100 - account["held"]["b"] * 100)


# ---------------------------------------------------------------- a crash in the evening


class Crash(BaseException):
    pass


def candle_day(ready: World, tmp_path) -> World:
    """A copy after the evening of yesterday, with today's candles and one bad answer."""
    import copy
    import shutil

    world = copy.copy(ready)
    world.data, world.folder = tmp_path, tmp_path / "cup"
    shutil.copytree(ready.folder, world.folder)
    day = world.days[RIM]
    found = {n: rows(day, world.quarters(n, RIM)) for n in world.stocks}
    found["BBB"] = off(found["BBB"], 1.02)
    day_file(world.folder, day, found, complete=True)
    return world


def outcome(world: World) -> dict:
    """What must be the same however the job got there."""
    found = {k: v for k, v in snapshot(world.folder).items()
             if k.startswith(("books/", "views/", "new/")) or k == "activity.jsonl"}
    state = world.state()
    for key in ("quarter", "hour"):
        stored = store.load_candles(world.folder, state[key])
        found[key] = {s: (t.tobytes(), p.tobytes()) for s, (t, p) in stored.items()}
    found.pop("views/summary.json")  # it holds the number of the run
    again = wanted(world)
    found["wanted"] = {k: v for k, v in again.items() if k not in ("again", "history")}
    return found


@pytest.mark.parametrize("place", ["store.save_candles", "store.save_state", "quick.build",
                                   "candles.wanted", "candles.clean"])
def test_a_crash_in_the_candle_step_then_a_new_run(ready, tmp_path, monkeypatch, place):
    whole = candle_day(ready, tmp_path / "whole")
    evening(whole, RIM)
    broken = candle_day(ready, tmp_path / "broken")
    module = {"store": store, "quick": jobs.quick, "candles": candles}[place.split(".")[0]]
    name = place.split(".")[1]
    real = getattr(module, name)
    calls = []

    def crash(*args, **kwargs):
        # save_state: the second call is the candle pointer's, after that of the prices
        calls.append(1)
        if len(calls) < (2 if name == "save_state" else 1):
            return real(*args, **kwargs)
        raise Crash

    monkeypatch.setattr(module, name, crash)
    with pytest.raises(Crash):
        broken.run(RIM)
    monkeypatch.setattr(module, name, real)
    evening(broken, RIM)  # the same time, so the saved times are the same too
    assert outcome(broken) == outcome(whole)
    state = broken.state()
    assert state["candles_through"] == number(broken.days[RIM])
    assert (broken.folder / state["quick"]).exists()
    assert len(list(broken.folder.glob("quick-*"))) == 1
    assert len(list(broken.folder.glob("quarter-*"))) == 1
