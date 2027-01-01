"""An installation of the version before 5 MIN gets it by itself, and nothing of the other three
charts changes: not their books, views or activity, at every crash point."""

from __future__ import annotations

import copy
import shutil
from datetime import date, timedelta

import pytest
from cup_helpers import (
    HANDLE, RIM, FakeCandles, World, bars, bonus, cup, day_file, fives, five_rows, make_pack,
    narrow, number, quiet, rows, setup, snapshot, split_day, stocks,
)

from scanner import history, indmoney
from scanner.cup import cup_handle_rules as R
from scanner.cup import app, candles, files, jobs, store
from scanner.cup.app import Cup, next_job
from scanner.cup.feed import CupFeed
from scanner.indmoney import Limiter

END = date(2026, 6, 30)
OLD = ("daily", "hour", "quarter")


@pytest.fixture(autouse=True)
def no_waiting(monkeypatch):
    monkeypatch.setattr(indmoney, "LIMITER", Limiter())
    monkeypatch.setattr(indmoney, "SECONDS_BETWEEN_CALLS", 0.0)


def no_internet(url: str):
    raise AssertionError(f"asked for {url}")


class Old(World):
    """The layout before 5 MIN after its evening job, with a trade on DAILY, 1 HOUR and 15 MIN.
    `new` daily candles are served by NSE after the stored day."""

    def __init__(self, data, new: int = 0) -> None:
        daily = setup((101.5, 102.5, 100.0, 102.0), *quiet(8 + new))
        found = stocks(daily)
        self.stored_days = len(daily) - new
        self.handle = narrow(cup() + HANDLE) + narrow(quiet(3))
        super().__init__(data, found, self.stored_days, END, quarter=self.candles(
            found, self.handle, 100, 15), hour=self.candles(
            found, cup() + HANDLE + quiet(3), 98, 60))
        self.last = self.stored_days - 1
        assert jobs.evening(self.folder, lambda: self.clock(self.last), get=no_internet,
                            pack=data / "no-pack") == 0

    def candles(self, found: dict, pattern: list, count: int, minutes: int,
                behind: int = 0) -> dict:
        """`count` candles of each stock, up to `behind` days before the stored day. CUPCO ends
        with `pattern`."""
        days = weekdays_of(self, found, behind)
        out = {"CUPCO": bars(days, setup()[RIM - (count - len(pattern)):RIM] + pattern, minutes)}
        for name in ("AAA", "BBB"):
            out[name] = bars(days, found[name][:self.stored_days][-count:], minutes)
        return out

    def pack(self, monkeypatch, behind: int = 0):
        """A pack folder with 5-minute candles up to `behind` days before the stored day."""
        pack = self.data / "pack"
        R.save_candles(self.candles(self.stocks, self.handle, 150, 5, behind),
                       pack / files.FIVE_FOLDER)
        day = number(self.days[self.last - behind])
        monkeypatch.setattr(store, "PACK_CANDLES_THROUGH", day)
        monkeypatch.setattr(store, "PACK_PRICES_THROUGH", day)
        return pack

    def upgrade(self, pack, i: int | None = None, hhmm: str = "21:00", get=no_internet) -> None:
        now = self.clock(self.last if i is None else i, hhmm)
        assert jobs.evening(self.folder, lambda: now, get=get, pack=pack) == 0


def weekdays_of(world, found: dict, behind: int) -> list:
    """The days of the stored candles."""
    from cup_helpers import weekdays

    length = max(len(c) for c in found.values())
    return weekdays(length, END)[:world.stored_days - behind]


def copied(ready: Old, tmp_path) -> Old:
    world = copy.copy(ready)
    world.data, world.folder = tmp_path, tmp_path / "cup"
    shutil.copytree(ready.folder, world.folder)
    return world


@pytest.fixture(scope="module")
def ready(tmp_path_factory):
    return Old(tmp_path_factory.mktemp("old"))


@pytest.fixture
def world(ready, tmp_path):
    return copied(ready, tmp_path)


def of_the_old_charts(world: World) -> dict:
    """The bytes of the books and views of the three older charts."""
    found = snapshot(world.folder)
    return {name: data for name, data in found.items() if name.startswith(("books/", "views/"))
            and any(f"-{chart}" in name for chart in OLD)}


def activity(world: World) -> bytes:
    return files.activity(world.folder).read_bytes()


