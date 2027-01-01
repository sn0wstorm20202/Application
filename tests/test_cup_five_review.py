"""Review of 5 MIN, against the version before it (commit 44c906d, read with `git show`).

1. A whole week through the app's own service and the real jobs. The previous version installs
   itself and runs Monday, Tuesday and Wednesday until noon; then the new version takes over the
   same folder. A control run does the whole week with the previous version on the same prices.
2. Random markets: updates after every 5-minute candle give the 15 MIN and 1 HOUR books of the
   previous version with its 15-minute candles, and 5 MIN equals one calculation in the evening.

The week (Thursday 2 July 2026 is a holiday):
  Fri 26 Jun  the pack ends here, also its 5-minute candles
  Mon 29 Jun  previous version: setup from the pack, trades
  Tue 30 Jun  previous version: the stores are now two days ahead of the 5-minute candles
  Wed 01 Jul  previous version until 12:00; new version from 12:05, without a token until 13:00,
              restarted at 14:00
  Fri 03 Jul  1:1 bonus of SPLITCO
  Mon, Tue    PC off
  Wed 08 Jul  RENCO is renamed RENNEW
  Thu 09 Jul  a normal day

Needs git and the commit of the previous version; no internet, no token.
"""

from __future__ import annotations

import contextlib
import io
import json
import pickle
import random
import shutil
import subprocess
import sys
import urllib.parse
from datetime import date, datetime, timedelta
from pathlib import Path

import numpy as np
import pytest
from cup_helpers import (
    HANDLE, RIM, Short, aggregate, bars, bonus, cup, day_file, fives, five_rows, index_value,
    market, narrow, number, quarter_rows, rows, setup, signal_today, split_day,
)
from test_cup_review_week import (
    HOLIDAY, RENAME_AT, SPLIT_AT, S, W, build_candles, build_daily, even, times, week_days,
)

from scanner import history
from scanner.cup import cup_handle_rules as R
from scanner.cup import files, jobs, store
from scanner.cup.five_minute import together
from scanner.market import IST

ROOT = Path(__file__).resolve().parent.parent
DRIVER = Path(__file__).with_name("cup_five_driver.py")
BEFORE = "44c906d"  # the last version without 5 MIN
PACK_END = S - 1  # the row of the last day of the pack
OLD_BOOKS = [(v, c) for c in ("DAILY", "HOUR", "QUARTER") for v in files.VERSIONS]
FIELDS = ("state", "why", "signal", "buy", "price", "stop", "target", "sell", "sold", "line",
          "shares", "due")


def git(*args: str) -> bytes:
    return subprocess.run(["git", "-C", str(ROOT), *args], check=True, capture_output=True).stdout


@pytest.fixture(scope="module")
def previous(tmp_path_factory) -> Path:
    """The previous version's scanner/ and test helpers in a folder of their own."""
    if not shutil.which("git"):
        pytest.skip("git is needed")
    try:
        names = git("ls-tree", "-r", "--name-only", BEFORE, "--", "scanner",
                    "tests/cup_helpers.py").decode().splitlines()
    except subprocess.CalledProcessError:
        pytest.skip(f"the commit {BEFORE} is not here")
    folder = tmp_path_factory.mktemp("previous")
    for name in names:
        path = folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(git("show", f"{BEFORE}:{name}"))
    return folder


def run_code(code: Path, job: dict, work: Path) -> dict:
    work.mkdir(parents=True, exist_ok=True)
    job = job | {"result": str(work / "result.pickle")}
    (work / "job.pickle").write_bytes(pickle.dumps(job))
    found = subprocess.run(
        [sys.executable, "-X", "utf8", str(DRIVER), str(code), str(work / "job.pickle")],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=900)
    assert found.returncode == 0, found.stderr[-4000:]
    return pickle.loads((work / "result.pickle").read_bytes())


