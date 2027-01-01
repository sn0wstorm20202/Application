"""The jobs, the books and the marks on small markets."""

from __future__ import annotations

import json
import shutil
import zipfile
from datetime import date, datetime, timedelta

import numpy as np
import pytest
from cup_helpers import (
    SIGNAL, World, bars, bonus, market, price_zip, quiet, rows_of, setup, snapshot, stocks,
    weekdays,
)

from scanner import history
from scanner.cup import books, events, files, jobs, ledger, lists, nse, store, words
from scanner.cup import cup_handle_rules as R
from scanner.market import IST

BUY = (101.5, 103.0, 100.5, 102.0)  # the day after the signal


def held(*after: tuple) -> list[tuple]:
    return setup(BUY, *after)


def number(day: date) -> int:
    return int(f"{day:%Y%m%d}")


def started(tmp_path, candles, stored: int = SIGNAL, **more) -> World:
    """The store ends before the signal, and the books are filled in."""
    world = World(tmp_path, stocks(candles), stored, **more)
    assert world.run(stored - 1) == 0
    return world


def bought(tmp_path, candles=None) -> World:
    """A FINAL trade that was saved on the signal day and bought on the next."""
    world = started(tmp_path, held(*quiet(3)) if candles is None else candles)
    assert world.run(SIGNAL) == 0
    assert world.run(SIGNAL + 1) == 0
    assert world.trade()["state"] == "open"
    return world


def kinds(world: World, version: str = "FINAL") -> list[str]:
    return [e["kind"] for e in world.events() if e["of"].startswith(version)]


# ---------------------------------------------------------------- marks

NEXT = jobs.next_regular_day({date(2026, 1, 26)})


def at(text: str) -> datetime:
    return datetime.fromisoformat(text).replace(tzinfo=IST)


def a_market(days: list[int]) -> R.Market:
    return R.Market(np.array(days), np.zeros(len(days)), np.zeros(len(days)), {})


@pytest.mark.parametrize("saved,mark", [("2026-01-27T08:59:59", "LIVE"),
                                        ("2026-01-27T09:00:00", "REBUILT")])
def test_daily_mark_at_9_of_the_buy_day(saved, mark):
    m = a_market([20260122, 20260123, 20260127])
    got = books.mark("DAILY", 20260123, "open", 20260127, at(saved), 20260122, m, NEXT)
    assert got == mark


@pytest.mark.parametrize("saved,mark", [("2026-03-02T12:29:59", "LIVE"),
                                        ("2026-03-02T12:30:00", "REBUILT")])
def test_15_minute_mark_at_the_end_of_the_next_candle(saved, mark):
    got = books.mark("QUARTER", 202603021200, "waiting", None, at(saved), 202602270000,
                     a_market([]), NEXT)
    assert got == mark


@pytest.mark.parametrize("chart,signal,last", [
    ("QUARTER", 202601231515, "2026-01-27T09:30:00"),  # a weekend and a holiday in between
    ("HOUR", 202601231515, "2026-01-27T10:15:00"),
    ("HOUR", 202601231415, "2026-01-23T15:30:00"),
])
def test_the_candle_after_the_signal(chart, signal, last):
    assert books.deadline(chart, signal, NEXT) == at(last)


def test_the_first_filling_in_is_rebuilt_even_while_it_waits(tmp_path):
    world = started(tmp_path, setup(), stored=SIGNAL + 1)
    assert (world.trade()["state"], world.trade()["mark"]) == ("waiting", "REBUILT")
    assert {e["mark"] for e in world.events()} == {"REBUILT"}


def test_a_daily_signal_saved_late_waits_without_a_mark(tmp_path):
    world = started(tmp_path, setup())
    # The signal is saved at 10:00 of the next trading day: too late to have bought today.
    after = world.days[SIGNAL] + timedelta(days=1)
    while after.weekday() >= 5:
        after += timedelta(days=1)
    assert world.run(after, "10:00") == 0
    assert world.trade()["mark"] == ""
    assert rows_of(world.view("final-daily-setups"), "WAITING")[0]["MARK"] == "SET AT THE BUY"


