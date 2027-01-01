"""The fixes of round 1: events once in a large file, left-out stocks, candles with volume 0,
and files that are on the disk before the pointer names them."""

from __future__ import annotations

import copy
import json
import os
import random
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

import numpy as np
import pytest
from cup_helpers import (
    HANDLE, RIM, SIGNAL, FakeCandles, Short, World, aggregate, bars, cup, day_file,
    five_rows, history_candles, index_value, market, quarter_rows, rows, rows_of, setup,
    signal_today, stocks, weekdays,
)
from test_cup_review import HourCup, ticking

from scanner import history
from scanner.cup import app, books, candles, events, files, jobs, lists, quick, store
from scanner.cup import cup_handle_rules as R
from scanner.cup.feed import FIVE, CupFeed
from scanner.feed import FeedDown
from scanner.indmoney import IndmoneyFeed, Quote
from scanner.market import IST, Timeframe

M15, H1 = Timeframe.M15, Timeframe.H1


# ---------------------------------------------------------------- each event once


def event(at: int) -> dict:
    return events.make("FINAL|DAILY|CUPCO~1", "CUPCO", 100.0, at, "near", 99.0, "Near \"x\".",
                       "LIVE", "2026-06-30T20:10:00+05:30")


def test_an_event_at_the_start_of_a_large_file_is_found(tmp_path):
    path = tmp_path / "activity.jsonl"
    assert events.add(path, [event(1)]) == 1
    filler = json.dumps({"of": "x", "id": "x", "text": "y" * 150}) + "\n"
    with open(path, "ab") as file:
        file.write(filler.encode() * 30_000)
    assert path.stat().st_size > 4 << 20
    assert events.add(path, [event(1)]) == 0
    whole = json.dumps(event(3), separators=(",", ":"))
    with open(path, "ab") as file:  # cut behind its id: it is not stored
        file.write(whole[: whole.index('"symbol"')].encode())
    assert events.add(path, [event(1), event(3)]) == 1
    last = path.read_bytes().split(b"\n")[-3:]
    assert json.loads(last[1]) == event(3) and last[2] == b""


# ---------------------------------------------------------------- saved_at


def test_events_and_records_have_the_time_of_saving(tmp_path, monkeypatch):
    world = Short(tmp_path, [signal_today()])
    assert world.run(RIM - 1) == 0
    before = {e["id"] for e in world.events()}
    world.file(RIM, 3)
    now = ticking(monkeypatch, datetime(*world.today.timetuple()[:3], 10, 14, 58, tzinfo=IST), 5)
    assert jobs.update(world.folder, lambda: now[0], files.slots(int(f"{world.today:%Y%m%d}"))[8],
                       set()) == 0
    saved = world.trade("FINAL", "QUARTER")["saved_at"]
    assert saved.endswith("10:15:03+05:30")
    new = [e for e in world.events() if e["id"] not in before and "|QUARTER|" in e["of"]]
    assert new and {(e["saved"], e["mark"]) for e in new} == {(saved, "REBUILT")}


# ---------------------------------------------------------------- left-out stocks


def test_a_left_out_stock_comes_back_without_new_events(tmp_path):
    world = HourCup(tmp_path)
    assert world.run(RIM - 1) == 0
    world.file(RIM, 13)
    assert world.update(RIM, 12) == 0

    def listed(chart: str) -> dict:
        view = world.view(f"final-{chart}-live")
        return {t["title"].split(" (")[0]: [r["key"] for r in t["rows"] if r["cells"][0] == "CUPCO"]
                for t in view["tables"]}

    def told() -> list[str]:
        return [e["id"] for e in world.events() if e["symbol"] == "CUPCO"]

    def counted() -> int:
        return world.json("views/summary.json")["FINAL-HOUR"]["count"]

    first, events_before, count = listed("hour"), told(), counted()
    trades = world.book("FINAL", "HOUR")["trades"]
    watch = world.book("FINAL", "HOUR")["watch"]
    assert any(first.values())

    world.file(RIM, 15, gaps={"CUPCO": range(13, 15)})  # no new whole hour for the book
    assert world.update(RIM, 14) == 0
    for chart in ("hour", "quarter"):
        assert not any(listed(chart).values())
    assert counted() < count
    assert world.book("FINAL", "HOUR")["trades"] == trades
    assert world.book("FINAL", "HOUR")["watch"] == watch
    assert told() == events_before

    world.file(RIM, 16)
    assert world.update(RIM, 15) == 0
    assert listed("hour") == first and counted() == count
    assert world.book("FINAL", "HOUR")["watch"] == watch
    assert [i for i in told() if "|left|" in i or "|near|" in i] == [
        i for i in events_before if "|left|" in i or "|near|" in i]


# ---------------------------------------------------------------- volume 0


def answer(day: date, candles: list[tuple], empty: set[int], make=five_rows) -> list[list[int]]:
    """The rows INDmoney sends, with volume 0 in the slots `empty`."""
    return [[*r, 0] if i in empty else r for i, r in enumerate(make(day, candles))]