def unchanged(world: World, kept: dict, told: bytes) -> None:
    assert of_the_old_charts(world) == kept
    now = activity(world)
    assert now.startswith(told)
    assert all("|FIVE|" in line for line in now[len(told):].decode().splitlines())


def test_the_old_layout_has_no_5_minute_key_and_trades_on_all_three_charts(world):
    assert "five" not in world.state()
    for chart in ("DAILY", "HOUR", "QUARTER"):
        assert world.book("FINAL", chart)["trades"], chart


def backtested(world: World, charts: tuple) -> dict:
    assert jobs.backtest(world.folder, lambda: world.clock(world.last, "22:00"), charts) == 0
    found = {}
    for version in files.VERSIONS:
        for chart in OLD:
            name = f"views/{version.lower()}-{chart}-backtest"
            found[name] = ((world.folder / f"{name}.csv").read_bytes(),
                           (world.folder / f"{name}-details.jsonl").read_bytes(),
                           world.json(f"{name}.json")["tables"][0])
    return found


def test_the_upgrade_changes_nothing_of_the_other_charts(world, monkeypatch):
    before = backtested(world, ("DAILY", "HOUR", "QUARTER"))
    kept, told, state = of_the_old_charts(world), activity(world), world.state()
    world.upgrade(world.pack(monkeypatch))
    unchanged(world, kept, told)
    after = world.state()
    assert (after["quarter"], after["hour"], after.get("candles_run")) == (
        state["quarter"], state["hour"], state.get("candles_run"))
    assert world.book("FINAL", "FIVE")["trades"] and len(activity(world)) > len(told)
    assert backtested(world, files.CHARTS) == before


def test_the_upgrade_starts_without_a_price_day(world, monkeypatch):
    pack = world.pack(monkeypatch)
    now = world.clock(world.last, "21:00")
    service = Cup(world.data, lambda: now, set(), lambda *a: None, pack=pack)
    flags = service._flags(service._wanted())
    assert flags["five"] and not flags["unfinished"]
    status = world.json("status.json")
    flags |= {"started": True, "morning_day": number(now.date())}
    assert next_job(now, status, service._wanted(), flags, set()) == ["evening"]
    service.close()
    world.upgrade(pack)  # no_internet: no file of NSE is asked for
    assert files.book(world.folder, "FINAL", "FIVE").exists()


def test_all_trades_of_the_upgrade_are_rebuilt(world, monkeypatch):
    world.upgrade(world.pack(monkeypatch))
    for version in files.VERSIONS:
        book = world.book(version, "FIVE")
        assert {r["mark"] for r in book["trades"].values()} <= {"REBUILT"}
    assert {e["mark"] for e in world.events() if "|FIVE|" in e["of"]} == {"REBUILT"}


def test_the_account_starts_with_the_first_candle(world, monkeypatch):
    world.upgrade(world.pack(monkeypatch))
    book = world.book("FINAL", "FIVE")
    assert book["start"] == number(world.days[world.last - 1])  # two days of candles
    assert book["account"]["taken"]


