"""Review: rows of CUP-AND-HANDLE.md section 11 proved through the job or the app, and what is
likely to go wrong in real use: marks at the deadline, events stored once, a job that is killed,
and the limits of the 8-stock account."""

from __future__ import annotations

import json
import pickle
import random
import subprocess
import sys
import textwrap
import time
from datetime import date, datetime, timedelta
from pathlib import Path

import numpy as np
import pytest
from cup_helpers import (
    HANDLE, RIM, SIGNAL, Short, World, bars, bonus, cup, history_candles, narrow, number,
    quiet, rows_of, setup, signal_today, snapshot, stocks, weekdays,
)

from scanner import history
from scanner.cup import books, files, jobs, ledger
from scanner.cup import cup_handle_rules as R
from scanner.cup.app import Cup
from scanner.market import IST

ROOT = Path(__file__).resolve().parent.parent
BUY = (101.5, 103.0, 100.5, 102.0)  # the day after the signal
WAIT = (94.0, 95.0, 93.5, 94.5)  # a day of the handle, below the line


def started(tmp_path, candles, stored: int = SIGNAL, **more) -> World:
    world = World(tmp_path, stocks(candles), stored, **more)
    assert world.run(stored - 1) == 0
    return world


def kinds(world: World, version: str = "FINAL", chart: str = "DAILY") -> list[str]:
    return [e["kind"] for e in world.events() if e["of"].startswith(f"{version}|{chart}|")]


# ---------------------------------------------------------------- section 11, through the job


@pytest.mark.parametrize("handle_days,passes", [(25, True), (26, False)])
def test_signal_on_handle_day_25_and_26_through_the_job(tmp_path, handle_days, passes):
    handle = [HANDLE[0], *[WAIT] * (handle_days - 2), HANDLE[2]]
    candles = history_candles() + cup() + handle
    signal = len(candles) - 1
    world = started(tmp_path, candles, stored=signal)
    assert world.run(signal) == 0
    crossed = rows_of(world.view("final-daily-live"), "JUST CROSSED")
    if passes:
        assert (world.trade()["state"], world.trade()["signal"]) == (
            "waiting", number(world.days[signal]))
        assert crossed[0]["STATUS"] == "BUY AT THE NEXT OPEN"
    else:
        assert world.book()["trades"] == {}
        assert crossed[0]["STATUS"] == "REJECTED: the handle is 26 trading days long, more than 25"


def test_an_open_above_8_percent_is_skipped_for_good(tmp_path):
    gap = (109.09, 110.0, 108.5, 109.5)
    back = (101.0, 103.0, 100.0, 102.0)  # the price comes back into the allowed range
    world = started(tmp_path, setup(gap, back, back))
    for i in (SIGNAL, SIGNAL + 1, SIGNAL + 2, SIGNAL + 3):
        assert world.run(i) == 0
    trade = world.trade()
    assert (trade["state"], trade["buy"], trade["why"]) == (
        "not bought", None, "opened more than 8% above the signal close")
    assert world.book()["account"]["taken"] == {}
    assert kinds(world).count("skipped") == 1 and "bought" not in kinds(world)
    assert rows_of(world.view("final-daily-setups"), "NOT BOUGHT")[0]["STATUS"].endswith(
        "opened more than 8% above the signal close")


@pytest.mark.parametrize("after,days,price", [
    ([(101.5, 102.0, 90.0, 92.0)], 1, .9 * 101.5),  # the low touches the stop on the buy day
    ([BUY, (80.0, 82.0, 79.0, 81.0)], 2, 80.0),  # the open is below the stop later
])
def test_the_stop_through_the_job_and_the_account(tmp_path, after, days, price):
    world = started(tmp_path, setup(*after))
    for i in range(SIGNAL, SIGNAL + 1 + days):
        assert world.run(i) == 0
    trade = world.trade()
    assert (trade["state"], trade["why"], trade["sell"]) == (
        "closed", "stop", number(world.days[SIGNAL + days]))
    assert trade["sold"] == pytest.approx(price)
    account = world.book()["account"]
    (shares,) = account["taken"].values()
    assert shares == 985 and account["held"] == {}
    assert account["cash"] == pytest.approx(800_000 + 985 * (price - 101.5) - .004 * 985 * 101.5)
    assert kinds(world).count("stop") == 1


