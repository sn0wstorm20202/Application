"""Review of 5 MIN: the rows of section 4 of 5-MINUTE.md through the app and the jobs, late and
changed candles, partial candles, the 8-stock account, which job runs, the requests and the page.

Small synthetic markets, no internet, no token."""

from __future__ import annotations

import contextlib
import io
import json
import random
import shutil
import threading
from datetime import date, datetime, timedelta

import pytest
from cup_helpers import (
    HANDLE, RIM, FakeCandles, Short, World, aggregate, bars, cup, day_file, five_rows, fives,
    history_candles, narrow, number, rows, setup, signal_today, snapshot, split_day, steady,
    weekdays,
)
from test_cup_five import Five, app_of, slot, today_rows
from test_cup_page import (  # noqa: F401  (page is a fixture)
    LIVE, SETUPS, choose, needs_node, page, run, switch, view,
)
from test_cup_review_week import Done

from scanner import indmoney
from scanner.cup import cup_handle_rules as R
from scanner.cup import files, jobs
from scanner.cup.app import Cup
from scanner.cup.feed import FIVE, CupFeed
from scanner.indmoney import LAST, IndmoneyFeed, Limiter
from scanner.market import IST, Timeframe

END = date(2026, 6, 30)


@pytest.fixture(autouse=True)
def no_waiting(monkeypatch):
    monkeypatch.setattr(indmoney, "LIMITER", Limiter())
    monkeypatch.setattr(indmoney, "SECONDS_BETWEEN_CALLS", 0.0)


def when(day: date, hhmmss: str) -> datetime:
    return datetime(day.year, day.month, day.day, *map(int, hhmmss.split(":")), tzinfo=IST)


def copied(ready, tmp_path):
    import copy

    found = copy.copy(ready)
    found.data, found.folder = tmp_path, tmp_path / "cup"
    shutil.copytree(ready.folder, found.folder)
    return found


@pytest.fixture(scope="module")
def ready(tmp_path_factory):
    world = Five(tmp_path_factory.mktemp("review"), [signal_today(), signal_today()])
    assert world.run(RIM - 1) == 0
    return world


@pytest.fixture
def world(ready, tmp_path):
    return copied(ready, tmp_path)


def quietly(job, *args, **kwargs) -> int:
    with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
        return job(*args, **kwargs)


def markets(monkeypatch) -> list:
    """Every market that a book is worked out on: (chart, symbol -> candle starts, left out)."""
    seen: list = []
    real = jobs._one_book

    def spy(run_, daily, q, version, chart, holidays, summary, left=None):
        made = {s.symbol: {int(q.days[d]): (s.o[i], s.h[i], s.l[i], s.c[i])
                           for i, d in enumerate(s.day)} for s in q.stocks.values()}
        seen.append((chart, made, set(left or ())))
        return real(run_, daily, q, version, chart, holidays, summary, left)

    monkeypatch.setattr(jobs, "_one_book", spy)
    return seen


# ---------------------------------------------------------------- section 4 through the app


class App:
    """The app's service on a world, its jobs run in this process."""

    def __init__(self, world: Short) -> None:
        self.world = world
        self.now = when(world.today, "12:15:10")
        self.jobs: list = []
        self.api = FakeCandles(list(world.stocks), {
            (n, "5minute"): rows(world.today, world.quarters(n, RIM)) for n in world.stocks})

        def make(folder, clock, unknown):
            return CupFeed(folder, clock, fetch=self.api, token="t", unknown=unknown)

        self.cup = Cup(world.data, lambda: self.now, set(), self.spawn, make,
                       world.data / "no-pack")

    def spawn(self, args, log, env):
        clock = lambda: self.now
        folder = self.world.folder
        self.jobs.append(args[0])
        if args[0] == "evening":
            code = quietly(jobs.evening, folder, clock, get=self.world.nse.get,
                           pack=self.world.data / "no-pack", holidays=set())
        elif args[0] == "morning":
            code = quietly(jobs.morning, folder, clock, get=self.world.nse.get)
        else:
            code = quietly(jobs.update, folder, clock, int(args[2]), set())
        assert code == 0, args
        return Done(code)

    def tick(self, hhmmss: str) -> None:
        self.now = when(self.world.today, hhmmss)
        for _ in range(8):
            self.cup.work()
            while self.cup.fetch():
                pass