def test_a_raw_signal_saved_late_and_bought_later_is_live(tmp_path):
    green = (100.0, 105.0, 99.0, 104.0)
    red = (106.0, 107.0, 103.0, 105.0)  # above the line, no retest
    candles = setup(red, green, red, green, red, red, (102.0, 103.0, 100.0, 102.0))
    second, last = SIGNAL + 4, SIGNAL + 7
    world = World(tmp_path, stocks(candles), second)
    assert world.run(second - 1) == 0
    assert world.run(second) == 0  # saved on the day of the second green close
    assert (world.trade("RAW")["state"], world.trade("RAW")["mark"]) == ("waiting", "LIVE")
    book = world.book("RAW")
    (record,) = book["trades"].values()
    # As if the app had saved it only at 10:00 the next morning: too late to have bought then.
    record.update(mark="", saved_at=world.clock(world.days[second + 1], "10:00").isoformat())
    history.save(files.book(world.folder, "RAW", "DAILY"), book)
    assert world.run(second, "20:30") == 0
    assert world.trade("RAW")["mark"] == ""
    assert rows_of(world.view("raw-daily-setups"), "WAITING")[0]["MARK"] == "SET AT THE BUY"
    assert world.run(last) == 0
    assert (world.trade("RAW")["state"], world.trade("RAW")["mark"]) == ("open", "LIVE")


# ---------------------------------------------------------------- a saved trade is kept


def test_a_changed_price_keeps_the_saved_one_and_says_check_prices(tmp_path):
    world = bought(tmp_path)
    book = world.book()
    (key, record), = book["trades"].items()
    record["price"], record["stop"] = 101.0, 90.9
    history.save(files.book(world.folder, "FINAL", "DAILY"), book)
    assert world.run(SIGNAL + 2) == 0
    now = world.trade()
    assert (now["price"], now["stop"]) == (101.0, 90.9)
    assert now["check"].startswith("CHECK PRICES: the new calculation buys at 101.50 on ")
    assert now["check"].endswith("saved is 101.00.")
    assert rows_of(world.view("final-daily-setups"), "OPEN")[0]["STATUS"] == "CHECK PRICES"
    assert kinds(world)[-1] == "check"
    assert any("CHECK PRICES" in p for p in world.json("status.json")["problems"])
    now["price"], now["stop"] = 101.5, .9 * 101.5  # they agree again
    book = world.book()
    book["trades"][key] = now
    history.save(files.book(world.folder, "FINAL", "DAILY"), book)
    assert world.run(SIGNAL + 3) == 0
    assert world.trade()["check"] == ""


def test_a_trade_that_the_new_calculation_no_longer_finds_is_kept(tmp_path):
    world = bought(tmp_path)
    path = world.folder / world.state()["prices"]
    m = R.load(path)
    m.nifty50[SIGNAL] = 5_000.0  # the market filter now rejects the signal
    R.save(m, path)
    assert world.run(SIGNAL + 2) == 0
    now = world.trade()
    assert (now["state"], now["price"]) == ("open", 101.5)
    assert now["check"] == "CHECK PRICES: the new calculation does not find this signal any more."


def test_a_line_that_leaves_a_list_and_comes_back_is_told_once():
    m = market({"CUPCO": setup()[:SIGNAL]}, weekdays(SIGNAL, date(2026, 6, 30)))
    book = books.new_book(m, "FINAL", at("2026-07-01T20:00:00"), int(m.days[-1]))
    top = m.stocks["CUPCO"].top

    def watch() -> list[str]:
        found = lists.groups(m, "FINAL", book)
        return [e["kind"] for e in lists.watch(m, book, found, at("2026-07-01T20:00:00"), NEXT)]

    assert watch() == ["cup_complete", "handle_formed", "near"]
    top[-1] = False
    assert watch() == ["left"]
    assert watch() == []
    top[-1] = True
    assert watch() == ["near"]