def test_a_bonus_leaves_the_same_profit(tmp_path):
    """The same prices with and without a 1:1 bonus show the same profit in both tables."""
    figures = []
    for split in (False, True):
        after = quiet(2, 110.0)
        if split:
            after = [tuple(round(x / 2, 2) for x in c) for c in after]
        world = World(tmp_path / str(split), stocks(setup(BUY) + after), SIGNAL + 2)
        if split:
            world.serve(SIGNAL + 2, [bonus("CUPCO", world.days[SIGNAL + 2])])
        for i in (SIGNAL + 1, SIGNAL + 2):
            assert world.run(i) == 0
        setups = rows_of(world.view("final-daily-setups"), "OPEN")[0]
        folio = rows_of(world.view("final-daily-portfolio"), "OPEN")[0]
        figures.append((setups["P&L RS"], setups["P&L %"],
                        [v for k, v in folio.items() if "PROFIT" in k or k.startswith("P&L")]))
        assert not split or setups["SHARES"].replace(",", "") == "1970"
    assert figures[0] == figures[1]


def test_two_lines_of_a_stock_two_trades_in_setups_one_in_the_account(tmp_path):
    world = started(tmp_path, setup(BUY))
    assert world.run(SIGNAL) == 0
    book = world.book()
    (key, record), = book["trades"].items()
    second = {**record, "line": 99.0, "rim": record["rim"] - 1}
    book["trades"][f"CUPCO~{second['rim']}"] = second
    history.save(files.book(world.folder, "FINAL", "DAILY"), book)
    assert world.run(SIGNAL + 1) == 0
    assert len(rows_of(world.view("final-daily-setups"), "OPEN")) == 2
    assert {r["LINE"] for r in rows_of(world.view("final-daily-setups"), "OPEN")} == {
        "100.00", "99.00"}
    assert len(rows_of(world.view("final-daily-portfolio"), "OPEN")) == 1
    account = world.book()["account"]
    assert len(account["held"]) == 1 and list(account["left"].values()) == ["already held"]


def entering(monkeypatch) -> None:
    """CUPCO is in the top 20% only from the day RIM on, whatever the prices say."""
    real = R.prepare

    def prepare(m):
        real(m)
        s = m.stocks["CUPCO"]
        s.s6 = s.s6.copy()
        s.s6[:RIM] = .10
        s.s6[RIM:] = .95

    monkeypatch.setattr(R, "prepare", prepare)


def test_top_20_percent_from_this_evening_does_not_count_for_this_day(tmp_path, monkeypatch):
    entering(monkeypatch)
    world = Short(tmp_path, [signal_today()])
    assert world.run(RIM - 1) == 0
    world.file(RIM, complete=True)
    assert world.run(RIM) == 0
    assert world.state()["days_through"] == number(world.today)
    assert world.book("FINAL", "QUARTER")["trades"] == {}
    crossed = rows_of(world.view("final-quarter-live"), "JUST CROSSED")
    assert crossed[0]["STATUS"] == "REJECTED: 6-month return is not in the top 20%"


def test_top_20_percent_counts_from_the_next_day(tmp_path, monkeypatch):
    entering(monkeypatch)
    world = Short(tmp_path, [narrow(cup())[-25:], signal_today()], held_back=25)
    assert world.run(RIM - 1) == 0
    for i in (RIM, RIM + 1):
        world.file(i, complete=True)
        assert world.run(i) == 0
    trade = world.trade("FINAL", "QUARTER")
    assert trade["signal"] // 10000 == number(world.days[RIM + 1])


def test_a_stock_without_candles_for_two_hours_is_in_no_short_list(tmp_path):
    world = Short(tmp_path, [signal_today()])
    assert world.run(RIM - 1) == 0
    world.file(RIM, 12, gaps={"CUPCO": range(1, 9)})  # the signal candle is among them
    assert world.update(RIM, 11) == 0
    for chart in ("quarter", "hour"):
        view = world.view(f"final-{chart}-live")
        assert [r for t in view["tables"] for r in t["rows"] if r["cells"][0] == "CUPCO"] == []
    assert world.book("FINAL", "QUARTER")["trades"] == {}
    assert any("CUPCO (candles are missing from 09:30)" in p
               for p in world.json("status.json")["update_problems"])
    world.file(RIM, 13)  # they are there now
    assert world.update(RIM, 12) == 0
    assert world.trade("FINAL", "QUARTER")["state"] == "open"