def test_missing_days_are_asked_as_history_and_the_books_wait_for_them(world, monkeypatch):
    pack = world.pack(monkeypatch, behind=2)
    kept, told = of_the_old_charts(world), activity(world)
    world.upgrade(pack)
    unchanged(world, kept, told)
    assert not files.book(world.folder, "FINAL", "FIVE").exists()
    wanted = world.json("wanted.json")
    asked_from = number(world.days[world.last - 2])
    assert wanted["history"] == {n: {"five": asked_from} for n in world.stocks}

    history_ = {}
    for i in range(world.last - 2, world.last + 1):
        for name in world.stocks:
            history_.setdefault((name, "5minute"), []).extend(
                five_rows(world.days[i], fives(split_day(world.candle(name, i)))))
    api = FakeCandles(list(world.stocks), history_)
    now = [world.clock(world.last, "21:30")]
    service = Cup(world.data, lambda: now[0], set(), lambda *a: None,
                  lambda folder, clock, unknown: CupFeed(folder, clock, fetch=api, token="t",
                                                         unknown=unknown), pack)
    state = service.state()
    assert state["charts"]["FINAL-FIVE"]["note"] == (
        "5 MIN is being set up: the 5-minute candles after 31 December 2026 are being asked for, "
        "3 stock(s) are still missing. The other three charts are not affected.")
    assert state["charts"]["FINAL-QUARTER"]["note"] == ""
    assert not any("no candles up to date" in p for p in state["problems"])

    # Meanwhile a chart update of the next day works for 15 MIN and 1 HOUR.
    other = copied(world, world.data / "meanwhile")
    day = world.days[world.last] + timedelta(days=1)
    day_file(other.folder, day, {n: rows(day, [(103.0, 103.5, 102.5, 103.0)] * 4)
                                 for n in world.stocks})
    files.write(files.ex_today(other.folder), files.dump({"day": number(day), "symbols": {}}))
    at = other.clock(day, "10:15")
    assert jobs.update(other.folder, lambda: at, files.slots(number(day))[11]) == 0
    assert other.json("status.json")["update_problems"] == []
    assert other.view("final-quarter-live")["head"].startswith(f"CANDLES UP TO {day:%d %b %Y}")
    assert other.view("final-hour-live")["head"].startswith(f"CANDLES UP TO {day:%d %b %Y}")

    while service.fetch():
        pass
    assert api.asked("/5minute") and not api.asked("/15minute") and not api.asked("/60minute")
    assert service._flags(service._wanted())["history"]
    service.close()
    world.upgrade(pack, hhmm="21:45")
    unchanged(world, kept, told)
    assert world.state()["five_ready"]
    book = world.book("FINAL", "FIVE")
    assert book["trades"] and {r["mark"] for r in book["trades"].values()} == {"REBUILT"}
    assert book["filled_through"] == files.slots(number(world.days[world.last]))[-1]
    assert world.json("wanted.json")["history"] == {}


def stored(world: World) -> dict:
    state = world.state()
    return {key: {s: (t.tobytes(), p.tobytes()) for s, (t, p) in store.load_candles(
        world.folder, state[key]).items()} for key in files.KEYS}


def test_splits_and_new_symbols_since_the_pack_are_applied(tmp_path, monkeypatch):
    def made(data) -> Old:
        world = Old(data, new=2)
        first = world.stored_days
        for i in (first, first + 1):  # a bonus 1:1 of CUPCO on the first new day
            world.stocks["CUPCO"][i] = tuple(round(x / 2, 2) for x in world.stocks["CUPCO"][i])
        world.nse.days.clear()
        world.serve(first, [bonus("CUPCO", world.days[first])])
        world.serve(first + 1, AAA="AAANEW")
        world.nse.renamed = [("AAA", "AAANEW", world.days[first + 1])]
        return world

    had = made(tmp_path / "had")
    pack = had.pack(monkeypatch)
    had.upgrade(pack)
    for i in (had.last + 1, had.last + 2):
        had.upgrade(pack, i, "20:10", get=had.nse.get)
    late = made(tmp_path / "late")
    for i in (late.last + 1, late.last + 2):
        late.upgrade(late.data / "no-pack", i, "20:10", get=late.nse.get)
    assert "five" not in late.state()
    late.upgrade(late.pack(monkeypatch), late.last + 2, "21:00")
    assert late.state()["days_through"] == number(late.days[late.last + 2])
    a, b = stored(had)["five"], stored(late)["five"]
    assert a == b and "AAANEW" in b and "AAA" not in b
    assert store.load_candles(late.folder, late.state()["five"])["CUPCO"][1].max() < 6200


class Crash(BaseException):
    pass


def behind(ready: Old, tmp_path, monkeypatch) -> tuple:
    """A job that has everything to do: the 5-minute candles of the pack end two days early, and
    the histories of these days are in."""
    world = copied(ready, tmp_path)
    pack = world.pack(monkeypatch, behind=2)
    for name in world.stocks:
        found = []
        for i in (world.last - 1, world.last):
            found += five_rows(world.days[i], fives(split_day(world.candle(name, i))))
        files.write(files.history_file(world.folder, name), files.dump(
            {"symbol": name, "five": found, "quarter": [], "hour": []}))
    return world, pack


def outcome(world: World) -> dict:
    found = {k: v for k, v in snapshot(world.folder).items()
             if k.startswith(("books/", "views/", "new/")) or k == "activity.jsonl"}
    found.pop("views/summary.json")  # it holds the numbers of the runs
    found["stores"] = stored(world)
    found["wanted"] = world.json("wanted.json")
    return found


