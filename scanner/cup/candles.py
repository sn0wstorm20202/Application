"""The stored candles of 5 MIN, 15 MIN and 1 HOUR in the evening job: new days, second answers and
histories, each day checked against NSE's high and low, and never across a gap.

A stock's candles "reach" a day if NSE has no row of that stock between its last stored candle
and that day. Only such a stock gets the day.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import date, datetime, timedelta
from pathlib import Path

import numpy as np

from scanner.cup import cup_handle_rules as R
from scanner.cup import files, store
from scanner.cup.five_minute import together
from scanner.market import TradingCalendar

KEYS = tuple(files.KEYS)  # of the three candle stores in the pointer
CHARTS = files.KEYS
LOOK_BACK = {"five": 35, "quarter": 90, "hour": 400}  # calendar days of a new history
FITS = 0.005  # the day's high and low beside NSE's
NEAR = 0.05
CHECK_DAYS = 5  # for how many candle days CHECK PRICES stays


def _date(day: int) -> date:
    return datetime.strptime(str(day), "%Y%m%d").date()


def _number(day: date) -> int:
    return int(f"{day:%Y%m%d}")


def text_of(day: int) -> str:
    return f"{_date(day):%d %b %Y}"


def waiting_text(day: int) -> str:
    return f"CHARTS WAITING: 5-minute candles of {text_of(day)} are missing"


def latest(m: R.Market) -> dict[str, R.Stock]:
    """The stock of each symbol, as R.intraday chooses it."""
    found: dict[str, R.Stock] = {}
    for s in m.stocks.values():
        if s.symbol not in found or s.day[-1] > found[s.symbol].day[-1]:
            found[s.symbol] = s
    return found


def arrays(rows: list) -> tuple[np.ndarray, np.ndarray]:
    """[start, open, high, low, close] rows as (starts, 4 rows of paise), in time order."""
    a = np.array(sorted(rows), np.int64).reshape(-1, 5)
    return a[:, 0], a[:, 1:].T.copy()


def row_of(m: R.Market, s: R.Stock, day: int) -> int | None:
    """The stock's row of that day, None if NSE has none."""
    position = int(np.searchsorted(m.days, day))
    if position >= len(m.days) or m.days[position] != day:
        return None
    row = int(np.searchsorted(s.day, position))
    return row if row < len(s.day) and s.day[row] == position else None


def days_between(m: R.Market, s: R.Stock, after: int, upto: int, quiet: Iterable[int]) -> list:
    """The days of the stock after `after` and up to `upto` that should have candles."""
    days = m.days[s.day]
    found = days[(days > after) & (days <= upto)].tolist()
    return [d for d in found if d not in quiet]


def last_day(candles: dict, symbol: str) -> int | None:
    t = candles.get(symbol)
    return None if t is None or not len(t[0]) else int(t[0][-1]) // 10000


def reaches(m: R.Market, s: R.Stock, candles: dict, symbol: str, day: int, quiet) -> bool:
    """True if `day` may be added behind the stored candles of this stock."""
    last = last_day(candles, symbol)
    return last is not None and last < day and not days_between(m, s, last, day - 1, quiet)


def scaled(s: R.Stock, row: int, p: np.ndarray, within: float) -> np.ndarray | None:
    """The day's prices on the scale of today, None if they do not fit NSE's high and low.

    If they fit the prices as they were traded, the later splits are applied here. If they fit
    the adjusted ones, INDmoney has already rescaled them.
    """
    high, low = p[1].max() / 100, p[2].min() / 100
    raw_high, raw_low, raw_close = s.raw[1, row] / 100, s.raw[2, row] / 100, s.raw[3, row] / 100

    def fits(top: float, bottom: float) -> bool:
        return (top > 0 and bottom > 0 and abs(high / top - 1) <= within + 1e-12
                and abs(low / bottom - 1) <= within + 1e-12)

    if fits(raw_high, raw_low):
        factor = s.c[row] / raw_close
        return p if abs(factor - 1) < 1e-9 else np.rint(p * factor).astype(np.int64)
    if fits(s.h[row], s.l[row]):
        return p
    return None


