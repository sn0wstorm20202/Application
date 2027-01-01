"""The 5 MIN chart: every case of section 4 of 5-MINUTE.md, the 5-minute feed, the slots that
INDmoney does not send, and the texts. Small synthetic markets, no internet, no token."""

from __future__ import annotations

import json
from datetime import date, datetime, timedelta
from pathlib import Path

import pytest
from cup_helpers import (
    HANDLE, RIM, FakeCandles, Short, aggregate, bars, bonus, cup, day_file, fives, five_rows,
    make_pack, make_store, market, narrow, number, quarter_rows, quiet, rows, setup,
    signal_today, snapshot, split_day, steady, weekdays,
)

from scanner import history, indmoney
from scanner.cup import books, candles, files, jobs, store, words
from scanner.cup import cup_handle_rules as R
from scanner.cup.app import Answer, Cup, next_job
from scanner.cup.feed import FIVE, CupFeed
from scanner.cup.five_minute import FIVE as FRAME
from scanner.indmoney import Limiter
from scanner.market import IST, Timeframe

END = date(2026, 6, 30)
DAY = date(2026, 7, 1)  # a Wednesday
NAMES = [f"S{i:02d}" for i in range(12)]
NEXT = jobs.next_regular_day(set())


@pytest.fixture(autouse=True)
def no_waiting(monkeypatch):
    monkeypatch.setattr(indmoney, "LIMITER", Limiter())
    monkeypatch.setattr(indmoney, "SECONDS_BETWEEN_CALLS", 0.0)


def at(day: date, hhmmss: str) -> datetime:
    return datetime(day.year, day.month, day.day, *map(int, hhmmss.split(":")), tzinfo=IST)


def slot(day: date, hhmm: int) -> int:
    return number(day) * 10000 + hhmm


class Five(Short):
    """A short world that also has 5-minute candles: 2 whole days up to yesterday 15:25, with the
    same cup as the 15-minute chart."""

    def __init__(self, data: Path, todays: list, **more) -> None:
        super().__init__(data, todays, **more)
        tail = narrow(cup())
        self.lead = setup()[RIM - (150 - len(tail)):RIM] + tail
        days = self.days[:RIM]
        found = {"CUPCO": bars(days, self.lead, 5)}
        for name in ("AAA", "BBB"):
            found[name] = bars(days, self.stocks[name][RIM - 150:RIM], 5)
        self.add_store(found)

    def add_store(self, found: dict) -> None:
        R.save_candles(found, self.folder / "five-00001")
        state = self.state()
        state.update(five="five-00001", five_run=None, five_ready=False)
        history.save(files.store(self.folder), state)

    def upto(self, i: int, hhmm: int) -> int:
        return slot(self.days[i], hhmm)