def through(world: Short, chart: str) -> int:
    return world.book("FINAL", chart)["through"] % 10000


def test_the_first_three_rows_of_section_4_through_the_app(world, monkeypatch):
    app = App(world)
    seen = markets(monkeypatch)

    # 12:15:10: the 12:10 candle is not final. 15 MIN has not the 12:00 candle yet.
    app.tick("12:15:10")
    assert [through(world, c) for c in ("FIVE", "QUARTER", "HOUR")] == [1205, 1145, 1015]
    app.tick("12:15:20")
    assert [through(world, c) for c in ("FIVE", "QUARTER", "HOUR")] == [1210, 1200, 1115]

    # 12:20:20: 5 MIN gets the 12:15 candle, the others are not worked out again.
    seen.clear()
    app.tick("12:20:20")
    assert {chart for chart, _, _ in seen} == {"FIVE"}
    assert through(world, "FIVE") == 1215

    app.tick("12:25:20")
    assert {chart for chart, _, _ in seen} == {"FIVE"}
    # 12:30:20: 5 MIN to 12:25, 15 MIN to 12:15, the 12:15 hour is still running.
    seen.clear()
    app.tick("12:30:20")
    assert {chart for chart, _, _ in seen} == {"FIVE", "QUARTER"}
    assert [through(world, c) for c in ("FIVE", "QUARTER", "HOUR")] == [1225, 1215, 1115]
    for chart, made, _ in seen:
        last = {"FIVE": 1225, "QUARTER": 1215}[chart]
        assert max(made["CUPCO"]) % 10000 == last
    app.cup.close()


