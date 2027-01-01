"""Review: a whole week through the app's own service and the real jobs, and the intraday updates
candle by candle against one calculation over the same prices.

The service (scanner.cup.app.Cup) decides itself which job runs when; `spawn` runs the real job
in this process with a fake NSE and the simulated clock, and INDmoney is FakeCandles. Nothing
here uses the internet or a real token.

The week (Thursday 2 July 2026 is a holiday):
  Mon 29 Jun  first start, books filled in; the cup of LIVE15 completes during the day
  Tue 30 Jun  15 MIN signal of LIVE15 in the morning, DAILY signal of CUPCO; app restarted at noon
  Wed 01 Jul  CUPCO bought; NSE's price file is not there before 21:00
  Fri 03 Jul  1:1 bonus of SPLITCO, which has an open trade on all three charts
  Mon 06 Jul  PC off
  Tue 07 Jul  PC off
  Wed 08 Jul  started at 10:00; RENCO is renamed RENNEW, with an open trade on all three charts
  Thu 09 Jul  a normal day
"""

from __future__ import annotations

import contextlib
import io
import json
import random
import shutil
from datetime import date, datetime, timedelta
from pathlib import Path

import pytest
from cup_helpers import (
    HANDLE, RIM, FakeCandles, FakeNse, Short, aggregate, bars, bonus, cup, history_candles, index_value,
    make_store, market, narrow, number, quarter_rows, quiet, rows, setup, signal_today,
    split_day, steady,
    weekdays,
)

from scanner import history, indmoney
from scanner.cup import cup_handle_rules as R
from scanner.cup import files, jobs
from scanner.cup.app import Cup
from scanner.cup.feed import CupFeed
from scanner.market import IST

TOKEN = "SECRET-token-4711"
HOLIDAY = date(2026, 7, 2)
BUY = (101.5, 103.0, 100.5, 102.0)
S = 314  # stored days before the week
W = 8  # trading days of the week
SPLIT_AT, RENAME_AT = S + 3, S + 6
SHORT = ("DAILY", "HOUR", "QUARTER")
BOOKS = [(v, c) for c in SHORT for v in files.VERSIONS]
IPO_FILES = ("paper/trades-1.json", "paper/activity.jsonl", "live/candles.json",
             "backtest/result.json", "event_candles/X.json", "nse_equity_list.csv")


def times(candles: list[tuple], factor: float) -> list[tuple]:
    return [tuple(round(x * factor, 2) for x in c) for c in candles]


def even(candles: list[tuple]) -> list[tuple]:
    """Even paise, so that a 1:1 bonus halves them exactly."""
    return [tuple(round(x * 50) / 50 for x in c) for c in candles]


def rising(count: int) -> list[tuple]:
    """Days that creep up: no stop and no close below the 100-candle average."""
    return [(p, round(p + .6, 2), round(p - .6, 2), round(p + .05, 2))
            for p in (round(103 + .1 * i, 2) for i in range(count))]


def week_days() -> list[date]:
    found = [d for d in weekdays(S + W + 1, date(2026, 7, 9)) if d != HOLIDAY]
    assert len(found) == S + W
    return found


def build_daily() -> tuple[dict, dict]:
    """symbol -> daily candles of all days (raw), and LIVE15's 15-minute candles of the week."""
    live15 = [narrow(cup())[-25:], signal_today()]
    live15 += [split_day(c) for c in narrow(quiet(W - 2))]
    stocks = {
        "CUPCO": times([(30.0, 30.3, 29.7, 30.0)] * 12, 1) + setup(BUY, *quiet(5)),
        "SPLITCO": even(setup(BUY, *rising(17))),
        "RENCO": times(setup(BUY, *rising(17)), 2),
        "LIVE15": [(30.0, 30.3, 29.7, 30.0)] * 54 + history_candles()
        + [aggregate(day) for day in live15],
    }
    stocks["SPLITCO"] = [c if i < SPLIT_AT else tuple(round(x / 2, 2) for x in c)
                         for i, c in enumerate(stocks["SPLITCO"])]
    for n in range(20):
        stocks[f"FLAT{n:02d}"] = steady(S + W, 40.0 + 3 * n)
    assert {len(c) for c in stocks.values()} == {S + W}
    return stocks, live15


