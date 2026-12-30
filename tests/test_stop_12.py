"""The shorter hold's stop moves up at +12%: the rule, the texts and the saved paper trades.

tests/old_books/*.json were written by the code of commit d7322dc (version 1).
"""

import csv
import io
import json
import re
import shutil
import subprocess
import sys
import types
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import pytest

import old_simulate
from helpers import D1, H1, M15, at, breakout15, d1, day, m15, opening, run, setup15
from scanner import backtest, history, indmoney, ipo_breakout, paper, report, web
from scanner.backtest import simulate
from test_backtest import Run, charts, inputs, rows_of
from test_indmoney import FakeApi
from test_paper import World, bought, candles, rescale

ROOT = Path(__file__).resolve().parent.parent
BOOKS = ROOT / "tests" / "old_books"
SHORT, LONG = ipo_breakout.EXIT_PLANS
OLD_SHORT = replace(SHORT, raise_at_pct=Decimal(20))
NOW_RULE, OLD_RULE = Decimal(12), Decimal(20)


@pytest.fixture(autouse=True)
def no_waiting(monkeypatch):
    monkeypatch.setattr(indmoney.clock, "sleep", lambda seconds: None)


# The rule: bought at 100 with the stop at 90


def daily(n, o, h=None, low=None, c=None):
    return d1(day(1) + timedelta(days=n), o, o if h is None else h, o if low is None else low,
              o if c is None else c)


def match(hhmm="09:15"):
    return SimpleNamespace(entry_at=at(1, hhmm), entry_price=Decimal(100), stop_loss=Decimal(90))


def sold(plan, days, hhmm="09:15", m15_=(), steps=()):
    return simulate(plan, match(hhmm), {D1: days, M15: list(m15_), H1: []}, steps)


FIRST = daily(0, 100, 101, 99, 100)


def test_the_two_holds_have_their_own_trigger():
    assert (SHORT.raise_at_pct, LONG.raise_at_pct) == (12, 20)
    assert SHORT.raised_stop_pct == LONG.raised_stop_pct == 1
    assert not hasattr(ipo_breakout, "RAISE_TRIGGER_PCT")


@pytest.mark.parametrize("high, short, longer", [
    ("111.99", False, False), ("112.00", True, False), ("119.99", True, False),
    ("120.00", True, True),
])
def test_the_highest_high_that_raises_the_stop(high, short, longer):
    days = [FIRST, daily(1, 101, float(high), 100.5, 110)]
    for plan, raised in ((SHORT, short), (LONG, longer)):
        found = sold(plan, days)
        # The day's own low of 100.50 is under the new stop, which works from the next day only.
        assert found.reason == "open" and found.state.raised is raised
        assert found.state.stop == (Decimal("101.00") if raised else Decimal(90))
        after = sold(plan, [*days, daily(2, 105, 106, 100.9, 105)])
        assert after.reason == ("raised stop" if raised else "open")


def test_a_day_that_reaches_the_trigger_and_closes_below_is_sold_at_the_next_open():
    days = [FIRST, daily(1, 101, 112, 100, 101), daily(2, 96, 97, 95, 96)]
    found = sold(SHORT, days)
    assert (found.reason, found.day) == ("raised stop", days[2].start.date())
    assert found.state.sales[0].price == 96
    assert sold(LONG, days).reason == "open"


def test_a_fall_under_the_new_stop_before_the_close_sells_nothing():
    found = sold(SHORT, [FIRST, daily(1, 101, 112, 95, 105)])
    assert found.reason == "open" and found.state.sales == () and found.state.pending is None


def test_a_gap_through_the_raised_stop_is_sold_at_the_open():
    found = sold(SHORT, [FIRST, daily(1, 101, 112, 101, 110), daily(2, 98, 99, 97, 98)])
    assert (found.reason, found.state.sales[0].price) == ("raised stop", 98)


def test_on_the_buy_day_only_what_came_after_the_buy_counts():
    days = [daily(0, 100, 113, 99, 105)]
    before = [m15(1, "09:15", 100, 113, 99, 100), m15(1, "11:15", 100, 105, 99, 105)]
    assert not sold(SHORT, days, "11:15", before).state.raised
    after = [m15(1, "09:15", 100, 105, 99, 100), m15(1, "11:15", 100, 113, 99, 105)]
    assert sold(SHORT, days, "11:15", after).state.raised