PLACES = {  # name -> (module, function, which call, before or after it)
    "copy": (store.shutil, "copytree", 1, "after"),
    "adopt, before save_state": (store, "save_state", 1, "before"),
    "adopt, after save_state": (store, "save_state", 1, "after"),
    "take, save_candles": (store, "save_candles", 1, "after"),
    "take, before save_state": (store, "save_state", 2, "before"),
    "take, after save_state": (store, "save_state", 2, "after"),
    "events.add": (jobs.events, "add", 1, "after"),
    "the book": (store, "save_digest", None, "before"),
    "write_views": (jobs.words, "write_views", 1, "before"),
    "quick.build": (jobs.quick, "build", 1, "after"),
    "candles.wanted": (candles, "wanted", 1, "before"),
    "candles.clean": (candles, "clean", 1, "before"),
}


@pytest.mark.parametrize("place", PLACES)
def test_a_crash_during_the_upgrade_then_a_new_run(ready, tmp_path, monkeypatch, place):
    whole, pack = behind(ready, tmp_path / "whole", monkeypatch)
    whole.upgrade(pack)
    assert whole.book("FINAL", "FIVE")["trades"]
    broken, pack = behind(ready, tmp_path / "broken", monkeypatch)
    kept, told = of_the_old_charts(broken), activity(broken)
    module, name, call, when = PLACES[place]
    real = getattr(module, name)
    calls = []

    def crash(*args, **kwargs):
        if call is None:  # the first book that is saved
            if args[0].parent.name != "books":
                return real(*args, **kwargs)
        else:
            calls.append(1)
            if len(calls) != call:
                return real(*args, **kwargs)
        if when == "after":
            real(*args, **kwargs)
        raise Crash

    monkeypatch.setattr(module, name, crash)
    with pytest.raises(Crash):
        broken.upgrade(pack)
    monkeypatch.setattr(module, name, real)
    unchanged(broken, kept, told)
    broken.upgrade(pack)  # the same time, so the saved times are the same too
    unchanged(broken, kept, told)
    assert outcome(broken) == outcome(whole)
    state = broken.state()
    assert state["five_ready"] and (broken.folder / state["quick"]).exists()
    assert len(list(broken.folder.glob("five-*"))) == 1
    ids = [e["id"] for e in broken.events()]
    assert len(ids) == len(set(ids))


# ---------------------------------------------------------------- a new installation


def damage(folder) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    for path in list(folder.iterdir()):
        path.unlink()
    (folder / "1-open.npz").write_bytes(b"not a file of numpy")


@pytest.mark.parametrize("kind", ("empty", "damaged"))
def test_a_new_installation_with_a_bad_5_minute_folder(ready, tmp_path, monkeypatch, kind):
    pack = make_pack(tmp_path / "pack", ready.folder)
    five = pack / files.FIVE_FOLDER
    if kind == "empty":
        five.mkdir()
    else:
        damage(five)
    day = number(ready.days[ready.last])
    monkeypatch.setattr(store, "PACK_PRICES_THROUGH", day)
    monkeypatch.setattr(store, "PACK_CANDLES_THROUGH", day)
    world = copy.copy(ready)
    world.data, world.folder = tmp_path / "data", tmp_path / "data" / "cup"
    world.upgrade(pack)
    state = world.state()
    assert state["five"] is None and (state["quarter"], state["hour"]) == (
        "quarter-00001", "hour-00001")
    assert not list(world.folder.glob("five-*"))
    for chart in ("DAILY", "HOUR", "QUARTER"):
        assert files.book(world.folder, "FINAL", chart).exists(), chart
    assert world.json("status.json")["ok"]
    told = f"5 MIN is NOT SET UP: {five} cannot be read ("
    now = world.clock(world.last, "21:00")
    service = Cup(world.data, lambda: now, set(), lambda *a: None, pack=pack)
    shown = service.state()
    assert shown["charts"]["FINAL-FIVE"]["note"].startswith(told)
    assert shown["charts"]["FINAL-QUARTER"]["note"] == ""
    assert any(p.startswith(told) for p in shown["problems"])
    assert service._flags(service._wanted())["five"]  # it is tried again
    world.upgrade(pack)  # still bad: the other charts go on
    assert world.state()["five"] is None and world.json("status.json")["ok"]

    shutil.rmtree(five)
    R.save_candles(ready.candles(ready.stocks, ready.handle, 150, 5), five)
    world.upgrade(pack)
    assert world.book("FINAL", "FIVE")["trades"]
    shown = service.state()
    assert shown["charts"]["FINAL-FIVE"]["note"] == ""
    assert not any("NOT SET UP" in p for p in shown["problems"])
    service.close()