def build_candles(stocks: dict, days: list[date]) -> tuple[dict, dict]:
    """The two candle stores up to the day before the week."""
    lead = setup()[RIM - 59:RIM]
    pattern = narrow(cup() + HANDLE)
    quarter, hour = {}, {}
    for name, factor in (("SPLITCO", 1), ("RENCO", 2)):
        round_ = even if name == "SPLITCO" else lambda found: found
        quarter[name] = bars(
            days[:S], round_(times(lead + pattern + narrow(quiet(47)), factor)), 15)
        hour[name] = bars(days[:S], round_(times(lead + pattern + narrow(quiet(51)), factor)), 60)
    others = {"LIVE15": bars(days[:S], (lead + narrow(cup()))[:-25], 15)}
    for name in stocks:
        if name not in ("SPLITCO", "RENCO", "LIVE15"):
            others[name] = bars(days[:S], [q for i in range(S - 6, S)
                                           for q in split_day(stocks[name][i])], 15)
    quarter.update(others)
    hour.update(R.hours(others))
    return quarter, hour


class Done:
    def __init__(self, code: int) -> None:
        self.code = code

    def poll(self) -> int:
        return self.code

    def kill(self) -> None:
        pass

    def wait(self, timeout=None) -> int:
        return self.code


class Week:
    def __init__(self, data: Path) -> None:
        self.data, self.folder = data, data / "cup"
        self.days = week_days()
        self.stocks, live15 = build_daily()
        quarter, hour = build_candles(self.stocks, self.days)
        first = {n: c[:S] for n, c in self.stocks.items()}
        make_store(self.folder, market(first, self.days[:S]), quarter=quarter, hour=hour)
        for name in IPO_FILES:
            (data / name).parent.mkdir(parents=True, exist_ok=True)
            (data / name).write_text(f"kept {name}\n", "utf-8")

        self.nse = FakeNse()
        charts: dict = {}
        for i in range(S, S + W):
            day = self.days[i]
            names = {"RENCO": "RENNEW"} if i >= RENAME_AT else {}
            prices = {names.get(n, n): c[i] for n, c in self.stocks.items()}
            previous = {names.get(n, n): c[i - 1][3] for n, c in self.stocks.items()}
            actions = [bonus("SPLITCO", day)] if i == SPLIT_AT else []
            self.nse.add(day, prices, previous, index_value(i), actions)
            for name, daily in self.stocks.items():
                quarters = live15[i - S] if name == "LIVE15" else split_day(daily[i])
                found = quarter_rows(day, quarters)
                for symbol in ([name] if name != "RENCO" else
                               ["RENNEW"] if i >= RENAME_AT else ["RENCO", "RENNEW"]):
                    charts.setdefault((symbol, "5minute"), []).extend(rows(day, quarters))
                    charts.setdefault((symbol, "15minute"), []).extend(found)
                    built = R.hours({symbol: bars([day], quarters, 15)})[symbol]
                    charts.setdefault((symbol, "60minute"), []).extend(
                        [int(t), *map(int, built[1][:, n])] for n, t in enumerate(built[0]))
        self.nse.renamed = [("RENCO", "RENNEW", self.days[RENAME_AT])]
        self.api = FakeCandles(list(self.stocks), charts)
        self.names = list(self.stocks)

        self.now = self.at(S, "07:55")
        self.late: dict[date, str] = {self.days[S + 2]: "21:00"}  # price file not before
        self.ran: list[tuple] = []  # (time, job, exit code, output)
        self.environments: list[dict] = []
        self.app = self.start()

    # ---------------------------------------------------------------- the fakes

    def at(self, i: int | date, hhmm: str) -> datetime:
        day = self.days[i] if isinstance(i, int) else i
        hour, minute = map(int, hhmm.split(":"))
        return datetime(day.year, day.month, day.day, hour, minute, 25, tzinfo=IST)

    def get(self, url: str) -> tuple[int, bytes]:
        """NSE publishes a day's price and index file at 18:30 of that day."""
        if "BhavCopy" in url or "ind_close_all" in url:
            if "BhavCopy" in url:
                day = datetime.strptime(url.split("_")[-3], "%Y%m%d").date()
                out = self.late.get(day, "18:30")
            else:
                day = datetime.strptime(url[-12:-4], "%d%m%Y").date()
                out = "18:30"
            if self.now < self.at(day, out).replace(second=0):
                return 404, b"<html>not yet</html>"
        return self.nse.get(url)

    def spawn(self, args: list[str], log: Path, env: dict) -> Done:
        self.environments.append(env)
        clock = lambda: self.now
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            if args[0] == "evening":
                code = jobs.evening(self.folder, clock, get=self.get, pack=self.data / "no-pack",
                                    holidays={HOLIDAY})
            elif args[0] == "morning":
                code = jobs.morning(self.folder, clock, get=self.get)
            elif args[0] == "update":
                code = jobs.update(self.folder, clock, int(args[2]), {HOLIDAY})
            else:
                code = jobs.backtest(self.folder, clock)
        log.write_text(out.getvalue(), encoding="utf-8")
        self.ran.append((self.now, args[0], code, out.getvalue()))
        return Done(code)

    def start(self) -> Cup:
        make = lambda folder, now, unknown: CupFeed(folder, now, fetch=self.api, token=TOKEN,
                                                    unknown=unknown)
        return Cup(self.data, lambda: self.now, {HOLIDAY}, self.spawn, make,
                   self.data / "no-pack")

    # ---------------------------------------------------------------- time

    def tick(self) -> None:
        for _ in range(12):
            before = len(self.ran)
            self.app.work()
            asked = 0
            while self.app.fetch() and asked < 300:
                asked += 1
            if len(self.ran) == before and not asked:
                break

    def live(self, day: int | date, start: str = "07:55", end: str = "23:35") -> None:
        """The PC is on from `start` to `end`: the app looks every 5 minutes."""
        self.now = self.at(day, start)
        if self.now.date() >= self.days[RENAME_AT] and "RENCO" in self.api.symbols:
            # INDmoney's list has the new symbol. The kept copy would be hours old by now, but its
            # age is measured by the real clock, so it is taken away here.
            self.api.symbols = ["RENNEW" if n == "RENCO" else n for n in self.names]
            (self.folder / indmoney.INSTRUMENTS_FILE).unlink(missing_ok=True)
        while self.now <= self.at(day, end):
            if day == S + 2:
                assert self.app.state() is not None
            self.tick()
            self.now += timedelta(minutes=5)

    def restart(self) -> None:
        self.app.close()
        self.app = self.start()

    # ---------------------------------------------------------------- what is there

    def json(self, name: str) -> dict:
        return files.read_json(self.folder / name)

    def state(self) -> dict:
        return history.load(files.store(self.folder))

    def book(self, version: str, chart: str, folder: Path | None = None) -> dict:
        return history.load(files.book(folder or self.folder, version, chart))

    def trades_of(self, version: str, chart: str, ident: str) -> list[dict]:
        return [r for r in self.book(version, chart)["trades"].values() if r["id"] == ident]

    def events(self) -> list[dict]:
        text = files.activity(self.folder).read_text(encoding="utf-8")
        return [json.loads(line) for line in text.splitlines()]


