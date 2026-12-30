"""Checks of the stop at +12% and of the activity list against rules written here a second time.

`rules_of` is deliberately not `backtest.simulate`: it is the rules as the user states them, so
that the list and the trade cannot be wrong together. Buy at 09:15, so the whole buy day counts.
"""

import json
import random
from datetime import timedelta
from decimal import ROUND_HALF_UP, Decimal

import pytest

from helpers import D1, H1, M15, at, breakout15, d1, day, m15, run, setup15
from scanner import activity, history, indmoney, ipo_breakout, paper, web
from scanner.backtest import simulate
from scanner.__main__ import main
from scanner.market import Event, State, TradingCalendar
from test_activity import times_of
from test_paper import World, bought, candles, match
from test_web import ask, serve  # noqa: F401  (a fixture)
from test_stop_12 import backups, closed_of, files, old_world, start

SHORT, LONG = ipo_breakout.EXIT_PLANS
PAISA = Decimal("0.01")
RULES = (  # raise at, targets (per cent, part), trail, most days
    (12, ((25, "half"), (50, "half")), 15, 120),
    (20, ((25, "third"),), 25, None),
)


@pytest.fixture(autouse=True)
def no_waiting(monkeypatch):
    monkeypatch.setattr(indmoney.clock, "sleep", lambda seconds: None)


def paise(value):
    return value.quantize(PAISA, ROUND_HALF_UP)


def random_bars(rng, buy, count):
    """(o, h, low, c) from the buy day; no overnight move large enough to look like a split."""
    bars, close = [], buy
    for number in range(count):
        opened = buy if number == 0 else paise(close * Decimal(rng.randint(930, 1080)) / 1000)
        closed = paise(opened * Decimal(rng.randint(910, 1120)) / 1000)
        high = paise(max(opened, closed) * Decimal(rng.randint(1000, 1090)) / 1000)
        low = paise(min(opened, closed) * Decimal(rng.randint(940, 1000)) / 1000)
        if number and rng.random() < 0.06:  # locked at the circuit
            opened = high = low = closed = paise(close * Decimal(rng.choice((950, 1050))) / 1000)
        bars.append((opened, high, low, closed))
        close = closed
    return bars


def rules_of(plan, buy, stop, bars, days, shares=None):
    """(sales, raise, due, highs, locked days). A sale is (day, price, shares or part)."""
    raise_at, targets, trail, most = RULES[plan]
    left = Decimal(1) if shares is None else shares
    whole = left
    waiting_targets = list(targets)
    highest, raised, pending = Decimal(0), None, None
    sales, highs, locked, due = [], [], [], []
    for number, ((opened, high, low, close), when) in enumerate(zip(bars, days)):
        if number == 0:
            opened = buy
        if high != low:
            if pending:
                sales.append((when, opened, left))
                left = 0
            elif low <= stop:
                sales.append((when, min(stop, opened), left))
                left = 0
            else:
                for gain, part in list(waiting_targets):
                    goal = buy * (100 + gain) / 100
                    if high < goal:
                        continue
                    waiting_targets.remove((gain, part))
                    if shares is None:
                        sold = Decimal(1) / 3 if part == "third" else min(Decimal("0.5"), left)
                    else:  # a share of the first number bought, in whole shares
                        sold = whole // 3 if part == "third" else whole // 2
                        if part == "half" and not waiting_targets:
                            sold = left
                    left -= sold
                    sales.append((when, max(opened, goal), sold))
            if not left:
                break
        else:
            locked.append(when)
        if high > highest:
            highest = high
            highs.append((when, high))
        if raised is None and highest * 100 >= buy * (100 + raise_at):
            new = max(stop, paise(buy * 101 / 100))
            raised = (when, stop, new)
            stop = new
            if close <= stop and not pending:
                pending = "raised stop"
                due.append((when, pending))
        if not pending and close * 100 < highest * (100 - trail):
            pending = "trail"
            due.append((when, pending))
        if not pending and most is not None and number >= most:
            pending = "time"
            due.append((when, pending))
    return sales, raised, due, highs, locked


def text(day_):
    return f"{day_:%d %b %Y}"


def trading_dates(count):
    """`count` weekdays from the buy day on; `helpers.day` has a short table only."""
    found = [day(2)]
    while len(found) < count:
        found.append(TradingCalendar(set(), set()).next_trading_day(found[-1]))
    return found