# ---------------------------------------------------------------- the account, when data comes late


def one_stock_account(through: int, **record) -> tuple[R.Market, dict, dict]:
    days = [20260105, 20260106, 20260107, 20260108]
    stock = R.Stock("A", "A", np.arange(4), np.full((4, 4), 10_000), np.zeros(4), np.ones(4, bool))
    stock.adjust()
    m = R.Market(np.array(days), np.zeros(4), np.zeros(4), {"A": stock})
    rec = {"id": "A", "price": 100.0, "score": 1.0, "buy": 20260106, "sell": None, "sold": None,
           "last": 100.0, **record}
    account = {"through": through, "cash": 800_000.0, "value": 800_000.0, "held": {}, "taken": {},
               "left": {}}
    return m, account, {"k": rec}


def test_a_buy_of_the_same_day_is_taken_at_once_and_an_older_one_left_out():
    m, account, records = one_stock_account(20260108, buy=20260108)
    ledger.advance(account, m, records)
    assert account["held"] == {"k": 1000} and account["value"] == 800_000.0
    m, account, records = one_stock_account(20260108)
    ledger.advance(account, m, records)
    assert account["left"] == {"k": "found too late for the account"}


def test_a_sale_found_late_is_booked_at_its_own_price():
    m, account, records = one_stock_account(20260105)
    ledger.advance(account, m, records)
    assert account["held"] == {"k": 1000}
    records["k"].update(sell=20260107, sold=90.0)  # known only after the steps were done
    ledger.advance(account, m, records)
    assert account["held"] == {}
    assert account["cash"] == account["value"] == 800_000 - 10_000 - .004 * 100_000
    assert account["through"] == 20260108


# ---------------------------------------------------------------- a crash at any moment


class Crash(Exception):
    pass


POINTS = [
    (store, "save_prices", 1), (store, "upkeep_candles", 1), (store, "save_state", 1),
    (store, "tidy", 2), (events, "add", 1), (events, "add", 2), (history, "save", 2),
    (history, "save", 3), (words, "write_views", 1), (words, "write_views", 2),
    (files, "write", 3), (files, "write", 6),
]


def crash_world(folder) -> World:
    """Three days to add: the signal, the buy and a bonus. With a 15-minute store."""
    candles = held(*[tuple(x / 2 for x in c) for c in quiet(1)])
    world = World(folder, stocks(candles), SIGNAL)
    days = world.days[:SIGNAL]
    state = world.state()
    state["quarter"] = "quarter-00001"
    R.save_candles({"CUPCO": bars(days, quiet(30, 100.0), 15)}, world.folder / "quarter-00001")
    history.save(files.store(world.folder), state)
    world.serve(SIGNAL + 2, [bonus("CUPCO", world.days[SIGNAL + 2])])
    assert world.run(SIGNAL - 1) == 0
    return world


@pytest.fixture(scope="module")
def crashed(tmp_path_factory):
    """The world before the run, and what a run without a crash leaves."""
    start = tmp_path_factory.mktemp("crash") / "start"
    world = crash_world(start)
    whole = start.parent / "whole"
    shutil.copytree(start, whole)
    reference = World.__new__(World)
    reference.__dict__.update(world.__dict__, data=whole, folder=whole / "cup")
    assert reference.run(SIGNAL + 2) == 0
    return world, snapshot(reference.folder), reference


@pytest.mark.parametrize("module,name,nth", POINTS,
                         ids=[f"{m.__name__.split('.')[-1]}.{n}-{k}" for m, n, k in POINTS])