def run_week(data: Path) -> tuple[Week, dict]:
    week = Week(data)
    seen: dict = {}
    week.live(S)  # Monday: first start
    seen["monday"] = {b: week.book(*b) for b in BOOKS}
    week.live(S + 1, "07:55", "11:55")
    seen["tuesday noon"] = week.book("FINAL", "QUARTER")
    week.restart()  # in the middle of the day
    week.live(S + 1, "12:05")
    seen["tuesday"] = {b: week.book(*b) for b in BOOKS}
    week.live(S + 2, "07:55", "20:55")
    seen["file missing"] = (week.json("status.json"), week.state(), week.app.state())
    week.live(S + 2, "21:00")
    seen["file there"] = week.state()
    week.live(HOLIDAY)
    week.live(S + 3, "07:55", "12:00")
    seen["split morning"] = (week.json("status.json"), week.book("FINAL", "QUARTER"))
    week.live(S + 3, "12:05")
    seen["before off"] = {b: week.book(*b) for b in BOOKS}
    week.live(date(2026, 7, 4))
    week.live(date(2026, 7, 5))
    week.app.close()  # Monday and Tuesday the PC is off
    week.now = week.at(S + 6, "10:00")
    week.app = week.start()
    week.live(S + 6, "10:00")
    week.live(S + 7)
    week.app.close()
    return week, seen


@pytest.fixture(scope="module")
def week(tmp_path_factory):
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(indmoney, "SECONDS_BETWEEN_CALLS", 0.0)
        yield run_week(tmp_path_factory.mktemp("week") / "data")