class HourCup(Short):
    """CUPCO has its cup on the 1-hour chart too: complete yesterday, the handle today."""

    def __init__(self, data: Path) -> None:
        daily = history_candles() + [(98.0, 98.6, 96.5, 98.0)]
        found = stocks(daily)
        today = narrow([HANDLE[0]]) + narrow([HANDLE[1]]) * 24
        self.todays = [today]
        lead = setup()[RIM - (154 - len(cup())):RIM] + narrow(cup())
        days = weekdays(len(daily), date(2026, 6, 30))
        hour = {"CUPCO": bars(days[:RIM], lead, 60)}
        quarter = {"CUPCO": bars(days[:RIM], lead[-150:], 15)}
        for name in ("AAA", "BBB"):
            hour[name] = bars(days[:RIM], found[name][RIM - 154:RIM], 60)
            quarter[name] = bars(days[:RIM], found[name][RIM - 150:RIM], 15)
        World.__init__(self, data, found, RIM, date(2026, 6, 30), quarter=quarter, hour=hour)
        self.today = self.days[RIM]


def test_a_stock_that_is_reported_as_left_out_is_in_no_short_list(tmp_path):
    """Spec B5: a stock is cut before its first missing slot "for both charts" and the left out
    stocks "are in no list". Here only the newest candle, 12:15, has not come for CUPCO."""
    world = HourCup(tmp_path)
    assert world.run(RIM - 1) == 0
    world.file(RIM, 13)
    assert world.update(RIM, 12) == 0

    def listed() -> list[str]:
        view = world.view("final-hour-live")
        return [t["title"] for t in view["tables"]
                if any(r["cells"][0] == "CUPCO" for r in t["rows"])]

    assert listed(), "the world must have CUPCO in a 1 HOUR list"
    # The next round: everything is there up to 13:15, CUPCO's 12:30 candle is still missing.
    world.file(RIM, 15, gaps={"CUPCO": range(13, 15)})
    assert world.update(RIM, 14) == 0
    said = [p for p in world.json("status.json")["update_problems"] if "CUPCO" in p]
    assert said, "it is reported as left out"
    assert listed() == []


# ---------------------------------------------------------------- LIVE and REBUILT


@pytest.mark.parametrize("hhmm,mark", [("08:30", "LIVE"), ("09:00", "REBUILT")])
def test_the_evening_job_in_the_next_morning_before_9(tmp_path, hhmm, mark):
    world = started(tmp_path, setup(BUY))
    morning = world.days[SIGNAL] + timedelta(days=1)
    while morning.weekday() >= 5:
        morning += timedelta(days=1)
    assert morning == world.days[SIGNAL + 1]
    assert world.run(morning, hhmm) == 0  # the PC was off in the evening of the signal
    assert world.trade()["mark"] == ("LIVE" if mark == "LIVE" else "")
    assert world.run(SIGNAL + 1) == 0
    assert (world.trade()["state"], world.trade()["mark"]) == ("open", mark)


def ticking(monkeypatch, start: datetime, seconds: int) -> list[datetime]:
    """A clock that moves on while the signals are worked out."""
    now = [start]
    real = books.signals

    def slow(*args):
        now[0] = start + timedelta(seconds=seconds)
        return real(*args)

    monkeypatch.setattr(books, "signals", slow)
    return now


@pytest.mark.parametrize("took,mark", [(1, "LIVE"), (5, "REBUILT")])
def test_saved_at_is_the_moment_of_saving(tmp_path, monkeypatch, took, mark):
    """Spec A6 and MD 9: LIVE only if the signal was SAVED before the next candle was over.
    The update starts at 10:14:58; the 10:00 candle is over at 10:15:00."""
    world = Short(tmp_path, [signal_today()])
    assert world.run(RIM - 1) == 0
    world.file(RIM, 3)
    now = ticking(monkeypatch, datetime(*world.today.timetuple()[:3], 10, 14, 58, tzinfo=IST), took)
    upto = files.slots(number(world.today))[8]  # the last 5 minutes of the 09:45 quarter
    assert jobs.update(world.folder, lambda: now[0], upto, set()) == 0
    assert world.trade("FINAL", "QUARTER")["mark"] == mark


# ---------------------------------------------------------------- each event once


