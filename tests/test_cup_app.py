"""The service inside the app: which job is next, how a job is started and ended, the rounds that
fetch candles, and what it hands to the page. No internet, no token, no job on real data."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time as clock_
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from cup_helpers import RIM, FakeCandles, Short, number, quarter_rows, rows, signal_today

from scanner import indmoney
from scanner.cup import app, files
from scanner.cup.app import Cup, next_job, price_mark
from scanner.cup.feed import CupFeed
from scanner.indmoney import Limiter, Quote
from scanner.market import IST

ROOT = Path(__file__).resolve().parent.parent
DAY = date(2026, 7, 1)  # a Wednesday
TODAY = number(DAY)
YESTERDAY = 20260630
NAMES = [f"S{i:02d}" for i in range(12)]


@pytest.fixture(autouse=True)
def no_waiting(monkeypatch):
    monkeypatch.setattr(indmoney, "LIMITER", Limiter())
    monkeypatch.setattr(indmoney, "SECONDS_BETWEEN_CALLS", 0.0)


def at(hhmmss: str, day: date = DAY) -> datetime:
    parts = [int(x) for x in hhmmss.split(":")]
    return datetime(day.year, day.month, day.day, *parts, tzinfo=IST)


class Process:
    def __init__(self) -> None:
        self.code = None
        self.killed = False

    def poll(self):
        return self.code

    def kill(self):
        self.killed = True
        self.code = 1

    def wait(self, timeout=None):
        return self.code


class Jobs:
    """Stands in for `spawn`."""

    def __init__(self) -> None:
        self.started: list[tuple] = []

    def __call__(self, args, log, env):
        Path(log).write_text("working\n", "utf-8")
        process = Process()
        self.started.append((args, log, env, process))
        return process

    def names(self) -> list[str]:
        return [args[0] for args, *_ in self.started]


class World:
    def __init__(self, tmp_path: Path, hhmmss: str = "12:00:00", holidays=frozenset(),
                 api: FakeCandles | None = None, pack: Path | None = None) -> None:
        self.data, self.folder = tmp_path / "data", tmp_path / "data" / "cup"
        self.now = at(hhmmss)
        self.api = api or FakeCandles(NAMES)
        self.jobs = Jobs()
        self.pack = pack or tmp_path / "no-pack"
        self.cup = self.start(holidays)

    def start(self, holidays=frozenset()) -> Cup:
        def make_feed(folder, now, unknown):
            return CupFeed(folder, now, fetch=self.api, token="the-token", unknown=unknown)

        return Cup(self.data, lambda: self.now, set(holidays), self.jobs, make_feed, self.pack)

    def save(self, name: str, data: dict) -> None:
        files.write(self.folder / name, files.dump(data))

    def stored(self, through: int = YESTERDAY, candles: int = YESTERDAY, **wanted) -> None:
        """store.json (only its presence counts here), status.json and wanted.json."""
        (self.folder / "store.json").write_text("x", "utf-8")
        self.save("status.json", {"days_through": through, "candles_through": candles,
                                  "closed": []})
        self.save("wanted.json", {"prices_through": through, "symbols": NAMES, "days": [],
                                  "history": {}, "again": {}} | wanted)

    def finish(self, code: int = 0) -> None:
        self.jobs.started[-1][3].code = code

    def rounds(self) -> int:
        """Fetch until there is nothing more to do."""
        count = 0
        while self.cup.fetch():
            count += 1
            assert count < 500
        return count

    def new(self, day: int = TODAY) -> dict:
        return json.loads(files.new_day(self.folder, day).read_text("utf-8"))


def charts(day: date = DAY, count: int = 25, names=NAMES) -> dict:
    flat = [(100.0, 101.0, 99.0, 100.0)] * count
    return {(n, "5minute"): rows(day, flat) for n in names}


# ---------------------------------------------------------------- which job is next

FLAGS = {"store": True, "pack": True, "morning_day": TODAY, "started": True}
STATUS = {"days_through": YESTERDAY, "closed": []}


@pytest.mark.parametrize("hhmm,flags,expected", [
    ("07:59:59", {"morning_day": 0}, None),
    ("08:00:00", {"morning_day": 0}, ["morning"]),
    ("23:00:00", {"morning_day": 0}, ["morning"]),
    ("17:59:59", {}, None),
    ("18:00:00", {}, ["evening"]),
    ("23:30:00", {}, ["evening"]),
    ("23:31:00", {}, None),  # again at the next start
    ("23:31:00", {"started": False}, ["evening"]),
    ("12:00:00", {"started": False}, ["evening"]),
    ("12:00:00", {"store": False}, ["evening"]),
    ("12:00:00", {"store": False, "pack": False}, None),
    ("12:00:00", {"upto": 202607011145}, ["update", "--upto", "202607011145"]),
    ("12:00:00", {"upto": 202607011145, "updated": 202607011145}, None),
    ("12:00:00", {"backtest": True}, ["backtest"]),
    ("12:00:00", {"backtest": True, "upto": 202607011145}, ["update", "--upto",
                                                            "202607011145"]),
    ("18:00:00", {"upto": 202607011515, "backtest": True}, ["evening"]),
])
def test_next_job_by_time_of_day(hhmm, flags, expected):
    assert next_job(at(hhmm), STATUS, {}, FLAGS | flags, set()) == expected


def test_next_job_on_other_days():
    saturday, monday = date(2026, 7, 4), date(2026, 7, 6)
    status = {"days_through": 20260703, "closed": []}
    assert next_job(at("09:00:00", saturday), status, {}, FLAGS | {"morning_day": 0},
                    set()) is None
    assert next_job(at("19:59:00", saturday), status, {}, FLAGS, set()) is None
    assert next_job(at("20:00:00", saturday), status, {}, FLAGS, set()) == ["evening"]
    asked = {"days_through": 20260703, "closed": [20260704, 20260705]}
    flags = FLAGS | {"morning_day": 20260706}
    assert next_job(at("12:00:00", monday), asked, {}, flags, set()) is None
    holiday = next_job(at("10:00:00"), {"days_through": YESTERDAY, "closed": []}, {},
                       FLAGS | {"morning_day": 0}, {DAY})
    assert holiday is None


def test_next_job_waits_15_minutes_after_a_try_that_changed_nothing():
    flags = FLAGS | {"evening_tried": at("18:00:00")}
    assert next_job(at("18:14:59"), STATUS, {}, flags, set()) is None
    assert next_job(at("18:15:00"), STATUS, {}, flags, set()) == ["evening"]
    tried = FLAGS | {"morning_day": 0, "morning_tried": at("08:00:00")}
    assert next_job(at("08:14:00"), STATUS, {}, tried, set()) is None
    assert next_job(at("08:15:00"), STATUS, {}, tried, set()) == ["morning"]


@pytest.mark.parametrize("wanted,flags,wakes", [
    ({"days": [20260629, YESTERDAY]}, {"complete": {20260629}}, True),
    ({"days": [20260629, YESTERDAY]}, {"complete": {YESTERDAY}}, False),  # the gap first
    ({"again": {"20260629": ["A"], "20260630": ["B"]}}, {"again": {20260629}}, False),
    ({"again": {"20260629": ["A"]}}, {"again": {20260629}}, True),
    ({}, {"history": True}, True),
    ({}, {}, False),
])
def test_next_job_when_candles_wait(wanted, flags, wakes):
    found = next_job(at("12:00:00"), STATUS, wanted, FLAGS | flags, set())
    assert found == (["evening"] if wakes else None)


# ---------------------------------------------------------------- the jobs


def test_no_numpy_in_the_web_server_process():
    code = ("import sys, scanner.__main__, scanner.cup.app, scanner.cup.files, "
            "scanner.cup.feed; print('numpy' in sys.modules)")
    found = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True,
                           text=True, timeout=60)
    assert (found.stdout.strip(), found.stderr) == ("False", "")


def test_how_a_job_is_started(tmp_path, monkeypatch):
    seen = {}

    def popen(command, **more):
        seen.update(more, command=command)
        return Process()

    monkeypatch.setattr(app.subprocess, "Popen", popen)
    monkeypatch.setenv("INDSTOCKS_TOKEN", "the-secret")
    (tmp_path / "pack").mkdir()
    cup = Cup(tmp_path, lambda: at("12:00:00"), set(), pack=tmp_path / "pack")
    cup.work()
    cup.close()
    assert seen["command"][1:] == ["-m", "scanner.cup", "evening", "--data-dir",
                                   str(tmp_path.resolve())]
    assert seen["cwd"] == ROOT and seen["stdin"] == subprocess.DEVNULL
    assert seen["stderr"] == subprocess.STDOUT
    if os.name == "nt":
        assert seen["creationflags"] == (subprocess.CREATE_NO_WINDOW
                                         | subprocess.BELOW_NORMAL_PRIORITY_CLASS)
    assert "INDSTOCKS_TOKEN" not in seen["env"]
    assert "the-secret" not in str(seen)
    assert seen["env"]["OPENBLAS_NUM_THREADS"] == "1"
    assert seen["env"]["CUP_PACK"] == str(tmp_path / "pack")


def test_a_real_job_writes_job_log(tmp_path, monkeypatch):
    monkeypatch.setenv("INDSTOCKS_TOKEN", "the-secret")
    (tmp_path / "cup").mkdir()
    env = {k: v for k, v in os.environ.items() if k != "INDSTOCKS_TOKEN"}
    env["CUP_PACK"] = str(tmp_path / "no-pack")
    log = tmp_path / "cup" / "job.log"
    process = app.spawn(["evening", "--data-dir", str(tmp_path)], log, env)
    assert process.wait(60) == 1
    text = log.read_text("utf-8")
    assert "NOT SET UP" in text and "the-secret" not in text


def test_close_ends_a_running_job(tmp_path, monkeypatch):
    beat = tmp_path / "beat"
    code = ("import sys, time, pathlib\n"
            f"p = pathlib.Path({str(beat)!r})\n"
            "while True:\n    p.write_text(str(time.time())); time.sleep(0.05)\n")
    monkeypatch.setattr(app, "COMMAND", [sys.executable, "-c", code])
    (tmp_path / "pack").mkdir()
    cup = Cup(tmp_path / "data", lambda: at("12:00:00"), set(), pack=tmp_path / "pack")
    cup.work()
    for _ in range(200):
        if beat.exists():
            break
        clock_.sleep(0.05)
    assert beat.exists()
    process = cup._job.process
    cup.close()
    assert process.poll() is not None
    clock_.sleep(0.3)  # the real Python under the venv's launcher is gone too
    before = beat.read_text()
    clock_.sleep(0.5)
    assert beat.read_text() == before
    with files.lock(tmp_path / "data" / "cup" / "app.lock"):
        pass  # free again
    cup.work()
    assert cup._job is None


def test_a_second_copy_only_shows(tmp_path):
    first = World(tmp_path)
    first.stored()
    second = first.start()
    assert second.read_only and not first.cup.read_only
    second.work()
    assert second.fetch() is False and first.jobs.started == []
    second.quotes()
    state = second.state()
    assert state["status"] == "read only"
    assert "Another copy of the scanner works on the cup and handle data" in state["message"]
    assert second.start_backtest() and state["backtest"]["can_run"] is False
    first.cup.close(), second.close()
    assert not first.start().read_only


def test_the_pack_is_missing(tmp_path):
    world = World(tmp_path)
    world.cup.work()
    assert world.jobs.started == []
    state = world.cup.state()
    assert state["status"] == "not set up"
    assert state["message"] == (
        f"NOT SET UP: the price history is read once from {world.pack}, but that folder is not "
        "there. Put it back, or name it in CUP_PACK, and restart the scanner.")


def test_setting_up_and_one_job_at_a_time(tmp_path):
    (tmp_path / "pack").mkdir()
    world = World(tmp_path, pack=tmp_path / "pack")
    world.cup.work()
    world.cup.work()
    assert world.jobs.names() == ["evening"]
    state = world.cup.state()
    assert state["status"] == "setting up" and state["working"] == "Evening update since 12:00:00."
    assert state["message"].startswith("The price history is being read")


def test_a_failed_job_says_why_and_is_tried_again(tmp_path):
    world = World(tmp_path, "18:00:00")
    world.stored()
    world.save("ex-today.json", {"day": TODAY, "symbols": {}})
    world.cup.work()
    (world.folder / "job.log").write_text("Traceback\nprices are damaged.\n\n", "utf-8")
    world.finish(1)
    world.cup.work()
    assert world.jobs.names() == ["evening"]
    assert world.cup.state()["working"] == (
        "The evening update stopped: prices are damaged. It is tried again at 18:15.")
    world.now = at("18:15:00")
    world.cup.work()
    assert world.jobs.names() == ["evening", "evening"]


def test_a_job_that_finds_the_lock_taken_is_tried_after_10_seconds(tmp_path):
    world = World(tmp_path, "12:00:00")
    world.stored()
    world.save("ex-today.json", {"day": TODAY, "symbols": {}})
    world.cup.work()
    world.finish(3)
    world.cup.work()
    world.now = at("12:00:09")
    world.cup.work()
    assert world.jobs.names() == ["evening"]
    world.now = at("12:00:10")
    world.cup.work()
    assert world.jobs.names() == ["evening", "evening"]
    assert world.cup.state()["working"] == "Evening update since 12:00:10."


def test_a_job_over_20_minutes_is_ended(tmp_path):
    world = World(tmp_path)
    world.stored()
    world.save("ex-today.json", {"day": TODAY, "symbols": {}})
    world.cup.work()
    process = world.jobs.started[0][3]
    world.now = at("12:20:00")
    world.cup.work()
    assert not process.killed
    world.now = at("12:20:01")
    world.cup.work()
    assert process.killed and "more than 20 minutes" in world.cup.state()["working"]


def test_the_order_of_the_jobs_and_the_update_after_a_round(tmp_path):
    world = World(tmp_path, "09:30:20", api=FakeCandles(NAMES, charts()))
    world.stored()
    world.rounds()
    assert world.new()["upto"] == files.slots(TODAY)[2]
    for name in ("morning", "evening", "update"):
        world.cup.work()
        assert world.jobs.names()[-1] == name
        world.finish()
    world.cup.work()
    assert world.jobs.names() == ["morning", "evening", "update"]
    assert world.jobs.started[-1][0][1:3] == ["--upto", str(files.slots(TODAY)[2])]
    assert world.cup.start_backtest() == ""
    assert world.cup.start_backtest() == "The backtest is already asked for."
    world.cup.work()
    assert world.jobs.names()[-1] == "backtest"
    assert world.cup.state()["backtest"]["text"] == "The backtest runs since 09:30:20."


# ---------------------------------------------------------------- the rounds


@pytest.mark.parametrize("now,last", [
    ("09:20:19", None), ("09:20:20", 915), ("12:15:10", 1205), ("12:15:19", 1205),
    ("12:15:20", 1210), ("15:30:19", 1520), ("15:30:20", 1525), ("23:00:00", 1525),
])
def test_a_candle_is_asked_20_seconds_after_its_end(now, last):
    found = files.last_candle(at(now))
    assert (None if found is None else found % 10000) == last


def test_a_round_asks_five_at_a_time_and_writes_the_file(tmp_path):
    world = World(tmp_path, "12:15:10", api=FakeCandles(NAMES, charts()))
    world.stored()
    assert world.rounds() == 3  # 12 symbols
    asked = world.api.asked("/5minute")
    assert [q["scrip-codes"].count(",") + 1 for q in asked] == [5, 5, 2]
    assert int(asked[0]["start_time"]) == int(at("00:00:00").timestamp() * 1000)
    doc = world.new()
    assert doc["upto"] % 10000 == 1205 and not doc["complete"]  # the 12:10 candle is not final
    assert [r[0] % 10000 for r in doc["candles"]["S00"]][-1] == 1205
    assert world.cup._upto == doc["upto"]
    world.now = at("12:15:20")
    assert world.rounds() == 3
    assert world.new()["upto"] % 10000 == 1210
    assert world.rounds() == 0


def test_the_next_candle_ends_before_the_round_is_done(tmp_path):
    world = World(tmp_path, "12:15:20", api=FakeCandles(NAMES, charts()))
    world.stored()
    assert world.cup.fetch()  # the first five
    world.now = at("12:30:20")
    assert world.cup.fetch()
    assert world.new()["upto"] % 10000 == 1210  # what was there, for an update
    assert world.api.asked("/5minute")[1]["scrip-codes"].startswith("NSE_6,")  # oldest first
    world.rounds()
    assert world.new()["upto"] % 10000 == 1225
    assert all(rows_[-1][0] % 10000 == 1225 for rows_ in world.new()["candles"].values())


def test_a_single_missing_slot_counts_as_no_trades_after_a_second_round(tmp_path):
    found = charts()
    del found[("S00", "5minute")][5]
    del found[("S01", "5minute")][5:9]  # four of them: stays missing
    world = World(tmp_path, "12:15:20", api=FakeCandles(NAMES, found))
    world.stored()
    world.rounds()
    slot = files.slots(TODAY)[5]
    assert world.new()["untraded"] == {}
    world.now = at("12:30:20")
    world.rounds()
    assert world.new()["untraded"] == {"S00": [slot]}


def test_the_day_is_complete_after_the_close_and_not_if_most_are_empty(tmp_path):
    api = FakeCandles(NAMES, charts())
    world = World(tmp_path, "15:30:20", api=api)
    world.stored()
    api.unserved = {"S03"}
    world.rounds()
    doc = world.new()
    assert doc["complete"] and doc["upto"] % 10000 == 1525
    assert doc["failed"] == {"S03": "INDmoney returned no candles"}
    files.new_day(world.folder, TODAY).unlink()
    api.empty = set(NAMES[:7])
    other = World(tmp_path / "b", "15:30:20", api=api)
    other.stored()
    other.rounds()
    assert not other.new()["complete"]


def test_missing_days_in_windows_of_6_days_and_before_the_rounds(tmp_path):
    days = [date(2026, 6, 18) + timedelta(days=i) for i in range(13)]
    days = [d for d in days if d.weekday() < 5]
    found: dict = {}
    for d in days:
        for key, value in charts(d).items():
            found.setdefault(key, []).extend(value)
    world = World(tmp_path, "12:15:20", api=FakeCandles(NAMES, found))
    world.stored(candles=20260617, days=[number(d) for d in days])
    world.rounds()
    asked = world.api.asked("/5minute")
    spans = [int(q["end_time"]) - int(q["start_time"]) for q in asked]
    assert max(spans) <= 6 * 86_400_000 and len(asked) >= 6
    for d in days:
        doc = world.new(number(d))
        assert doc["complete"] and len(doc["candles"]["S11"]) == 75
    assert world.new()["upto"] % 10000 == 1210  # the round came after them
    first = int(asked[0]["start_time"])
    assert first == int(at("00:00:00", days[0]).timestamp() * 1000)


def test_second_answers_and_histories(tmp_path):
    old = date(2026, 6, 29)
    found = charts(old)
    found[("S01", "15minute")] = quarter_rows(old, [(100.0, 101.0, 99.0, 100.0)] * 25)
    found[("S01", "60minute")] = quarter_rows(old, [(1.0, 1.0, 1.0, 1.0)])
    world = World(tmp_path, "20:00:00", api=FakeCandles(NAMES, found))
    world.stored(through=TODAY, candles=TODAY, again={str(number(old)): ["S00"]},
                 history={"S01": {"quarter": 20260620, "hour": 20260601}})
    world.rounds()
    again = json.loads(files.again(world.folder, number(old)).read_text("utf-8"))
    assert list(again["candles"]) == ["S00"] and len(again["candles"]["S00"]) == 75
    history = json.loads(files.history_file(world.folder, "S01").read_text("utf-8"))
    assert (len(history["quarter"]), len(history["hour"])) == (25, 1)
    hours = world.api.asked("/60minute")
    assert max(int(q["end_time"]) - int(q["start_time"]) for q in hours) <= 14 * 86_400_000
    calls = len(world.api.urls)
    world.rounds()
    assert len(world.api.urls) == calls  # neither is asked again
    assert world.cup._flags(world.cup._wanted())["history"]
    files.history_file(world.folder, "S01").unlink()  # the job used it and asks again
    world.rounds()
    assert len(world.api.urls) == calls  # once a day


def test_history_waits_while_a_round_is_due(tmp_path):
    world = World(tmp_path, "12:15:20", api=FakeCandles(NAMES, charts()))
    world.stored(history={"S01": {"quarter": 20260620}})
    for _ in range(3):
        assert world.cup.fetch()
        assert not files.history_file(world.folder, "S01").exists()
    assert world.cup.fetch()
    assert files.history_file(world.folder, "S01").exists()


def test_no_round_on_a_holiday_or_after_the_day_is_stored(tmp_path):
    api = FakeCandles(NAMES, charts())
    holiday = World(tmp_path, "12:00:00", holidays={DAY}, api=api)
    holiday.stored()
    assert holiday.rounds() == 0
    stored = World(tmp_path / "b", "20:00:00", api=api)
    stored.stored(through=TODAY, candles=TODAY)
    assert stored.rounds() == 0 and api.urls == []


def test_a_refused_token_waits_a_minute(tmp_path):
    api = FakeCandles(NAMES, charts())
    world = World(tmp_path, "12:15:20", api=api)
    world.stored()
    world.cup.fetch()
    api.refuse = True
    calls = len(api.urls)
    assert world.cup.fetch() is False and world.cup.fetch() is False
    assert len(api.urls) == calls + 1
    assert "the-token" not in world.cup.state()["message"]
    assert not files.new_day(world.folder, TODAY).exists()


def test_a_restart_keeps_what_was_fetched(tmp_path):
    api = FakeCandles(NAMES, charts())
    world = World(tmp_path, "12:15:20", api=api)
    world.stored()
    world.rounds()
    first = world.new()
    world.cup.close()
    again = world.start()
    api.refuse = False
    assert again.fetch()  # one request: the others are still there
    again.close()
    world.cup = again
    world.cup = world.start()
    world.rounds()
    assert world.new()["candles"] == first["candles"]


def test_the_turn_of_the_day(tmp_path):
    api = FakeCandles(NAMES, charts() | {})
    world = World(tmp_path, "15:30:20", api=api)
    world.stored()
    world.rounds()
    world.now = at("09:30:20", date(2026, 7, 2))
    world.stored(through=TODAY, candles=TODAY)
    world.api = FakeCandles(NAMES, charts(date(2026, 7, 2), 1))
    world.cup._make_feed = lambda folder, now, unknown: CupFeed(
        folder, now, fetch=world.api, token="t", unknown=unknown)
    world.rounds()
    doc = world.new(20260702)
    assert all(len(found) == 3 for found in doc["candles"].values())


def test_rounds_into_an_update_on_a_small_market(tmp_path):
    """The app's file is what the update reads."""
    short = Short(tmp_path, [signal_today()])
    assert short.run(RIM - 1) == 0
    found = {(n, "5minute"): rows(short.today, short.quarters(n, RIM)[:3]) for n in short.stocks}
    api = FakeCandles(list(short.stocks), found)
    now = datetime.combine(short.today, at("10:00:20").timetz())
    cup = Cup(tmp_path, lambda: now, set(), Jobs(),
              lambda folder, now, unknown: CupFeed(folder, now, fetch=api, token="t",
                                                   unknown=unknown), tmp_path / "no-pack")
    while cup.fetch():
        pass
    assert short.update(RIM, 2) == 0
    assert short.trade("FINAL", "QUARTER")["state"] == "waiting"
    cup.close()


