"""1 HOUR and 15 MIN on the real price pack, as during 31 December.

Its own shared run, so that it may run beside test_cup_pack.py: the stored candles are cut
before 31 December, the update gets the candles up to 12:00, and in the evening the app's job
takes in the whole day.
"""

from __future__ import annotations

import shutil
from datetime import datetime

import numpy as np
import pytest
from cup_helpers import PACK, day_file, needs_pack
from test_cup_pack import (
    ROOT, SLUG, crossed, no_internet, read, wanted_crossed, wanted_list, watch_list,
)

from scanner import history
from scanner.cup import books, candles, files, jobs, lists, quick, store
from scanner.cup import cup_handle_rules as R
from scanner.feed import load_holidays
from scanner.market import IST

pytestmark = needs_pack
TODAY = 20261231
CUT = 202612302359
SHORT = [(v, c) for c in ("HOUR", "QUARTER") for v in files.VERSIONS]


def todays(found: dict, upto: int) -> tuple[dict, dict]:
    """The pack's 15-minute candles of 31 December up to `upto`, as new/<day>.json has them.
    A slot that the pack left out had no trades."""
    slots = [s for s in files.slots(TODAY) if s <= upto]
    out, untraded = {}, {}
    for symbol, (t, p) in found.items():
        k = (t // 10000 == TODAY) & (t <= upto)
        if not k.any():
            continue
        out[symbol] = [[int(a), *map(int, prices)] for a, prices in zip(t[k], p[:, k].T)]
        missing = sorted(set(slots) - set(t[k].tolist()))
        if missing:
            untraded[symbol] = missing
    return out, untraded


def pack_hours(found: dict):
    """In place of R.hours: the pack's own hours up to 11:15."""
    def build(quarters: dict) -> dict:
        out = {}
        for symbol in quarters:
            if symbol not in found:
                continue
            t, p = found[symbol]
            k = (t // 10000 == TODAY) & (t <= 202612311115)
            if k.any():
                out[symbol] = t[k], p[:, k]
        return out

    return build


def differences(daily_full: R.Market, stored: dict, daily: R.Market, cut: dict,
                peaks: dict) -> list:
    """Where the quick file and the whole history give other lists or signals."""
    out = []
    for key, frame, chart in (("quarter", R.QUARTER, "QUARTER"), ("hour", R.HOUR, "HOUR")):
        full = R.intraday(daily_full, frame, stored[key])
        small = quick.intraday(daily, frame, cut[key], peaks[key])
        for version in files.VERSIONS:
            a, b = R.radar(full, version), R.radar(small, version)
            if a != b:
                out.append((key, version, "radar", len(a), len(b)))
            found = []
            for m in (full, small):
                since = len(m.days) - 1 - lists.BACK[chart]
                signals = (R.final_signals(m, since, True) if version == "FINAL"
                           else R.raw_signals(m, since))
                # as the page lists them: rejects of the 750 most traded with one or two checks
                signals = [g for g in signals if g.stock.top[g.row] and len(g.failed) <= 2]
                found.append([(g.stock.symbol, int(m.days[g.stock.day[g.row]]), g.line.line,
                               g.line.low, g.line.handle_low, tuple(g.failed),
                               R.score(g.stock, g.row)) for g in signals])
            if found[0] != found[1]:
                out.append((key, version, "signals", len(found[0]), len(found[1])))
    return out


@pytest.fixture(scope="session")
def run(tmp_path_factory):
    folder = tmp_path_factory.mktemp("cup-short") / "cup"
    holidays = load_holidays(ROOT / "nse_holidays.csv")[0]
    pack = {key: R.load_candles(PACK / name) for key, name in store.CANDLE_FOLDERS.items()}
    found = {"folder": folder}

    def evening(hour: int, minute: int) -> None:
        now = datetime(2026, 12, 31, hour, minute, tzinfo=IST)
        assert jobs.evening(folder, lambda: now, get=no_internet, pack=PACK,
                            holidays=holidays) == 0

    store.setup(folder, PACK)
    state = store.load_state(folder)
    for key in pack:
        store.save_candles(R.until(pack[key], CUT), folder, state[key])
    state["candles_through"] = state["candles_scaled_through"] = 20261230
    store.save_state(folder, state)
    evening(10, 0)  # the books of 30 December, quick and wanted.json

    def compare(state: dict, upto: int) -> list:
        daily_full = store.load_prices(folder, state)
        R.prepare(daily_full)
        stored = {key: R.until(pack[key], upto[key]) for key in pack}
        daily, cut, peaks = quick.load(folder / state["quick"])
        newer = {key: {s: (t[k], p[:, k]) for s, (t, p) in stored[key].items() if s in cut[key]
                       for k in [t // 10000 == TODAY] if k.any()} for key in pack}
        cut = {key: R.add_candles(cut[key], newer[key]) for key in pack}
        return differences(daily_full, stored, daily, cut, peaks)

    state = store.load_state(folder)
    found["quick_30"] = compare(state, {"quarter": CUT, "hour": CUT})
    found["quick_1215"] = compare(
        state, {"quarter": 202612311200, "hour": 202612311115})

    morning = folder.parent / "cup-morning"
    shutil.copytree(folder, morning)
    rows, untraded = todays(pack["quarter"], 202612311200)
    for place in (folder, morning):
        day_file(place, datetime(2026, 12, 31).date(), rows, untraded)
        files.write(files.ex_today(place), files.dump({"day": TODAY, "symbols": {}}))
    at = datetime(2026, 12, 31, 12, 15, 25, tzinfo=IST)
    assert jobs.update(folder, lambda: at, 202612311200, holidays,
                       pack_hours(pack["hour"])) == 0
    found["live_1215"] = {(v, c): read(folder, f"views/{files.slug(v, c)}-live.json")
                          for v, c in SHORT}
    found["status_1215"] = read(folder, "status.json")
    kept = {p.name: p.read_bytes() for p in (folder / "books").iterdir()}
    assert jobs.update(folder, lambda: at, 202612311200, holidays,
                       pack_hours(pack["hour"])) == 0
    found["twice"] = kept == {p.name: p.read_bytes() for p in (folder / "books").iterdir()}

    # The evening: NSE's files of the pack, and the whole day of candles.
    shutil.rmtree(folder)
    morning.rename(folder)
    rows, untraded = todays(pack["quarter"], 202612311515)
    day = datetime(2026, 12, 31).date()
    day_file(folder, day, rows, untraded, complete=True)
    evening(20, 10)
    again = read(folder, "wanted.json")["again"].get(str(TODAY), [])
    found["again"] = again
    day_file(folder, day, {s: rows[s] for s in again}, untraded, name=f"{TODAY}-again.json")
    evening(20, 30)
    found["live_close"] = {(v, c): read(folder, f"views/{files.slug(v, c)}-live.json")
                           for v, c in SHORT}
    found["state"] = history.load(files.store(folder))
    stored = store.load_candles(folder, found["state"]["quarter"])
    found["behind"] = sorted(s for s in again
                             if int(stored[s][0][-1]) // 10000 != TODAY)
    found["kept_prices"] = all(
        np.array_equal(stored[s][1][:, stored[s][0] // 10000 == TODAY], np.array(
            [r[1:] for r in rows[s]]).T) for s in rows if s not in found["behind"]
        and s in stored)
    return found


def test_the_quick_file_gives_the_same_as_the_whole_history(run):
    assert run["quick_30"] == []
    assert run["quick_1215"] == []


@pytest.mark.parametrize("chart", ["HOUR", "QUARTER"])
@pytest.mark.parametrize("version", files.VERSIONS)
def test_the_watch_lists_at_12_15(run, version, chart):
    tag = f"{SLUG[chart]}-31-dec-2026-12-15"
    assert watch_list(run["live_1215"][(version, chart)]) == wanted_list(version, tag)


@pytest.mark.parametrize("chart", ["HOUR", "QUARTER"])
def test_just_crossed_at_12_15(run, chart):
    assert crossed(run["live_1215"][("FINAL", chart)]) == wanted_crossed(
        f"final-signals-just-crossed-{SLUG[chart]}-31-dec-2026-12-15.csv")


def test_nothing_is_left_out_at_12_15_and_a_second_update_changes_nothing(run):
    assert run["status_1215"]["ok"] and run["status_1215"]["update_problems"] == []
    assert run["status_1215"]["charts_waiting"] == ""
    assert run["twice"]


def test_the_evening_takes_in_the_day(run):
    state = run["state"]
    assert (state["days_through"], state["candles_through"]) == (TODAY, TODAY)
    assert run["again"] and run["kept_prices"]
    # the few that are missing a slot and do not fit NSE's high and low are left behind
    assert len(run["behind"]) < 5


@pytest.mark.parametrize("version", files.VERSIONS)
def test_the_15_minute_lists_after_the_evening(run, version):
    tag = f"{SLUG['QUARTER']}-31-dec-2026-close"
    have = watch_list(run["live_close"][(version, "QUARTER")])
    want = wanted_list(version, tag)
    behind = set(run["behind"])
    assert [r for r in have if r[1] not in behind] == [r for r in want if r[1] not in behind]