def test_an_event_is_stored_once_however_much_was_stored_since(tmp_path):
    """MD 8: "Store each event once". A line can wait for months (RAW: 250 days of handle), and
    the first filling-in of the real pack alone writes 8 MB."""
    world = started(tmp_path, setup(), stored=SIGNAL - 1)
    assert "cup_complete" in kinds(world)  # written while the line was watched
    filler = json.dumps({"of": "FINAL|HOUR|X~1", "id": "x", "text": "y" * 150}) + "\n"
    with open(files.activity(world.folder), "a", encoding="utf-8", newline="") as file:
        file.write(filler * 30_000)  # about 6 MB of other stocks' events
    assert world.run(SIGNAL - 1, "20:30") == 0
    assert world.run(SIGNAL) == 0  # the signal: the trade's story starts at the cup
    own = [json.loads(line) for line in
           files.activity(world.folder).read_text("utf-8").splitlines() if "CUPCO~" in line]
    ids = [e["id"] for e in own]
    assert sorted({i for i in ids if ids.count(i) > 1}) == []


# ---------------------------------------------------------------- a job killed, and two at once


CHILD = """
import pickle, sys, time
from datetime import datetime
from pathlib import Path
sys.path[:0] = [{root!r}, {tests!r}]
from scanner import history
from scanner.cup import files, jobs

spec = pickle.loads(Path(sys.argv[1]).read_bytes())
real_save, real_write = history.save, files.write

def stop(path):
    Path(spec["marker"]).write_text(str(path))
    time.sleep(120)

def save(path, data):
    if spec["at"] == "book" and Path(path).parent.name == "books":
        stop(path)
    return real_save(path, data)

def write(path, data):
    if spec["at"] == "views" and Path(path).parent.name == "views":
        stop(path)
    return real_write(path, data)

history.save, files.write = save, write
jobs.evening(spec["folder"], lambda: spec["now"], get=spec["nse"].get,
             pack=Path(spec["folder"]) / "no-pack", holidays=set())
"""