@pytest.fixture(scope="module")
def fresh(week, tmp_path_factory):
    """Books, lists and accounts calculated once, new, over the prices the week ended with."""
    found = week[0]
    folder = tmp_path_factory.mktemp("fresh") / "data" / "cup"
    shutil.copytree(found.folder, folder, ignore=shutil.ignore_patterns(
        "books", "views", "activity.jsonl", "status.json", "quick-*", "new", "*.lock"))
    state = history.load(files.store(folder))
    state["quick"] = None
    history.save(files.store(folder), state)
    with contextlib.redirect_stdout(io.StringIO()):
        assert jobs.evening(folder, lambda: found.now, get=lambda url: (404, b""),
                            pack=folder / "none", holidays={HOLIDAY}) == 0
    return folder


def test_every_job_of_the_week_ended_well(week):
    failed = [(f"{when:%a %H:%M}", job, code, out[-600:])
              for when, job, code, out in week[0].ran if code != 0]
    assert failed == []
    assert {job for _, job, _, _ in week[0].ran} == {"morning", "evening", "update"}


def test_the_missing_file_holds_the_day_until_21_00(week):
    found, seen = week
    status, store, state = seen["file missing"]
    day = found.days[S + 2]
    assert status["waiting"] == f"EVENING UPDATE WAITING: NSE's price file of {day:%d %b %Y}"
    assert status["waiting"] in state["message"]  # the page says which one
    assert store["days_through"] == number(found.days[S + 1])
    assert state["charts"]["FINAL-DAILY"]["upto"] == f"{found.days[S + 1]:%d %b %Y}"
    assert seen["file there"]["days_through"] == number(day)


def test_all_days_are_stored_and_the_holiday_and_weekend_are_closed(week):
    found = week[0]
    state = found.state()
    assert state["days_through"] == state["candles_through"] == number(found.days[-1])
    assert {20260702, 20260704, 20260705} <= set(state["closed"])
    stored = R.load(found.folder / state["prices"])
    assert stored.days[S - 1:].tolist() == [number(d) for d in found.days[S - 1:]]


def test_signals_found_in_the_week_are_live_and_the_first_filling_is_rebuilt(week):
    found, seen = week
    (daily,) = found.trades_of("FINAL", "DAILY", "CUPCO")
    assert (daily["signal"], daily["buy"]) == (number(found.days[S + 1]), number(found.days[S + 2]))
    assert (daily["state"], daily["mark"]) == ("open", "LIVE")
    (short,) = found.trades_of("FINAL", "QUARTER", "LIVE15")
    tuesday = files.slots(number(found.days[S + 1]), 15)
    assert (short["signal"], short["buy"], short["price"]) == (tuesday[2], tuesday[3], 101.35)
    assert short["mark"] == "LIVE"
    # saved by the update right after the signal candle, before the next candle was over
    assert datetime.fromisoformat(short["saved_at"]) < found.at(S + 1, "10:15")
    for chart in SHORT:
        for name in ("SPLITCO", "RENCO"):
            assert [r["mark"] for r in found.trades_of("FINAL", chart, name)] == ["REBUILT"], (
                chart, name)
    # Once saved, the trade was the same after the restart at noon.
    noon = next(r for r in seen["tuesday noon"]["trades"].values() if r["id"] == "LIVE15")
    assert (noon["buy"], noon["price"], noon["saved_at"], noon["mark"]) == (
        short["buy"], short["price"], short["saved_at"], "LIVE")


def test_the_split_of_an_open_trade_on_all_three_charts(week):
    found, seen = week
    monday = seen["monday"]
    for chart in SHORT:
        (before,) = [r for r in monday[("FINAL", chart)]["trades"].values()
                     if r["id"] == "SPLITCO"]
        (after,) = found.trades_of("FINAL", chart, "SPLITCO")
        assert before["state"] == after["state"] == "open", chart
        assert after["price"] == pytest.approx(before["price"] / 2), chart
        assert after["stop"] == pytest.approx(before["stop"] / 2), chart
        assert after["line"] == pytest.approx(before["line"] / 2), chart
        assert after["shares"] == pytest.approx(before["shares"] * 2), chart
        assert (after["buy"], after["check"], after["split_check"]) == (before["buy"], "", ""), chart
        book = found.book("FINAL", chart)
        key = f"SPLITCO~{after['rim']}"
        assert book["account"]["held"][key] == pytest.approx(
            2 * monday[("FINAL", chart)]["account"]["held"][key]), chart
        of = f"FINAL|{book['chart']}|{key}"
        assert [e["kind"] for e in found.events() if e["of"] == of].count("split") == 1, chart


