"""Cases found by testing stop at +12% and the activity list, where the page says what is wrong
or old. Each test states what the page should say."""

import json
from dataclasses import replace
from decimal import Decimal

import pytest

from helpers import D1, H1, M15, at, below, company, d1, day, h1, m15, run
from scanner import activity, history, indmoney, ipo_breakout, report, web
from scanner.__main__ import main
from scanner.market import TradingCalendar, build_candle_set
from test_activity import told
from test_activity_web import needs_node, page
from test_paper import World, bought, candles, match, rescale
from test_stop_12 import BOOKS, files, old_world, start


@pytest.fixture(autouse=True)
def no_waiting(monkeypatch):
    monkeypatch.setattr(indmoney.clock, "sleep", lambda seconds: None)


def monitor_of(world):
    return web.Monitor(
        world.inputs, None, "x", 60, set(), lambda: world.now, lambda: world.now, None, world.paper)


def rule(answer, name, hold=0):
    return next(r for r in answer["holds"][hold]["exit"] if r["rule"] == name)


@needs_node
def test_a_row_open_only_in_the_longer_hold_is_refreshed(tmp_path):
    """The shorter hold is sold, the longer one runs on: PORTFOLIO, LONGER HOLD."""
    world = bought(tmp_path, (100, 113, 99, 112), (112, 126, 111, 125), (125, 151, 124, 150))
    made = monitor_of(world)
    state = made.state()
    assert [r["symbol"] for r in state["papers"][0]["holds"][1]["portfolio"]["rows"]] == ["TEST"]
    path = "/api/activity/1/paper/TEST"
    seen = page(
        state, activity={path: made.activity(1, "paper", "TEST")}, longer={"row": "1 TEST"})
    assert seen["opened"].count(path) == 1
    assert seen["refreshed"].count(path) == 3  # asked again after each of the two good answers


def test_a_raise_at_the_switch_is_not_told_as_reached_on_a_day_that_did_not_reach_it(tmp_path):
    """+15% on day 3 under the old rule. The new rule raises the stop on day 8, whose high is
    111: the price did not reach +12% (112) that day."""
    quiet = (110, 111, 108, 110)
    run_up = (101, 115, 100, 114)
    days = {"LIVEHIGH": [100, run_up, quiet, quiet, quiet, quiet, quiet, quiet]}
    world = start(old_world(tmp_path, days=days))
    world.go()
    world.go(at(9, "09:05"))
    answer = told(world, "LIVEHIGH")
    raised = next(x for x in answer["holds"][0]["activity"] if x["key"].startswith("raise "))
    assert not (raised["when"].startswith(f"{day(8):%d %b %Y}") and "+12% reached" in raised["what"]), (
        raised)


def test_a_trade_sold_by_an_older_version_gets_no_invented_exit_figures(tmp_path):
    """Both profits were booked under the old program, which saved the sales only."""
    world = bought(tmp_path, (101, 126, 101, 125), (125, 151, 124, 150))
    world.go(at(4, "09:05"))  # the sale is final and saved
    saved = world.saved()
    assert "Shorter hold" in saved["trades"]["TEST"]["closed"]
    saved["version"] = 1
    for trade in saved["trades"].values():
        for key in ("raises", "story", "diary"):
            del trade[key]
        for closed in trade["closed"].values():
            del closed["raise_at"], closed["events"]
    history.save(world.path(), saved)
    world.restart()
    world.round()
    world.go()
    answer = told(world)
    assert rule(answer, "Second profit")["state"] == "done"
    moved = rule(answer, "Stop moves up")
    trail = rule(answer, "Trail")
    assert moved["state_text"] != "Not reached", moved  # the price was 50% above the buy
    assert "highest high of 100.00" not in trail["text"], trail  # that is only the buy price
    assert "+20%" not in moved["text"], moved  # the shorter hold