@pytest.mark.parametrize("at", ["book", "views"])
def test_a_job_that_is_killed_and_started_again(tmp_path, at, capsys):
    candles = setup(*quiet(2))
    whole = World(tmp_path / "whole", stocks(candles), SIGNAL)
    killed = World(tmp_path / "killed", stocks(candles), SIGNAL)
    for world in (whole, killed):
        assert world.run(SIGNAL - 1) == 0
    assert whole.run(SIGNAL) == 0

    script = tmp_path / "child.py"
    script.write_text(textwrap.dedent(CHILD).format(
        root=str(ROOT), tests=str(ROOT / "tests")), "utf-8")
    marker = tmp_path / "marker"
    spec = tmp_path / "spec.pickle"
    spec.write_bytes(pickle.dumps({"at": at, "marker": str(marker), "folder": killed.folder,
                                   "now": killed.clock(SIGNAL), "nse": killed.nse}))
    child = subprocess.Popen([sys.executable, str(script), str(spec)], cwd=tmp_path,
                             stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    try:
        for _ in range(600):
            if marker.exists() or child.poll() is not None:
                break
            time.sleep(0.1)
        assert marker.exists(), child.communicate(timeout=10)[0]
        during = snapshot(killed.folder)
        assert killed.run(SIGNAL) == jobs.BUSY  # a second job, and an update, change nothing
        upto = files.slots(number(killed.days[SIGNAL]))[0]
        assert jobs.update(killed.folder, lambda: killed.clock(SIGNAL), upto) == jobs.BUSY
        assert snapshot(killed.folder) == during
    finally:
        child.kill()
        child.communicate(timeout=30)
    assert killed.run(SIGNAL) == 0  # the lock of the dead process is free
    a, b = snapshot(killed.folder), snapshot(whole.folder)
    assert {k: v for k, v in a.items() if not k.endswith(".part")} == b
    ids = [e["id"] for e in killed.events()]
    assert len(ids) == len(set(ids))


def test_an_app_that_was_killed_leaves_its_lock_free(tmp_path):
    code = textwrap.dedent(f"""
        import sys, time
        from pathlib import Path
        sys.path.insert(0, {str(ROOT)!r})
        from scanner.cup import files
        with files.lock(Path(sys.argv[1])):
            print("held", flush=True)
            time.sleep(120)
    """)
    (tmp_path / "cup").mkdir()
    child = subprocess.Popen([sys.executable, "-c", code, str(tmp_path / "cup" / "app.lock")],
                             stdout=subprocess.PIPE)
    try:
        assert child.stdout.readline().strip() == b"held"
        second = Cup(tmp_path, lambda: datetime(2026, 7, 1, tzinfo=IST), set(),
                     pack=tmp_path / "no")
        assert second.read_only
        second.close()
    finally:
        child.kill()
        child.communicate(timeout=30)
    again = Cup(tmp_path, lambda: datetime(2026, 7, 1, tzinfo=IST), set(), pack=tmp_path / "no")
    assert not again.read_only
    again.close()


# ---------------------------------------------------------------- the 8-stock account


@pytest.mark.parametrize("seed", range(60))
def test_the_account_holds_8_stocks_at_most_and_never_spends_more_than_its_cash(seed):
    """Days come one or several at a time; some trades and sales are only found later."""
    rng = random.Random(seed)
    days = np.arange(20260101, 20260131)
    names = [f"S{i}" for i in range(14)]
    closes = {n: np.array([rng.uniform(20, 5000) for _ in days]) for n in names}
    every = {}
    for k in range(60):
        name = rng.choice(names)
        buy = rng.randrange(0, 29)
        sell = rng.randrange(buy, 30) if rng.random() < .7 else None
        price = rng.choice([rng.uniform(20, 5000), rng.uniform(40_000, 150_000)])
        every[f"{name}~{k}"] = {
            "id": name, "price": price, "score": rng.random(), "buy": int(days[buy]),
            "sell": None if sell is None else int(days[sell]),
            "sold": None if sell is None else price * rng.uniform(.3, 2.5), "last": price,
            "known": buy + rng.choice([0, 0, 0, 1, 4]),  # found on that day
            "sale_known": None if sell is None else sell + rng.choice([0, 0, 2]),
        }
    account = {"through": 20251231, "cash": 800_000.0, "value": 800_000.0, "held": {},
               "taken": {}, "left": {}}
    known = 0
    while known < 30:
        known = min(30, known + rng.choice([1, 1, 1, 3]))
        stock = {n: R.Stock(n, n, np.arange(known), np.tile(
            np.rint(closes[n][:known] * 100).astype(np.int64), (4, 1)), np.zeros(known),
            np.ones(known, bool)) for n in names}
        for s in stock.values():
            s.adjust()
        m = R.Market(days[:known], np.zeros(known), np.zeros(known), stock)
        records = {}
        for key, rec in every.items():
            if rec["known"] < known:
                sold = rec["sale_known"] is not None and rec["sale_known"] < known
                records[key] = {**rec, "sell": rec["sell"] if sold else None,
                                "sold": rec["sold"] if sold else None}
        before = set(account["taken"])
        ledger.advance(account, m, records)
        held = [records[k]["id"] for k in account["held"]]
        assert len(held) == len(set(held)) and len(held) <= 8
        assert account["cash"] >= -0.004 * 800_000, account["cash"]
        for k in set(account["taken"]) - before:
            q = account["taken"][k]
            assert q >= 1 and q == int(q)
        worth = sum(q * float(stock[records[k]["id"]].c[-1]) for k, q in account["held"].items())
        assert account["value"] == pytest.approx(account["cash"] + worth, rel=1e-9)
        assert set(account["taken"]) & set(account["left"]) == set()


@pytest.mark.parametrize("seed", range(40))
def test_no_buy_takes_the_cash_below_zero(seed):
    rng = random.Random(1000 + seed)
    names = [f"S{i}" for i in range(12)]
    stock = {n: R.Stock(n, n, np.arange(1), np.full((4, 1), 10_000), np.zeros(1),
                        np.ones(1, bool)) for n in names}
    for s in stock.values():
        s.adjust()
    m = R.Market(np.array([20260105]), np.zeros(1), np.zeros(1), stock)
    cash = rng.uniform(0, 800_000)
    records = {n: {"id": n, "price": rng.uniform(1, 90_000), "score": rng.random(),
                   "buy": 20260105, "sell": None, "sold": None, "last": 100.0} for n in names}
    account = {"through": 20260104, "cash": cash, "value": 800_000.0, "held": {}, "taken": {},
               "left": {}}
    ledger.advance(account, m, records)
    spent = sum(q * records[k]["price"] for k, q in account["taken"].items())
    assert spent <= cash + 1e-6 and account["cash"] >= -1e-6 and len(account["held"]) <= 8