# ---------------------------------------------------------------- for the page


def quote(price, opened=None, high=None, low=None, prev=None) -> Quote:
    return Quote(*(None if x is None else Decimal(str(x))
                   for x in (price, opened, high, low, prev)))


def level(kind, **more) -> dict:
    return {"kind": kind, "symbol": "S00", "line": 100.0, "low": None, "high": None, "buy": None,
            "stop": None, "target": None, "since": None, "day": [90, 91, 89, 90]} | more


@pytest.mark.parametrize("row,found,text", [
    (level("near"), quote(100.5, 95, 101, 95, 90), "ABOVE THE LINE NOW"),
    (level("first"), quote(100, 95, 101, 95, 90), ""),
    (level("signal", buy=101.0, target=122.0), quote(101, 103, 104, 101, 90),
     "IN THE BUY ZONE NOW"),
    (level("signal", buy=101.0, target=122.0), quote(100, 103, 122, 100, 90),
     "TARGET TOUCHED TODAY"),
    (level("signal", low=93.0, high=108.0, since=20260630), quote(104, 108, 109, 103, 90),
     "OPENED AT 108.00, IN THE ALLOWED RANGE"),
    (level("signal", low=93.0, high=108.0, since=20260630), quote(104, 108.05, 109, 103, 90),
     "OPENED AT 108.05, ABOVE THE ALLOWED RANGE"),
    (level("signal", low=93.0, high=108.0, since=202606301515), quote(94, 93, 95, 92, 90),
     "OPENED AT 93.00, BELOW THE ALLOWED RANGE"),
    (level("signal", low=93.0, high=108.0, since=TODAY), quote(104, 103, 109, 103, 90), ""),
    (level("open", stop=92.0, since=20260601), quote(94, 95, 96, 92, 90), "STOP TOUCHED TODAY"),
    (level("open", target=96.0, since=20260601), quote(94, 95, 96, 93, 90),
     "TARGET TOUCHED TODAY"),
    (level("open", stop=92.0, since=TODAY), quote(94, 95, 96, 91, 90), ""),
])
def test_what_a_live_price_means(row, found, text):
    mark = price_mark(row, found, DAY)
    assert mark["text"] == (f"{text}, provisional" if text else "")


