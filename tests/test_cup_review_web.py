"""Review: the IPO scan beside the running cup service, the token, the app's job while another
runs, and hostile or damaged input to the server and the page."""

from __future__ import annotations

import copy
import json
import threading
import time
import urllib.parse
from datetime import datetime

import pytest
from cup_helpers import (
    RIM, SIGNAL, FakeCandles, Short, World, number, quiet, rows, setup, signal_today, steady,
)

from helpers import day as ipo_day
from scanner import indmoney
from scanner.cup import files
from scanner.cup.app import Cup
from scanner.cup.feed import CupFeed
from scanner.indmoney import Limiter
from scanner.market import IST
from test_backtest_web import ask
from test_cup_page import CUP, choose, needs_node, page, run, switch, view  # noqa: F401
from test_cup_web import Made
from test_indmoney import FakeApi
from test_live import Live, charts
from test_web import serve  # noqa: F401  (a fixture)

TOKEN = "eyJhbGciOiJIUzI1NiJ9.very-secret-token.4711"


def at(day, hhmmss: str) -> datetime:
    return datetime(day.year, day.month, day.day, *map(int, hhmmss.split(":")), tzinfo=IST)


def service(data, now: list, api, token: str = "t", spawn=lambda *a: None) -> Cup:
    make = lambda folder, moment, unknown: CupFeed(folder, moment, fetch=api, token=token,
                                                   unknown=unknown)
    return Cup(data, lambda: now[0], set(), spawn, make, data / "no-pack")


# ---------------------------------------------------------------- the IPO strategy beside it


def ipo_scan(folder) -> tuple[list, list]:
    """(the requests, what was found) of one live IPO scan."""
    api = FakeApi(charts())
    live = Live(folder, api)
    with indmoney.LIMITER.live_scan():
        matches, problems, ended, _ = live.scan(at(ipo_day(10), "12:15:00"))
    return api.urls, [repr(matches), repr(problems), repr(sorted(ended.items()))]


def test_an_ipo_scan_with_the_cup_service_running_is_as_without_it(tmp_path, monkeypatch):
    monkeypatch.setattr(indmoney, "LIMITER", Limiter())
    monkeypatch.setattr(indmoney, "SECONDS_BETWEEN_CALLS", 0.02)
    alone = ipo_scan(tmp_path / "alone")
    assert len(alone[0]) > 1

    world = Short(tmp_path / "cup-world", [signal_today()])
    assert world.run(RIM - 1) == 0
    names = [f"S{i:03d}" for i in range(400)]  # 80 requests in a round
    wanted = world.json("wanted.json")
    files.write(files.wanted(world.folder), files.dump({**wanted, "symbols": names}))
    api = FakeCandles(names)
    cup = service(world.data, [at(world.today, "12:15:20")], api)
    thread = threading.Thread(target=cup.fetch_forever, daemon=True)
    thread.start()
    try:
        for _ in range(500):
            if len(api.urls) > 3:
                break
            time.sleep(0.01)
        assert len(api.urls) > 3, "the round has started"
        before = len(api.urls)
        beside = ipo_scan(tmp_path / "beside")
        during = len(api.urls) - before
    finally:
        cup.close()
        thread.join(10)
    assert beside == alone
    assert during <= 1, f"{during} chart requests went while the IPO scan ran"


# ---------------------------------------------------------------- the token


def echo(kind: str):
    """INDmoney that repeats the token in what it answers."""
    good = FakeCandles(["CUPCO", "AAA", "BBB"])

    def answer(url: str, token: str):
        if "/market/instruments" in url:
            return good(url, token)
        if kind == "refused":
            return 401, json.dumps({"message": f"token {token} expired"}).encode()
        if kind == "server":
            return 500, f"<html>Authorization: {token}</html>".encode()
        if kind == "failure":
            return 200, json.dumps({"success": False, "status": "error",
                                    "message": f"bad {token}"}).encode()
        return 200, f"not json {token}".encode()

    return answer


@pytest.mark.parametrize("kind", ["refused", "server", "failure", "garbage"])
def test_the_token_is_in_no_file_and_no_answer(tmp_path, monkeypatch, kind):
    monkeypatch.setattr(indmoney, "SECONDS_BETWEEN_CALLS", 0.0)
    monkeypatch.setattr(indmoney.clock, "sleep", lambda seconds: None)
    monkeypatch.setenv(indmoney.TOKEN_NAME, TOKEN)
    world = Short(tmp_path, [signal_today()])
    assert world.run(RIM - 1) == 0
    seen = {}

    def spawn(args, log, env):
        seen.update(env)
        raise OSError("no process")

    now = [at(world.today, "12:15:20")]
    cup = service(tmp_path, now, echo(kind), TOKEN, spawn)
    for _ in range(10):
        cup.fetch()
    cup.work()
    cup.state()
    cup.now("FINAL", "DAILY")
    cup.quotes()
    answers = [cup.state(), cup.now("FINAL", "DAILY")]
    for key in world.book("FINAL", "QUARTER")["trades"]:
        answers.append(cup.details("FINAL", "QUARTER", "paper", key))
    cup.close()
    assert indmoney.TOKEN_NAME not in seen and TOKEN not in json.dumps(seen)
    assert "very-secret" not in json.dumps(answers)
    for path in tmp_path.rglob("*"):
        if path.is_file() and path.suffix != ".lock":
            assert b"very-secret" not in path.read_bytes(), path


# ---------------------------------------------------------------- one job at a time