# ---------------------------------------------------------------- a restart during the catch-up


class Done:
    def __init__(self, code: int) -> None:
        self.code = code

    def poll(self) -> int:
        return self.code

    def kill(self) -> None:
        pass

    def wait(self, timeout=None) -> int:
        return self.code


class CatchUp:
    """The upgrade through the app, one request for each stock, jobs run in this process.
    The 5-minute candles of the pack end two days early. `stuck` never gets candles."""

    def __init__(self, ready: Old, tmp_path, monkeypatch, stuck: str = "") -> None:
        monkeypatch.setattr(app, "PER_REQUEST", 1)
        self.world = copied(ready, tmp_path)
        self.pack = self.world.pack(monkeypatch, behind=2)
        found = {}
        for i in range(self.world.last - 2, self.world.last + 1):
            for name in self.world.stocks:
                found.setdefault((name, "5minute"), []).extend(
                    five_rows(self.world.days[i], fives(split_day(self.world.candle(name, i)))))
        self.api = FakeCandles(list(self.world.stocks), found)
        if stuck:
            self.api.empty.add(stuck)
        self.now = self.world.clock(self.world.last, "21:00")
        self.token = True
        self.jobs: list[tuple[str, bool]] = []  # (job, partial)
        self.service = None
        self.start()

    def start(self) -> None:
        if self.service is not None:
            self.service.close()
        self.service = Cup(
            self.world.data, lambda: self.now, set(), self.spawn,
            lambda folder, clock, unknown: CupFeed(
                folder, clock, fetch=self.api, token="t" if self.token else "", unknown=unknown),
            self.pack)

    def spawn(self, args, log, env):
        partial = env[files.PARTIAL] == "1"
        self.jobs.append((args[0], partial))
        code = 0
        if args[0] == "evening":
            code = jobs.evening(self.world.folder, lambda: self.now, get=no_internet,
                                pack=self.pack, partial=partial)
        return Done(code)

    def work(self) -> None:
        for _ in range(6):  # until no job is due
            self.service.work()

    def fetch(self, count: int = 99) -> None:
        for _ in range(count):
            if not self.service.fetch():
                break
        self.now += timedelta(seconds=61)  # past the pause after a fault

    def history(self) -> list[str]:
        return sorted(self.world.json("wanted.json")["history"])

    def result(self) -> tuple:
        books = {f"{v}-{c}": self.world.book(v, c) for v in files.VERSIONS for c in files.CHARTS}
        for book in books.values():  # only the times of saving depend on the clock
            book.pop("filled_at", None)
            for rec in [*book["trades"].values()]:
                for key in [k for k, v in rec.items() if _is_time(v)]:
                    rec.pop(key)
        told = sorted((e["id"], e["of"], e["kind"], e["price"], e["text"], e.get("mark", ""))
                      for e in self.world.events())
        assert len({t[0] for t in told}) == len(told)
        return books, told, stored(self.world), self.history()


def _is_time(value) -> bool:
    return isinstance(value, str) and len(value) > 18 and value[:2] == "20" and "T" in value


def has_five(run: CatchUp) -> bool:
    return files.book(run.world.folder, "FINAL", "FIVE").exists()


def old_files(world: World) -> dict:
    """Like `of_the_old_charts`, but while the app holds its lock."""
    found = [p for name in ("books", "views") for p in (world.folder / name).rglob("*")]
    return {p.name: p.read_bytes() for p in found
            if p.is_file() and any(f"-{chart}" in p.name for chart in OLD)}


def the_others_unchanged(world: World, kept: dict, told: bytes) -> None:
    assert old_files(world) == kept
    now = activity(world)
    assert now.startswith(told)
    assert all("|FIVE|" in line for line in now[len(told):].decode().splitlines())


@pytest.fixture(scope="module")
def without_restart(ready, tmp_path_factory):
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(indmoney, "LIMITER", Limiter())
        patch.setattr(indmoney, "SECONDS_BETWEEN_CALLS", 0.0)
        run = CatchUp(ready, tmp_path_factory.mktemp("whole"), patch)
        run.work()
        run.fetch()
        run.work()
        assert has_five(run) and run.history() == []
        found = run.result()
        run.service.close()
    return found