def test_a_crash_and_a_new_run_give_the_same_files(crashed, tmp_path, monkeypatch, module, name,
                                                   nth):
    world, want, _ = crashed
    shutil.copytree(world.data, tmp_path / "data")
    copy = World.__new__(World)
    copy.__dict__.update(world.__dict__, data=tmp_path / "data", folder=tmp_path / "data" / "cup")
    real, calls = getattr(module, name), []

    def breaks(*args, **kwargs):
        result = real(*args, **kwargs)
        calls.append(1)
        if len(calls) == nth:
            raise Crash
        return result

    with monkeypatch.context() as patch:
        patch.setattr(module, name, breaks)
        assert copy.run(SIGNAL + 2) == jobs.FAILED
    assert len(calls) >= nth
    assert copy.run(SIGNAL + 2) == 0
    have = snapshot(copy.folder)
    assert sorted(have) == sorted(want)
    assert [k for k in have if have[k] != want[k]] == []


def test_each_event_once_and_each_split_once(crashed):
    _, _, world = crashed
    ids = [e["id"] for e in world.events()]
    assert len(ids) == len(set(ids))
    assert len(world.state()["splits"]) == 1
    candles = R.load_candles(world.folder / world.state()["quarter"])
    assert candles["CUPCO"][1][3][0] == pytest.approx(5000, abs=30)  # 100 halved, once
    assert world.trade()["price"] == 101.5 / 2


# ---------------------------------------------------------------- splits, names, candles


def test_a_split_without_a_reason_says_check_prices(tmp_path):
    world = bought(tmp_path, held(*[tuple(x / 2 for x in c) for c in quiet(1)]))
    assert world.run(SIGNAL + 2) == 0
    now = world.trade()
    assert now["price"] == 101.5 / 2
    assert now["split_check"].startswith("CHECK PRICES: prices were rescaled on ")
    assert world.state()["splits"][0]["why"] == ""
    problems = world.json("status.json")["problems"]
    assert any("CUPCO was rescaled" in p for p in problems)


def test_shares_can_become_a_fraction(tmp_path):
    after = [tuple(round(x * 2 / 3, 2) for x in c) for c in quiet(1)]
    world = World(tmp_path, stocks(held(*after)), SIGNAL + 2)
    world.serve(SIGNAL + 2, [bonus("CUPCO", world.days[SIGNAL + 2], "Bonus 1:2")])
    assert world.run(SIGNAL + 1) == 0
    assert world.trade()["shares"] == 985
    assert world.run(SIGNAL + 2) == 0
    assert world.trade()["shares"] == pytest.approx(1477.5)
    assert rows_of(world.view("final-daily-setups"), "OPEN")[0]["SHARES"] == "1,477.50"


def test_a_company_renamed_while_held(tmp_path):
    world = bought(tmp_path)
    (key,) = world.book()["trades"]
    day = world.days[SIGNAL + 2]
    world.serve(SIGNAL + 2, CUPCO="NEWCO")
    world.nse.renamed.append(("CUPCO", "NEWCO", day))
    assert world.run(SIGNAL + 2) == 0
    assert list(world.book()["trades"]) == [key]  # the id stays
    assert (world.trade()["id"], world.trade()["symbol"]) == ("CUPCO", "NEWCO")
    assert world.trade()["state"] == "open" and world.trade()["check"] == ""


@pytest.mark.parametrize("days,status", [(9, "HOLD"), (10, "STOPPED TRADING")])
def test_stopped_trading_after_10_days_without_a_candle(tmp_path, days, status):
    world = bought(tmp_path, held(*quiet(11)))
    for i in range(SIGNAL + 2, SIGNAL + 2 + days):
        del world.nse.days[world.days[i]]["prices"]["CUPCO"]
    assert world.run(SIGNAL + 1 + days) == 0
    assert rows_of(world.view("final-daily-setups"), "OPEN")[0]["STATUS"] == status


def test_a_locked_buy_candle(tmp_path):
    world = bought(tmp_path, setup((101.5,) * 4, *quiet(1)))
    row = rows_of(world.view("final-daily-setups"), "OPEN")[0]
    assert row["STATUS"] == "HOLD, LOCKED, you may not get this price"


# ---------------------------------------------------------------- the days