def number(value):
    return Decimal(value.replace(",", ""))


def items(answer, hold, kind):
    """The activity lines of one kind, oldest first."""
    return [
        x for x in reversed(answer["holds"][hold]["activity"]) if x["key"].startswith(kind + " ")]


@pytest.mark.parametrize("seed", [3, 17, 2026])
def test_the_paper_activity_is_what_the_rules_give(tmp_path, seed):
    rng = random.Random(seed)
    trades, charts = {}, {}
    for n in range(30):
        symbol = f"S{n:02}"
        buy = paise(Decimal(rng.randint(5000, 90000)) / 100)
        stop = paise(buy * 90 / 100)
        bars = random_bars(rng, buy, 25)
        trades[symbol] = buy, stop, bars
        charts |= candles(*bars, symbol=symbol)
    world = World(tmp_path, charts, at(2, "14:00"))
    world.round(*[match(s, price=str(buy), stop=str(stop)) for s, (buy, stop, _) in trades.items()])
    world.go(at(28, "08:00"))
    world.go(at(28, "09:05"))
    made = web.Monitor(
        world.inputs, None, "x", 60, set(), lambda: world.now, lambda: world.now, None, world.paper)

    seen = {"sales": 0, "raises": 0, "locked": 0, "due": 0}
    answers = {}
    for symbol, (buy, stop, bars) in trades.items():
        answer = answers[symbol] = made.activity(1, "paper", symbol)
        shares = int(100_000 // buy)
        for hold in (0, 1):
            days = [day(2 + n) for n in range(len(bars))]
            sales, raised, due, highs, locked = rules_of(hold, buy, stop, bars, days, shares)
            tag = (seed, symbol, hold)

            lines = items(answer, hold, "sale")
            assert [(x["when"][:11], number(x["price"])) for x in lines] == [
                (text(d), paise(p)) for d, p, _ in sales], tag
            for line, (_, _, sold) in zip(lines, sales):
                assert f"sold {sold:,} share" in line["what"].lower(), tag
            booked = paise(sum((Decimal(s) * (p - buy) for _, p, s in sales), Decimal(0)))
            assert sum((number(x["gain"]) for x in lines), Decimal(0)) == booked, tag

            raises = items(answer, hold, "raise")
            assert [(x["when"][:11], x["what"].split("Stop moved ")[1]) for x in raises] == (
                [] if raised is None else
                [(text(raised[0]), f"from {raised[1]:,.2f} to {raised[2]:,.2f}.")]), tag
            assert [x["when"] for x in items(answer, hold, "due")] == [text(d) for d, _ in due], tag
            assert [x["when"] for x in items(answer, hold, "locked")] == list(map(text, locked)), tag

            shown = []  # a joined line stands for each of its days
            for x in items(answer, hold, "high"):
                shown += (
                    [(d, number(p)) for d, p, _ in x["days"]] if x["days"]
                    else [(x["when"], number(x["price"]))])
            assert shown == [(text(d), p) for d, p in highs], tag

            newest_first = [x["when"][:11] for x in answer["holds"][hold]["activity"]]
            parsed = [day_of(w) for w in newest_first]
            assert parsed == sorted(parsed, reverse=True), tag
            seen["sales"] += len(sales)
            seen["raises"] += raised is not None
            seen["locked"] += len(locked)
            seen["due"] += len(due)
    assert all(seen.values()), seen

    world.restart()
    world.round()
    world.go()
    again = web.Monitor(
        world.inputs, None, "x", 60, set(), lambda: world.now, lambda: world.now, None, world.paper)
    for symbol, answer in answers.items():
        assert again.activity(1, "paper", symbol)["holds"] == answer["holds"], symbol


def day_of(words):
    from datetime import datetime

    return datetime.strptime(words, "%d %b %Y").date()


def test_simulate_events_and_parts_over_many_series():
    """The loop that the backtest and the late signals use, against the rules written above."""
    rng = random.Random(8)
    days = trading_dates(150)
    reasons = set()
    for series in range(1500):
        buy = Decimal(100)
        bars = random_bars(rng, buy, rng.choice((3, 10, 40, 140)))
        chart = [d1(d, *bar) for d, bar in zip(days, bars)]
        bought_ = match(price="100", stop="90")
        for hold, plan in enumerate(ipo_breakout.EXIT_PLANS):
            found = simulate(plan, bought_, {D1: chart, M15: [], activity.Timeframe.H1: []})
            sales, raised, due, highs, locked = rules_of(
                hold, buy, Decimal(90), bars, days[: len(bars)])
            of = lambda kind: [e for e in found.events if e.kind == kind]  # noqa: E731
            assert [(e.day, e.price) for e in of("sale")] == [(d, p) for d, p, _ in sales], series
            assert [(e.day, e.before, e.level) for e in of("raise")] == (
                [] if raised is None else [raised]), series
            assert [e.day for e in of("due")] == [d for d, _ in due], series
            assert [(e.day, e.price) for e in of("high")] == highs, series
            assert [e.day for e in of("locked")] == locked, series
            _, _, gains = activity.in_parts(found.state.sales, buy, found.day is not None)
            total = sum((Decimal(g.split("%")[0]) for g in gains), Decimal(0))
            if found.day is not None:
                assert total - Decimal("0.5") == found.return_pct.quantize(PAISA), series
            reasons.add(found.reason)
    assert {"stop", "raised stop", "targets", "open"} <= reasons, reasons


def test_the_time_limit_row_is_done(tmp_path):
    """A gap that the developer named: no test reached "Done" on the time limit."""
    days = trading_dates(123)
    charts = {("TEST", D1): [d1(d, 100, 101, 99, 100) for d in days],
              ("TEST", M15): [], ("TEST", H1): []}
    world = World(tmp_path, charts, at(2, "14:00"))
    world.round(match())
    world.go(at(TradingCalendar(set(), set()).next_trading_day(days[-1]), "08:00"))
    made = web.Monitor(
        world.inputs, None, "x", 60, set(), lambda: world.now, lambda: world.now, None, world.paper)
    answer = made.activity(1, "paper", "TEST")
    row = next(r for r in answer["holds"][0]["exit"] if r["rule"] == "Time limit")
    due = items(answer, 0, "due")
    assert [x["what"] for x in due] == ["Time limit reached."]
    assert (row["state"], row["state_text"]) == ("done", f"Done on {due[0]['when']}")
    sale = items(answer, 0, "sale")
    assert sale and sale[0]["where"] == "open of the day" and "time limit" in sale[0]["what"]
    longer = next(r for r in answer["holds"][1]["exit"] if r["rule"] == "Time limit")
    assert (longer["text"], longer["state"]) == ("None.", "not used")


def test_a_start_that_broke_off_after_the_backup_is_finished_by_the_next(tmp_path, monkeypatch):
    world = old_world(tmp_path)
    before = files(world.folder / "paper")

    class Killed(BaseException):
        pass

    def killed(*args):
        raise Killed

    with monkeypatch.context() as patch:
        patch.setattr(paper.Paper, "_save", killed)
        with pytest.raises(Killed):
            start(world)
    assert files(world.folder / "paper") == before
    start(world)
    assert world.saved()["version"] == 2
    assert backups(world) == ["paper-backup-2025-08-13"]
    assert files(world.folder / "paper-backup-2025-08-13") == before


def test_half_a_backup_left_by_a_crash_is_not_taken_for_one(tmp_path):
    world = old_world(tmp_path)
    before = files(world.folder / "paper")
    part = world.folder / "paper-backup-2025-08-13.part"
    part.mkdir(parents=True)
    (part / "ipo-breakout.json").write_text("{", "utf-8")
    start(world)
    assert backups(world) == ["paper-backup-2025-08-13"]
    assert files(world.folder / "paper-backup-2025-08-13") == before


def test_a_rebuilt_sale_is_worked_out_once_the_token_is_back(tmp_path):
    world = old_world(tmp_path)
    good = list(world.api.answers)
    world.api.answers = [indmoney.FeedDown("No token.")] * 500
    start(world)
    world.go()
    assert closed_of(world, "REBSOLD")[2] in (None, "20")
    world.api.answers = good
    world.go(world.now + timedelta(hours=1))
    assert closed_of(world, "REBSOLD") == ("raised stop", day(4).isoformat(), "12")
    assert "worked out again" not in world.state()["message"]


def test_a_day_is_asked_for_once_however_often_the_stock_is_opened(tmp_path):
    levels = [m15(3, "10:00", 100, 113, 99, 112)]
    world = bought(tmp_path, 100, (100, 113, 99, 112), m15_=levels)
    world.paper._tracks.clear()  # no 15-minute candle in memory, as after a month
    world.restart()
    world.round()
    world.go()
    times = times_of(world)
    made = web.Monitor(
        world.inputs, None, "x", 60, set(), lambda: world.now, lambda: world.now, None,
        world.paper, times)
    made.activity(1, "paper", "TEST")
    times.work()
    asked = len(world.api.urls)
    book = world.path().read_bytes()
    for _ in range(20):
        answer = made.activity(1, "paper", "TEST")
        times.work()
    assert len(world.api.urls) == asked and answer["pending"] is False
    assert world.path().read_bytes() == book  # the look-up never writes the trades
    json.dumps(history.load(world.folder / "event_candles" / "TEST.json") or {})


def test_the_raise_stands_before_the_profit_of_the_same_day_without_15_minute_candles(tmp_path):
    world = bought(tmp_path, 100, (104, 126, 103, 120), (120, 121, 119, 120))
    answer = web.Monitor(
        world.inputs, None, "x", 60, set(), lambda: world.now, lambda: world.now, None,
        world.paper).activity(1, "paper", "TEST")
    oldest_first = [x["key"].split()[0] for x in reversed(answer["holds"][0]["activity"])]
    assert oldest_first.index("raise") < oldest_first.index("sale")


def test_a_candle_before_the_buy_gives_no_time():
    event = Event("raise", day(2), price=Decimal(112), high=Decimal(113), low=Decimal(99))
    quarters = [(at(2, "09:15"), Decimal(113), Decimal(99)),
                (at(2, "14:00"), Decimal(113), Decimal(100))]
    assert activity.time_of(event, quarters, at(2, "14:00")) == at(2, "14:00")
    assert activity.time_of(event, quarters, None) == at(2, "09:15")


def test_a_hold_that_is_being_worked_out_again_is_left_out_of_the_totals(tmp_path):
    world = old_world(tmp_path)
    world.api.answers = [indmoney.FeedDown("No token.")] * 500
    start(world)
    world.go()
    totals = world.hold()["setups"]["totals"][0]
    assert "(1 left out, BEING WORKED OUT AGAIN)" in totals["pnl"]
    groups = world.groups()
    rows = groups["OPEN"] | groups["CLOSED"]
    others = sum(  # rows without a candle are left out for that reason
        number(r["pnl"]) for s, r in rows.items()
        if s != "REBSOLD" and "MISSING" not in r["status"])
    assert number(totals["pnl"].split(" (")[0]) == others


def test_a_second_start_changes_no_saved_trade(tmp_path, serve, capsys):
    """With saved trades of the older version, which a first start would rewrite and back up."""
    world = old_world(tmp_path)
    before = files(world.folder)
    running = web.Monitor(None, None, "x", 60, set(), lambda: world.now, lambda: world.now)
    port = serve(running).server_port
    assert main(["--live", "--data-dir", str(world.folder), "--web", str(port)]) == 0
    assert capsys.readouterr().out == f"The scanner is already running at http://127.0.0.1:{port}/\n"
    assert files(world.folder) == before


def test_the_route_refuses_a_bad_symbol_before_anything_is_looked_up(serve, monkeypatch):
    made = web.Monitor(None, None, "x", 60, set(), lambda: at(1, "10:00"), lambda: at(1, "10:00"))
    asked = []
    monkeypatch.setattr(made, "activity", lambda *args: asked.append(args))
    server = serve(made)
    for symbol in ("A%20B", "..%2F.env", "%3Cimg%3E"):
        assert ask(server, f"/api/activity/1/live/{symbol}")[0].status == 404
    assert asked == []


def test_the_activity_says_when_the_entry_price_is_unknown():
    """A gap that the developer named: no test read this line."""
    found, _ = run(at(2, "11:00"), m15=[*setup15(), breakout15()])
    assert found.state is State.ENTRY_UNKNOWN
    details = activity.Details(
        "TEST", "Test Ltd", found.story, None,
        activity.waiting(found, found.story, found.trading_day),
        activity.not_held(ipo_breakout.EXIT_PLANS), (), (), TradingCalendar(set(), set()))
    answer = activity.answer(details, None, at(2, "11:00"))
    for hold in answer["holds"]:
        newest = hold["activity"][0]
        assert (newest["what"], newest["price"]) == ("Entry price unknown.", "")
        assert newest["means"].startswith("No candle for ")
    assert answer["entry"][-1].startswith("Entry price unknown, no candle for ")