def test_a_locked_day_that_reaches_the_trigger_raises_and_sells_nothing():
    found = sold(SHORT, [FIRST, daily(1, 112)])
    assert found.state.raised and found.reason == "open"
    assert [e.kind for e in found.events] == ["high", "locked", "high", "raise"]


def test_the_steps_give_the_per_cent_of_each_day():
    days = [FIRST, daily(1, 101, 115, 100.5, 110), daily(2, 110, 111, 108, 110),
            daily(3, 105, 106, 100, 102)]
    since = days[2].start.date()
    steps = ((None, OLD_RULE), (since, NOW_RULE))
    assert sold(OLD_SHORT, days).reason == "open"
    found = sold(SHORT, days, steps=steps)
    raised = next(e for e in found.events if e.kind == "raise")
    assert (raised.day, raised.price, found.reason) == (since, 112, "raised stop")
    assert sold(SHORT, days, steps=((None, OLD_RULE),)).reason == "open"
    whole = sold(OLD_SHORT, days, steps=((None, NOW_RULE),))
    assert next(e for e in whole.events if e.kind == "raise").day == days[1].start.date()


@pytest.mark.parametrize("plan", [SHORT, LONG, OLD_SHORT])
def test_without_steps_it_is_as_before(plan):
    for high in (111.99, 112, 115, 119.99, 120, 130):
        days = [FIRST, daily(1, 101, high, 100, 110), daily(2, 105, 106, 100, 102)]
        new = sold(plan, days)
        old = old_simulate.simulate(plan, match(), {D1: days, M15: [], H1: []})
        assert (new.reason, new.day, new.return_pct) == (old.reason, old.day, old.return_pct)


def test_a_bonus_after_the_stop_was_raised(tmp_path):
    bars = (100, (101, 115, 100.5, 114))
    plain = bought(tmp_path / "a", *bars)
    split = bought(tmp_path / "b", *bars)
    rescale(split.api, "TEST", Decimal("0.5"))
    split.go(at(4, "09:00"))
    assert split.port()["TEST"]["stop"].startswith("50.50 raised stop")
    plain.api.charts[("TEST", D1)].append(d1(4, 102, 102, 100, 101))
    split.api.charts[("TEST", D1)].append(d1(4, 51, 51, 50, 50.5))
    for world in (plain, split):
        world.go(at(5, "09:00"))
    here, there = (world.groups()["CLOSED"]["TEST"] for world in (plain, split))
    assert here["exit"] == there["exit"] == "raised stop, 07 Aug 2025"
    assert here["booked"] == there["booked"] == "+1,000.00"
    assert there["sales"] == ["07 Aug 2025: 2,000 shares at 50.50, raised stop"]


# The texts


def signal():
    found, _ = run(
        at(2, "11:00"), m15=[*setup15(), breakout15(), opening(2, "09:30", 1006)])
    return found


def test_both_raise_prices_in_the_terminal_and_on_the_page():
    found = signal()
    assert found.raise_triggers == (Decimal("1126.72"), Decimal("1207.20"))
    lines = [
        "  Shorter hold, raised stop: once price reaches 1,126.72 (+12%), move the stop to "
        "1,016.06 from the next trading day.",
        "  Longer hold, raised stop: once price reaches 1,207.20 (+20%), move the stop to "
        "1,016.06 from the next trading day.",
    ]
    for made in (report.match_lines(found, False), web._signal(found, False)["lines"]):
        at_ = made.index(lines[0])
        assert made[at_:at_ + 2] == lines
        assert not any("Shorter" in line and "+20%" in line for line in made)


def test_both_raise_prices_in_the_csv(tmp_path):
    tested = Run(tmp_path, FakeApi(charts()))
    tested.go()
    row = next(csv.DictReader(io.StringIO(tested.tester.csv(1)[1])))
    assert (row["shorter_hold_stop_moves_up_at"], row["longer_hold_stop_moves_up_at"]) == (
        "1126.72", "1207.20")


def test_no_text_keeps_the_old_rule():
    for path in [ROOT / "README.md", *(ROOT / "scanner").rglob("*.*")]:
        if path.suffix in (".py", ".js", ".html", ".md"):
            text = path.read_text("utf-8")
            assert not re.search(r"RAISE_TRIGGER_PCT|\braise_trigger\b", text), path