def test_candles_with_volume_0_and_moving_prices(tmp_path):
    day = date(2026, 6, 30)
    slots = files.slots(20260630)
    moving, flat = (10.0, 11.0, 9.0, 10.5), (10.5, 10.5, 10.5, 10.5)
    found = answer(day, [moving, moving, flat, moving, moving], {1, 2, 4})
    api = FakeCandles(["A"], {("A", "5minute"): found})
    now = datetime(2026, 6, 30, 9, 37, tzinfo=IST)  # the fifth candle is still running
    start = now.replace(hour=0, minute=0)
    feed = CupFeed(tmp_path, now, fetch=api, token="t")
    got = feed.batch(FIVE, ["A"], start, now)["A"]
    assert got == [found[0], found[1][:5], found[3]]
    assert feed.untraded_of("A", FIVE) == {slots[2]}

    # 1 hour: the 12:15 candle is still running at 12:20.
    hourly = [[202606300915 + 100 * i, *r[1:]] for i, r in
              enumerate(answer(day, [moving, flat, moving, moving], {0, 1, 2, 3}, quarter_rows))]
    later = now.replace(hour=12)
    feed = CupFeed(tmp_path, later, fetch=FakeCandles(["A"], {("A", "60minute"): hourly}),
                   token="t")
    assert feed.batch(H1, ["A"], start, later)["A"] == [hourly[0][:5], hourly[2][:5]]
    assert feed.untraded_of("A", H1) == {hourly[1][0]}

    def sent(candles: list) -> list[dict]:
        return [{"ts": int(datetime.strptime(str(r[0]), "%Y%m%d%H%M").replace(
            tzinfo=IST).timestamp()), "o": r[1] / 100, "h": r[2] / 100, "l": r[3] / 100,
            "c": r[4] / 100, "v": r[5] if len(r) > 5 else 100} for r in candles]

    ipo = IndmoneyFeed(tmp_path, later, fetch=api, token="t")
    quarters = answer(day, [moving, moving, flat, moving, moving], {1, 2, 4}, quarter_rows)
    assert [c.start.minute for c in ipo._candles("A", M15, sent(quarters[:4]))] == [15, 0]
    assert ipo._candles("A", H1, sent(hourly)) == [] and ipo.problems == []
    assert {int(f"{at:%Y%m%d%H%M}") for _, at in ipo.untraded["A"]} == {
        files.slots(20260630, 15)[2], hourly[1][0]}


def test_a_stock_with_such_candles_is_not_left_out_and_its_hour_is_built(tmp_path, monkeypatch):
    world = Short(tmp_path, [signal_today()])
    assert world.run(RIM - 1) == 0
    day = world.today
    empty = {3 * quarter + i for quarter in (0, 1, 3) for i in range(3)}
    charts = {("CUPCO", "5minute"): answer(day, world.quarters("CUPCO", RIM)[:4], empty, rows)}
    for name in ("AAA", "BBB"):
        charts[name, "5minute"] = rows(day, world.quarters(name, RIM)[:4])
    names = ["CUPCO", "AAA", "BBB"]
    now = datetime(day.year, day.month, day.day, 10, 15, 25, tzinfo=IST)
    feed = CupFeed(tmp_path / "feed", now, fetch=FakeCandles(names, charts), token="t")
    got = feed.batch(FIVE, names, now.replace(hour=0), now)
    day_file(world.folder, day, got,
             {n: sorted(feed.untraded_of(n, FIVE)) for n in names})
    built: dict = {}
    real = candles.together

    def together(found: dict, minutes: int) -> dict:
        made = real(found, minutes)
        if minutes == 60:
            built.update(made)
        return made

    monkeypatch.setattr(candles, "together", together)
    assert world.update(RIM, 3) == 0
    assert not any("CUPCO" in p for p in world.json("status.json")["update_problems"])
    first = aggregate(world.quarters("CUPCO", RIM)[:4])
    assert built["CUPCO"][1][:, 0].tolist() == [round(x * 100) for x in first]


# ---------------------------------------------------------------- on the disk before the pointer


def watched(monkeypatch, old: tuple = ()) -> list[str]:
    """At every save of store.json: are the files it newly points at flushed by then?"""
    flushed: set[int] = set()
    seen: list[str] = []
    real_sync, real_save = os.fsync, store.save_state

    def fsync(fd):
        flushed.add(os.fstat(fd).st_ino)
        real_sync(fd)

    def save_state(folder, state):
        for key in ("prices", "five", "quarter", "hour", "quick"):
            name = state.get(key)
            if not name or name in old:  # made by the test, not by the job
                continue
            path = folder / name
            for one in sorted(path.iterdir()) if path.is_dir() else [path]:
                assert one.stat().st_ino in flushed, f"{one} was not flushed"
            seen.append(key)
        real_save(folder, state)

    monkeypatch.setattr(os, "fsync", fsync)
    monkeypatch.setattr(store, "save_state", save_state)
    return seen


def test_new_files_are_flushed_before_the_pointer_moves(tmp_path, monkeypatch):
    world = Short(tmp_path, [signal_today()])
    assert world.run(RIM - 1) == 0
    world.file(RIM, complete=True)
    seen = watched(monkeypatch, ("prices-00001.npz", "quarter-00001", "hour-00001"))
    assert world.run(RIM) == 0
    assert set(seen) == {"prices", "quarter", "hour", "quick"}


def test_the_files_of_the_setup_are_flushed_before_the_pointer_is_made(tmp_path, monkeypatch):
    world = Short(tmp_path / "w", [signal_today()])
    pack = tmp_path / "pack"
    (pack / store.PRICES_FOLDER).mkdir(parents=True)
    R.save(R.load(world.folder / "prices-00001.npz"), pack / store.PRICES_FOLDER / "all.npz")
    for name, source in store.CANDLE_FOLDERS.items():
        kept = "quarter" if name == "five" else name  # this world has no 5-minute store
        R.save_candles(R.load_candles(world.folder / f"{kept}-00001"), pack / source)
        os.chmod(next((pack / source).iterdir()), 0o444)
    (pack / store.NSE_FOLDER).mkdir()
    seen = watched(monkeypatch)
    store.setup(tmp_path / "data" / "cup", pack)
    assert seen == ["prices", "five", "quarter", "hour"]