def todays(made: dict, symbol: str, day: date) -> list[int]:
    return [t % 10000 for t in made[symbol] if t // 10000 == number(day)]


def test_one_missing_slot_cuts_what_the_books_are_worked_out_on(world, monkeypatch):
    seen = markets(monkeypatch)
    upto = world.upto(RIM, 1110)
    today_rows(world, upto, without={"AAA": [world.upto(RIM, 1005)]})
    assert world.update_at(RIM, upto) == 0
    got = {chart: (todays(made, "AAA", world.today), "AAA" in left, made) for chart, made, left
           in seen}
    assert got["FIVE"][0][-1] == 1000 and got["FIVE"][1]
    assert got["QUARTER"][0] == [915, 930, 945] and got["QUARTER"][1]  # not 10:00, it holds 10:05
    assert got["HOUR"][0] == [] and got["HOUR"][1]  # not the 09:15 hour
    assert todays(got["QUARTER"][2], "BBB", world.today)[-1] == 1100  # the others go on


def test_a_quarter_without_trades_does_not_exist_and_is_not_missing(world, monkeypatch):
    seen = markets(monkeypatch)
    still = [world.upto(RIM, x) for x in (945, 950, 955)]
    upto = world.upto(RIM, 1025)
    today_rows(world, upto, untraded={"AAA": still})
    assert world.update_at(RIM, upto) == 0
    got = {chart: (todays(made, "AAA", world.today), left) for chart, made, left in seen}
    assert got["QUARTER"] == ([915, 930, 1000, 1015], set())
    assert got["HOUR"][0] == [915] and got["FIVE"][1] == set()
    assert not any("left out" in p for p in world.json("status.json")["update_problems"])

    # The evening stores the day without that candle, and nothing is asked for.
    found = {n: rows(world.today, world.quarters(n, RIM)) for n in world.stocks}
    found["AAA"] = [r for r in found["AAA"] if r[0] not in still]
    day_file(world.folder, world.today, found, {"AAA": still}, complete=True)
    assert world.run(RIM) == 0
    stored = R.load_candles(world.folder / world.state()["quarter"])["AAA"][0]
    assert [int(t) % 10000 for t in stored if t // 10000 == number(world.today)][:4] == [
        915, 930, 1000, 1015]
    wanted = world.json("wanted.json")
    assert (wanted["history"], wanted["again"], wanted["days"]) == ({}, {}, [])


def signal_at_12_10(tmp_path) -> Short:
    """The 5 MIN signal of CUPCO is today's 12:10 candle: the 36th of the day."""
    pattern = narrow(cup() + HANDLE)
    earlier, todays_ = pattern[:-36], pattern[-36:]
    five = todays_ + [todays_[-1]] * (75 - 36)
    quarters = [aggregate(five[i:i + 3]) for i in range(0, 75, 3)]
    world = Short(tmp_path, [quarters])
    days = world.days[:RIM]
    lead = setup()[RIM - (150 - len(earlier)):RIM] + earlier
    found = {"CUPCO": bars(days, lead, 5)}
    for name in ("AAA", "BBB"):
        found[name] = bars(days, world.stocks[name][RIM - 150:RIM], 5)
    Five.add_store(world, found)
    assert world.run(RIM - 1) == 0
    today = {"CUPCO": five_rows(world.today, five[:36])}
    for name in ("AAA", "BBB"):
        today[name] = rows(world.today, world.quarters(name, RIM))[:36]
    files.write(files.ex_today(world.folder),
                files.dump({"day": number(world.today), "symbols": {}}))
    day_file(world.folder, world.today, today)
    return world


@pytest.fixture(scope="module")
def at_1210(tmp_path_factory):
    return signal_at_12_10(tmp_path_factory.mktemp("at1210"))


@pytest.mark.parametrize("saved,mark", [
    ("12:16:00", "LIVE"), ("12:19:59", "LIVE"), ("12:20:00", "REBUILT"), ("12:21:00", "REBUILT"),
])
def test_the_job_marks_the_12_10_signal(at_1210, tmp_path, saved, mark):
    world = copied(at_1210, tmp_path)
    upto = slot(world.today, 1210)
    now = when(world.today, saved)
    assert jobs.update(world.folder, lambda: now, upto, set()) == 0
    trade = world.trade("FINAL", "FIVE")
    assert (trade["signal"], trade["state"], trade["mark"]) == (upto, "waiting", mark)
    told = [e for e in world.events() if e["kind"] == "signal" and "|FIVE|" in e["of"]]
    assert {e["mark"] for e in told if e["of"].startswith("FINAL")} == {mark}
    # A second run a little later changes no saved mark and says nothing twice.
    before = (files.activity(world.folder).read_bytes(), trade["saved_at"])
    later_ = when(world.today, "12:24:00")
    assert jobs.update(world.folder, lambda: later_, upto, set()) == 0
    assert (files.activity(world.folder).read_bytes(),
            world.trade("FINAL", "FIVE")["saved_at"]) == before
    assert world.trade("FINAL", "FIVE")["mark"] == mark


# ---------------------------------------------------------------- after a buy


def bought(world) -> dict:
    """The 5 MIN trade of CUPCO after its buy at 09:50."""
    for hhmm in (945, 1000):  # the signal is seen in time, then the buy
        today_rows(world, world.upto(RIM, hhmm))
        assert world.update_at(RIM, world.upto(RIM, hhmm)) == 0
    trade = world.trade("FINAL", "FIVE")
    assert (trade["state"], trade["buy"] % 10000, trade["mark"]) == ("open", 950, "LIVE")
    return trade


def keeps(trade: dict) -> tuple:
    return tuple(trade[k] for k in ("signal", "buy", "price", "stop", "shares", "mark",
                                    "saved_at", "state"))


def told_once(world) -> None:
    ids = [e["id"] for e in world.events()]
    assert len(ids) == len(set(ids))
    for of in ("FINAL|FIVE|", "RAW|FIVE|"):
        for kind in ("signal", "bought"):
            assert sum(e["of"].startswith(of) and e["kind"] == kind for e in world.events()) <= 1


def test_a_missing_buy_candle_keeps_the_buy(world):
    before = keeps(bought(world))
    upto = world.upto(RIM, 1030)
    today_rows(world, upto, without={"CUPCO": [world.upto(RIM, 950)]})
    assert world.update_at(RIM, upto) == 0
    assert keeps(world.trade("FINAL", "FIVE")) == before
    # And when it is there again, later candles are followed as before.
    today_rows(world, world.upto(RIM, 1040))
    assert world.update_at(RIM, world.upto(RIM, 1040)) == 0
    assert keeps(world.trade("FINAL", "FIVE")) == before
    told_once(world)


def test_a_changed_buy_candle_keeps_the_buy_and_the_evening_says_check_prices(world):
    before = keeps(bought(world))
    day = world.today
    found = {n: rows(day, world.quarters(n, RIM)) for n in world.stocks}
    at_ = world.upto(RIM, 950)
    found["CUPCO"] = [[r[0], r[1] + 20, r[2] + 20, r[3], r[4]] if r[0] == at_ else r
                      for r in found["CUPCO"]]
    upto = world.upto(RIM, 1030)
    day_file(world.folder, day, {n: [r for r in f if r[0] <= upto] for n, f in found.items()},
             upto=upto)
    assert world.update_at(RIM, upto) == 0
    assert keeps(world.trade("FINAL", "FIVE"))[:7] == before[:7]
    day_file(world.folder, day, found, complete=True)
    assert world.run(RIM) == 0
    trade = world.trade("FINAL", "FIVE")
    assert keeps(trade)[:7] == before[:7]
    assert trade["check"].startswith("CHECK PRICES")
    told_once(world)


def test_candles_that_come_late_after_a_buy(world):
    """A round without anything after 10:00 for CUPCO, then all of it."""
    before = keeps(bought(world))
    upto = world.upto(RIM, 1030)
    late = [t for t in files.slots(number(world.today)) if world.upto(RIM, 1000) < t <= upto]
    today_rows(world, upto, without={"CUPCO": late})
    assert world.update_at(RIM, upto) == 0
    assert keeps(world.trade("FINAL", "FIVE")) == before
    today_rows(world, upto)
    assert world.update_at(RIM, upto) == 0
    assert keeps(world.trade("FINAL", "FIVE")) == before
    assert world.trade("FINAL", "FIVE")["last_at"] == upto
    told_once(world)


# ---------------------------------------------------------------- never a partial candle


def walk(seed: int) -> list[tuple]:
    rng, price, out = random.Random(seed), 101.0, []
    for _ in range(75):
        close = round(min(110.0, max(95.0, price + rng.uniform(-1, 1))), 2)
        out.append((price, round(max(price, close) + rng.uniform(0, .4), 2),
                    round(min(price, close) - rng.uniform(0, .4), 2), close))
        price = close
    return out


@pytest.mark.parametrize("seed", [2, 9])
def test_never_a_partial_quarter_or_hour(world, monkeypatch, seed):
    """Every 5-minute update of a day, with candles that are late or never come and slots
    without trades. What 15 MIN and 1 HOUR are worked out on is always whole."""
    seen = markets(monkeypatch)
    rng = random.Random(seed)
    day = world.today
    slots = files.slots(number(day))
    truth = {n: {r[0]: r[1:] for r in five_rows(day, walk(seed * 10 + k))}
             for k, n in enumerate(world.stocks)}
    untraded = {n: set(rng.sample(slots[1:], 6)) for n in world.stocks}
    lost = {n: {slots[rng.randrange(20, 70)]} for n in ("AAA", "BBB")}  # never sent
    files.write(files.ex_today(world.folder), files.dump({"day": number(day), "symbols": {}}))
    checked = 0
    for end, upto in enumerate(slots):
        late = {n: ({upto} if rng.random() < .2 else set()) for n in world.stocks}
        have = {n: [[t, *truth[n][t]] for t in slots[:end + 1]
                    if t not in untraded[n] | late[n] | lost.get(n, set())]
                for n in world.stocks}
        day_file(world.folder, day, have, {n: sorted(s) for n, s in untraded.items()}, upto=upto)
        seen.clear()
        assert quietly(world.update_at, RIM, upto) == 0
        for chart, made, _ in seen:
            if chart == "FIVE":
                continue
            size = {"QUARTER": 3, "HOUR": 12}[chart]
            for name, candles in made.items():
                known = {r[0] for r in have[name]} | untraded[name]
                for at_, values in candles.items():
                    if at_ // 10000 != number(day):
                        continue
                    first = files.slots(number(day)).index(at_)
                    part = slots[first:first + size]
                    assert part[-1] <= upto, (chart, name, at_, upto)
                    assert set(part) <= known, (chart, name, at_, upto)
                    traded = [truth[name][t] for t in part if t not in untraded[name]]
                    want = (traded[0][0], max(x[1] for x in traded),
                            min(x[2] for x in traded), traded[-1][3])
                    assert [round(v * 100) for v in values] == list(want), (chart, name, at_)
                    checked += 1
    assert checked > 100


def test_skipped_updates_lose_nothing_for_15_min_and_1_hour(world, tmp_path):
    """Several 5-minute updates do not run. The next one works out all that became whole."""
    every = copied(world, tmp_path / "every")
    few = copied(world, tmp_path / "few")
    slots = files.slots(number(world.today))
    for end, upto in enumerate(slots):
        today_rows(every, upto)
        assert quietly(every.update_at, RIM, upto) == 0
        if end % 11 == 10 or end == 74:
            today_rows(few, upto)
            assert quietly(few.update_at, RIM, upto) == 0
            done = end + 1
            want = [t for t in files.slots(number(world.today), 15)[:done // 3]][-1]
            assert few.book("FINAL", "QUARTER")["through"] == want, upto
    for chart in ("HOUR", "QUARTER", "FIVE"):
        for v in files.VERSIONS:
            a, b = every.book(v, chart), few.book(v, chart)
            assert a["through"] == b["through"], (v, chart)
            assert {k: (r["state"], r["buy"], r["price"], r["sell"], r["sold"])
                    for k, r in a["trades"].items()} == {
                k: (r["state"], r["buy"], r["price"], r["sell"], r["sold"])
                for k, r in b["trades"].items()}, (v, chart)


# ---------------------------------------------------------------- the 8-stock account


def test_the_5_min_account_never_holds_more_than_8_or_spends_more_than_it_has(tmp_path):
    """Twelve stocks give their 5 MIN signal on the same candle."""
    names = [f"C{i:02d}" for i in range(12)]
    today = signal_today()
    daily = history_candles() + [aggregate(today)]
    stocks = {n: daily for n in names}
    # Enough shares that go nowhere, so that all twelve are among the strongest 20%.
    stocks |= {f"Z{i:02d}": steady(len(daily), 40.0 + i) for i in range(60)}

    days = weekdays(len(daily), END)[:RIM]
    tail = narrow(cup())
    lead5 = setup()[RIM - (150 - len(tail)):RIM] + tail
    lead15 = setup()[RIM - (100 - len(tail)):RIM] + tail
    quarter = {n: bars(days, lead15, 15) for n in names}
    five = {n: bars(days, lead5, 5) for n in names}
    # The 5 MIN books are made when half of the most traded have 5-minute candles.
    five |= {n: bars(days, c[:RIM][-150:], 5) for n, c in stocks.items() if n not in names}
    quarter |= {n: bars(days, c[:RIM][-100:], 15) for n, c in stocks.items() if n not in names}
    world = World(tmp_path, stocks, RIM, END, quarter=quarter, hour=R.hours(quarter), five=five)
    assert quietly(world.run, RIM - 1) == 0
    day = world.days[RIM]
    files.write(files.ex_today(world.folder), files.dump({"day": number(day), "symbols": {}}))
    def update(upto: int) -> None:
        start = datetime.strptime(str(upto), "%Y%m%d%H%M").replace(tzinfo=IST)
        now = start + timedelta(minutes=5, seconds=25)
        assert quietly(jobs.update, world.folder, lambda: now, upto, set()) == 0

    for count in (8, 25):
        found = {n: rows(day, today[:count]) for n in names}
        found |= {n: rows(day, [split_day(c[RIM])[0]] * count) for n, c in stocks.items()
                  if n not in names}
        day_file(world.folder, day, found, complete=count == 25)
        update(files.slots(number(day))[3 * count - 1])
    assert world.book("RAW", "FIVE")["account"]["cash"] == 800_000  # it waits for the retest
    for version in ("FINAL",):
        made = world.book(version, "FIVE")
        account = made["account"]
        opened = [r for r in made["trades"].values() if r["buy"] is not None]
        assert len(opened) == 12
        spent = sum(account["taken"][k] * made["trades"][k]["price"] for k in account["taken"])
        assert len(account["taken"]) == 8 and len(account["held"]) <= 8
        assert sorted(account["left"].values()) == ["8 stocks held"] * 4
        assert account["cash"] >= 0 and spent <= 800_000
        ids = {made["trades"][k]["id"] for k in account["held"]}
        assert len(ids) == len(account["held"])
    before = snapshot(world.folder)["activity.jsonl"]
    update(files.slots(number(day))[-1])
    assert snapshot(world.folder)["activity.jsonl"] == before
    ids = [e["id"] for e in world.events()]
    assert len(ids) == len(set(ids))


# ---------------------------------------------------------------- which job, and the requests


class Slow:
    """A job that runs until the test ends it."""

    def __init__(self, args) -> None:
        self.args, self.code = list(args), None

    def poll(self):
        return self.code

    def kill(self) -> None:
        self.code = 1

    def wait(self, timeout=None):
        return self.code


NAMES = [f"S{i:02d}" for i in range(11)]
DAY = date(2026, 7, 1)
FLAT = [(100.0, 101.0, 99.0, 100.0)] * 25


def service(folder, now: list, api, spawn=lambda *a: None, names=NAMES) -> Cup:
    def make(where, clock, unknown):
        return CupFeed(where, clock, fetch=api, token="t", unknown=unknown)

    files.write(folder / "cup" / "status.json",
                files.dump({"candles_through": number(DAY) - 1}))
    files.write(files.wanted(folder / "cup"), files.dump({"symbols": list(names)}))
    return Cup(folder, lambda: now[0], set(), spawn, make, folder / "no-pack")


def test_one_job_at_a_time_and_the_newest_candle_wins(tmp_path):
    api = FakeCandles(NAMES, {(n, "5minute"): rows(DAY, FLAT) for n in NAMES})
    now = [when(DAY, "12:00:20")]
    started: list[Slow] = []

    def spawn(args, log, env):
        assert all(j.code is not None for j in started), "two jobs at once"
        started.append(Slow(args[:3]))
        return started[-1]

    files.write(tmp_path / "cup" / "store.json", b"{}")  # it is set up
    cup_ = service(tmp_path, now, api, spawn)

    def rounds(at_: str) -> None:
        now[0] = when(DAY, at_)
        while cup_.fetch():
            pass

    rounds("12:00:20")
    assert cup_.start_backtest() == ""
    order = []
    cup_.work()  # the morning list first
    for at_ in ("12:05:20", "12:10:20", "12:15:20"):  # three candles end while jobs run
        rounds(at_)
        cup_.work()
        cup_.work()
        assert sum(j.code is None for j in started) == 1
    while len(order) < len(started):
        job = started[len(order)]
        order.append(job.args[0])
        job.code = 0
        cup_.work()
    assert order == ["morning", "evening", "update", "backtest"]
    newest = files.slots(number(DAY))[files.slots(number(DAY)).index(
        int(f"{DAY:%Y%m%d}1210"))]
    assert started[2].args == ["update", "--upto", str(newest)]  # 11:55 to 12:05 are not run
    cup_.work()
    assert len(started) == 4
    cup_.close()


def test_a_day_of_rounds_is_75_times_the_symbols_by_five(tmp_path):
    api = FakeCandles(NAMES, {(n, "5minute"): rows(DAY, FLAT) for n in NAMES})
    now = [when(DAY, "09:15:00")]
    cup_ = service(tmp_path, now, api)
    while now[0] <= when(DAY, "18:00:00"):
        while cup_.fetch():
            pass
        now[0] += timedelta(seconds=100)
    assert len(api.asked("/historical/5minute")) == 75 * 3
    assert len(api.asked("/historical/")) == 75 * 3
    cup_.close()


def test_a_round_of_868_stocks_is_174_requests_one_at_a_time_and_last(tmp_path, monkeypatch):
    names = [f"N{i:03d}" for i in range(868)]
    inner = FakeCandles(names, {})
    flying, most, order = [0], [0], []
    guard = threading.Lock()

    def api(url, token):
        history_ = "/historical/" in url
        if history_:
            with guard:
                flying[0] += 1
                most[0] = max(most[0], flying[0])
        try:
            return inner(url, token)
        finally:
            if history_:
                with guard:
                    flying[0] -= 1

    real = indmoney.LIMITER.wait

    def wait(background=False):
        order.append(background)
        return real(background)

    monkeypatch.setattr(indmoney.LIMITER, "wait", wait)
    now = [when(DAY, "12:15:20")]
    cup_ = service(tmp_path, now, api, names=names)
    threads = [threading.Thread(target=f, daemon=True)
               for f in (cup_.fetch_forever, cup_.quotes_forever, cup_.work_forever)]
    for thread in threads:
        thread.start()
    upto = files.new_day(tmp_path / "cup", number(DAY))
    for _ in range(600):
        if upto.exists():
            break
        threading.Event().wait(.05)
    cup_.close()
    for thread in threads:
        thread.join(10)
    assert upto.exists()
    assert len(inner.asked("/historical/5minute")) == 174 and most[0] == 1
    assert order and set(order) == {LAST}  # so every IPO request goes before it


def test_the_ipo_feed_has_no_5_minute_candles():
    assert [tf.name for tf in Timeframe] == ["M15", "H1", "D1"]
    assert FIVE not in Timeframe.__members__.values()
    assert IndmoneyFeed.use_moving_without_volume is False
    source = indmoney.__file__
    with open(source, encoding="utf-8") as file:
        assert "5minute" not in file.read().replace("15minute", "")


# ---------------------------------------------------------------- the page


@needs_node
def test_an_older_backend_without_5_min_on_the_page(page):  # noqa: F811
    served = json.loads(json.dumps(page[1]))
    charts = served["/api/cup/state"]["charts"]
    for book in [b for b in charts if b.endswith("FIVE")]:
        del charts[book]
    seen = run(page, [choose(LIVE), ["look", "daily"], switch(chart="FIVE"), ["look", "five"],
                      switch(chart="DAILY"), ["look", "back"]], served)
    assert seen["five"]["chart"] == ["5 MIN"] and seen["five"]["head"] == ""
    assert seen["five"]["table"] == "Nothing to show yet."
    assert "5 MIN is" not in seen["five"]["message"]
    assert seen["back"]["table"] == seen["daily"]["table"]


@needs_node
def test_the_count_of_5_min_and_a_long_table(page):  # noqa: F811
    served = json.loads(json.dumps(page[1]))
    charts = served["/api/cup/state"]["charts"]
    charts["FINAL-FIVE"] = dict(charts["FINAL-DAILY"], count=47, note="")
    rows_ = [{"key": f"x{i}~1", "cells": [f"SYM{i}", "2", "3"]} for i in range(3000)]
    served[view("FINAL", "setups", "FIVE")] = {
        "head": "CANDLES UP TO 31 Dec 2026, 15:30", "tone": "", "labels": [], "tables": [
            {"title": "OPEN (3,000)", "note": "", "live": False,
             "columns": [["SYMBOL", "symbol"], ["A", "num"], ["B", "num"]], "rows": rows_}]}
    seen = run(page, [choose(SETUPS), switch(chart="FIVE"), ["look", "five"]], served)["five"]
    assert seen["chart"] == ["5 MIN (47)"]
    assert "SYM199" in seen["table"] and "SYM200" not in seen["table"]


# ---------------------------------------------------------------- the 15:25 signal through the job


def signal_at_15_25(tmp_path) -> Short:
    first = setup()[RIM - 31:RIM] + narrow(cup() + HANDLE)  # the signal is the 75th candle
    world = Short(tmp_path, [[aggregate(first[i:i + 3]) for i in range(0, 75, 3)]])
    days = world.days[:RIM]
    found = {"CUPCO": bars(days, setup()[RIM - 181:RIM - 31], 5)}
    for name in ("AAA", "BBB"):
        found[name] = bars(days, world.stocks[name][RIM - 150:RIM], 5)
    Five.add_store(world, found)
    assert world.run(RIM - 1) == 0
    today = {"CUPCO": five_rows(world.today, first)}
    for name in ("AAA", "BBB"):
        today[name] = rows(world.today, world.quarters(name, RIM))
    day_file(world.folder, world.today, today, complete=True)
    return world


@pytest.fixture(scope="module")
def at_1525(tmp_path_factory):
    return signal_at_15_25(tmp_path_factory.mktemp("at1525"))


@pytest.mark.parametrize("after,saved,mark", [
    (0, "18:30:00", "LIVE"), (1, "09:19:59", "LIVE"), (1, "09:20:00", "REBUILT"),
])
def test_the_evening_job_marks_the_15_25_signal(at_1525, tmp_path, after, saved, mark):
    """It is LIVE if saved before the next morning's first candle is over."""
    world = copied(at_1525, tmp_path)
    day = world.today + timedelta(days=after)
    now = datetime(day.year, day.month, day.day, *map(int, saved.split(":")), tzinfo=IST)
    # Only 31 December's NSE files are there to be had; the next day has none yet.
    assert quietly(jobs.evening, world.folder, lambda: now, get=world.nse.get,
                   pack=world.data / "no-pack", holidays=set()) == 0
    trade = world.trade("FINAL", "FIVE")
    assert (trade["signal"] % 10000, trade["state"], trade["mark"]) == (1525, "waiting", mark)