def test_a_result_made_with_the_old_trigger_is_not_shown(tmp_path, monkeypatch):
    monkeypatch.setattr(ipo_breakout, "EXIT_PLANS", (OLD_SHORT, LONG))
    tested = Run(tmp_path, FakeApi(charts()))
    tested.go()
    monkeypatch.setattr(ipo_breakout, "EXIT_PLANS", (SHORT, LONG))
    fresh = tested.new()
    state = fresh.state(True)[0]
    assert state["result"] is None and fresh.csv(1) is None
    assert state["error"] == (
        "OLDER RULES, RUN AGAIN. The saved result was made with other rules, so it is not shown.")


# Saved trades of the older version. The switch is on day 8 (13 Aug 2025).

FLAT_DAY = (108, 109, 107, 108)
RUN = (101, 115, 100, 114)  # +15%: raises the stop under +12%, not under +20%
QUIET = (110, 111, 108, 110)
DAYS_OF = {  # from the buy day, day 2
    "REBOPEN": [100, RUN, QUIET, QUIET, QUIET, QUIET, QUIET, QUIET],
    "REBSOLD": [100, RUN, (108, 109, 100.5, 108), (100, 100, 89, 95), 95, 95, 95, 95],
    "LIVEOPEN": [100, (101, 105, 100, 104), 104, 104, 104, 104, 104, 104],
    "LIVEHIGH": [100, RUN, QUIET, QUIET, QUIET, QUIET, (110, 111, 109, 110), (105, 105, 100, 102)],
    "LIVEFINAL": [100, RUN, (100, 100, 89, 95), 95, 95, 95, 95, 95],
    "LIVEDUE": [100, RUN, QUIET, QUIET, (100, 100, 89, 95), 95, 95, 95],
}


def old_world(tmp_path, now=None, days=None):
    charts_ = {}
    for symbol, bars in (DAYS_OF | (days or {})).items():
        charts_ |= candles(*bars, symbol=symbol)
    world = World(tmp_path, charts_, now or at(8, "08:00"))
    saved = json.loads((BOOKS / "mixed.json").read_text("utf-8"))
    history.save(world.path(), saved)
    return world


def start(world, now=None):
    world.now = now or world.now
    world.restart()
    world.round()
    return world


def steps_of(world, symbol, plan="Shorter hold"):
    return world.saved()["trades"][symbol]["raises"][plan]


def closed_of(world, symbol, plan="Shorter hold"):
    found = world.saved()["trades"][symbol]["closed"].get(plan)
    return found and (found["reason"], found["day"], found.get("raise_at"))


def row(world, symbol, hold=0):
    groups = world.groups(hold)
    return groups["OPEN"].get(symbol) or groups["CLOSED"][symbol]


def backups(world):
    return sorted(p.name for p in world.folder.glob("paper-backup-*"))


def files(folder):
    return {
        str(p.relative_to(folder)): p.read_bytes()
        for p in sorted(folder.rglob("*")) if p.is_file() and p.name != paper.LOCK_FILE
    }


def test_the_old_books_load():
    for path in BOOKS.glob("*.json"):
        data = json.loads(path.read_text("utf-8"))
        assert data["version"] == 1
        book = paper.parse(data)
        for trade in book.trades.values():
            assert trade.raises == {} and trade.story == trade.diary == ()
            assert paper._steps(SHORT, trade) == ((None, OLD_RULE),)
            assert all(c.raise_at == OLD_RULE and c.events == () for c in trade.closed.values())


def test_the_first_start_fixes_the_steps_and_keeps_a_backup(tmp_path):
    world = old_world(tmp_path)
    before = files(world.folder / "paper")
    start(world)
    assert world.saved()["version"] == 2
    assert backups(world) == ["paper-backup-2025-08-13"]
    assert files(world.folder / "paper-backup-2025-08-13") == before
    since = day(8).isoformat()
    for symbol in ("REBOPEN", "REBSOLD"):
        assert steps_of(world, symbol) == [[None, "12"]]
    for symbol in ("LIVEOPEN", "LIVEHIGH", "LIVEDUE"):
        assert steps_of(world, symbol) == [[None, "20"], [since, "12"]]
    assert steps_of(world, "LIVEFINAL") == [[None, "20"]]  # its sale is final
    for symbol in DAYS_OF:  # the longer hold did not change
        assert steps_of(world, symbol, "Longer hold") == [[None, "20"]]
    old = json.loads((BOOKS / "mixed.json").read_text("utf-8"))["trades"]
    for symbol, trade in world.saved()["trades"].items():
        for key, value in old[symbol].items():
            if key != "closed":
                assert trade[key] == value, (symbol, key)
    state = world.state()
    assert state["error"] is None
    assert "1 rebuilt trade is being worked out again with the new rule." in state["message"]
    stale = row(world, "REBSOLD")
    assert (stale["status"], stale["tone"]) == ("CLOSED, OLDER RULE", "wait")
    assert ("Worked out with the older rule (+20%). It is being worked out again."
            in stale["notes"])
    total = world.hold()["setups"]["totals"][0]
    assert total["pnl"].endswith("(1 left out, BEING WORKED OUT AGAIN)")
    assert row(world, "REBSOLD", 1)["status"] == "CLOSED"
    assert "Sold under the older rule (+20%)" in row(world, "LIVEFINAL")["notes"]
    assert "Sold under the older rule (+20%)" not in row(world, "LIVEFINAL", 1)["notes"]