# ---------------------------------------------------------------- fix round 2: a saved buy


def narrowed(candles: list[tuple], by: float) -> list[tuple]:
    return [tuple(round(100 - (100 - x) * by, 2) for x in c) for c in candles]


class Hours(Short):
    """As HourCup, but today's candles are `hours`, and NSE's day is made of them."""

    def __init__(self, data: Path, hours: list[tuple], by: float = .6) -> None:
        today = []
        for o, h, low, c in hours:  # 4 quarters whose hour is this candle
            today += [(o, h, low, c), *[(c, c, c, c)] * 3]
        today = today[:25]
        daily = history_candles() + [aggregate(today)]
        found = stocks(daily)
        self.todays = [today]
        lead = setup()[RIM - (154 - len(cup())):RIM] + narrowed(cup(), by)
        days = weekdays(len(daily), date(2026, 6, 30))
        hour = {"CUPCO": bars(days[:RIM], lead, 60)}
        quarter = {"CUPCO": bars(days[:RIM], lead[-150:], 15)}
        for name in ("AAA", "BBB"):
            hour[name] = bars(days[:RIM], found[name][RIM - 154:RIM], 60)
            quarter[name] = bars(days[:RIM], found[name][RIM - 150:RIM], 15)
        World.__init__(self, data, found, RIM, date(2026, 6, 30), quarter=quarter, hour=hour)
        self.today = self.days[RIM]