@pytest.mark.parametrize("asked", (1, 2))
@pytest.mark.parametrize("token", (True, False))
def test_a_restart_during_the_catch_up(ready, tmp_path, monkeypatch, without_restart, asked,
                                       token):
    run = CatchUp(ready, tmp_path, monkeypatch)
    kept, told = old_files(run.world), activity(run.world)
    run.work()  # the job that adopts the candles and writes wanted.json
    assert len(run.history()) == 3 and not has_five(run)
    run.fetch(asked)
    run.start()
    run.token = token
    # Before the fetch thread has done anything, the app must not think that all is asked.
    assert not run.service._flags(run.service._wanted())["history"]
    before = len(run.jobs)
    run.work()  # the job of every start
    assert run.jobs[before:] == [("morning", False), ("evening", True)] or (
        run.jobs[before:] == [("evening", True)])
    assert not has_five(run) and not run.world.state()["five_ready"]
    assert len(run.history()) == 3 - asked  # what was there is stored
    the_others_unchanged(run.world, kept, told)
    if not token:
        for _ in range(3):
            run.fetch()
            run.work()
        assert not has_five(run) and not run.service._flags(run.service._wanted())["history"]
        assert "token" in run.service.state()["message"]
        the_others_unchanged(run.world, kept, told)
        run.token = True
    run.fetch()
    run.work()
    the_others_unchanged(run.world, kept, told)
    assert run.result() == without_restart
    run.service.close()


def test_a_restart_after_the_last_histories_were_taken(ready, tmp_path, monkeypatch,
                                                       without_restart):
    """A job that was started as partial took the last files in, and then the app ended."""
    run = CatchUp(ready, tmp_path, monkeypatch)
    run.work()
    run.fetch()
    assert jobs.evening(run.world.folder, lambda: run.now, get=no_internet, pack=run.pack,
                        partial=True) == 0
    assert not has_five(run) and not list(run.world.folder.glob("new/history/*.json"))
    run.start()
    run.work()
    assert has_five(run)
    assert run.result() == without_restart
    run.service.close()


def test_the_last_histories_taken_by_a_partial_job(ready, tmp_path, monkeypatch,
                                                   without_restart):
    """The files can come in between the start of a job and its reading of them."""
    run = CatchUp(ready, tmp_path, monkeypatch)
    run.work()
    real = run.spawn

    def late(args, log, env):
        if args[0] == "evening":
            run.fetch()
        return real(args, log, env)

    run.fetch(1)
    run.service.close()
    run.spawn = late
    run.start()
    run.work()
    assert ("evening", True) in run.jobs and has_five(run)
    assert run.jobs[-1] == ("evening", False)
    assert run.result() == without_restart
    run.service.close()


def test_a_stock_that_never_gets_candles_does_not_block(ready, tmp_path, monkeypatch):
    run = CatchUp(ready, tmp_path, monkeypatch, stuck="BBB")
    run.work()
    run.fetch(1)
    run.start()
    run.work()
    assert not has_five(run)
    run.fetch()
    run.work()
    assert has_five(run) and run.history() == ["BBB"]
    count = len(run.jobs)
    run.fetch()
    run.work()
    assert len(run.jobs) == count  # no job again and again
    run.start()  # after a restart it is asked once more, and the books are there
    run.work()
    assert has_five(run)
    run.fetch()
    run.work()
    assert run.history() == ["BBB"]
    run.service.close()


def test_a_single_new_stock_later(ready, tmp_path, monkeypatch):
    run = CatchUp(ready, tmp_path, monkeypatch)
    run.work()
    run.fetch()
    run.work()
    wanted = run.world.json("wanted.json")
    wanted["history"] = {"AAA": {"five": number(run.world.days[run.world.last - 2])}}
    files.write(files.wanted(run.world.folder), files.dump(wanted))
    run.service._history_asked.clear()
    assert not run.service._flags(wanted)["history"]
    before = len(run.jobs)
    run.fetch()
    assert run.service._flags(wanted)["history"]
    run.work()
    assert run.jobs[before:] == [("evening", False)]
    assert run.world.json("wanted.json")["history"] == {}
    run.service.close()