def test_two_starts_on_one_day_make_one_backup_and_write_once(tmp_path):
    world = start(old_world(tmp_path))
    saved = world.path().read_bytes()
    start(world)
    assert world.path().read_bytes() == saved and len(backups(world)) == 1


def test_another_book_on_the_same_day_gets_its_own_backup(tmp_path):
    world = start(old_world(tmp_path))
    data = json.loads((BOOKS / "mixed.json").read_text("utf-8"))
    del data["trades"]["LIVEOPEN"]
    history.save(world.path(), data)
    start(world)
    assert backups(world) == ["paper-backup-2025-08-13", "paper-backup-2025-08-13-2"]


def test_the_backup_is_there_before_the_first_write(tmp_path, monkeypatch):
    world = old_world(tmp_path)
    real, seen = history.save, []

    def save(path, data):
        if path.name == "ipo-breakout.json":
            seen.append(backups(world))
        real(path, data)

    monkeypatch.setattr(history, "save", save)
    start(world)
    assert seen[0] == ["paper-backup-2025-08-13"]


@pytest.mark.parametrize("what", ["backup", "save"])
def test_a_backup_or_save_that_fails_changes_nothing(tmp_path, monkeypatch, what):
    world = old_world(tmp_path)
    before = world.path().read_bytes()

    def full(*args, **kwargs):
        raise PermissionError("full")

    if what == "backup":
        monkeypatch.setattr(paper.shutil, "copytree", full)
        said = "copied to a backup"
    else:
        monkeypatch.setattr(history, "save", full)
        said = "saved with the new rule"
    start(world)
    world.go(at(9, "08:00"))
    assert world.path().read_bytes() == before
    state = world.state()
    assert state["error"] == (
        f"The paper trades could not be {said} (PermissionError), so nothing was changed and "
        "they are not shown. Free some space and restart.")
    assert state["holds"] == [] and world.paper.add(1, "LIVEOPEN") == state["error"]
    monkeypatch.undo()
    start(world, at(8, "09:00"))  # the same day, so the same backup name
    assert world.saved()["version"] == 2 and world.state()["error"] is None
    assert backups(world) == ["paper-backup-2025-08-13"]


def test_live_trades_get_the_new_rule_from_the_next_candle(tmp_path):
    world = start(old_world(tmp_path))
    world.go()
    # The highest high was +15% before the switch: no sale in the past, the stop is still first.
    assert row(world, "LIVEHIGH")["status"] != "CLOSED"
    assert world.port()["LIVEHIGH"]["stop"].startswith("90.00 first stop")
    world.go(at(9, "09:05"))  # day 8 is complete and raises it
    assert world.port()["LIVEHIGH"]["stop"].startswith("101.00 raised stop")
    assert world.port(1)["LIVEHIGH"]["stop"].startswith("90.00 first stop")
    world.go(at(10, "09:05"))
    assert closed_of(world, "LIVEHIGH") == ("raised stop", day(9).isoformat(), "12")
    assert closed_of(world, "LIVEHIGH", "Longer hold") is None
    assert not any("older rule" in n for n in row(world, "LIVEHIGH")["notes"])
    assert closed_of(world, "LIVEOPEN") is None
    start(world)
    world.go()
    assert closed_of(world, "LIVEHIGH") == ("raised stop", day(9).isoformat(), "12")


def test_no_sale_is_booked_before_the_switch(tmp_path):
    """Day 4 went under 101 after +15%. The new rule was not there, so nothing was sold."""
    days = {"LIVEHIGH": [100, RUN, (105, 106, 100, 105), *DAYS_OF["LIVEHIGH"][3:]]}
    world = start(old_world(tmp_path, days=days))
    world.go()
    assert closed_of(world, "LIVEHIGH") is None
    assert world.port()["LIVEHIGH"]["sales"] == []