def check_day(m: R.Market, s: R.Stock, day: int, rows: list, untraded: list,
              second: bool) -> tuple[str, np.ndarray | None, np.ndarray | None]:
    """("none" | "add" | "check" | "again" | "gap", starts, prices) of one stock and day."""
    row = row_of(m, s, day)
    if row is None:
        return "none", None, None  # NSE has no row: nothing is missing
    rows = [r for r in rows if r[0] // 10000 == day]
    again = "gap" if second else "again"
    if not rows:
        return again, None, None
    t, p = arrays(rows)
    found = scaled(s, row, p, FITS)
    if found is not None:
        return "add", t, found  # slots that are missing had no trades
    if not second:
        return "again", None, None
    found = scaled(s, row, p, NEAR)
    whole = not set(files.slots(day)) - set(t.tolist()) - set(untraded)
    if found is not None and whole:
        return "check", t, found
    return "gap", None, None


def _add(candles: dict, symbol: str, t: np.ndarray, p: np.ndarray) -> None:
    old = {symbol: candles[symbol]} if symbol in candles else {}
    candles.update(R.add_candles(old, {symbol: (t, p)}))


def add_day(m: R.Market, s: R.Stock, stores: dict, symbol: str, day: int, t: np.ndarray,
            p: np.ndarray, quiet) -> set[str]:
    """Behind the stored candles of the charts that reach the day. Returns their keys."""
    added = set()
    for key, candles in stores.items():
        if not reaches(m, s, candles, symbol, day, quiet):
            continue
        new = (t, p)
        if key != "five":
            new = together({symbol: new}, files.MINUTES[CHARTS[key]])[symbol]
        _add(candles, symbol, *new)
        added.add(key)
    return added


def merge_history(m: R.Market, s: R.Stock, kept: tuple | None, rows: list, upto: int,
                  back: int, quiet) -> tuple | None:
    """The stored candles of a stock with those of its history, None if nothing changes."""
    days = days_between(m, s, 0, upto, quiet)
    by: dict[int, list] = {}
    for r in rows:
        by.setdefault(r[0] // 10000, []).append(r)
    good, bad = {}, 0
    for day in days:
        if day not in by:
            continue
        t, p = arrays(by[day])
        i = row_of(m, s, day)
        found = scaled(s, i, p, FITS)
        if found is None:
            found = scaled(s, i, p, NEAR)
        if found is None:
            bad = max(bad, day)  # everything before it is cut
        else:
            good[day] = (t, found)
    good = {day: v for day, v in good.items() if day > bad}
    if kept is not None and len(kept[0]):
        last = int(kept[0][-1]) // 10000
        if (_date(upto) - _date(last)).days > back or (bad and last < bad):
            kept = None
    else:
        kept = None
    chosen = []
    if kept is not None:
        for day in (d for d in days if d > int(kept[0][-1]) // 10000):
            if day not in good:
                break  # never across a gap
            chosen.append(good[day])
    else:
        for day in reversed(days):
            if day in good:
                chosen.insert(0, good[day])
            elif chosen:
                break
    if not chosen:
        return None
    if kept is not None:
        chosen.insert(0, kept)
    return (np.concatenate([t for t, _ in chosen]),
            np.concatenate([p for _, p in chosen], axis=1))


# ---------------------------------------------------------------- the files the app writes


def _day_of_name(path: Path) -> int | None:
    name = path.stem.removesuffix("-again")
    return int(name) if name.isdigit() else None


def pending(folder: Path, state: dict) -> bool:
    """True if the evening job has something to do with candles, without a new price day."""
    if not state.get("quick") or not (Path(folder) / state["quick"]).exists():
        return True
    if not files.wanted(folder).exists():
        return True
    new = Path(folder) / "new"
    if any(new.glob("history/*.json")) or any(map(files.read_day, new.glob("*-again.json"))):
        return True
    days = files.read_json(files.wanted(folder)).get("days", [])
    return bool(days) and bool(files.read_day(files.new_day(folder, days[0])).get("complete"))


def _pending_again(folder: Path) -> dict[int, set[str]]:
    found = files.read_json(files.wanted(folder)).get("again", {})
    return {int(day): set(symbols) for day, symbols in found.items()}


def take(folder: Path, m: R.Market, state: dict, holidays: set[date],
         partial: bool = False) -> tuple[dict, list[Path]]:
    """Add what the app fetched and save the stores that changed under a new number.
    While `partial` (5-minute histories are still to be asked) `five_ready` is not set.

    Returns the symbols that are asked once more, by day, and the files that are used up.
    """
    folder = Path(folder)
    stores = {key: store.load_candles(folder, state[key]) for key in KEYS if state.get(key)}
    touched: set[str] = set()  # the stores that changed
    stocks = latest(m)
    quiet = set(state.get("no_candles", []))
    checked: dict[str, set[str]] = {
        day: set(symbols) for day, symbols in state.get("candle_check", {}).items()}
    again = _pending_again(folder)
    used: list[Path] = []
    through = state["candles_through"]

    def day_of_stock(symbol: str, day: int, doc: dict, second: bool) -> str:
        s = stocks.get(symbol)
        if s is None or not any(reaches(m, s, c, symbol, day, quiet) for c in stores.values()):
            return "none"
        verdict, t, p = check_day(m, s, day, doc.get("candles", {}).get(symbol, []),
                                  doc.get("untraded", {}).get(symbol, []), second)
        if verdict in ("add", "check"):
            touched.update(add_day(m, s, stores, symbol, day, t, p, quiet))
        if verdict == "check":
            checked.setdefault(str(day), set()).add(symbol)
        return verdict

    # The second answers first, as later days can only follow them.
    for day in sorted(again):
        path = files.again(folder, day)
        doc = files.read_day(path)  # {} for one of 15-minute candles: it is asked for again
        if not path.exists():
            continue
        for symbol in sorted(again[day]):
            if symbol in doc.get("candles", {}) or symbol in doc.get("failed", {}):
                day_of_stock(symbol, day, doc, True)
                again[day].discard(symbol)
        used.append(path)
    again = {day: symbols for day, symbols in again.items() if symbols}
    asked_again = set().union(*again.values()) if again else set()

    for path in sorted(folder.glob("new/history/*.json")):
        doc = files.read_json(path)
        symbol = doc.get("symbol")
        s = stocks.get(symbol)
        used.append(path)
        if s is None or symbol in asked_again:
            continue
        for key, candles in stores.items():
            found = merge_history(m, s, candles.get(symbol), doc.get(key) or [], through,
                                  LOOK_BACK[key], quiet)
            if found is not None:
                candles[symbol] = found
                touched.add(key)

    calendar = TradingCalendar(holidays, set())
    for day in [d for d in m.days.tolist() if d > state["candles_through"]]:
        path = files.new_day(folder, day)
        doc = files.read_day(path)
        if not doc.get("complete"):
            break
        symbols = sorted(set(doc.get("candles", {})) | set(doc.get("failed", {})))
        if not calendar.is_regular_day(_date(day)) and not any(doc.get("candles", {}).values()):
            quiet.add(day)  # a session outside the hours of the candles, as on Diwali
            symbols = []
        for symbol in symbols:
            if symbol not in asked_again and day_of_stock(symbol, day, doc, False) == "again":
                again.setdefault(day, set()).add(symbol)
                asked_again.add(symbol)
        through = day
        used.append(path)

    keep = sorted(checked)[-CHECK_DAYS:]
    new_state = {
        "candles_through": through,
        "candle_check": {day: sorted(checked[day]) for day in keep},
        "no_candles": sorted(quiet),
    }
    if "five" in stores:
        new_state["five_ready"] = bool(state.get("five_ready")) or (
            not partial and _caught_up(m, stocks, stores["five"], through, quiet))
    moved = bool(touched) or any(state.get(k, type(v)()) != v for k, v in new_state.items())
    state.update(new_state)
    if moved:
        state["run"] += 1
        for key, candles in stores.items():
            if key in touched:
                name = f"{key}-{state['run']:05d}"
                store.save_candles(candles, folder, name)
                state[key] = name
        # Two numbers, so that new 5-minute candles alone do not work the other charts out again.
        if touched & {"quarter", "hour"}:
            state["candles_run"] = state["run"]
        if "five" in touched:
            state["five_run"] = state["run"]
        state["quick"] = None  # until it is built again, also after a crash
        store.save_state(folder, state)
        store.tidy(folder, state)
    return again, used


def _caught_up(m: R.Market, stocks: dict, candles: dict, through: int, quiet) -> bool:
    """True if at least half of the 750 most traded stocks have 5-minute candles that reach
    `through`. Then the 5 MIN books are made."""
    last = len(m.days) - 1
    most = [s for s in stocks.values() if s.day[-1] == last and s.top[-1]]
    reached = 0
    for s in most:
        at = last_day(candles, s.symbol)
        reached += at is not None and not days_between(m, s, at, through, quiet)
    return bool(most) and 2 * reached >= len(most)


def check_texts(state: dict) -> list[str]:
    """One line for all the candle days that are kept."""
    found = {int(day): symbols for day, symbols in state.get("candle_check", {}).items() if symbols}
    if not found:
        return []
    symbols = sorted(set().union(*found.values()))
    first, last = text_of(min(found)), text_of(max(found))
    when = first if len(found) == 1 else f"{len(found)} days from {first} to {last}"
    more = f" and {len(symbols) - 20} more" if len(symbols) > 20 else ""
    return [f"CHECK PRICES: the candles of {len(symbols)} stock(s) on {when} do not fit "
            f"NSE's high and low: {', '.join(symbols[:20])}{more}."]


def followed(m: R.Market, trades: Iterable[dict]) -> list[str]:
    """The 750 most traded of the last day, and the stocks of waiting and open short trades."""
    last = len(m.days) - 1
    found = {s.symbol for s in latest(m).values() if s.day[-1] == last and s.top[-1]}
    found |= {m.stocks[r["id"]].symbol for r in trades
              if r["state"] in ("waiting", "open") and r["id"] in m.stocks}
    return sorted(found)


def wanted(folder: Path, m: R.Market, state: dict, symbols: list[str],
           again: dict[int, set[str]]) -> None:
    """wanted.json: what the app has to ask INDmoney for."""
    stores = {key: store.load_candles(folder, state[key]) for key in KEYS if state.get(key)}
    stocks, quiet = latest(m), set(state.get("no_candles", []))
    through = state["candles_through"]
    asked_again = set().union(*again.values()) if again else set()
    history: dict[str, dict[str, int]] = {}
    for symbol in symbols:
        s = stocks.get(symbol)
        if s is None or symbol in asked_again:
            continue
        for key, candles in stores.items():
            start = _number(_date(through) - timedelta(days=LOOK_BACK[key]))
            last = last_day(candles, symbol)
            if last is not None and not days_between(m, s, last, through, quiet):
                continue
            if last is None and not days_between(m, s, start - 1, through, quiet):
                continue
            history.setdefault(symbol, {})[key] = start if last is None else max(last, start)
    files.write(files.wanted(folder), files.dump({
        "prices_through": state["days_through"], "symbols": symbols,
        "days": [d for d in m.days.tolist() if d > through],
        "history": history,
        "again": {str(day): sorted(found) for day, found in sorted(again.items())},
    }))


def clean(folder: Path, state: dict, used: list[Path]) -> None:
    """Delete the files that are stored now, and day files of days that are already in."""
    for path in used:
        path.unlink(missing_ok=True)
    for path in (Path(folder) / "new").glob("*.json"):
        day = _day_of_name(path)
        if day is not None and day <= state["candles_through"] and (
                not path.stem.endswith("-again")):
            path.unlink(missing_ok=True)