def test_the_split_line_gives_the_shares_that_were_held(tmp_path):
    """Longer hold: 1,000 bought, 333 sold, 667 held when a 1:1 bonus comes."""
    world = bought(tmp_path, 100, (100, 126, 99, 120))
    rescale(world.api, "TEST", Decimal("0.5"))
    world.api.charts[("TEST", D1)].append(d1(4, 60, 61, 59, 60))
    world.go(at(5, "08:00"))
    answer = told(world)
    assert "666 shares" in next(
        x["what"] for x in answer["holds"][1]["activity"] if x["key"].startswith("sale "))
    line = next(x for x in answer["holds"][1]["activity"] if x["key"].startswith("split "))
    assert "shares 667 to 1,334" in line["means"], line["means"]


def test_waiting_gives_the_real_lowest_price():
    """The 15-minute chart closes above the high at once and is finished. The price then falls
    to 975, which the ENTRY line must not report as 985."""
    lst = [
        m15(1, "09:15", 990, 1000, 985, 990), *below(1, "09:30", 24, 985, 995),
        m15(2, "09:15", 999, 1003, 994, 1002), m15(2, "09:30", 1002, 1002, 975, 980),
    ]
    hours = [h1(1, "09:15", 990, 1000, 985, 990), h1(1, "10:15", 990, 995, 985, 990)]
    daily = [d1(1, 990, 1000, 985, 990)]
    now = at(2, "09:45")
    found, _ = run(now, m15=lst, h1=hours, d1=daily)
    assert found is None
    raw = {M15: lst, H1: hours, D1: daily}
    calendar = TradingCalendar(set(), {day(1), day(2)})
    story = ipo_breakout.story(company(), build_candle_set(raw, now), calendar, now)
    text = activity.waiting(None, story, 2)[0]
    assert "Lowest so far 975.00" in text, text


def test_a_late_signal_whose_stop_was_hit_today_does_not_show_an_untouched_stop(tmp_path):
    late = replace(match("LATE", n=4, breakout_day=11), stop_hit_at=at(5, "10:00"),
                   stop_loss=Decimal(90))
    world = World(tmp_path, candles(100), at(5, "11:00"))
    read = {D1: [d1(4, 100, 105, 99, 102)], M15: [m15(5, "10:00", 95, 96, 89, 92)], H1: []}
    scan = report.Scan(world.now, None, [late], [], True, "", {}, {"LATE": read})
    made = web.Monitor(
        world.inputs, lambda inputs: scan, "x", 60, set(), lambda: world.now, lambda: world.now)
    made.run_round()
    answer = made.activity(1, "live", "LATE")
    said = json.dumps(answer)
    print(said)
    assert "Stop loss already hit" in said or "Stop touched" in said, rule(answer, "Stop now")


def test_a_second_start_at_the_same_moment_changes_nothing(tmp_path, monkeypatch, capsys):
    """Both starts find the port free; this one then loses it to the other."""
    world = old_world(tmp_path)
    before = files(world.folder)
    answers = iter(["", "scanner"])
    monkeypatch.setattr(web, "in_use", lambda port: next(answers))

    def taken(*args):
        raise OSError("in use")

    monkeypatch.setattr(web, "make_server", taken)
    assert main(["--live", "--web", "8765", "--data-dir", str(world.folder)]) in (0, None)
    assert "already running at http://127.0.0.1:8765/" in capsys.readouterr().out
    assert files(world.folder) == before


def test_a_time_is_not_given_when_earlier_15_minute_candles_are_missing():
    """The stop of 101 was raised at a level of 112. The day has its candles only from 14:00, so
    nobody knows whether 112 was reached before that."""
    from scanner.market import Event

    event = Event("raise", day(3), price=Decimal(112), high=Decimal(115), low=Decimal(100))
    later = [(at(3, "14:00"), Decimal(115), Decimal(111)),
             (at(3, "14:15"), Decimal(113), Decimal(110))]
    assert activity.time_of(event, later, None) is None