def test_after_the_close_the_next_day_is_the_first_under_the_new_rule(tmp_path):
    world = start(old_world(tmp_path, at(8, "15:30")))
    assert steps_of(world, "LIVEHIGH") == [[None, "20"], [day(9).isoformat(), "12"]]
    world.go(at(9, "09:05"))
    assert world.port()["LIVEHIGH"]["stop"].startswith("90.00 first stop")  # day 8 was not enough
    world.go(at(10, "09:05"))
    assert world.port()["LIVEHIGH"]["stop"].startswith("101.00 raised stop")


@pytest.mark.parametrize("hhmm, n", [("09:00", 8), ("15:29", 8), ("15:30", 9), ("23:00", 9)])
def test_from_which_day_the_new_rule_counts(hhmm, n):
    book = paper.parse(json.loads((BOOKS / "mixed.json").read_text("utf-8")))
    made = paper.with_new_rule(book, ipo_breakout.EXIT_PLANS, at(8, hhmm))
    assert made.trades["LIVEOPEN"].raises["Shorter hold"][-1] == (day(n), NOW_RULE)


def test_a_sale_that_was_not_final_stays_and_becomes_final_with_the_note(tmp_path):
    world = start(old_world(tmp_path))
    world.go()
    assert closed_of(world, "LIVEDUE") == ("stop", day(6).isoformat(), "20")
    for hold in (0, 1):
        assert row(world, "LIVEDUE", hold)["exit"] == "stop, 11 Aug 2025"
    assert "Sold under the older rule (+20%)" in row(world, "LIVEDUE")["notes"]
    assert "Sold under the older rule (+20%)" not in row(world, "LIVEDUE", 1)["notes"]


def test_if_the_sale_disappears_the_trade_goes_on_under_the_new_rule(tmp_path):
    days = {"LIVEDUE": [100, RUN, QUIET, QUIET, (100, 100, 98, 99), 99, 99, 99]}
    world = start(old_world(tmp_path, days=days))
    world.go()
    assert closed_of(world, "LIVEDUE") is None
    world.go(at(10, "09:05"))  # day 8 closes under 101: sold at the open of day 9
    assert closed_of(world, "LIVEDUE") == ("raised stop", day(9).isoformat(), "12")
    assert closed_of(world, "LIVEDUE", "Longer hold") is None


def test_rebuilt_trades_are_worked_out_again(tmp_path):
    world = start(old_world(tmp_path))
    world.go()
    assert closed_of(world, "REBSOLD") == ("raised stop", day(4).isoformat(), "12")  # another day
    assert closed_of(world, "REBSOLD", "Longer hold") == ("stop", day(5).isoformat(), "20")
    assert world.port()["REBOPEN"]["stop"].startswith("101.00 raised stop")
    assert world.port(1)["REBOPEN"]["stop"].startswith("90.00 first stop")
    state = world.state()
    assert "worked out again" not in state["message"]
    assert "BEING WORKED OUT" not in world.hold()["setups"]["totals"][0]["pnl"]
    views = state["holds"]
    start(world)
    world.go()
    assert world.hold(0)["setups"] == views[0]["setups"]


def test_a_stale_hold_without_a_token_stays(tmp_path):
    world = old_world(tmp_path)
    world.api.answers = [indmoney.FeedDown("No token.")] * 500
    start(world)
    world.go()
    assert closed_of(world, "REBSOLD") == ("stop", day(5).isoformat(), None) or (
        closed_of(world, "REBSOLD") == ("stop", day(5).isoformat(), "20"))
    assert row(world, "REBSOLD")["status"] == "CLOSED, OLDER RULE"


def test_the_older_app_refuses_the_new_file(tmp_path, monkeypatch):
    if not shutil.which("git"):
        pytest.skip("git is not there")
    shown = subprocess.run(
        ["git", "show", "d7322dc:scanner/paper.py"], cwd=ROOT, capture_output=True)
    if shown.returncode:
        pytest.skip("commit d7322dc is not there")
    old = types.ModuleType("paper_d7322dc")
    monkeypatch.setitem(sys.modules, old.__name__, old)
    exec(compile(shown.stdout.decode("utf-8"), old.__name__, "exec"), old.__dict__)
    world = start(old_world(tmp_path))
    with pytest.raises(ValueError):
        old.parse(world.saved())