def test_on_the_split_day_the_stock_is_left_out_of_the_short_charts(week):
    status, book = week[1]["split morning"]
    assert any("SPLITCO (a split or bonus today)" in p for p in status["update_problems"])
    (trade,) = [r for r in book["trades"].values() if r["id"] == "SPLITCO"]
    assert trade["state"] == "open" and trade["sell"] is None


def test_the_renamed_stock_keeps_its_trades_and_gets_its_candles_back(week):
    found = week[0]
    for chart in SHORT:
        (trade,) = found.trades_of("FINAL", chart, "RENCO")
        assert (trade["symbol"], trade["state"], trade["check"]) == ("RENNEW", "open", ""), chart
        assert trade["last_at"] // (10_000 if chart != "DAILY" else 1) == number(found.days[-1])
    state = found.state()
    for key, per_day in (("quarter", 25), ("hour", 7)):
        candles = R.load_candles(found.folder / state[key])
        assert "RENCO" not in candles
        for name in ("RENNEW", "SPLITCO", "CUPCO", "LIVE15", "FLAT00"):
            have = candles[name][0]
            for i in range(S, S + W):  # every day of the week, none twice
                on_day = have[have // 10_000 == number(found.days[i])]
                assert len(on_day) == per_day, (key, name, found.days[i], len(on_day))
            assert len(set(have.tolist())) == len(have)


def test_no_check_prices_anywhere_after_the_week(week):
    found = week[0]
    said = [(v, c, k, r["check"] or r["split_check"]) for v, c in BOOKS
            for k, r in found.book(v, c)["trades"].items() if r["check"] or r["split_check"]]
    assert said == []
    status = found.json("status.json")
    assert [p for p in status["problems"] if "CHECK PRICES" in p] == []
    assert [e for e in found.events() if e["kind"] == "check"] == []


def test_nothing_is_doubled_in_the_activity(week):
    events = week[0].events()
    ids = [e["id"] for e in events]
    assert len(ids) == len(set(ids))
    once = {}
    for e in events:
        if e["kind"] in ("rim", "cup_complete", "signal", "bought", "sold", "stop", "target",
                         "split", "skipped", "ran_away", "second_close"):
            once[e["of"], e["kind"]] = once.get((e["of"], e["kind"]), 0) + 1
    assert {k: n for k, n in once.items() if n > 1} == {}
    for e in events:
        assert e["mark"] in ("LIVE", "REBUILT")


FIELDS = ("state", "why", "signal", "buy", "price", "stop", "target", "sell", "sold", "line",
          "shares", "due")


def split_while_held(record: dict) -> bool:
    return any("Split or bonus" in note for note in record["notes"])


def test_the_books_equal_a_new_calculation_over_the_same_prices(week, fresh):
    found = week[0]
    differences = []
    for v, c in BOOKS:
        kept, new = found.book(v, c)["trades"], found.book(v, c, fresh)["trades"]
        for key in sorted(set(kept) | set(new)):
            if key not in kept or key not in new:
                differences.append((v, c, key, "only in the week" if key in kept else "only new"))
                continue
            for name in FIELDS:
                a, b = kept[key][name], new[key][name]
                if name == "shares" and split_while_held(kept[key]):
                    # MD 6.4: the shares that were bought, divided by the factor.
                    b = 2 * (100_000 // (2 * new[key]["price"]))
                same = a == pytest.approx(b, abs=0.02) if isinstance(a, float) else a == b
                if not same:
                    differences.append((v, c, key, name, a, b))
    assert differences == []


def test_the_accounts_equal_a_new_calculation(week, fresh):
    found = week[0]
    for v, c in BOOKS:
        kept, new = found.book(v, c)["account"], found.book(v, c, fresh)["account"]
        # A new calculation buys after the split and may get one share more of the split stock
        # (floor of twice the number). The money that share costs is then cash here.
        records, cash, value = found.book(v, c)["trades"], new["cash"], new["value"]
        expected = dict(new["held"])
        for key, q in new["held"].items():
            if split_while_held(records[key]):
                expected[key] = 2 * (q // 2)
                more = q - expected[key]
                cash += more * records[key]["price"]
                value += more * (records[key]["price"] - records[key]["last"])
        assert kept["held"] == pytest.approx(expected), (v, c)
        assert kept["left"] == new["left"], (v, c)
        assert kept["cash"] == pytest.approx(cash, abs=0.05), (v, c)
        assert kept["value"] == pytest.approx(value, abs=0.05), (v, c)


def test_the_lists_equal_a_new_calculation(week, fresh):
    found = week[0]
    for v, c in BOOKS:
        kept = json.loads(files.view(found.folder, v, c, "live.json").read_text("utf-8"))
        new = json.loads(files.view(fresh, v, c, "live.json").read_text("utf-8"))
        assert [(t["title"], [r["key"] for r in t["rows"]]) for t in kept["tables"]] == [
            (t["title"], [r["key"] for r in t["rows"]]) for t in new["tables"]], (v, c)
        assert kept["head"] == new["head"], (v, c)


def test_the_cup_jobs_wrote_nothing_outside_their_folder(week):
    data = week[0].data
    found = {p.relative_to(data).as_posix(): p.read_text("utf-8")
             for p in data.rglob("*") if p.is_file() and p.relative_to(data).parts[0] != "cup"}
    assert found == {name: f"kept {name}\n" for name in IPO_FILES}


def test_the_token_is_nowhere_in_the_data_or_the_jobs(week):
    found = week[0]
    for path in found.data.rglob("*"):
        if path.is_file() and path.suffix != ".lock":
            assert TOKEN.encode() not in path.read_bytes(), path
    assert all(TOKEN not in out for _, _, _, out in found.ran)
    assert all(TOKEN not in json.dumps(env) for env in found.environments)
    assert found.api.urls  # it was used


# ---------------------------------------------------------------- candle by candle


def wild(seed: int) -> list[list[tuple]]:
    """A day with a signal and then prices that wander, and a second such day."""
    rng = random.Random(seed)

    def walk(count: int, price: float) -> list[tuple]:
        out = []
        for _ in range(count):
            close = round(min(112.0, max(94.0, price + rng.uniform(-1.6, 1.7))), 2)
            high = round(max(price, close) + rng.uniform(0, .6), 2)
            low = round(min(price, close) - rng.uniform(0, .6), 2)
            out.append((price, high, low, close))
            price = close
        return out

    at = rng.randrange(2, 12)
    start = signal_today(at)[: at + 1]
    first = start + walk(25 - len(start), start[-1][3])
    return [first, walk(25, first[-1][3])]


def small(tmp_path: Path, name: str, seed: int) -> Short:
    world = Short(tmp_path / name, wild(seed))
    assert world.run(RIM - 1) == 0
    return world


def outcome(world: Short) -> dict:
    """What has to be the same, whichever way the candles came in."""
    found = {}
    for v, c in BOOKS:
        book = world.book(v, c)
        found[v, c] = (
            {k: {n: (round(r[n], 4) if isinstance(r[n], float) else r[n]) for n in FIELDS}
             for k, r in book["trades"].items()},
            book["account"]["held"], book["account"]["left"],
            round(book["account"]["cash"], 2), round(book["account"]["value"], 2))
    return found


@pytest.mark.parametrize("seed", [1, 2, 3, 5, 8, 13, 21, 34])
def test_updates_candle_by_candle_equal_one_calculation_at_the_end(tmp_path, seed):
    slow, quick_ = small(tmp_path, "slow", seed), small(tmp_path, "quick", seed)
    for i in (RIM, RIM + 1):
        for slot in range(25):
            slow.file(i, slot + 1)
            assert slow.update(i, slot) == 0
        slow.file(i, complete=True)
        assert slow.run(i) == 0
        quick_.file(i, complete=True)  # only the evening sees the day
        assert quick_.run(i) == 0
    assert outcome(slow) == outcome(quick_)
    for v, c in BOOKS:
        assert [r["check"] for r in slow.book(v, c)["trades"].values() if r["check"]] == [], (v, c)
    assert [e for e in slow.events() if e["kind"] == "check"] == []
    ids = [e["id"] for e in slow.events()]
    assert len(ids) == len(set(ids))


def test_the_wild_days_really_buy_and_sell(tmp_path):
    """Else the comparison above would compare nothing."""
    states = []
    for seed in (1, 2, 3, 5, 8, 13, 21, 34):
        world = small(tmp_path, str(seed), seed)
        for i in (RIM, RIM + 1):
            world.file(i, complete=True)
            assert world.run(i) == 0
        states += [(r["state"], r["why"]) for v, c in BOOKS
                   for r in world.book(v, c)["trades"].values() if r["id"] == "CUPCO"]
    assert {"open", "closed"} <= {s for s, _ in states}, states