def test_a_weekend_session_is_added(tmp_path):
    world = started(tmp_path, setup(), stored=SIGNAL + 1, end=date(2026, 6, 26))  # a Friday
    saturday = date(2026, 6, 27)
    before = {name: world.candle(name, SIGNAL)[3] for name in world.stocks}
    world.nse.days = {saturday: {"prices": {n: world.candle(n, SIGNAL) for n in world.stocks},
                                 "previous": before, "index": 20_000, "actions": []}}
    assert world.run(saturday, "19:00") == 0  # not asked before 20:00
    assert number(saturday) not in world.state()["closed"]
    assert world.run(saturday, "20:10") == 0
    assert world.state()["days_through"] == number(saturday)


def test_a_holiday_that_the_file_lacks(tmp_path):
    world = started(tmp_path, setup(*quiet(3)))
    holiday, after = world.days[SIGNAL], world.days[SIGNAL + 1]
    del world.nse.days[holiday]
    world.nse.days[after]["previous"] = {n: world.candle(n, SIGNAL - 1)[3] for n in world.stocks}
    assert world.run(after) == 0
    assert number(holiday) in world.state()["closed"]
    assert world.state()["days_through"] == number(after)
    assert any("nse_holidays.csv" in p for p in world.json("status.json")["problems"])


def test_a_skipped_day_is_noticed(tmp_path):
    world = started(tmp_path, setup(*quiet(3)))
    missed, after = world.days[SIGNAL], world.days[SIGNAL + 1]
    kept = world.nse.days.pop(missed)
    assert world.run(after) == 0
    assert world.json("status.json")["waiting"] == (
        f"EVENING UPDATE WAITING: a trading day before {after:%d %b %Y} seems to be missing")
    assert world.state()["days_through"] == number(world.days[SIGNAL - 1])
    assert number(missed) not in world.state()["closed"]
    world.nse.days[missed] = kept
    assert world.run(after, "20:30") == 0
    assert world.state()["days_through"] == number(after)


def test_too_few_shares_wait(tmp_path):
    world = started(tmp_path, setup(*quiet(1)))
    day = world.days[SIGNAL]
    world.nse.days[day]["prices"] = {"AAA": world.candle("AAA", SIGNAL)}
    assert world.run(SIGNAL) == 0
    assert world.json("status.json")["waiting"].endswith("has too few shares")


def half_zip(day: date, world: World) -> bytes:
    found = world.nse.days[day]
    return price_zip(day, found["prices"], found["previous"])[:200]


UNUSABLE = {
    "html": lambda world, day: (200, b"<html>busy</html>"),
    "wrong day": lambda world, day: (200, price_zip(day - timedelta(days=7),
                                                    world.nse.days[day]["prices"], {})),
    "half a file": lambda world, day: (200, half_zip(day, world)),
    "refused": lambda world, day: (403, b"no"),
}


@pytest.mark.parametrize("kind", ["price", "index", "actions"])
@pytest.mark.parametrize("what", sorted(UNUSABLE))
def test_an_unusable_answer_counts_as_not_in(tmp_path, kind, what):
    world = started(tmp_path, setup(*quiet(1)))
    day = world.days[SIGNAL]
    world.nse.answers[(day, kind)] = UNUSABLE[what](world, day)
    assert world.run(SIGNAL) == 0
    assert world.json("status.json")["waiting"].startswith("EVENING UPDATE WAITING: NSE's ")
    assert world.state()["days_through"] == number(world.days[SIGNAL - 1])
    names = {"price": "BhavCopy", "index": "ind_close", "actions": "corporate"}
    kept = files.nse_day(world.folder, number(day))
    assert not list(kept.glob(names[kind] + "*"))
    del world.nse.answers[(day, kind)]
    assert world.run(SIGNAL, "20:30") == 0
    assert world.state()["days_through"] == number(day)


def test_an_answer_that_is_too_large(monkeypatch):
    class Answer:
        status = 200

        def read(self, most):
            return b"x" * most

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    monkeypatch.setattr(nse.indmoney._opener, "open", lambda request, timeout: Answer())
    with pytest.raises(ValueError, match="too large"):
        nse.get("https://nsearchives.nseindia.com/x")