def test_no_mark_without_a_trade_today_and_none_after_a_rescale():
    assert price_mark(level("near"), quote(90, 90, 91, 89, 90), DAY) is None
    changed = price_mark(level("near"), quote(200, 95, 201, 95, 180), DAY)
    assert changed["text"] == "Prices changed, wait for the evening update"


def test_live_prices_only_while_the_page_looks_and_they_change_no_file(tmp_path):
    api = FakeCandles(NAMES)
    api.quotes = {"S00": {"live_price": 101, "day_open": 95, "day_high": 102, "day_low": 95,
                          "prev_close": 90}}
    world = World(tmp_path, "12:00:00", api=api)
    world.stored()
    world.save("views/final-daily-levels.json", {"rows": {"S00~20260101": level("near")}})
    world.cup.quotes()
    assert api.urls == []  # no one looks
    assert world.cup.now("FINAL", "DAILY") == {"on": False, "time": "", "message": "",
                                               "rows": {}}
    before = {p: p.read_bytes() for p in world.folder.rglob("*.json")}
    world.cup.quotes()
    found = world.cup.now("FINAL", "DAILY")
    assert found["on"] and found["time"] == "12:00:00"
    assert found["rows"]["S00~20260101"] == {
        "price": "101.00", "away": "0.99% above", "text": "ABOVE THE LINE NOW, provisional",
        "tone": "signal"}
    assert {p: p.read_bytes() for p in world.folder.rglob("*.json")
            if p.name != "indmoney_instruments.csv"} == before
    calls = len(api.urls)
    world.now = at("12:02:01")
    world.cup.quotes()
    assert len(api.urls) == calls