def read(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def book(folder: Path, version: str, chart: str) -> dict:
    return history.load(files.book(folder, version, chart))


def events(folder: Path) -> list[dict]:
    return [json.loads(x) for x in files.activity(folder).read_text("utf-8").splitlines()]


# ---------------------------------------------------------------- 1. the week


def rising_fives(count: int, factor: float) -> list[tuple]:
    """5-minute candles that creep up, so that no close is below the 100-candle average."""
    out, last = [], 101.3
    for i in range(count):
        close = round(101.3 + 1.6 * (i + 1) / count, 2)
        out.append((last, round(close + .05, 2), round(last - .05, 2), close))
        last = close
    return even(times(out, factor))


def week_data(root: Path) -> dict:
    days = week_days()
    daily, live15 = build_daily()
    quarter, hour = build_candles(daily, days)
    # The 5-minute candles of the pack: each 15-minute one as three. The two stocks with trades
    # get a tail that keeps their FINAL trades on 5 MIN open into the week.
    pattern = setup()[RIM - 59:RIM] + narrow(cup() + HANDLE)
    five = {}
    for name, (t, p) in quarter.items():
        candles = [tuple(x / 100 for x in p[:, n]) for n in range(p.shape[1])]
        made = fives(candles)
        if name in ("SPLITCO", "RENCO"):
            factor = 2 if name == "RENCO" else 1
            lead = fives(times(pattern, factor))
            if name == "SPLITCO":
                lead = even(lead)
            made = lead + rising_fives(len(made) - len(lead), factor)
        five[name] = bars(days[:S], made, 5)

    pack = root / "pack"
    (pack / store.PRICES_FOLDER).mkdir(parents=True)
    first = {n: c[:S] for n, c in daily.items()}
    R.save(market(first, days[:S]), pack / store.PRICES_FOLDER / "all.npz")
    for key, found in (("quarter", quarter), ("hour", hour), ("five", five)):
        R.save_candles(found, pack / store.CANDLE_FOLDERS[key])
    (pack / store.NSE_FOLDER).mkdir()

    nse, charts, truth = {}, {}, {}

    def add(symbol: str, interval: str, found: list) -> None:
        charts.setdefault((symbol, interval), []).extend(found)

    for name in daily:  # the pack's last day, for a history that asks from there on
        t, p = five[name]
        last = [[int(x), *map(int, p[:, n])] for n, x in enumerate(t)
                if x // 10000 == number(days[PACK_END])]
        add(name, "5minute", last)
        if name == "RENCO":
            add("RENNEW", "5minute", last)
    for i in range(S, S + W):
        day = days[i]
        renamed = {"RENCO": "RENNEW"} if i >= RENAME_AT else {}
        nse[day] = {
            "prices": {renamed.get(n, n): c[i] for n, c in daily.items()},
            "previous": {renamed.get(n, n): c[i - 1][3] for n, c in daily.items()},
            "index": index_value(i),
            "actions": [bonus("SPLITCO", day)] if i == SPLIT_AT else []}
        for name, candles in daily.items():
            quarters = live15[i - S] if name == "LIVE15" else split_day(candles[i])
            hours_ = R.hours({name: bars([day], quarters, 15)})[name]
            symbols = ([name] if name != "RENCO" else
                       ["RENNEW"] if i >= RENAME_AT else ["RENCO", "RENNEW"])
            for symbol in symbols:
                add(symbol, "5minute", rows(day, quarters))
                add(symbol, "15minute", quarter_rows(day, quarters))
                add(symbol, "60minute", [[int(t), *map(int, hours_[1][:, n])]
                                         for n, t in enumerate(hours_[0])])
    # What the 5-minute store must hold at the end: everything, adjusted and under today's name.
    for name, (t, p) in five.items():
        symbol = "RENNEW" if name == "RENCO" else name
        week_rows = [r for r in charts[(symbol, "5minute")]
                     if r[0] // 10000 > number(days[PACK_END])]
        all_t = np.concatenate([t, np.array([r[0] for r in week_rows], np.int64)])
        all_p = np.concatenate([p, np.array([r[1:5] for r in week_rows], np.int64).T], axis=1)
        if name == "SPLITCO":
            before = all_t // 10000 < number(days[SPLIT_AT])
            all_p = all_p.copy()
            all_p[:, before] = all_p[:, before] // 2
        truth[symbol] = all_t, all_p
    return {"days": days, "daily": daily, "nse": nse, "charts": charts, "pack": pack,
            "truth": truth, "names": list(daily),
            "renamed": [("RENCO", "RENNEW", days[RENAME_AT])]}


def job_of(data: dict, folder: Path, ops: list) -> dict:
    return {"mode": "week", "data": str(folder), "pack": str(data["pack"]),
            "pack_through": number(data["days"][PACK_END]), "nse": data["nse"],
            "renamed": data["renamed"], "charts": data["charts"], "names": data["names"],
            "holidays": {HOLIDAY}, "days": data["days"],
            "rename": ("RENCO", "RENNEW", RENAME_AT), "ops": ops}


def later(days: list) -> list:
    """Friday to the end, the same in both runs."""
    return [("live", HOLIDAY, "07:55", "23:35"), ("live", S + 3, "07:55", "23:35"),
            ("live", date(2026, 7, 4), "07:55", "23:35"),
            ("live", date(2026, 7, 5), "07:55", "23:35"), ("close",),  # Mon, Tue: PC off
            ("live", S + 6, "10:00", "23:35"), ("live", S + 7, "07:55", "23:35")]


@pytest.fixture(scope="module")
def week(previous, tmp_path_factory):
    root = tmp_path_factory.mktemp("five-week")
    data = week_data(root)
    first = [("live", S, "07:55", "23:35"), ("live", S + 1, "07:55", "23:35")]
    control_ops = first + [
        ("live", S + 2, "07:55", "12:00"), ("close",), ("refuse", True),
        ("live", S + 2, "12:05", "12:55"), ("refuse", False),
        ("live", S + 2, "13:00", "13:55"), ("close",),
        ("live", S + 2, "14:05", "23:35")] + later(data["days"])
    control = run_code(previous, job_of(data, root / "control", control_ops), root / "w-control")

    folder = root / "data"
    half1 = run_code(previous, job_of(data, folder, first + [
        ("live", S + 2, "07:55", "12:00"), ("look", "before"), ("close",)]), root / "w-first")
    at_switch = {name: (folder / "cup" / name).read_bytes()
                 for name in (f"books/{files.slug(v, c)}.json" for v, c in OLD_BOOKS)
                 if (folder / "cup" / name).exists()}
    new_ops = [
        ("refuse", True), ("live", S + 2, "12:05", "12:55"), ("look", "no token"),
        ("refuse", False), ("live", S + 2, "13:00", "13:00"), ("look", "caught up"),
        ("live", S + 2, "13:05", "13:55"), ("close",),
        ("live", S + 2, "14:05", "23:35"), ("look", "wednesday")] + later(data["days"]) + [
        ("look", "end")]
    half2 = run_code(ROOT, job_of(data, folder, new_ops), root / "w-second")
    return {"data": data, "folder": folder / "cup", "control": root / "control" / "cup",
            "ran": {"control": control["ran"], "first": half1["ran"], "second": half2["ran"]},
            "seen": half1["seen"] | half2["seen"], "urls": half2["urls"],
            "first_urls": half1["urls"], "at_switch": at_switch, "root": root}


def test_every_job_of_both_runs_ended_well(week):
    failed = [(run, at_, args, code, out[-600:]) for run, ran in week["ran"].items()
              for at_, args, code, out in ran if code != 0]
    assert failed == []


def test_the_installation_at_the_switch_is_the_previous_one(week):
    """Else the test proves nothing: the old layout, 15-minute day files, stores two days ahead."""
    seen = week["seen"]["before"]
    days = week["data"]["days"]
    assert "five" not in seen["store"] and seen["fives"] == []
    assert seen["store"]["candles_through"] == number(days[S + 1])  # two days after the pack
    assert seen["new"] and set(seen["new"].values()) == {None}  # written without "minutes"
    assert not any("/5minute" in u for u in week["first_urls"])


def test_the_new_version_asks_only_5_minute_candles_but_for_a_history(week):
    """Every request of the new version is for `5minute`, but for the histories of the renamed
    stock, which lacks the days that the PC was off."""
    urls = [urllib.parse.urlsplit(u) for u in week["urls"] if "/historical/" in u]
    other = [u for u in urls if not u.path.endswith("/5minute")]
    renamed = f"NSE_{week['data']['names'].index('RENCO') + 1}"
    assert {dict(urllib.parse.parse_qsl(u.query))["scrip-codes"] for u in other} <= {renamed}
    assert len(other) <= 2 and len(urls) > 500


def test_without_a_token_during_the_catch_up(week):
    seen = week["seen"]["no token"]
    state = seen["state"]
    assert seen["fives"] == [] and seen["store"]["five"]
    assert state["charts"]["FINAL-FIVE"]["note"].startswith(
        "5 MIN is being set up: the 5-minute candles after 31 December 2026 are being asked for, "
        f"{len(week['data']['names'])} stock(s)")
    assert state["message"].count("INDmoney token") == 1
    assert not any("no candles up to date" in p for p in state["problems"])
    assert state["charts"]["FINAL-QUARTER"]["upto"] and state["charts"]["FINAL-HOUR"]["upto"]


def test_the_catch_up_ends_as_soon_as_the_token_is_there(week):
    seen = week["seen"]["caught up"]
    assert seen["fives"] == ["final-five.json", "raw-five.json"]
    assert seen["store"]["five_ready"] and seen["wanted"]["history"] == {}
    assert seen["state"]["charts"]["FINAL-FIVE"]["note"] == ""


def test_the_5_minute_candles_are_whole_adjusted_and_renamed(week):
    state = history.load(files.store(week["folder"]))
    stored = R.load_candles(week["folder"] / state["five"])
    truth = week["data"]["truth"]
    assert set(stored) == set(truth)
    for symbol, (t, p) in truth.items():
        assert stored[symbol][0].tolist() == t.tolist(), symbol
        assert np.array_equal(stored[symbol][1], p), symbol


def test_daily_hour_and_quarter_equal_the_previous_version(week):
    """Same prices, previous version all week against previous then new: same trades with the same
    marks, accounts, lists and watched lines."""
    new, old = week["folder"], week["control"]
    different = []
    for v, c in OLD_BOOKS:
        a, b = book(new, v, c), book(old, v, c)
        if set(a["trades"]) != set(b["trades"]):
            different.append((v, c, "lines", set(a["trades"]) ^ set(b["trades"])))
            continue
        for key, rec in a["trades"].items():
            for name in (*FIELDS, "mark", "check", "split_check", "notes"):
                if rec[name] != b["trades"][key][name]:
                    different.append((v, c, key, name, rec[name], b["trades"][key][name]))
        for name in ("cash", "value", "held", "left", "taken"):
            if a["account"][name] != b["account"][name]:
                different.append((v, c, "account", name, a["account"][name], b["account"][name]))
        for view in ("live", "setups", "portfolio"):
            x, y = (read(files.view(f, v, c, f"{view}.json")) for f in (new, old))
            if x != y:
                different.append((v, c, view))
    assert different == []
    assert any(book(new, v, c)["trades"] for v, c in OLD_BOOKS if c == "QUARTER")


def test_the_activity_of_the_other_charts_equals_the_previous_version(week):
    def of(folder: Path) -> set:
        return {(e["of"], e["kind"], e["at"], e["price"], e["text"], e["mark"])
                for e in events(folder) if "|FIVE|" not in e["of"]}

    assert of(week["folder"]) == of(week["control"])
    ids = [e["id"] for e in events(week["folder"])]
    assert len(ids) == len(set(ids))


def test_the_books_of_the_other_charts_keep_their_saved_trades_at_the_switch(week):
    assert len(week["at_switch"]) == len(OLD_BOOKS)
    for name, before in week["at_switch"].items():
        kept = week["root"] / "at-switch.json"
        kept.write_bytes(before)
        old = history.load(kept)
        now = history.load(week["folder"] / name)["trades"]
        for key, rec in old["trades"].items():
            assert key in now, (name, key)
            for part in ("signal", "saved_at", "mark"):
                assert now[key][part] == rec[part], (name, key, part)
            if rec["buy"] is not None:
                assert now[key]["buy"] == rec["buy"], (name, key)


@pytest.fixture(scope="module")
def fresh(week, tmp_path_factory):
    """A new installation from a pack that holds all candles of the week's end."""
    found = history.load(files.store(week["folder"]))
    root = tmp_path_factory.mktemp("five-fresh")
    pack = root / "pack"
    (pack / store.PRICES_FOLDER).mkdir(parents=True)
    shutil.copyfile(week["folder"] / found["prices"], pack / store.PRICES_FOLDER / "all.npz")
    truth = week["data"]["truth"]
    for key, candles in (("five", truth), ("quarter", together(truth, 15)),
                         ("hour", together(truth, 60))):
        R.save_candles(candles, pack / store.CANDLE_FOLDERS[key])
    (pack / store.NSE_FOLDER).mkdir()
    last = week["data"]["days"][-1]
    folder = root / "data" / "cup"
    with pytest.MonkeyPatch.context() as patch, contextlib.redirect_stdout(io.StringIO()):
        patch.setattr(store, "PACK_PRICES_THROUGH", number(last))
        patch.setattr(store, "PACK_CANDLES_THROUGH", number(last))
        now = datetime(last.year, last.month, last.day, 23, 50, tzinfo=IST)
        assert jobs.evening(folder, lambda: now, get=lambda url: (404, b""), pack=pack,
                            holidays={HOLIDAY}) == 0
    return folder


def split_while_held(rec: dict) -> bool:
    return any("Split or bonus" in note for note in rec["notes"])


@pytest.mark.parametrize("version", files.VERSIONS)
def test_the_5_min_book_equals_a_fresh_calculation(week, fresh, version):
    kept, new = book(week["folder"], version, "FIVE"), book(fresh, version, "FIVE")
    assert kept["start"] == new["start"] and kept["trades"]
    assert set(kept["trades"]) == set(new["trades"])
    different = []
    for key, rec in kept["trades"].items():
        for name in FIELDS:
            a, b = rec[name], new["trades"][key][name]
            if name == "shares" and split_while_held(rec):
                b = 2 * (100_000 // (2 * new["trades"][key]["price"]))
            same = a == pytest.approx(b, abs=0.02) if isinstance(a, float) else a == b
            if not same:
                different.append((key, name, a, b))
        assert rec["check"] == "" and rec["split_check"] == "", key
    assert different == []


@pytest.mark.parametrize("version", files.VERSIONS)
def test_the_5_min_account_and_lists_equal_a_fresh_calculation(week, fresh, version):
    kept, new = book(week["folder"], version, "FIVE"), book(fresh, version, "FIVE")
    a, b = kept["account"], new["account"]
    cash, value, held = b["cash"], b["value"], dict(b["held"])
    for key, q in b["held"].items():
        rec = kept["trades"][key]
        if split_while_held(rec):  # the shares that were bought, doubled
            held[key] = 2 * (q // 2)
            cash += (q - held[key]) * rec["price"]
            value += (q - held[key]) * (rec["price"] - rec["last"])
    assert a["held"] == pytest.approx(held)
    assert a["left"] == b["left"]
    assert a["cash"] == pytest.approx(cash, abs=0.05)
    assert a["value"] == pytest.approx(value, abs=0.05)
    x, y = (read(files.view(f, version, "FIVE", "live.json"))
            for f in (week["folder"], fresh))
    assert x["head"] == y["head"]
    assert [(t["title"], [r["key"] for r in t["rows"]]) for t in x["tables"]] == [
        (t["title"], [r["key"] for r in t["rows"]]) for t in y["tables"]]


def test_the_5_min_trades_through_the_bonus_and_the_rename(week):
    """The scenario is there: trades open before the switch, halved on Friday and renamed."""
    five = book(week["folder"], "FINAL", "FIVE")["trades"].values()
    by = {r["id"]: r for r in five if r["id"] in ("SPLITCO", "RENCO") and r["state"] == "open"}
    assert set(by) == {"SPLITCO", "RENCO"}, [(r["id"], r["state"]) for r in five]
    assert by["RENCO"]["symbol"] == "RENNEW" and split_while_held(by["SPLITCO"])
    assert {r["mark"] for r in by.values()} == {"REBUILT"}
    assert by["SPLITCO"]["price"] < 60 < by["RENCO"]["price"]
    assert by["SPLITCO"]["stop"] == pytest.approx(.98 * by["SPLITCO"]["price"])


def test_the_split_and_rename_of_5_min_events_once(week):
    told = [e for e in events(week["folder"]) if "|FIVE|" in e["of"]]
    assert told and len({e["id"] for e in told}) == len(told)
    once: dict = {}
    for e in told:
        if e["kind"] in ("signal", "bought", "sold", "stop", "target", "split", "skipped"):
            once[e["of"], e["kind"]] = once.get((e["of"], e["kind"]), 0) + 1
    assert {k: n for k, n in once.items() if n > 1} == {}
    assert [e for e in told if e["kind"] == "check"] == []


def test_no_candle_file_of_another_length_is_left_and_the_ipo_side_has_nothing(week):
    seen = week["seen"]["end"]
    assert set(seen["new"].values()) <= {5}
    assert not any(week["folder"].parent.glob("*5*minute*"))
    outside = [p.relative_to(week["folder"].parent).as_posix()
               for p in week["folder"].parent.rglob("*")
               if p.is_file() and p.relative_to(week["folder"].parent).parts[0] != "cup"]
    assert outside == []


# ---------------------------------------------------------------- 2. candle by candle


def random_day(seed: int, start: tuple = ()) -> list[tuple]:
    """75 candles of 5 minutes that wander; `start` are the first ones."""
    rng = random.Random(seed)
    out = list(start)
    price = out[-1][3] if out else 101.0
    while len(out) < 75:
        close = round(min(112.0, max(94.0, price + rng.uniform(-1.1, 1.15))), 2)
        high = round(max(price, close) + rng.uniform(0, .4), 2)
        low = round(min(price, close) - rng.uniform(0, .4), 2)
        out.append((price, high, low, close))
        price = close
    return out


def quarters_of(five: list[tuple]) -> list[tuple]:
    return [(x[0][0], max(c[1] for c in x), min(c[2] for c in x), x[-1][3])
            for x in (five[i:i + 3] for i in range(0, 75, 3))]


def random_days(seed: int) -> list[list[tuple]]:
    signal = random.Random(seed).randrange(2, 12)
    first = random_day(seed, fives(signal_today(signal)[: signal + 1]))
    second = random_day(seed + 1000)
    return [first, second]


def rows_for(day: date, world: Short, name: str, i: int, five: list, minutes: int) -> list:
    if name == "CUPCO":
        found = five[i - RIM]
        return (five_rows(day, found) if minutes == 5
                else quarter_rows(day, quarters_of(found)))
    found = split_day(world.candle(name, i))
    return rows(day, found) if minutes == 5 else quarter_rows(day, found)


def day_bytes(day: date, candles: dict, minutes: int, complete: bool) -> bytes:
    doc = {"day": number(day), **({"minutes": 5} if minutes == 5 else {}),
           "asked": f"{day:%Y-%m-%d}T15:31:00+05:30",
           "upto": max(r[0] for found in candles.values() for r in found),
           "complete": complete, "candles": candles, "untraded": {}, "failed": {}}
    return files.dump(doc)


def ops_of(world: Short, five: list, minutes: int, updates: bool) -> list:
    ops = [("evening", world.clock(RIM - 1))]
    per = 75 if minutes == 5 else 25
    for i in (RIM, RIM + 1):
        day = world.days[i]
        name_of_file = f"new/{number(day)}.json"
        full = {n: rows_for(day, world, n, i, five, minutes) for n in world.stocks}
        for slot in range(per if updates else 0):
            ops.append(("write", name_of_file, day_bytes(
                day, {n: r[:slot + 1] for n, r in full.items()}, minutes, False)))
            start = datetime.strptime(str(files.slots(number(day), minutes)[slot]),
                                      "%Y%m%d%H%M").replace(tzinfo=IST)
            ops.append(("update", start + timedelta(minutes=minutes, seconds=25),
                        files.slots(number(day), minutes)[slot]))
        ops.append(("write", name_of_file, day_bytes(day, full, minutes, True)))
        ops.append(("evening", world.clock(i)))
    return ops


def add_five_store(world: Short) -> None:
    """Two whole days of 5-minute candles up to yesterday 15:25, with the same cup."""
    tail = narrow(cup())
    lead = setup()[RIM - (150 - len(tail)):RIM] + tail
    days = world.days[:RIM]
    found = {"CUPCO": bars(days, lead, 5)}
    for name in ("AAA", "BBB"):
        found[name] = bars(days, world.stocks[name][RIM - 150:RIM], 5)
    R.save_candles(found, world.folder / "five-00001")
    state = world.state()
    state.update(five="five-00001", five_run=None, five_ready=False)
    history.save(files.store(world.folder), state)


def run_ops(code: Path, world: Short, ops: list, work: Path) -> None:
    nse = {day: world.nse.days[day] for day in world.days[RIM:]}
    found = run_code(code, {"mode": "steps", "data": str(world.data), "nse": nse, "ops": ops},
                     work)
    assert [c for c in found["codes"] if c[1] != 0] == []


def outcome(world: Short, chart: str, names=(*FIELDS, "mark", "saved_at")) -> dict:
    found = {}
    for v in files.VERSIONS:
        made = world.book(v, chart)
        found[v] = (
            {k: {n: (round(r[n], 4) if isinstance(r[n], float) else r[n]) for n in names}
             for k, r in made["trades"].items()},
            made["account"]["held"], made["account"]["left"],
            round(made["account"]["cash"], 2), round(made["account"]["value"], 2))
    return found


SEEDS = (1, 4, 7)


@pytest.fixture(scope="module")
def random_runs(previous, tmp_path_factory):
    """seed -> (new with 5-minute updates, previous with 15-minute updates, new evening only)."""
    out = {}
    for seed in SEEDS:
        root = tmp_path_factory.mktemp(f"random{seed}")
        five = random_days(seed)
        days = [quarters_of(found) for found in five]
        slow = Short(root / "slow", days)
        old = Short(root / "old", days)
        quick_ = Short(root / "quick", days)
        add_five_store(slow)
        add_five_store(quick_)
        run_ops(ROOT, slow, ops_of(slow, five, 5, True), root / "w-slow")
        run_ops(previous, old, ops_of(old, five, 15, True), root / "w-old")
        run_ops(ROOT, quick_, ops_of(quick_, five, 5, False), root / "w-quick")
        out[seed] = slow, old, quick_
    return out


@pytest.mark.parametrize("seed", SEEDS)
@pytest.mark.parametrize("chart", ["QUARTER", "HOUR"])
def test_5_minute_updates_give_the_books_of_15_minute_updates(random_runs, seed, chart):
    slow, old, _ = random_runs[seed]
    assert outcome(slow, chart) == outcome(old, chart)

    def told(world: Short) -> set:
        return {(e["of"], e["kind"], e["at"], e["mark"]) for e in world.events()
                if f"|{chart}|" in e["of"]}

    assert told(slow) == told(old)


@pytest.mark.parametrize("seed", SEEDS)
def test_5_min_candle_by_candle_equals_one_calculation_at_the_end(random_runs, seed):
    slow, _, quick_ = random_runs[seed]
    assert outcome(slow, "FIVE", FIELDS) == outcome(quick_, "FIVE", FIELDS)
    assert [e for e in slow.events() if e["kind"] == "check"] == []
    ids = [e["id"] for e in slow.events()]
    assert len(ids) == len(set(ids))


def test_the_random_days_really_trade(random_runs):
    """Else the comparisons above would compare nothing."""
    states: dict = {}
    for slow, _, _ in random_runs.values():
        for chart in ("HOUR", "QUARTER", "FIVE"):
            for v in files.VERSIONS:
                states.setdefault(chart, []).extend(
                    (r["state"], r["mark"]) for r in slow.book(v, chart)["trades"].values()
                    if r["id"] == "CUPCO")
    assert {"open", "closed"} <= {s for s, _ in states["FIVE"]}, states
    assert "LIVE" in {m for _, m in states["FIVE"]} and states["QUARTER"], states