def test_a_price_file_that_unpacks_too_large(monkeypatch):
    monkeypatch.setattr(nse, "MOST_UNPACKED", 100)
    raw = price_zip(date(2026, 1, 1), {"AAA": (1, 1, 1, 1)}, {})
    assert zipfile.is_zipfile(__import__("io").BytesIO(raw))
    with pytest.raises(ValueError, match="usable size"):
        nse._price_rows(raw, 20260101)


# ---------------------------------------------------------------- damaged files


def test_a_damaged_book_is_left_and_the_others_go_on(tmp_path):
    world = bought(tmp_path)
    path = files.book(world.folder, "FINAL", "DAILY")
    path.write_bytes(b"half a book")
    view = (world.folder / "views" / "final-daily-setups.json").read_bytes()
    assert world.run(SIGNAL + 2) == 0
    assert path.read_bytes() == b"half a book"
    assert (world.folder / "views" / "final-daily-setups.json").read_bytes() == view
    assert world.book("RAW")["through"] == number(world.days[SIGNAL + 2])
    (problem,) = [p for p in world.json("status.json")["problems"] if "damaged" in p]
    assert problem == (f"{path} is damaged or cannot be read, so FINAL RULES on DAILY is not "
                       "updated. The file was not changed. Put back a good copy, or move it away "
                       "to have it built again.")


@pytest.mark.parametrize("which", ["store.json", "prices"])
def test_a_damaged_store_stops_the_job_and_changes_nothing(tmp_path, which):
    world = started(tmp_path, setup(*quiet(1)))
    path = world.folder / ("store.json" if which == "store.json" else world.state()["prices"])
    path.write_bytes(b"broken")
    before = snapshot(world.folder) if which == "store.json" else None
    books_before = {p.name: p.read_bytes() for p in (world.folder / "books").iterdir()}
    assert world.run(SIGNAL) == jobs.FAILED
    assert path.read_bytes() == b"broken"
    assert {p.name: p.read_bytes() for p in (world.folder / "books").iterdir()} == books_before
    if before:
        assert snapshot(world.folder) == before
    status = world.json("status.json")
    assert not status["ok"] and "is damaged or cannot be read" in status["error"]


def test_a_cut_off_last_line_of_the_activity(tmp_path):
    world = bought(tmp_path)
    path = files.activity(world.folder)
    with open(path, "ab") as file:
        file.write(b'{"of":"FINAL|DAI')
    whole = len(path.read_bytes().splitlines())
    assert world.run(SIGNAL + 4) == 0
    lines = path.read_bytes().splitlines()
    assert lines[whole - 1] == b'{"of":"FINAL|DAI'
    for line in lines[:whole - 1] + lines[whole:]:
        assert tuple(json.loads(line)) == events.KEYS
    event = json.loads(lines[0])
    assert events.add(path, [event]) == 0


def test_the_turn_of_the_year(tmp_path):
    world = started(tmp_path, setup(*quiet(4)), stored=SIGNAL + 1, end=date(2027, 1, 6))
    assert world.days[SIGNAL] == date(2026, 12, 31)
    saturday = date(2027, 1, 2)
    assert world.run(saturday, "19:00") == 0
    assert world.state()["closed"] == []
    assert world.state()["days_through"] == 20270101
    assert world.run(date(2027, 1, 4)) == 0
    assert world.state()["closed"] == [20270102, 20270103]
    assert world.state()["days_through"] == 20270104
    assert world.trade()["buy"] == 20270101


def test_today_is_asked_from_18_00(tmp_path):
    world = started(tmp_path, setup(*quiet(2)))  # a Thursday, then a Friday
    asked = len(world.nse.asked)
    assert world.run(SIGNAL, "17:59") == 0
    assert len(world.nse.asked) == asked
    assert world.run(SIGNAL, "18:00") == 0
    assert world.state()["days_through"] == number(world.days[SIGNAL])