def test_live_prices_of_many_stocks_are_asked_in_parts(tmp_path):
    """INDmoney refused one address with 728 shares as too long (HTTP 414, 1 January 2027)."""
    names = [f"S{i:03}" for i in range(1000)]
    api = FakeCandles(names)
    api.quotes = {s: {"live_price": 101, "day_open": 95, "day_high": 102, "day_low": 95,
                      "prev_close": 90} for s in names}
    world = World(tmp_path, "12:00:00", api=api)
    world.stored()
    rows = {f"{s}~20260101": level("near", symbol=s) for s in names}
    world.save("views/raw-five-levels.json", {"rows": rows})
    world.cup.now("RAW", "FIVE")
    world.cup.quotes()
    asked = [url for url in api.urls if "/market/quotes/" in url]
    assert len(asked) == 3 and max(map(len, asked)) < 6000
    assert set(world.cup.now("RAW", "FIVE")["rows"]) == set(rows)


def test_views_details_and_csv(tmp_path):
    world = World(tmp_path)
    world.stored()
    line = {"key": "AB~20260105", "symbol": "AB", "name": "AB Limited", "entry": [["r", "f",
            "PASSED"]], "exit": [], "notes": []}
    (world.folder / "views").mkdir()
    (world.folder / "views" / "final-daily-details.jsonl").write_text(
        "not json\n" + files.dump(line).decode() + "\n", "utf-8")
    events = [{"of": "FINAL|DAILY|AB~20260105", "id": str(i), "at": 20260105 + i, "kind": k,
               "price": 100.0, "text": "t", "mark": "LIVE"}
              for i, k in enumerate(("cup_complete", "signal"))]
    (world.folder / "activity.jsonl").write_text(
        "".join(files.dump(e).decode() + "\n" for e in events) + '{"of":"cut', "utf-8")
    found = world.cup.details("FINAL", "DAILY", "paper", "AB~20260105")
    assert found["name"] == "AB Limited" and found["entry"] == line["entry"]
    assert [(a["when"], a["what"], a["price"]) for a in found["activity"]] == [
        ("06 Jan 2026", "signal", "100.00"), ("05 Jan 2026", "cup complete", "100.00")]
    for bad in ("../x", "AB~2026", "ab~20260105", "AB~20260105\n"):
        assert world.cup.details("FINAL", "DAILY", "paper", bad) is None
    assert world.cup.details("FINAL", "DAILY", "paper", "CD~20260105") is None
    assert world.cup.details("../..", "DAILY", "paper", "AB~20260105") is None
    assert world.cup.view("FINAL", "DAILY", "live") is None
    assert world.cup.view("FINAL", "../x", "live") is None
    assert world.cup.csv("FINAL", "DAILY") is None
    (world.folder / "views" / "final-daily-backtest.csv").write_bytes(b"symbol\n")
    assert world.cup.csv("FINAL", "DAILY") == ("cup-final-daily-backtest.csv", b"symbol\n")
    state = world.cup.state()
    assert state["status"] == "ready" and len(state["charts"]) == 8
    assert state["charts"]["FINAL-DAILY"]["live"] == ""