class Running:
    def __init__(self) -> None:
        self.code = None

    def poll(self):
        return self.code


def test_a_round_that_ends_while_the_evening_job_runs_waits_for_it(tmp_path, monkeypatch):
    monkeypatch.setattr(indmoney, "SECONDS_BETWEEN_CALLS", 0.0)
    world = Short(tmp_path, [signal_today()])
    assert world.run(RIM - 1) == 0
    api = FakeCandles(list(world.stocks), {
        (n, "15minute"): rows(world.today, world.quarters(n, RIM)) for n in world.stocks})
    started = []

    def spawn(args, log, env):
        started.append((args[0], Running()))
        return started[-1][1]

    files.write(files.ex_today(world.folder), files.dump(
        {"day": number(world.today), "symbols": {}}))
    now = [at(world.today, "12:15:20")]
    cup = service(tmp_path, now, api, spawn=spawn)
    cup.work()
    assert [name for name, _ in started] == ["evening"]  # at every start
    while cup.fetch():
        pass
    cup.work()
    assert len(started) == 1  # the round is done, and waits
    started[0][1].code = 0
    cup.work()
    assert [name for name, _ in started] == ["evening", "update"]
    started[-1][1].code = 3  # another process holds the lock: the update is not lost
    cup.work()
    now[0] = at(world.today, "12:15:31")
    cup.work()
    assert [name for name, _ in started] == ["evening", "update", "update"]
    started[-1][1].code = 0
    cup.work()
    cup.close()


# ---------------------------------------------------------------- hostile names and damaged files


def get(server, path: str):
    return ask(server, path, "GET")


def test_a_symbol_with_an_ampersand_from_the_job_to_the_page(tmp_path, serve):  # noqa: F811
    stocks = {"M&M": setup((101.5, 103.0, 100.5, 102.0), *quiet(1))}
    length = len(stocks["M&M"])
    stocks |= {"BAJAJ-AUTO": steady(length), "BBB": steady(length, 70.0)}
    world = World(tmp_path / "data", stocks, SIGNAL)
    for i in (SIGNAL - 1, SIGNAL, SIGNAL + 1):
        assert world.run(i) == 0
    trade = world.trade()
    assert (trade["symbol"], trade["state"]) == ("M&M", "open")
    cup = service(tmp_path / "data", [world.clock(SIGNAL + 1, "21:00")], None)
    key = f"M&M~{trade['rim']}"
    made = cup.details("FINAL", "DAILY", "paper", key)
    assert made["symbol"] == "M&M" and made["activity"]
    made_web = Made.monitor(type("Holder", (), {"cup": cup})())
    server = serve(made_web)
    response, body = get(server, "/api/cup/details/FINAL/DAILY/paper/"
                         + urllib.parse.quote(key, safe=""))
    assert response.status == 200 and json.loads(body)["symbol"] == "M&M"
    cup.close()


GARBAGE = [b"", b"{", b"\xff\xfe\x00garbage", b"[1, 2]", b"null", b'{"rows": {"x~1": {"sym']


def test_damaged_files_never_break_the_server(tmp_path, serve):  # noqa: F811
    made = Made(tmp_path)
    server = serve(made.monitor())
    folder = made.world.folder
    names = ["views/final-daily-live.json", "views/final-daily-details.jsonl",
             "views/final-daily-backtest-details.jsonl", "views/final-daily-levels.json",
             "views/final-daily-backtest.csv", "views/summary.json", "status.json", "wanted.json",
             "activity.jsonl"]
    wrong = []
    for name in names:
        path = folder / name
        kept = path.read_bytes() if path.exists() else None
        for garbage in [*GARBAGE, None]:
            if garbage is None:
                path.unlink(missing_ok=True)
            else:
                path.write_bytes(garbage)
            made.cup.quotes()
            for address in made.paths():
                status = get(server, address)[0].status
                if status not in (200, 404) or (address == "/api/cup/state" and status != 200):
                    wrong.append((name, garbage, address, status))
        if kept is not None:
            path.write_bytes(kept)
    made.cup.close()
    assert wrong == []


@needs_node
def test_two_switches_pressed_quickly_with_slow_answers(page):  # noqa: F811
    served = copy.deepcopy(page[1])
    names = {("FINAL", "DAILY"): "FD", ("RAW", "DAILY"): "RD", ("RAW", "QUARTER"): "RQ"}
    stamps = served["/api/cup/state"]["charts"]
    for (version, chart), name in names.items():
        served[view(version, "live", chart)] = {
            **page[1][view("FINAL", "live")], "head": f"HEAD {name}"}
        stamps[f"{version}-{chart}"] = {**stamps["FINAL-DAILY"], "live": name}
    held = [view(version, "live", chart) for version, chart in names]
    steps = [*[["hold", address] for address in held], choose(1), switch("RAW"),
             switch(chart="QUARTER"), ["release", held[1]], ["look", "one"], ["release", held[2]],
             ["look", "two"], ["release", held[0]], ["look", "three"], switch("FINAL"),
             switch(chart="DAILY"), ["look", "back"]]
    seen = run(page, steps, served)
    assert seen["one"]["head"] == "" and seen["one"]["table"] == "Loading."
    assert seen["two"]["head"] == "HEAD RQ"
    assert seen["three"]["head"] == "HEAD RQ"  # the oldest answer came last
    assert seen["three"]["version"] == ["RAW PLAN, NO STOP"]
    assert seen["back"]["head"] == "HEAD FD"
    assert seen["back"]["foreign"] == 0