def test_nothing_new_ends_without_loading_the_prices(tmp_path, monkeypatch):
    world = bought(tmp_path)
    monkeypatch.setattr(store, "load_prices", lambda *a: pytest.fail("loaded"))
    assert world.run(SIGNAL + 1, "21:00") == 0
    assert world.json("status.json")["ok"]


def test_without_the_pack_nothing_is_written(tmp_path, capsys):
    folder = tmp_path / "cup"
    now = datetime(2027, 1, 1, 20, 0, tzinfo=IST)
    code = jobs.evening(folder, lambda: now, get=pytest.fail, pack=tmp_path / "nowhere")
    assert code == jobs.FAILED
    assert sorted(p.name for p in folder.iterdir()) == ["status.json", "work.lock"]
    error = json.loads((folder / "status.json").read_text())["error"]
    assert error.startswith("NOT SET UP: the price history is read once from ")
    assert "Put it back, or name it in CUP_PACK" in error


def test_the_ipo_paper_trades_are_not_touched(tmp_path):
    paper = tmp_path / "paper"
    paper.mkdir()
    (paper / "ipo.json").write_bytes(b"as it was")
    bought(tmp_path)
    assert {p.name: p.read_bytes() for p in paper.iterdir()} == {"ipo.json": b"as it was"}
    assert sorted(p.name for p in tmp_path.iterdir()) == ["cup", "paper"]


def test_ipo_modules_do_not_import_the_strategy():
    root = jobs.Path(__file__).resolve().parent.parent / "scanner"
    for path in root.glob("*.py"):
        if path.name not in ("__main__.py", "web.py"):
            assert "scanner.cup" not in path.read_text(encoding="utf-8"), path.name


def test_the_command_line(tmp_path, capsys, monkeypatch):
    from scanner.cup import __main__ as command

    monkeypatch.setenv("CUP_PACK", str(tmp_path / "nowhere"))
    assert command.main(["--data-dir", str(tmp_path)]) == jobs.FAILED
    assert "NOT SET UP" in capsys.readouterr().out
    assert command.main(["backtest", "--data-dir", str(tmp_path)]) == jobs.FAILED
    assert command.main(["update", "--data-dir", str(tmp_path)]) == jobs.FAILED


def test_the_backtest_of_a_small_store(tmp_path):
    world = bought(tmp_path)
    now = world.clock(SIGNAL + 2)
    assert jobs.backtest(world.folder, lambda: now) == 0
    view = world.view("final-daily-backtest")
    assert rows_of(view, "TRADES")[0]["SYMBOL"] == "CUPCO"
    text = (world.folder / "views" / "final-daily-backtest-details.jsonl").read_text("utf-8")
    line = json.loads(text.splitlines()[0])
    assert list(line)[0] == "key" and line["story"][0]["kind"] == "rim"
    assert world.json("status.json")["job"] == "backtest"


def test_the_view_files(tmp_path):
    world = bought(tmp_path)
    for version in files.VERSIONS:
        for name in ("live", "setups", "portfolio"):
            view = world.view(f"{files.slug(version, 'DAILY')}-{name}")
            assert list(view) == ["version", "chart", "view", "title", "head", "tone", "count",
                                  "labels", "tables"]
            for table in view["tables"]:
                assert all(len(r["cells"]) == len(table["columns"]) for r in table["rows"])
    (row,) = world.view("final-daily-levels")["rows"].values()
    assert row["kind"] == "open" and row["stop"] == pytest.approx(.9 * 101.5)
    assert row["day"] == [101.5, 103.0, 100.5, 102.0]
    details = (world.folder / "views" / "final-daily-details.jsonl").read_text("utf-8")
    line = json.loads(details.splitlines()[0])
    assert list(line) == ["key", "symbol", "name", "entry", "exit", "notes"]
    assert line["name"] == "CUPCO Limited"
    assert all(state in ("PASSED", "FAILED", "WAITING") for _, _, state in line["entry"])
    assert all(state in ("waiting", "done", "not used") for _, _, state in line["exit"])
    assert ["Cup depth", "22.0% (12% to 60%)", "PASSED"] in line["entry"]