def test_a_fault_never_stops_a_thread(tmp_path):
    world = World(tmp_path)
    calls = []

    def step():
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("x")
        world.cup._stop.set()
        assert "jobs" in world.cup._faults

    world.cup._loop("jobs", step, 0.01)
    assert len(calls) == 2 and world.cup._faults == {}


def test_the_app_starts_and_closes_the_service(tmp_path, monkeypatch):
    from scanner import __main__ as cli
    from scanner import web

    made, closed = [], []

    class Server:
        def serve_forever(self):
            raise KeyboardInterrupt

        def server_close(self):
            pass

    monkeypatch.setattr(web, "in_use", lambda port: "")
    monkeypatch.setattr(web, "make_server", lambda port, monitor: Server())
    monkeypatch.setattr(web.Monitor, "run_forever", lambda self: None)
    for name in ("work_forever", "fetch_forever", "quotes_forever"):
        monkeypatch.setattr(Cup, name, lambda self: None)
    close = Cup.close
    monkeypatch.setattr(Cup, "close", lambda self: closed.append(self) or close(self))
    monkeypatch.setattr(cli.Paper, "follow_forever", lambda self: None)
    monkeypatch.setattr(cli.Paper, "quotes_forever", lambda self: None)
    monkeypatch.setattr(cli.Times, "run_forever", lambda self: None)
    assert cli.main(["--live", "--data-dir", str(tmp_path), "--web", "1234"]) == 0
    assert len(closed) == 1 and closed[0].folder == tmp_path.resolve() / "cup"
    assert cli.main(["--sample", "--web", "1234"]) == 0
    assert len(closed) == 1

    def broken(*args):
        raise OSError("no")

    monkeypatch.setattr(cli, "Cup", broken)
    assert cli.main(["--live", "--data-dir", str(tmp_path), "--web", "1234"]) == 0