def today_rows(world: Short, upto: int, without: dict | None = None,
               untraded: dict | None = None) -> None:
    """new/<today>.json with the 5-minute candles up to `upto`. `without`: symbol -> starts."""
    i = world.days.index(datetime.strptime(str(upto // 10000), "%Y%m%d").date())
    found = {}
    for name in world.stocks:
        gone = set((without or {}).get(name, ())) | set((untraded or {}).get(name, ()))
        found[name] = [r for r in rows(world.days[i], world.quarters(name, i))
                       if r[0] <= upto and r[0] not in gone]
    files.write(files.ex_today(world.folder), files.dump({"day": upto // 10000, "symbols": {}}))
    day_file(world.folder, world.days[i], found, untraded, upto=upto)


def update(world: Five, hhmm: int, **more) -> None:
    upto = world.upto(RIM, hhmm)
    today_rows(world, upto, **more)
    assert world.update_at(RIM, upto) == 0


def through(world: Five, chart: str) -> int:
    return world.book("FINAL", chart)["through"] % 10000


def problems(world: Short) -> list[str]:
    return world.json("status.json")["update_problems"]


@pytest.fixture(scope="module")
def ready(tmp_path_factory):
    """After yesterday's evening, with the books of all four charts. Copied by each test."""
    world = Five(tmp_path_factory.mktemp("five"), [signal_today(), signal_today()])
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


# ---------------------------------------------------------------- section 4 of 5-MINUTE.md


def app_of(data: Path, now: list, api: FakeCandles, pack: Path | None = None) -> Cup:
    def make(folder, clock, unknown):
        return CupFeed(folder, clock, fetch=api, token="t", unknown=unknown)

    return Cup(data, lambda: now[0], set(), lambda *a: None, make, pack or data / "no-pack")


def test_5_min_at_12_15_10_the_12_10_candle_is_not_final(world, tmp_path):
    api = FakeCandles(list(world.stocks), {
        (n, "5minute"): rows(world.today, world.quarters(n, RIM)) for n in world.stocks})
    now = [at(world.today, "12:15:10")]
    service = app_of(tmp_path, now, api)
    path = files.new_day(world.folder, number(world.today))
    for hhmmss, last in (("12:15:10", 1205), ("12:15:20", 1210)):
        now[0] = at(world.today, hhmmss)
        while service.fetch():
            pass
        doc = files.read_day(path)
        assert doc["upto"] % 10000 == last
        assert {found[-1][0] % 10000 for found in doc["candles"].values()} == {last}
    service.close()


def test_12_20_20_only_5_min_is_worked_out(world):
    update(world, 1210)

    def of(chart: str) -> dict:
        return {k: v for k, v in snapshot(world.folder).items() if f"-{chart}" in k}

    kept = {chart: of(chart) for chart in ("quarter", "hour", "five")}
    update(world, 1215)
    assert of("quarter") == kept["quarter"] and of("hour") == kept["hour"]
    assert of("five") != kept["five"] and through(world, "FIVE") == 1215


def test_12_30_20_5_min_and_15_min_but_not_the_running_hour(world):
    update(world, 1210)
    update(world, 1225)
    assert [through(world, c) for c in ("FIVE", "QUARTER", "HOUR")] == [1225, 1215, 1115]


def test_one_missing_5_minute_slot_cuts_all_three_charts(world):
    gap = world.upto(RIM, 1005)
    update(world, 1110, without={"AAA": [gap]})
    why = "AAA (candles are missing from 10:05)"
    assert problems(world) == [f"1 stock(s) are left out of the 5 MIN lists: {why}.",
                               f"1 stock(s) are left out of the 1 HOUR and 15 MIN lists: {why}."]
    today = files.read_day(files.new_day(world.folder, number(world.today)))
    daily = store.load_prices(world.folder, world.state())
    found, missing = jobs._today(daily, today, {"AAA"}, world.upto(RIM, 1110))
    assert int(found["AAA"][0][-1]) % 10000 == 1000 and missing["AAA"] == gap
    for minutes, last in ((15, [915, 930, 945]), (60, [])):  # not the candle that holds 10:05
        built = jobs._whole(found, minutes, missing, world.upto(RIM, 1110))
        assert [int(t) % 10000 for t in built.get("AAA", ([],))[0]] == last


def test_a_quarter_without_trades_is_not_missing(world):
    still = [world.upto(RIM, hhmm) for hhmm in (945, 950, 955)]
    update(world, 1010, untraded={"AAA": still})
    assert problems(world) == []
    doc = files.read_day(files.new_day(world.folder, number(world.today)))
    daily = store.load_prices(world.folder, world.state())
    found, missing = jobs._today(daily, doc, {"AAA"}, world.upto(RIM, 1010))
    built = jobs._whole(found, 15, missing, world.upto(RIM, 1010))
    assert missing == {} and [int(t) % 10000 for t in built["AAA"][0]] == [915, 930, 1000]


def test_a_final_signal_on_the_15_25_candle_is_bought_at_09_15(tmp_path):
    lead = setup()[RIM - 31:RIM]
    first = lead + narrow(cup() + HANDLE)  # the signal is the 75th candle of the day
    buy = (100.6, 100.9, 100.4, 100.7)
    second = [buy] * 75
    world = Short(tmp_path, [first, second])
    days = world.days[:RIM]
    earlier = setup()[RIM - 181:RIM - 31]
    found = {"CUPCO": bars(days, earlier, 5)}
    for name in ("AAA", "BBB"):
        found[name] = bars(days, world.stocks[name][RIM - 150:RIM], 5)
    Five.add_store(world, found)
    assert world.run(RIM - 1) == 0

    def candles_of(i: int, count: int) -> None:
        today = {"CUPCO": five_rows(world.days[i], world.todays[i - RIM][:count])}
        for name in ("AAA", "BBB"):
            today[name] = rows(world.days[i], world.quarters(name, i))[:count]
        day_file(world.folder, world.days[i], today, complete=count == 75)

    candles_of(RIM, 75)
    assert world.update_at(RIM, slot(world.today, 1525)) == 0
    trade = world.trade("FINAL", "FIVE")
    assert (trade["signal"] % 10000, trade["state"], trade["mark"]) == (1525, "waiting", "LIVE")
    assert world.run(RIM) == 0
    assert world.trade("FINAL", "FIVE")["state"] == "waiting"
    candles_of(RIM + 1, 1)
    assert world.update_at(RIM + 1, slot(world.days[RIM + 1], 915)) == 0
    trade = world.trade("FINAL", "FIVE")
    assert (trade["buy"], trade["price"]) == (slot(world.days[RIM + 1], 915), buy[0])
    assert trade["mark"] == "LIVE" and trade["check"] == ""
    assert trade["stop"] == pytest.approx(.98 * buy[0])


@pytest.mark.parametrize("saved,mark", [
    ("12:16:00", "LIVE"), ("12:19:59", "LIVE"), ("12:20:00", "REBUILT"), ("12:21:00", "REBUILT"),
])
def test_5_min_live_until_the_next_candle_is_over(saved, mark):
    got = books.mark("FIVE", slot(END, 1210), "waiting", None, at(END, saved),
                     slot(END, 915) - 10000, None, NEXT)
    assert got == mark


def test_the_15_25_candle_is_live_until_09_20_of_the_next_regular_day():
    friday, monday = date(2026, 6, 26), date(2026, 6, 29)
    assert books.deadline("FIVE", slot(friday, 1525), NEXT) == at(monday, "09:20:00")
    assert books.deadline("FIVE", slot(friday, 1520), NEXT) == at(friday, "15:30:00")
    assert books.deadline("QUARTER", slot(friday, 1515), NEXT) == at(monday, "09:30:00")


def test_a_round_not_finished_when_the_next_candle_is_over(tmp_path):
    flat = [(100.0, 101.0, 99.0, 100.0)] * 25
    api = FakeCandles(NAMES, {(n, "5minute"): rows(DAY, flat) for n in NAMES})
    folder = tmp_path / "cup"
    now = [at(DAY, "12:15:20")]
    service = app_of(tmp_path, now, api)
    files.write(folder / "status.json", files.dump({"candles_through": number(DAY) - 1}))
    files.write(files.wanted(folder), files.dump({"symbols": NAMES}))
    assert service.fetch()  # the first five
    now[0] = at(DAY, "12:20:20")
    assert service.fetch()
    path = files.new_day(folder, number(DAY))
    assert files.read_day(path)["upto"] % 10000 == 1210  # what was there, for an update
    assert api.asked("/5minute")[1]["scrip-codes"].startswith("NSE_6,")  # the oldest first
    while service.fetch():
        pass
    doc = files.read_day(path)
    assert doc["upto"] % 10000 == 1215
    assert {found[-1][0] % 10000 for found in doc["candles"].values()} == {1215}
    service.close()


def test_a_cup_on_5_min_and_on_15_min_in_the_same_stock(world):
    update(world, 1010)
    quarter, five = world.trade("FINAL", "QUARTER"), world.trade("FINAL", "FIVE")
    assert quarter["id"] == five["id"] == "CUPCO" and quarter["rim"] != five["rim"]
    assert quarter["signal"] % 10000 == five["signal"] % 10000 == 945
    told = {e["of"] for e in world.events() if e["kind"] == "signal"}
    assert {of.split("|")[1] for of in told} == {"QUARTER", "FIVE"}


def test_a_split_rescales_the_5_minute_candles(world):
    update(world, 1010)
    day_file(world.folder, world.today, {
        n: rows(world.today, world.quarters(n, RIM)) for n in world.stocks}, complete=True)
    assert world.run(RIM) == 0
    before = world.trade("FINAL", "FIVE")
    assert before["state"] == "open"
    old = store.load_candles(world.folder, world.state()["five"])["CUPCO"]
    i = RIM + 1
    world.stocks["CUPCO"][i] = tuple(round(x / 2, 2) for x in world.stocks["CUPCO"][i])
    world.serve(i, [bonus("CUPCO", world.days[i])])
    assert world.run(i) == 0
    new = store.load_candles(world.folder, world.state()["five"])["CUPCO"]
    assert new[0].tolist() == old[0].tolist()
    assert new[1][:, -1].tolist() == [round(x / 2) for x in old[1][:, -1].tolist()]
    after = world.trade("FINAL", "FIVE")
    assert after["price"] == pytest.approx(before["price"] / 2)
    assert after["stop"] == pytest.approx(before["stop"] / 2)
    assert after["shares"] == pytest.approx(before["shares"] * 2)


def old_files(folder: Path, day: date, found: dict) -> None:
    """A day file and a second answer of the version before: 15-minute candles, no note."""
    old = {n: quarter_rows(day, [(100.0, 101.0, 99.0, 100.0)] * 25) for n in found}
    day_file(folder, day, old, complete=True, minutes=None)
    day_file(folder, day, old, complete=True, minutes=None, name=f"{number(day)}-again.json")


def test_old_15_minute_day_files_are_asked_again_by_the_app(tmp_path):
    flat = [(100.0, 101.0, 99.0, 100.0)] * 25
    before = date(2026, 6, 30)
    api = FakeCandles(NAMES, {
        (n, "5minute"): rows(before, flat) + rows(DAY, flat) for n in NAMES})
    folder = tmp_path / "cup"
    now = [at(DAY, "12:15:20")]
    for day in (before, DAY):
        old_files(folder, day, NAMES)
    files.write(folder / "status.json", files.dump({"candles_through": number(before) - 1}))
    files.write(files.wanted(folder), files.dump({
        "symbols": NAMES, "days": [number(before)], "again": {str(number(before)): ["S00"]}}))
    service = app_of(tmp_path, now, api)
    assert not service._flags(service._wanted())["complete"]
    assert not service._flags(service._wanted())["again"]
    while service.fetch():
        pass
    assert len(files.read_day(files.new_day(folder, number(before)))["candles"]["S00"]) == 75
    assert len(files.read_day(files.again(folder, number(before)))["candles"]["S00"]) == 75
    today = files.read_day(files.new_day(folder, number(DAY)))
    assert today["minutes"] == 5 and len(today["candles"]) == len(NAMES)
    assert today["candles"]["S00"][-1][0] % 10000 == 1210
    service.close()


def test_old_15_minute_day_files_are_not_taken_in_by_the_job(world):
    assert world.run(RIM) == 0  # the prices of today, without candles
    stored = {key: store.load_candles(world.folder, world.state()[key])["AAA"][0].tolist()
              for key in files.KEYS}
    old_files(world.folder, world.today, world.stocks)
    wanted = world.json("wanted.json") | {"again": {str(number(world.days[RIM - 1])): ["AAA"]}}
    files.write(files.wanted(world.folder), files.dump(wanted))
    day_file(world.folder, world.days[RIM - 1], {"AAA": []}, minutes=None,
             name=f"{number(world.days[RIM - 1])}-again.json")
    (world.folder / world.state()["quick"]).unlink()  # so that the job takes in what is there
    assert world.run(RIM, "21:00") == 0
    state = world.state()
    assert state["candles_through"] == number(world.days[RIM - 1])
    assert {key: store.load_candles(world.folder, state[key])["AAA"][0].tolist()
            for key in files.KEYS} == stored
    assert not files.again(world.folder, number(world.days[RIM - 1])).exists()  # used up
    assert world.json("wanted.json")["again"] == {str(number(world.days[RIM - 1])): ["AAA"]}


def test_without_the_5_minute_folder_5_min_is_not_set_up(tmp_path, monkeypatch):
    source = Short(tmp_path / "source", [signal_today()])
    pack = make_pack(tmp_path / "pack", source.folder)  # it has no 5-minute store
    last = source.days[RIM - 1]
    monkeypatch.setattr(store, "PACK_PRICES_THROUGH", number(last))
    monkeypatch.setattr(store, "PACK_CANDLES_THROUGH", number(last))
    folder = tmp_path / "data" / "cup"
    now = [at(last, "20:10:00")]

    def evening() -> None:
        assert jobs.evening(folder, lambda: now[0], get=lambda url: (404, b""), pack=pack) == 0

    evening()
    state = history.load(files.store(folder))
    assert state["five"] is None and state["quarter"] == "quarter-00001"
    service = app_of(tmp_path / "data", now, FakeCandles([]), pack)
    shown = service.state()["charts"]
    assert shown["FINAL-FIVE"]["note"] == shown["RAW-FIVE"]["note"] == (
        f"5 MIN is NOT SET UP: its candles are read once from {pack}\\"
        "candles-5-minute-to-31-dec-2026, but that folder is not there. Put it back and the app "
        "sets 5 MIN up by itself. The other three charts work without it.")
    assert {entry["note"] for key, entry in shown.items() if "FIVE" not in key} == {""}
    assert shown["FINAL-DAILY"]["upto"] and shown["FINAL-QUARTER"]["upto"]
    assert not files.book(folder, "FINAL", "FIVE").exists()
    assert not service._flags({})["five"]

    five = {n: bars(source.days[:RIM], source.stocks[n][RIM - 150:RIM], 5)
            for n in source.stocks}
    R.save_candles(five, pack / files.FIVE_FOLDER)
    assert service._flags({})["five"]
    assert "being set up: its candles are read" in service.state()["charts"]["FINAL-FIVE"]["note"]
    evening()
    assert history.load(files.store(folder))["five"] == "five-00001"
    assert files.book(folder, "FINAL", "FIVE").exists()
    assert service.state()["charts"]["FINAL-FIVE"]["note"] == ""
    assert not service._flags({})["five"]
    service.close()


def test_a_5_minute_folder_that_cannot_be_read(world, tmp_path):
    state = world.state()
    state["five"] = None
    history.save(files.store(world.folder), state)
    (tmp_path / "pack" / files.FIVE_FOLDER).mkdir(parents=True)
    files.write(tmp_path / "pack" / files.FIVE_FOLDER / "1-open.npz", b"not a file of numpy")
    now = at(world.days[RIM - 1], "21:00:00")
    assert jobs.evening(world.folder, lambda: now, get=world.nse.get, pack=tmp_path / "pack") == 0
    assert world.state()["five"] is None
    assert any(p.startswith(f"5 MIN is NOT SET UP: {tmp_path / 'pack' / files.FIVE_FOLDER} "
                            "cannot be read (") for p in world.json("status.json")["problems"])


# ---------------------------------------------------------------- the feed


def sent(start: datetime, o, h, low, c, v=100) -> dict:
    return {"ts": int(start.timestamp()), "o": o, "h": h, "l": low, "c": c, "v": v}


def test_the_5_minute_feed(tmp_path):
    now = at(END, "09:47:00")
    feed = CupFeed(tmp_path, now, token="t")
    first = at(END, "09:17:31")  # the first trade comes late, the slot is the same
    found = feed._candles("A", FIVE, [
        sent(at(END, "09:00:00"), 9, 9, 9, 9),  # before the opening
        sent(first, 10, 11, 9, 10.5),
        sent(at(END, "09:20:00"), 10, 10, 10, 10, 0),  # nothing traded
        sent(at(END, "09:25:00"), 10, 11, 9, 10.5, 0),  # moving without volume, over
        sent(at(END, "09:30:00"), 10, 11, 9, 10),
        sent(at(END, "09:32:00"), 10, 11, 9, 10),  # the same slot twice
        sent(at(END, "09:35:00"), 10, 9, 11, 10),  # high below low
        sent(at(END, "09:45:00"), 10, 8, 12, 11),  # still running: only its open
        sent(at(END, "15:30:00"), 9, 9, 9, 9),
    ])
    assert [(c.start.hour * 100 + c.start.minute, c.end - c.start) for c in found] == [
        (hhmm, timedelta(minutes=5)) for hhmm in (915, 925, 930, 945)]
    assert (found[-1].open, found[-1].high, found[-1].low, found[-1].close) == (10, 10, 10, 10)
    assert feed.untraded_of("A", FIVE) == {slot(END, 920)}
    assert feed.problems == [
        "A: 2 5-minute candle(s) from INDmoney could not be used, first: two candles for "
        "30 Jun 2026 09:30."]
    running = feed._candles("B", FIVE, [sent(at(END, "09:45:00"), 10, 11, 9, 10.5, 0)])
    assert running == [] and len(Timeframe) == 3


def test_the_5_minute_requests(tmp_path):
    api = FakeCandles(["A"])
    feed = CupFeed(tmp_path, at(END, "10:00:00"), fetch=api, token="t")
    assert feed.batch(FIVE, ["A"], at(END - timedelta(days=6), "10:00:00"),
                      at(END, "10:00:00")) == {"A": []}
    assert len(api.asked("/market/historical/5minute")) == 1
    with pytest.raises(ValueError):
        feed.batch(FIVE, ["A"], at(END - timedelta(days=7), "09:00:00"), at(END, "10:00:00"))


# ---------------------------------------------------------------- slots that are not sent


def noted(tmp_path, missing: tuple, later: tuple, newest: int = 20) -> list[int]:
    """The slots (numbers of 5-minute slots) taken as without trades after two rounds: `missing`
    have no candle in either, and the second ends `later` slots after `newest`."""
    service = app_of(tmp_path, [at(DAY, "12:00:00")], FakeCandles([]))
    service._today = number(DAY)
    day = files.slots(number(DAY))
    for end in (newest, newest + later):
        found = [[t, 1, 1, 1, 1] for i, t in enumerate(day[:end + 1]) if i not in missing]
        service._note("A", found, set(), at(DAY, "12:00:00"), day[end])
    got = [day.index(t) for t in service._answers["A"].untraded]
    service.close()
    return got


@pytest.mark.parametrize("missing", [(5,), (5, 6, 7), (0,), (0, 1, 2)])
def test_up_to_three_slots_are_confirmed_after_15_minutes(tmp_path, missing):
    assert noted(tmp_path / "a", missing, 3) == list(missing)
    assert noted(tmp_path / "b", missing, 1) == []  # 5 minutes are not enough
    assert noted(tmp_path / "c", missing, 2) == []


@pytest.mark.parametrize("missing,later", [
    ((5, 6, 7, 8), 3), ((23,), 3), ((22, 23), 3),  # the last two reach the newest slot
])
def test_a_long_run_and_a_run_at_the_newest_slot_stay_missing(tmp_path, missing, later):
    assert noted(tmp_path, missing, later) == []


def test_a_slot_that_comes_late_is_forgotten(tmp_path):
    service = app_of(tmp_path, [at(DAY, "12:00:00")], FakeCandles([]))
    service._today = number(DAY)
    day = files.slots(number(DAY))

    def round_(end: int, missing: tuple) -> list:
        found = [[t, 1, 1, 1, 1] for i, t in enumerate(day[:end + 1]) if i not in missing]
        service._note("A", found, set(), at(DAY, "12:00:00"), day[end])
        return service._answers["A"].untraded

    assert round_(10, (5,)) == []
    assert round_(11, ()) == []  # it is there
    assert round_(13, (5,)) == []  # missing again: counted from now
    assert round_(15, (5,)) == []
    assert round_(16, (5,)) == [day[5]]
    assert round_(17, ()) == []  # a candle wins over what was confirmed
    service.close()


def test_a_run_at_the_newest_slot_is_counted_from_when_a_candle_follows(tmp_path):
    service = app_of(tmp_path, [at(DAY, "12:00:00")], FakeCandles([]))
    service._today = number(DAY)
    day = files.slots(number(DAY))
    service._note("A", [[t, 1, 1, 1, 1] for t in day[:10]], set(), at(DAY, "12:00:00"), day[10])
    assert service._lacking["A"] == {}
    found = [[t, 1, 1, 1, 1] for i, t in enumerate(day[:14]) if i != 10]
    service._note("A", found, set(), at(DAY, "12:00:00"), day[13])
    assert service._lacking["A"] == {day[10]: day[13]}
    assert isinstance(service._answers["A"], Answer) and service._answers["A"].untraded == []
    service.close()


# ---------------------------------------------------------------- one store, not the other


def test_a_stock_with_only_15_minute_and_one_with_only_5_minute_candles(world):
    for key, name in (("five", "AAA"), ("quarter", "BBB"), ("hour", "BBB")):
        folder = world.state()[key]
        found = store.load_candles(world.folder, folder)
        del found[name]
        store.save_candles(found, world.folder, folder)
    (world.folder / world.state()["quick"]).unlink()
    assert world.run(RIM - 1, "21:00") == 0
    history_ = world.json("wanted.json")["history"]
    assert (sorted(history_["AAA"]), sorted(history_["BBB"])) == (["five"], ["hour", "quarter"])
    update(world, 1010)
    assert problems(world) == [
        "1 stock(s) are left out of the 5 MIN lists: AAA (candles of earlier days are missing).",
        "1 stock(s) are left out of the 1 HOUR and 15 MIN lists: BBB (candles of earlier days "
        "are missing)."]


def test_a_5_minute_history_leaves_the_other_charts_alone(world):
    state = world.state()
    found = store.load_candles(world.folder, state["five"])
    full = found.pop("AAA")
    store.save_candles(found, world.folder, state["five"])
    rows_ = [[int(t), *map(int, p)] for t, p in zip(full[0], full[1].T)]
    files.write(files.history_file(world.folder, "AAA"),
                files.dump({"symbol": "AAA", "five": rows_, "quarter": [], "hour": []}))
    assert world.run(RIM - 1, "21:00") == 0
    after = world.state()
    assert "AAA" in store.load_candles(world.folder, after["five"])
    assert (after["quarter"], after["hour"], after.get("candles_run")) == (
        state["quarter"], state["hour"], state.get("candles_run"))
    assert after["five_run"] != state["five_run"]


def test_each_history_asks_its_own_interval_and_look_back(world, tmp_path):
    state = world.state()
    for key in files.KEYS:
        found = store.load_candles(world.folder, state[key])
        del found["AAA"]
        store.save_candles(found, world.folder, state[key])
    (world.folder / state["quick"]).unlink()
    assert world.run(RIM - 1, "21:00") == 0
    last = world.days[RIM - 1]
    asked_from = {key: number(last - timedelta(days=days))
                  for key, days in (("five", 35), ("quarter", 90), ("hour", 400))}
    assert world.json("wanted.json")["history"] == {"AAA": asked_from}
    api = FakeCandles(list(world.stocks))
    service = app_of(tmp_path, [at(last, "21:00:00")], api)
    while service.fetch():
        pass
    for path, days, window in (("/5minute", 35, 6), ("/15minute", 90, 6), ("/60minute", 400, 14)):
        asked = api.asked(path)
        spans = [int(q["end_time"]) - int(q["start_time"]) for q in asked]
        assert max(spans) == window * 86_400_000
        assert int(asked[0]["start_time"]) == int(
            at(last - timedelta(days=days), "00:00:00").timestamp() * 1000)
    service.close()


def test_the_other_charts_count_only_finished_quarters(world):
    gap = world.upto(RIM, 1000)
    update(world, 1005, without={"AAA": [gap]})
    assert problems(world) == [
        "1 stock(s) are left out of the 5 MIN lists: AAA (candles are missing from 10:00)."]
    update(world, 1010, without={"AAA": [gap]})
    assert problems(world)[1].startswith("1 stock(s) are left out of the 1 HOUR and 15 MIN")


# ---------------------------------------------------------------- texts and jobs


def test_the_texts_of_5_min(world):
    assert words.candle_end(slot(END, 1525), "FIVE") == "30 Jun 2026, 15:30"
    assert words.candle_end(slot(END, 1210), "FIVE") == "30 Jun 2026, 12:15"
    assert [words.size(x) for x in (.035, .025, .1, .98 - .9)] == ["3.5%", "2.5%", "10%", "8%"]
    update(world, 1010)
    trade = world.trade("FINAL", "FIVE")
    entry = words.entry("FINAL", "FIVE", FRAME, trade["facts"], trade)
    assert entry[1][1].endswith("(2.5% to 10%)") and entry[-1][1].endswith("(at most 3.5%)")
    assert words.entry("RAW", "FIVE", FRAME, trade["facts"], None)[2][1].endswith(
        "(at least 3.5%)")
    assert words.exit_rows("FINAL", "FIVE", FRAME, trade)[1][0] == "Stop 2% below the buy price"
    old = words.entry("FINAL", "QUARTER", R.QUARTER, trade["facts"], trade)
    assert old[1][1].endswith("(4% to 18%)") and old[-1][1].endswith("(at most 6%)")


def test_the_backtest_of_5_min(world):
    assert jobs.backtest(world.folder, lambda: world.clock(RIM - 1), ("FIVE",)) == 0
    view = world.view("final-five-backtest")
    assert view["head"].endswith(f"candles up to {world.days[RIM - 1]:%d %b %Y}, 15:30.")
    assert view["tables"][0]["title"] == "5 MIN: RAW PLAN, FINAL RULES AND NIFTY 500"
    assert [c[0] for c in view["tables"][1]["columns"]] == [
        "FIGURE", "5 MIN", "15 MIN", "1 HOUR", "DAILY"]
    assert view["tables"][1]["title"].endswith("ON THE FOUR CHARTS")


FLAGS = {"store": True, "pack": True, "morning_day": 20260701, "started": True}


@pytest.mark.parametrize("flag", ["five", "unfinished"])
def test_the_evening_job_for_5_min_and_after_a_broken_one(flag):
    status = {"days_through": 20260630, "closed": []}
    now = at(DAY, "12:00:00")
    assert next_job(now, status, {}, FLAGS, set()) is None
    assert next_job(now, status, {}, FLAGS | {flag: True}, set()) == ["evening"]
    tried = FLAGS | {flag: True, "evening_tried": now}
    assert next_job(now + timedelta(minutes=14), status, {}, tried, set()) is None
    assert next_job(now + timedelta(minutes=15), status, {}, tried, set()) == ["evening"]


def test_the_app_sees_an_unfinished_evening_job(world, tmp_path):
    service = app_of(tmp_path, [at(world.today, "12:00:00")], FakeCandles([]))
    assert not service._flags({})["unfinished"] and not service._flags({})["five"]
    stored = service._stored()
    state = world.state()
    state["quick"] = None
    history.save(files.store(world.folder), state)
    assert service._flags({})["unfinished"]
    state["five"] = "five-00002"
    history.save(files.store(world.folder), state)
    assert service._stored() != stored  # the job that adopts the candles changed something
    files.store(world.folder).write_text("damaged", "utf-8")
    assert service._store_doc() == {}
    service.close()