def answer_of(world: Short, count: int, missing=(), changed: dict | None = None,
              complete: bool = False) -> None:
    """new/<today>.json: the first `count` candles. The slots `missing` had no trades."""
    slots = files.slots(int(f"{world.today:%Y%m%d}"))
    found = {}
    for name in world.stocks:
        candles = list(world.quarters(name, RIM))
        if name == "CUPCO":
            for i, candle in (changed or {}).items():
                candles[i] = candle
        gone = missing if name == "CUPCO" else ()
        found[name] = [r for n, r in enumerate(rows(world.today, candles[:count]))
                       if n // 3 not in gone]
    day_file(world.folder, world.today, found,
             {"CUPCO": [slot for i in missing for slot in slots[3 * i:3 * i + 3]]},
             complete=complete)


def round_of(world: Short, slot: int, **more) -> None:
    answer_of(world, slot + 1, **more)
    assert world.update(RIM, slot) == 0


def at_slot(world: Short, slot: int) -> int:
    return files.slots(int(f"{world.today:%Y%m%d}"), 15)[slot]


BUY_AT = (101.35, 101.62, 101.08, 101.35)  # a quiet candle after the signal
EARLIER = (101.0, 101.5, 100.8, 101.2)  # the one that comes late


def quarter_day(after: dict) -> list[tuple]:
    """The signal at slot 2, quiet candles, and `after`: slot -> candle, which stays from there."""
    today = signal_today()
    for slot, candle in sorted(after.items()):
        today[slot:] = [candle] * (25 - slot)
    return today


def trade_without_its_10_00_candle(world: Short) -> dict:
    """Signal at 09:45, no 10:00 candle, bought on the 10:15 candle."""
    round_of(world, 2)
    round_of(world, 4, missing=(3,))
    trade = world.trade("FINAL", "QUARTER")
    assert (trade["state"], trade["buy"], trade["price"]) == ("open", at_slot(world, 4), 101.35)
    return trade


def test_the_stop_works_after_a_candle_before_the_buy_arrived_late(tmp_path):
    fall = (101.0, 101.2, 91.0, 91.22)
    world = Short(tmp_path, [quarter_day({3: BUY_AT, 7: fall, 8: (91.22, 91.4, 91.0, 91.22)})])
    assert world.run(RIM - 1) == 0
    saved = trade_without_its_10_00_candle(world)
    round_of(world, 6, changed={3: EARLIER})  # now R would buy at 10:00
    assert world.trade("FINAL", "QUARTER")["state"] == "open"
    round_of(world, 7, changed={3: EARLIER})
    trade = world.trade("FINAL", "QUARTER")
    assert (trade["state"], trade["why"], trade["sell"]) == ("closed", "stop", at_slot(world, 7))
    assert (trade["buy"], trade["price"], trade["stop"]) == (saved["buy"], 101.35, saved["stop"])
    assert trade["sold"] == saved["stop"] == pytest.approx(.97 * 101.35)
    assert [e["price"] for e in world.events() if "|QUARTER|" in e["of"] and e["kind"] == "stop"
            and e["of"].startswith("FINAL")] == [saved["stop"]]
    answer_of(world, 25, changed={3: EARLIER}, complete=True)
    assert world.run(RIM) == 0
    trade = world.trade("FINAL", "QUARTER")
    assert (trade["state"], trade["sold"]) == ("closed", saved["stop"])


def test_the_average_works_after_a_candle_before_the_buy_arrived_late(tmp_path):
    up, down = (140.0, 140.5, 139.5, 140.0), (99.5, 99.8, 98.6, 99.0)
    world = Short(tmp_path, [quarter_day({3: BUY_AT, 5: up, 20: down,
                                          21: (98.9, 99.2, 98.6, 99.0)})])
    assert world.run(RIM - 1) == 0
    saved = trade_without_its_10_00_candle(world)
    round_of(world, 22, changed={3: EARLIER})
    trade = world.trade("FINAL", "QUARTER")
    assert (trade["state"], trade["why"], trade["sell"], trade["sold"]) == (
        "closed", "average", at_slot(world, 21), 98.9)
    assert trade["buy"] == saved["buy"] and trade["sold"] > saved["stop"]


@pytest.mark.parametrize("comes", ["the 10:00 candle late", "the buy candle gone"])
def test_the_evening_job_follows_the_saved_buy(tmp_path, comes):
    fall = (95.0, 95.2, 91.0, 91.22)  # opens below the stop
    world = Short(tmp_path, [quarter_day({3: BUY_AT, 7: fall})])
    assert world.run(RIM - 1) == 0
    saved = trade_without_its_10_00_candle(world)
    if comes == "the buy candle gone":
        answer_of(world, 25, missing=(3, 4), complete=True)
    else:
        answer_of(world, 25, changed={3: EARLIER}, complete=True)
    assert world.run(RIM) == 0
    trade = world.trade("FINAL", "QUARTER")
    assert (trade["state"], trade["why"], trade["sell"]) == ("closed", "stop", at_slot(world, 7))
    assert (trade["buy"], trade["price"]) == (saved["buy"], 101.35)
    assert trade["sold"] == 95.0  # the open, as it is below the stop
    account = world.book("FINAL", "QUARTER")["account"]
    assert account["held"] == {}


RAW_DAY = [(98.2, 98.5, 96.9, 97.3), *[(97.3, 97.8, 97.0, 97.5)] * 4,
           (99.5, 101.5, 99.4, 101.0), (101.0, 102.0, 100.8, 101.8), (101.5, 101.8, 101.0, 101.3)]
RAW_LATE = (101.5, 101.8, 101.01, 101.3)  # the low of the retest, a paisa higher


def test_the_target_works_after_the_low_of_the_retest_changed(tmp_path):
    top = (101.5, 122.0, 101.2, 121.0)
    world = Short(tmp_path, [(RAW_DAY + [RAW_LATE] * 4 + [top] + [top] * 20)[:25]])
    assert world.run(RIM - 1) == 0
    round_of(world, 7)
    saved = world.trade("RAW", "QUARTER")
    assert (saved["state"], saved["buy"], saved["price"]) == ("open", at_slot(world, 7), 101.0)
    round_of(world, 11, changed={7: RAW_LATE})
    assert world.trade("RAW", "QUARTER")["state"] == "open"
    round_of(world, 12, changed={7: RAW_LATE})
    trade = world.trade("RAW", "QUARTER")
    assert (trade["state"], trade["why"], trade["sell"]) == ("closed", "target", at_slot(world, 12))
    assert (trade["price"], trade["sold"]) == (101.0, saved["target"])


def hour_of(candles: list[tuple]) -> list[tuple]:
    return narrowed(candles, .6)


def test_the_stop_on_1_hour_after_the_candle_before_the_buy_arrived_late(tmp_path):
    handle = hour_of(HANDLE)
    buy = (101.6, 101.9, 101.3, 101.6)
    hours = [*handle, buy, buy, (101.0, 101.2, 91.0, 91.22), (91.2, 91.4, 91.0, 91.2)]
    world = Hours(tmp_path, hours)
    assert world.run(RIM - 1) == 0
    gap = range(12, 16)  # the hour of 12:15
    round_of(world, 11)
    round_of(world, 19, missing=gap)
    saved = world.trade("FINAL", "HOUR")
    assert (saved["state"], saved["buy"], saved["price"]) == ("open", at_slot(world, 16), 101.6)
    late = {12: (101.2, 101.9, 101.1, 101.6)}
    round_of(world, 23, changed=late)
    trade = world.trade("FINAL", "HOUR")
    assert (trade["state"], trade["why"], trade["sell"]) == ("closed", "stop", at_slot(world, 20))
    assert (trade["buy"], trade["sold"]) == (saved["buy"], saved["stop"])


def test_the_target_on_1_hour_after_the_low_of_the_retest_changed(tmp_path):
    first = (98.0, 98.4, 95.8, 96.4)
    hours = [first, (96.4, 97.0, 96.0, 96.6), (96.6, 97.0, 96.2, 96.8), (96.8, 97.2, 96.4, 97.0),
             (96.8, 97.2, 96.4, 97.0)]
    # today: 7 hours. The two green closes need 5 candles after the cup was complete.
    hours = [first, *[(96.4, 97.0, 96.0, 96.6)] * 3, (99.5, 101.5, 99.4, 101.0),
             (101.0, 102.0, 100.8, 101.8), (101.5, 101.8, 101.0, 101.3)]
    world = Hours(tmp_path, hours)
    assert world.run(RIM - 1) == 0
    answer_of(world, 25, complete=True)
    assert world.run(RIM) == 0
    saved = world.trade("RAW", "HOUR")
    assert (saved["state"], saved["buy"], saved["price"]) == ("open", at_slot(world, 24), 101.0)
    m = short_market(world, R.HOUR)
    later = with_candles(m, {202607010915: (101.5, 130.0, 101.2, 129.0)},
                         changed={saved["buy"]: RAW_LATE})
    book, _ = books.update(world.book("RAW", "HOUR"), later, "RAW", world.clock(RIM), NEXT, False,
                           {}, daily=store.load_prices(world.folder, world.state()))
    trade = next(iter(book["trades"].values()))
    assert (trade["state"], trade["why"], trade["sold"]) == ("closed", "target", saved["target"])


def short_market(world: Short, frame: R.Frame) -> R.Market:
    state = world.state()
    daily = store.load_prices(world.folder, state)
    R.prepare(daily)
    key = "hour" if frame == R.HOUR else "quarter"
    return R.intraday(daily, frame, store.load_candles(world.folder, state[key]))


# ---------------------------------------------------------------- the saved buy, candle by candle

NEXT = jobs.next_regular_day(set())
NOW = datetime(2026, 6, 30, 20, 10, tzinfo=IST)


def with_candles(m: R.Market, new: dict | None = None, gone=(), changed: dict | None = None,
                 factor: float = 1.0, name: str = "CUPCO") -> R.Market:
    """The market with other candles of one stock: time -> candle in rupees. `factor`: all its
    older prices are rescaled."""
    s = m.stocks[name]
    found = {int(m.days[d]): s.raw[:, i] / 100 * factor for i, d in enumerate(s.day)}
    for at, candle in {**(changed or {}), **(new or {})}.items():
        found[int(at)] = np.array(candle, float)
    for at in gone:
        found.pop(at, None)
    days = np.union1d(m.days, np.array(sorted(found), np.int64))
    nifty = [index_value(i) for i in range(len(days))]
    stocks_ = {}
    for other in m.stocks.values():
        if other.id == name:
            times = np.array(sorted(found), np.int64)
            raw = np.rint(np.array([found[t] for t in times.tolist()]).T * 100).astype(np.int64)
        else:
            times, raw = m.days[other.day], other.raw
        n = len(times)
        made = R.Stock(other.id, other.symbol, np.searchsorted(days, times), raw,
                       np.full(n, 1000.0), np.ones(n, bool))
        made.adjust()
        stocks_[other.id] = made
    out = R.Market(days, np.array(nifty), np.array(nifty), stocks_, R.DAILY)
    if m.frame == R.DAILY:
        R.prepare(out)
        return out
    # A short chart: its daily checks are not made here, only its own candles count.
    out.frame, out.rising = m.frame, np.ones(len(days), bool)
    for other in out.stocks.values():
        none = np.full(len(other.c), np.nan)
        other.s6 = other.s12 = other.r12 = other.range20 = none
        other.avg = {n: R.average(other.c, n) for n in (50, 100, 150, 200)}
        other.ath = np.maximum.accumulate(other.h)
    return out


DAYS = weekdays(400, date(2027, 6, 30))
RAW_TAIL = [(102.0, 103.0, 101.5, 102.8), (102.0, 103.2, 101.6, 103.0),
            (103.0, 103.6, 102.4, 103.4)]  # a second green close


def daily_market(*after: tuple) -> R.Market:
    candles = setup(*after)
    return market(stocks(candles), DAYS[:len(candles)])


def day(row: int) -> int:
    return int(f"{DAYS[row]:%Y%m%d}")


def up_to(m: R.Market, row: int) -> R.Market:
    return with_candles(m, gone=[d for d in m.days.tolist() if d > day(row)])


def after_buy(version: str, *tail: tuple) -> tuple[R.Market, dict, dict]:
    """(market, book, its one trade) with a saved buy on the last candle of the market."""
    if version == "FINAL":
        m = daily_market(*tail)
    else:
        m = daily_market(*RAW_TAIL, *tail)
    book, _ = books.update(None, m, version, NOW, NEXT, True, {})
    trade = next(t for t in book["trades"].values() if t["buy"] is not None)
    return m, book, trade


def followed(book: dict, m: R.Market, version: str, steps: dict | None = None) -> dict:
    book, _ = books.update(book, m, version, NOW, NEXT, True, steps or {})
    return next(t for t in book["trades"].values() if t["buy"] is not None)


BOUGHT = (101.5, 103.0, 100.5, 102.0)
RETEST = (101.5, 102.0, 100.5, 101.2)


def row_after(m: R.Market) -> int:
    return int(f"{DAYS[len(m.stocks['CUPCO'].c)]:%Y%m%d}")


@pytest.mark.parametrize("gone", [(), ("buy",), ("rim",), ("done",), ("signal",),
                                  ("buy", "rim", "done", "ready", "signal")])
def test_final_is_sold_at_the_stop_whichever_saved_candle_is_gone(gone):
    m, book, saved = after_buy("FINAL", BOUGHT)
    assert saved["state"] == "open" and saved["stop"] == pytest.approx(.9 * 101.5)
    low = with_candles(m, {row_after(m): (99.0, 99.5, 90.0, 95.0)},
                       gone=[saved[name] for name in gone],
                       changed={} if "buy" in gone else {saved["buy"]: (101.6, 103.0, 100.5, 102)})
    trade = followed(book, low, "FINAL")
    assert (trade["state"], trade["why"], trade["sell"]) == ("closed", "stop", row_after(m))
    assert (trade["buy"], trade["price"], trade["sold"]) == (saved["buy"], 101.5, saved["stop"])
    assert trade["held"] == 2


@pytest.mark.parametrize("candle,sold", [((80.0, 85.0, 79.0, 82.0), 80.0),
                                         ((99.0, 99.5, 91.0, 95.0), None)])
def test_final_gaps_below_the_stop(candle, sold):
    m, book, saved = after_buy("FINAL", BOUGHT)
    trade = followed(book, with_candles(m, {row_after(m): candle}), "FINAL")
    assert trade["sold"] == (saved["stop"] if sold is None else sold)


def test_final_stop_on_the_buy_day_is_at_the_stop_price():
    m, book, saved = after_buy("FINAL", BOUGHT)
    changed = with_candles(m, changed={saved["buy"]: (85.0, 103.0, 84.0, 86.0)})
    trade = followed(book, changed, "FINAL")
    assert (trade["why"], trade["sell"], trade["sold"]) == ("stop", saved["buy"], saved["stop"])


def test_final_close_below_the_average_on_the_buy_day():
    m, book, saved = after_buy("FINAL", BOUGHT)
    for trade in book["trades"].values():
        trade["stop"] = 80.0  # below the average, so that the stop is not touched first
    changed = with_candles(m, changed={saved["buy"]: (101.5, 103.0, 85.0, 86.0)})
    assert saved["average"] > 86.0
    due = followed(book, changed, "FINAL")
    assert (due["state"], due["due"]) == ("open", True)
    trade = followed(book, with_candles(changed, {row_after(m): (87.0, 88.0, 86.0, 87.5)}),
                     "FINAL")
    assert (trade["why"], trade["sell"], trade["sold"]) == ("average", row_after(m), 87.0)


def test_final_a_saved_price_at_the_handle_low_is_still_followed():
    m, book, saved = after_buy("FINAL", BOUGHT)
    for trade in book["trades"].values():
        trade["handle_low"] = trade["price"] + 5  # R would skip such a buy
    trade = followed(book, with_candles(m, {row_after(m): (99.0, 99.5, 90.0, 95.0)}), "FINAL")
    assert (trade["why"], trade["sold"]) == ("stop", saved["stop"])


def test_raw_is_not_sold_on_the_buy_day_has_no_stop_and_takes_a_gap_above_the_target():
    m, book, saved = after_buy("RAW", RETEST)
    assert saved["state"] == "open" and saved["stop"] is None
    high = saved["target"] + 3
    same = followed(book, with_candles(m, changed={saved["buy"]: (101.5, high, 50.0, 101.2)}),
                    "RAW")
    assert same["state"] == "open"
    later = with_candles(m, {row_after(m): (high, high + 1, high - 1, high)})
    trade = followed(book, later, "RAW")
    assert (trade["why"], trade["sold"]) == ("target", high)


@pytest.mark.parametrize("gone", [("buy",), ("signal", "first"), ("buy", "rim", "signal")])
def test_raw_reaches_the_target_whichever_saved_candle_is_gone(gone):
    m, book, saved = after_buy("RAW", RETEST)
    top = (110.0, saved["target"], 109.0, 112.0)
    changed = with_candles(m, {row_after(m): top}, gone=[saved[name] for name in gone])
    trade = followed(book, changed, "RAW")
    assert (trade["why"], trade["buy"], trade["price"], trade["sold"]) == (
        "target", saved["buy"], saved["price"], saved["target"])


@pytest.mark.parametrize("version", ["FINAL", "RAW"])
def test_after_a_split_the_saved_scaled_stop_and_target_are_used(version):
    m, book, saved = after_buy(version, BOUGHT if version == "FINAL" else RETEST)
    split = row_after(m)
    factor = 1 / 3
    level = saved["stop"] if version == "FINAL" else saved["target"]
    near = round(level * factor, 2)
    candle = ((33.0, 33.2, near - .5, 33.0) if version == "FINAL"
              else (36.0, near + .5, 35.5, 36.0))
    later = with_candles(m, {split: candle}, factor=factor)
    trade = followed(book, later, version, {"CUPCO": [(split, factor, "split")]})
    assert trade["state"] == "closed" and trade["sell"] == split
    assert trade["stop"] == (saved["stop"] and saved["stop"] * factor)
    assert trade["target"] == (saved["target"] and saved["target"] * factor)
    want = trade["stop"] if version == "FINAL" else max(candle[0], trade["target"])
    assert trade["sold"] == want


def test_a_waiting_signal_whose_candle_is_gone_is_still_bought():
    m = daily_market()
    book, _ = books.update(None, m, "FINAL", NOW, NEXT, True, {})
    saved = next(iter(book["trades"].values()))
    assert saved["state"] == "waiting"
    later = with_candles(m, {row_after(m): BOUGHT},
                         gone=[saved["signal"], saved["rim"], saved["done"]])
    trade = followed(book, later, "FINAL")
    assert (trade["state"], trade["buy"], trade["price"]) == ("open", row_after(m), 101.5)


# ---------------------------------------------------------------- random candles after the buy


def always_followed(book: dict, m: R.Market) -> None:
    """No open trade that the candles of `m` would have sold."""
    for key, rec in book["trades"].items():
        if rec["state"] != "open":
            continue
        s = m.stocks[rec["id"]]
        at = m.days[s.day]
        if book["version"] == "FINAL":
            rows_ = np.flatnonzero(at >= rec["buy"])
            assert not [i for i in rows_ if s.l[i] <= rec["stop"]], (key, "stop")
            assert not [i for i in rows_ if s.c[i] < s.avg[100][i] and i + 1 < len(at)], (
                key, "average")
        else:
            assert not [i for i in np.flatnonzero(at > rec["buy"]) if s.h[i] >= rec["target"]], (
                key, "target")


def walk(rng: random.Random, price: float, count: int) -> list[tuple]:
    out = []
    for _ in range(count):
        o = round(price * (1 + rng.gauss(0, .012)), 2)
        price = round(o * (1 + rng.gauss(.001, .025)), 2)
        high = round(max(o, price) * (1 + abs(rng.gauss(0, .012))), 2)
        low = round(min(o, price) * (1 - abs(rng.gauss(0, .012))), 2)
        out.append((o, high, low, price))
    return out


def nudge(rng: random.Random, candle: tuple) -> tuple:
    o, h, low, c = (round(x + rng.choice((-.03, -.01, 0, .01, .03)), 2) for x in candle)
    return o, max(o, h, low, c), min(o, h, low, c), c


@pytest.mark.parametrize("version", ["FINAL", "RAW"])
def test_random_candles_after_the_buy_never_freeze_a_trade(version):
    first = BOUGHT if version == "FINAL" else RETEST
    base, start, saved = after_buy(version, first)
    sold = bought = 0
    for seed in range(60):
        rng = random.Random(seed)
        book = copy.deepcopy(start)
        tail = walk(rng, first[3], rng.randint(3, 25))
        truth = {day(len(base.stocks["CUPCO"].c) + i): c for i, c in enumerate(tail)}
        old = [t for t in base.days.tolist() if t >= saved["rim"]]
        late = set(rng.sample(old + list(truth), 4))  # not there at first
        gone: set[int] = set()
        changed: dict[int, tuple] = {}
        factor, steps = 1.0, {}
        times = list(truth)
        for step in range(1, len(times) + 1):
            if rng.random() < .3:
                gone.add(rng.choice(old + times[:step]))
            if rng.random() < .3:
                at = rng.choice(old[-3:] + times[:step])
                candle = changed.get(at) or truth.get(at) or tuple(
                    base.stocks["CUPCO"].raw[:, int(np.searchsorted(base.days, at))] / 100)
                changed[at] = nudge(rng, candle)
            if rng.random() < .3:
                late.discard(rng.choice(sorted(late) or [0]))
            new = {t: truth[t] for t in times[:step]}
            if not steps and rng.random() < .05:
                factor, split = .5, times[step - 1]
                steps = {"CUPCO": [(split, factor, "split")]}
            if steps:  # the adjusted prices of before the split
                split = steps["CUPCO"][0][0]
                new = {t: c if t >= split else tuple(x * factor for x in c)
                       for t, c in new.items()}
                edits = {t: c if t >= split else tuple(x * factor for x in c)
                         for t, c in changed.items()}
            else:
                edits = changed
            seen = (gone | late) - set()
            m = with_candles(base, {**new, **{t: c for t, c in edits.items()
                                              if t in new or t <= base.days[-1]}},
                             gone=[t for t in seen if t != times[step - 1] or rng.random() < .5],
                             factor=factor)
            if steps or rng.random() < .5:  # an evening job: it compares and knows the splits
                book, _ = books.update(book, m, version, NOW, NEXT, True, steps)
            else:  # a chart update
                book, _ = books.update(book, m, version, NOW, NEXT, False, {},
                                       through=book["scaled_through"])
            always_followed(book, m)
        rec = next(r for r in book["trades"].values() if r["rim"] == saved["rim"])
        assert rec["buy"] == saved["buy"]  # the saved buy stays
        assert rec["price"] == pytest.approx(
            saved["price"] * (factor if steps and saved["buy"] < steps["CUPCO"][0][0] else 1))
        bought += 1
        sold += rec["state"] == "closed"
    assert bought == 60 and sold > 10


@pytest.mark.parametrize("seed", range(6))
def test_random_candles_through_the_real_jobs(tmp_path, seed):
    rng = random.Random(seed)
    if seed % 2:
        today = RAW_DAY + walk(rng, 101.3, 25 - len(RAW_DAY))
        today = [*today[:8], *walk(rng, 103.0, 17)]
        first, version = 7, "RAW"
    else:
        today = signal_today()[:4] + walk(rng, 101.35, 21)
        first, version = 3, "FINAL"
    world = Short(tmp_path, [today])
    assert world.run(RIM - 1) == 0
    round_of(world, first)
    assert world.trade(version, "QUARTER")["buy"] == at_slot(world, first)
    late = set(rng.sample(range(0, 20), 2))
    gone: set[int] = set()
    changed: dict[int, tuple] = {}
    for slot in sorted(rng.sample(range(first + 1, 24), 4)):
        gone.add(rng.randrange(slot))
        at = rng.randrange(slot)
        changed[at] = nudge(rng, today[at])
        late -= {rng.randrange(25)}
        round_of(world, slot, missing=sorted((gone | late) & set(range(slot))), changed=changed)
        check_chart(world, version, slot)
    answer_of(world, 25, missing=sorted(gone), changed=changed, complete=True)
    assert world.run(RIM) == 0
    m = short_market(world, R.QUARTER)
    always_followed(world.book(version, "QUARTER"), m)


def check_chart(world: Short, version: str, slot: int) -> None:
    """After a chart update: by the candles that the update had."""
    state = world.state()
    daily, kept, peaks = quick.load(world.folder / state["quick"])
    doc = world.json(f"new/{world.today:%Y%m%d}.json")
    new = candles.together(
        {s: candles.arrays(found) for s, found in doc["candles"].items() if found}, 15)
    m = quick.intraday(daily, R.QUARTER, R.add_candles(kept["quarter"], new), peaks["quarter"])
    always_followed(world.book(version, "QUARTER"), m)


# ---------------------------------------------------------------- CHECK PRICES only with candles


def test_a_stock_whose_candles_of_today_are_not_stored_yet_is_not_checked(tmp_path):
    world = Short(tmp_path, [signal_today()])
    o, h, low, c = world.stocks["CUPCO"][RIM]
    world.stocks["CUPCO"][RIM] = (o, round(h * 1.02, 2), low, c)  # NSE's high is not in them
    world.serve(RIM)
    assert world.run(RIM - 1) == 0
    round_of(world, 2)
    round_of(world, 5)
    assert world.trade("FINAL", "QUARTER")["mark"] == "LIVE"
    answer_of(world, 25, complete=True)
    assert world.run(RIM) == 0
    assert world.json("wanted.json")["again"]  # its candles are asked for once more

    def checks() -> list:
        found = [e for e in world.events() if e["kind"] == "check"]
        return found + [t["check"] for v in files.VERSIONS for c_ in ("HOUR", "QUARTER")
                        for t in world.book(v, c_)["trades"].values() if t["check"]]

    assert checks() == []
    again = rows(world.today, world.quarters("CUPCO", RIM))
    day_file(world.folder, world.today, {"CUPCO": again}, complete=True,
             name=f"{world.today:%Y%m%d}-again.json")
    assert world.run(RIM, "21:00") == 0
    assert checks() == []


def test_a_real_difference_is_still_reported():
    m, book, saved = after_buy("FINAL", BOUGHT)
    changed = with_candles(m, changed={saved["buy"]: (101.9, 103.0, 100.5, 102.0)})
    trade = followed(book, changed, "FINAL")
    assert trade["check"].startswith("CHECK PRICES: the new calculation buys at 101.90")
    assert trade["price"] == 101.5
    short = up_to(m, len(m.stocks["CUPCO"].c) - 2)  # up to the signal only
    for rec in book["trades"].values():
        rec["check"] = ""
    assert followed(book, short, "FINAL")["check"] == ""


# ---------------------------------------------------------------- marks, disk and texts


@pytest.mark.parametrize("price,level,text", [
    (96.99, {"stop": 97.0}, "STOP TOUCHED TODAY"), (97.0, {"stop": 97.0}, "STOP TOUCHED TODAY"),
    (97.01, {"stop": 97.0}, ""), (110.0, {"target": 110.0}, "TARGET TOUCHED TODAY"),
    (109.99, {"target": 110.0}, "")])
def test_a_trade_bought_today_is_marked_by_the_live_price(price, level, text):
    level = {"symbol": "A", "kind": "open", "line": 100.0, "stop": None, "target": None,
             "since": 202606300915, "day": None, **level}
    quote = Quote(Decimal(str(price)), Decimal("100"), Decimal("120"), Decimal("80"), None)
    got = app.price_mark(level, quote, date(2026, 6, 30))
    assert got["text"] == (f"{text}, provisional" if text else "")


def test_books_and_the_pointer_are_flushed_before_they_take_their_place(tmp_path, monkeypatch):
    flushed: set[int] = set()
    placed: list[str] = []
    real_sync, real_replace = os.fsync, files.replace

    def fsync(fd):
        flushed.add(os.fstat(fd).st_ino)
        real_sync(fd)

    def replace(part, path):
        if path.name == "store.json" or path.parent.name == "books":
            assert part.stat().st_ino in flushed, path.name
            placed.append(path.name)
        real_replace(part, path)

    monkeypatch.setattr(os, "fsync", fsync)
    monkeypatch.setattr(files, "replace", replace)
    world = Short(tmp_path, [signal_today()])
    assert world.run(RIM) == 0
    assert "store.json" in placed and len({n for n in placed if n != "store.json"}) == 6
    assert history.load(files.store(world.folder)) and world.book("RAW", "HOUR")
    assert not list(world.folder.rglob("*.new"))


@pytest.mark.parametrize("why,token", [
    ("no access token. Create one at x", True),
    ("INDmoney refused the access token (HTTP 401: expired).", True),
    ("INDmoney cannot be reached (gaierror). Check the internet connection.", False),
    ("INDmoney's request limit was reached (slow down). Scan less often.", False)])
def test_only_a_token_fault_asks_for_a_new_token(tmp_path, why, token):
    cup_ = app.Cup(tmp_path, lambda: NOW, set(), spawn=lambda *a: None, pack=tmp_path / "no")

    def down(now):
        raise FeedDown(why)

    cup_._fetch_step = down
    cup_.fetch()
    message = cup_.state()["message"]
    cup_.close()
    assert why in message
    assert ("wait for a new INDmoney token" in message) is token
    assert ("get no new candles" in message) is not token


def test_the_status_is_setting_up_while_books_are_missing(tmp_path):
    world = Short(tmp_path / "data", [signal_today()])
    running = type("P", (), {"poll": lambda self: None, "kill": lambda self: None,
                             "wait": lambda self, timeout=None: None})()
    cup_ = app.Cup(world.data, lambda: world.clock(RIM), set(), spawn=lambda *a: running,
                   pack=tmp_path / "no")
    cup_._job = app.Job(["evening"], running, world.clock(RIM), ())
    state = cup_.state()
    assert state["status"] == "setting up" and app.SETTING_UP in state["message"]
    cup_._job = None
    assert world.run(RIM - 1) == 0
    cup_._job = app.Job(["evening"], running, world.clock(RIM), ())
    assert cup_.state()["status"] == "ready"
    files.book(world.folder, "RAW", "QUARTER").unlink()
    state = cup_.state()
    assert state["status"] == "setting up" and state["charts"]["FINAL-DAILY"]["live"]
    cup_._job = None
    assert cup_.state()["status"] == "ready"
    cup_.close()


def test_a_closed_trade_has_no_price_in_trade_setups(tmp_path):
    world = World(tmp_path, stocks(setup(BOUGHT, (99.0, 99.5, 88.0, 89.0))), SIGNAL)
    for i in (SIGNAL - 1, SIGNAL, SIGNAL + 1, SIGNAL + 2):
        assert world.run(i) == 0
    closed = rows_of(world.view("final-daily-setups"), "CLOSED")[0]
    assert closed["PRICE"] is None and closed["SOLD AT"] == "91.35"


def test_the_number_of_a_chart_counts_each_stock_once():
    found = {"SIGNAL": [{"id": "A"}, {"id": "B"}], "FIRST GREEN CLOSE": [{"id": "A"}],
             "NEAR THE LINE": [{"id": "C"}], "RADAR": [{"id": "D"}]}
    assert lists.count(found) == 3
