"""The jobs that run as a process of their own: evening, morning, update and backtest.

Each runs under work.lock, writes every file so that a crash at any moment leaves a state from
which the next start goes on, and writes status.json at its end.
"""

from __future__ import annotations

import hashlib
import json
import re
import traceback
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path

import numpy as np

from scanner.cup import backtest as backtests
from scanner.cup import books, candles, events, files, ledger, lists, nse, quick, store, words
from scanner.cup import cup_handle_rules as R
from scanner.market import TradingCalendar

DONE, FAILED, BUSY = 0, 1, 3
BUSY_TEXT = "Another cup and handle job is running. Try again in a minute."
TODAY_FROM = 18  # NSE's files of a trading day are asked for from this hour
OTHER_DAY_FROM = 20  # a weekend or holiday is asked once, from this hour
NOT_SET_UP = ("NOT SET UP: the price history is read once from {}, but that folder is not there. "
              "Put it back, or name it in CUP_PACK, and restart the scanner.")


# A CHECK PRICES line of one trade or one rescaling, and what its reason is called.
CHECKS = re.compile(r"(?:(?P<symbol>\S+) \((?:FINAL RULES|RAW PLAN) on [^)]+\): )?"
                    r"CHECK PRICES: (?P<text>.+)")
REASONS = (
    (r"(?P<symbol>\S+) was rescaled on ", "NSE's list gives no reason for a rescaling"),
    (r"prices were rescaled on ", "prices were rescaled and NSE's list gives no reason"),
    (r"the new calculation does not find ", "the new calculation does not find the signal"),
    (r"the new calculation has the line at ", "the new calculation has another line than saved"),
    (r"the new calculation (buys at|has no buy)", "the new calculation has another buy than saved"),
    (r"the new calculation (sells at|has no sale)",
     "the new calculation has another sale than saved"),
    (r"the new calculation says ", "the new calculation has another state than saved"),
)


def short_checks(lines: list[str]) -> list[str]:
    """One line for one reason of CHECK PRICES, with at most 20 names. A reason that only one
    line has keeps that line, with its figures."""
    out: list[str] = []
    groups: dict[str, list[tuple[str, str]]] = {}  # reason -> (symbol, line)
    for line in dict.fromkeys(lines):
        found = CHECKS.fullmatch(line)
        reason = None
        if found:
            for pattern, name in REASONS:
                match = re.match(pattern, found["text"])
                if match:
                    symbol = found["symbol"] or match.groupdict().get("symbol")
                    reason = name if symbol else None
                    break
        if reason is None:
            out.append(line)
        else:
            groups.setdefault(reason, []).append((symbol, line))
    for reason, found_ in groups.items():
        if len(found_) == 1:
            out.append(found_[0][1])
            continue
        names = sorted({symbol for symbol, _ in found_})
        more = f" and {len(names) - 20} more" if len(names) > 20 else ""
        out.append(f"CHECK PRICES: {reason}, {len(names)} stock(s): {', '.join(names[:20])}{more}. "
                   "Open the stock for the figures.")
    return out


@dataclass
class Run:
    """What one job knows and reports."""

    folder: Path
    now: Callable[[], datetime]
    waiting: str = ""
    charts_waiting: str = ""
    problems: list[str] = field(default_factory=list)
    update_problems: list[str] = field(default_factory=list)  # of the last chart update
    state: dict | None = None


def _number(day: date) -> int:
    return int(f"{day:%Y%m%d}")


def _date(day: int) -> date:
    return datetime.strptime(str(day), "%Y%m%d").date()


def next_regular_day(holidays: set[date]) -> books.NextDay:
    calendar = TradingCalendar(holidays, set())

    def after(day: int) -> int:
        d = _date(day) + timedelta(days=1)
        while not calendar.is_regular_day(d):
            d += timedelta(days=1)
        return _number(d)

    return after


def _checksum(path: Path) -> str:
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        return ""


def _pretty(data: dict) -> bytes:
    return json.dumps(data, ensure_ascii=False, indent=1).encode("utf-8")


def _job(name: str, folder: Path, clock: Callable[[], datetime], work: Callable[[Run], None],
         keep: bool = False) -> int:
    """`keep` takes over the waiting texts and problems of the job before."""
    run = Run(Path(folder), clock)
    try:
        with files.lock(run.folder / "work.lock"):
            started = clock()
            error, code = "", DONE
            before = files.read_json(files.status(run.folder))
            if keep:
                run.waiting = before.get("waiting", "")
                run.charts_waiting = before.get("charts_waiting", "")
                run.problems = list(before.get("problems", []))
                run.update_problems = list(before.get("update_problems", []))
            try:
                work(run)
            except store.Damaged as damaged:
                error, code = str(damaged), FAILED
                run.problems.append(error)
            except Exception as failure:
                traceback.print_exc()
                error, code = f"{type(failure).__name__}: {failure}", FAILED
            state = run.state or {}
            files.write(files.status(run.folder), _pretty({
                "job": name, "started": started.isoformat(), "finished": clock().isoformat(),
                "ok": code == DONE, "error": error,
                "days_through": state.get("days_through", before.get("days_through")),
                "candles_through": state.get("candles_through", before.get("candles_through")),
                "closed": state.get("closed", before.get("closed", [])),
                "waiting": run.waiting, "charts_waiting": run.charts_waiting,
                "problems": list(dict.fromkeys(run.problems)),
                "update_problems": run.update_problems,
            }))
            if error:
                print(error.encode("ascii", "replace").decode())
            return code
    except files.Busy:
        print(BUSY_TEXT)
        return BUSY


# ---------------------------------------------------------------- the evening job


def _new_days(run: Run, get: nse.Get, holidays: set[date]) -> tuple[list, list[int]]:
    """Fetch the days after the store, up to the first file that is not in."""
    now = run.now()
    today = _number(now.date())
    state = run.state
    calendar = TradingCalendar(holidays, set())
    wanted = []
    d = _date(state["days_through"]) + timedelta(days=1)
    while d <= now.date():
        if _number(d) not in state["closed"]:
            wanted.append(_number(d))
        d += timedelta(days=1)
    new, closed, memo = [], [], {}
    after = state["days_through"]
    for day in wanted:
        d = _date(day)
        regular = calendar.is_regular_day(d)
        if day == today and now.hour < (TODAY_FROM if regular else OTHER_DAY_FROM):
            break
        try:
            found = nse.fetch_day(run.folder, day, after, regular, get, memo)
        except nse.Closed:
            closed.append(day)
            continue
        except nse.Waiting as waiting:
            later = [x for x in wanted if x > day and calendar.is_regular_day(_date(x))]
            if waiting.missing and day < today and nse.holiday(day, later, get):
                closed.append(day)
                run.problems.append(
                    f"NSE has no files of {words.date(day)}: add the holiday to nse_holidays.csv.")
                continue
            run.waiting = f"EVENING UPDATE WAITING: {waiting}"
            break
        new.append((day, found))
        after = day
    return new, closed


def _behind(run: Run, version: str, chart: str, summary: dict) -> bool:
    """Is there something to work out for this book? A damaged one is only reported."""
    state = run.state
    path = files.book(run.folder, version, chart)
    if chart != "DAILY" and not state.get(files.key_of(chart)):
        return False
    if not path.exists():  # the 5 MIN books wait until their candles have caught up
        return chart != "FIVE" or bool(state.get("five_ready"))
    book = store.read_digest(path)
    if book is None:
        run.problems.append(store.damaged(path, _what(version, chart)))
        return False
    entry = summary.get(f"{version}-{chart}", {})
    if entry.get("book") != _checksum(path):
        return True  # the views are not those of this book
    if chart == "DAILY":
        return book["through"] < state["days_through"]
    if entry.get("candles") != _candles_run(state, chart):
        return True  # stored candles that the book has not been worked out on
    return (book["through"] // 10000 < min(state["candles_through"], state["days_through"])
            or any(s["day"] > book["scaled_through"] for s in state["splits"]))


def _candles_run(state: dict, chart: str) -> int | None:
    """The number of the run that last changed the stored candles of a chart."""
    return state.get("five_run" if chart == "FIVE" else "candles_run")


def _what(version: str, chart: str) -> str:
    return f"{words.VERSION_NAMES[version]} on {files.NAMES[chart]}"


def _steps(m: R.Market, state: dict) -> dict:
    """stock id -> (day, factor, why) of every rescaling."""
    why = {(s["id"], s["day"]): s["why"] for s in state["splits"]}
    return {name: [(day, factor, why.get((name, day), "")) for day, factor in found]
            for name, found in store.factors(m, state, 0).items()}


def _problems_of(book: dict) -> list[str]:
    what = _what(book["version"], book["chart"])
    return [f"{rec['symbol']} ({what}): {words.check_of(rec)}"
            for rec in book["trades"].values() if words.check_of(rec)]


def _one_book(run: Run, daily: R.Market, q: R.Market, version: str, chart: str,
              holidays: set[date], summary: dict,
              left: frozenset[str] | None = None) -> None:
    """A6 to A10 for one book: events first, then the book, then the views.

    `left` is given by a chart update: the symbols that are in no list. Only the newest
    signals are looked for then, and nothing is compared.
    """
    state = run.state
    path = files.book(run.folder, version, chart)
    book = None
    if path.exists():
        book = store.read_digest(path)
        if book is None:
            run.problems.append(store.damaged(path, _what(version, chart)))
            return
    next_day = next_regular_day(holidays)
    now = run.now()
    known = set() if book is None else set(book["trades"])
    if left is None:
        through = state["days_through"]
        if chart != "DAILY":
            through = max(through, state.get("candles_scaled_through") or through)
        book, found = books.update(book, q, version, now, next_day, True, _steps(daily, state),
                                   daily=daily, through=through)
    else:
        book, found = books.update(book, q, version, now, next_day, False, {}, daily=daily,
                                   through=book["scaled_through"],
                                   since=max(0, len(q.days) - 1 - lists.BACK[chart]))
    ledger.advance(book["account"], q, book["trades"])
    out = left or frozenset()
    groups = lists.without(lists.groups(q, version, book), out)
    found += lists.watch(q, book, groups, now, next_day, out)
    books.stamp(book, found, known, run.now(), q, next_day)  # all is worked out: saved now
    events.add(files.activity(run.folder), found)
    store.save_digest(path, book)
    page = words.Page(version, chart, q, daily, book, groups, state.get("names", {}))
    up = q.up()
    words.write_views(run.folder, page, lambda s, x, i: books.facts_of(
        q, daily, s, x, i, bool(up[s.day[i]])))
    summary[f"{version}-{chart}"] = {
        "count": lists.count(groups), "upto": words.upto(page), "through": book["through"],
        "book": _checksum(path), "candles": _candles_run(state, chart),
        "left": sorted(out), "problems": _problems_of(book)}
    files.write(files.summary(run.folder), _pretty(summary))
    print(f"{_what(version, chart)}: up to {words.upto(page)}, {len(book['trades'])} trades, "
          f"{len(found)} events".encode("ascii", "replace").decode())


def short_charts(run: Run, daily: R.Market, todo: list, holidays: set[date],
                 summary: dict) -> None:
    """The books of the short charts from the stored candles, one chart in memory at a time."""
    for chart in ("HOUR", "QUARTER", "FIVE"):
        versions = [v for v, c in todo if c == chart]
        if not versions:
            continue
        key = files.key_of(chart)
        stored = store.load_candles(run.folder, run.state[key])
        q = R.intraday(daily, books.FRAMES[chart], stored)
        del stored
        for version in versions:
            _one_book(run, daily, q, version, chart, holidays, summary)
        del q


def _set_up(run: Run, pack: Path) -> None:
    if not (pack / store.PRICES_FOLDER).is_dir():
        raise store.Damaged(NOT_SET_UP.format(pack))
    print("Reading the price history of the pack.")
    store.setup(run.folder, pack)
    run.state = store.load_state(run.folder)


def _evening(run: Run, get: nse.Get, pack: Path, holidays: set[date], partial: bool) -> None:
    run.state = store.load_state(run.folder)
    store.tidy(run.folder, run.state)
    if run.state is None:
        _set_up(run, pack)
    state = run.state
    five = pack / store.CANDLE_FOLDERS["five"]
    adopt = not state.get("five") and five.is_dir()  # an installation without 5-minute candles
    if adopt:
        why = store.unreadable(five)
        if why:
            adopt = False
            run.problems.append(f"5 MIN is NOT SET UP: {five} cannot be read ({why}).")
    new, closed = _new_days(run, get, holidays)
    if closed:
        state["closed"] = sorted(set(state["closed"]) | set(closed))
    summary = files.read_json(files.summary(run.folder))
    todo = [(v, c) for c in files.CHARTS for v in files.VERSIONS if _behind(run, v, c, summary)]
    short = any(state.get(key) for key in files.KEYS)
    # The first filling of 5 MIN may have been held back by a job that ran during the catch-up.
    held = not partial and bool(state.get("five")) and not state.get("five_ready")
    if not (new or todo or adopt or held or (short and candles.pending(run.folder, state))):
        if closed:
            store.save_state(run.folder, state)
        _report(run, summary)
        return
    m = store.load_prices(run.folder, state)
    renamed = False
    if new:
        before = state["days_through"], list(state["closed"])
        equity = store.equity_names(run.folder.parent)
        state["equity"] = equity
        waiting = store.add_days(m, new, state)  # checks each day, adds and prepares
        state.pop("equity")
        renamed = bool(state.get("renamed"))
        if waiting:
            run.waiting = f"EVENING UPDATE WAITING: {waiting}"
        if state["days_through"] != before[0]:
            state["run"] += 1
            state["prices"] = store.save_prices(m, run.folder, state["run"])
            store.upkeep_candles(m, run.folder, state, state["run"])
            state["quick"] = None  # until it is built again, also after a crash
        state.pop("renamed", None)
        if state["days_through"] != before[0] or state["closed"] != before[1] or closed:
            store.save_state(run.folder, state)
            store.tidy(run.folder, state)
        todo = [(v, c) for c in files.CHARTS for v in files.VERSIONS
                if _behind(run, v, c, summary) or (renamed and files.book(run.folder, v, c).exists()
                                                  and store.read_digest(
                                                      files.book(run.folder, v, c)) is not None)]
    else:
        R.prepare(m)
        if closed:
            store.save_state(run.folder, state)
    if adopt:  # after the new days, so that `m` has every split and new symbol
        store.adopt_five(m, run.folder, state, pack)
    for version, chart in todo:
        if chart == "DAILY":
            _one_book(run, m, m, version, chart, holidays, summary)
    if not any(state.get(key) for key in files.KEYS):
        _report(run, summary)
        return
    again, used = candles.take(run.folder, m, state, holidays, partial)
    todo = [(v, c) for v, c in todo if c != "DAILY"]
    todo += [(v, c) for c in ("HOUR", "QUARTER", "FIVE") for v in files.VERSIONS
             if (v, c) not in todo and _behind(run, v, c, summary)]
    short_charts(run, m, todo, holidays, summary)
    _quick(run, m, again, used)
    _report(run, summary)


def _short_books(run: Run) -> dict[str, list[dict]]:
    """key of the candle store -> the books of that chart that can be read."""
    found = {}
    for key, chart in candles.CHARTS.items():
        paths = [files.book(run.folder, version, chart) for version in files.VERSIONS]
        found[key] = [book for book in (store.read_digest(p) for p in paths if p.exists())
                      if book is not None]
    return found


def _quick(run: Run, m: R.Market, again: dict, used: list[Path]) -> None:
    """quick-*.npz and wanted.json, then the files of new/ that are stored now are deleted."""
    state = run.state
    stored = {key: store.load_candles(run.folder, state[key])
              for key in candles.KEYS if state.get(key)}
    found = _short_books(run)
    state["run"] += 1
    name = quick.build(run.folder, state["run"], m, stored, found)
    del stored
    symbols = candles.followed(m, (r for books_ in found.values() for b in books_
                                   for r in b["trades"].values()))
    candles.wanted(run.folder, m, state, symbols, again)
    candles.clean(run.folder, state, used)
    state["quick"] = name  # last: without it the next run does all of this again
    store.save_state(run.folder, state)
    store.tidy(run.folder, state)


def _report(run: Run, summary: dict) -> None:
    for entry in summary.values():
        run.problems.extend(entry.get("problems", []))
    run.problems.extend(item["text"] for item in run.state.get("check", []))
    run.problems.extend(candles.check_texts(run.state))
    run.problems = short_checks(run.problems)
    days = files.read_json(files.wanted(run.folder)).get("days", [])
    if days:
        run.charts_waiting = candles.waiting_text(days[0])
        print(run.charts_waiting)
    print(f"Prices up to {words.date(run.state['days_through'])}.")
    if run.waiting:
        print(run.waiting)


def evening(folder: Path, clock: Callable[[], datetime], get: nse.Get = nse.get,
            pack: Path | None = None, holidays: set[date] | None = None,
            partial: bool = False) -> int:
    """Add the new days from NSE and work out the books and views. 0 done or waiting.

    `partial`: the app has histories of 5-minute candles that it has not asked yet."""
    pack = store.pack_path() if pack is None else Path(pack)
    holidays = set() if holidays is None else holidays
    return _job("evening", folder, clock,
                lambda run: _evening(run, get, pack, holidays, partial))


# ---------------------------------------------------------------- the chart update

SPLITS_UNKNOWN = "Today's list of splits could not be read."
LOW_OPEN, HIGH_OPEN = 0.75, 1.35  # of the last close: then it may be a split that is not known


def _previous_day(day: int, holidays: set[date], closed: list[int]) -> int:
    """The regular day before `day`."""
    calendar = TradingCalendar(holidays, set())
    d = _date(day) - timedelta(days=1)
    while not calendar.is_regular_day(d) or _number(d) in closed:
        d -= timedelta(days=1)
    return _number(d)


def _today(daily: R.Market, doc: dict, followed: set[str], upto: int) -> tuple[dict, dict]:
    """(symbol -> (starts, prices) of today's candles, symbol -> first missing slot).

    Each stock is cut before its first missing slot: a slot that has neither a candle nor is
    known to have had no trades.
    """
    day = upto // 10000
    due = [slot for slot in files.slots(day) if slot <= upto]
    found, missing = {}, {}
    for symbol in followed:
        rows = [r for r in doc.get("candles", {}).get(symbol, []) if day * 10000 <= r[0] <= upto]
        have = {r[0] for r in rows} | set(doc.get("untraded", {}).get(symbol, []))
        first = next((slot for slot in due if slot not in have), None)
        if first is not None:
            missing[symbol] = first
            rows = [r for r in rows if r[0] < first]
        if rows:
            found[symbol] = candles.arrays(rows)
    return found, missing


def _whole(found: dict, minutes: int, missing: dict, upto: int) -> dict:
    """Candles of `minutes` from today's 5-minute ones: only those that are over and whose slots
    are all there or had no trades."""
    slots = files.slots(upto // 10000)
    out = {}
    for symbol, (t, p) in candles.together(found, minutes).items():
        keep = []
        for at in t.tolist():
            end = slots[slots.index(at):][:minutes // 5][-1]  # its last 5-minute slot
            keep.append(end <= upto and end < missing.get(symbol, end + 1))
        if any(keep):
            out[symbol] = t[keep], p[:, keep]
    return out


def _update(run: Run, upto: int, holidays: set[date]) -> None:
    state = run.state
    if not (state.get("quick") and any(state.get(key) for key in files.KEYS)):
        print("There are no candles for the short charts yet.")
        return
    day = upto // 10000
    before = _previous_day(day, holidays, state.get("closed", []))
    if state["days_through"] < before:
        run.charts_waiting = f"CHARTS WAITING: daily prices of {words.date(before)} are missing"
        print(run.charts_waiting)
        return
    if day <= state["candles_through"]:
        print("The candles of that day are already stored.")
        return
    try:
        daily, kept, peaks = quick.load(run.folder / state["quick"])
    except Exception:
        path = run.folder / state["quick"]
        raise store.Damaged(store.damaged(path, "the short charts")) from None
    quiet = set(state.get("no_candles", []))
    pending = [d for d in daily.days.tolist()
               if state["candles_through"] < d < day and d not in quiet]
    if pending:
        run.charts_waiting = candles.waiting_text(pending[0])
        print(run.charts_waiting)
        return
    path = files.new_day(run.folder, day)
    doc = files.read_day(path)
    if not doc:
        print("There are no candles of that day yet.")
        return
    stocks = candles.latest(daily)
    followed = set(files.read_json(files.wanted(run.folder)).get("symbols", []))
    today, missing = _today(daily, doc, followed, upto)

    why: dict[str, str] = {}  # of the symbols that are left out altogether
    ex = files.read_json(files.ex_today(run.folder))
    if ex.get("day") == day:
        why = {s: "a split or bonus today" for s in followed & set(ex.get("symbols", {}))}
    else:
        run.update_problems.append(SPLITS_UNKNOWN)
        for symbol, (t, p) in today.items():
            s = stocks.get(symbol)
            if s is None or t[0] != files.slots(day)[0]:
                continue
            row = int(np.searchsorted(s.day, np.searchsorted(daily.days, day))) - 1
            if row == len(s.day) - 1:  # the quick market keeps the price of the last day only
                ratio = p[0, 0] / 100 / s.c[-1]
                if not LOW_OPEN <= ratio <= HIGH_OPEN:
                    why[symbol] = "today's open is far from the last close"
    today = {s: v for s, v in today.items() if s not in why}

    slots = files.slots(day)
    done = sum(slot <= upto for slot in slots)
    quarter_over = done % 3 == 0
    quarter_end = slots[done // 3 * 3 - 1] if done >= 3 else 0  # of the last whole quarter
    # "five" has its own left-out stocks; "old" is the one set of 1 HOUR and 15 MIN.
    left = {"five": dict(why), "old": dict(why)}
    paths = {key: {v: files.book(run.folder, v, chart) for v in files.VERSIONS}
             for key, chart in files.KEYS.items()}
    there = {key: [v for v in files.VERSIONS if paths[key][v].exists()]  # an update creates none
             for key in files.KEYS}
    newer: dict[str, dict] = {}  # key -> today's candles of the stocks that reach today
    for key, chart in files.KEYS.items():  # 5 MIN first: its deadline is the nearest
        if key not in kept or not there[key]:
            continue
        old, out = kept[key], left["five" if key == "five" else "old"]
        new = {}
        for symbol in followed - set(why):
            s = stocks.get(symbol)
            if s is None or not candles.reaches(daily, s, old, symbol, day, quiet):
                if candles.last_day(old, symbol) != day:
                    out[symbol] = "candles of earlier days are missing"
            elif symbol in today:
                new[symbol] = today[symbol]
        if key != "five":
            new = _whole(new, files.MINUTES[chart], missing, upto)
        newer[key] = new
    for symbol, slot in missing.items():
        reason = doc.get("failed", {}).get(symbol)
        at = f"candles are missing from {slot % 10000 // 100:02d}:{slot % 100:02d}"
        text = reason if reason and symbol not in today else at
        left["five"].setdefault(symbol, text)
        if slot <= quarter_end:
            left["old"].setdefault(symbol, text)
    for name, charts, shown in (("five", "5 MIN", "five" in newer),
                                ("old", "1 HOUR and 15 MIN", True)):
        out = left[name]
        if out and shown:
            names = [f"{s} ({out[s]})" for s in sorted(out)]
            more = f" and {len(names) - 20} more" if len(names) > 20 else ""
            run.update_problems.append(
                f"{len(names)} stock(s) are left out of the {charts} lists: "
                f"{', '.join(names[:20])}{more}.")

    summary = files.read_json(files.summary(run.folder))
    for key, chart in files.KEYS.items():
        if key not in newer:
            continue
        versions, out = there[key], left["five" if key == "five" else "old"]
        if key != "five":  # a new whole candle, or other stocks are left out than in its lists
            newest = max((int(t[-1]) for t, _ in newer[key].values()), default=0)
            last = max([newest, *(int(t[-1]) for t, _ in kept[key].values())])
            through = {v: (store.read_digest(paths[key][v]) or {"through": 0})["through"]
                       for v in versions}
            versions = [v for v in versions
                        if through[v] < newest or (quarter_over and through[v] <= last
                            and sorted(out) != summary.get(f"{v}-{chart}", {}).get("left", []))]
        if not versions:
            continue
        market = quick.intraday(daily, books.FRAMES[chart],
                                R.add_candles(kept[key], newer[key]), peaks[key])
        for version in versions:
            _one_book(run, daily, market, version, chart, holidays, summary, frozenset(out))
        del market


def update(folder: Path, clock: Callable[[], datetime], upto: int,
           holidays: set[date] | None = None) -> int:
    """The short charts with today's candles up to the 5-minute one that starts at `upto`."""
    holidays = set() if holidays is None else holidays

    def work(run: Run) -> None:
        run.charts_waiting, run.update_problems = "", []
        run.state = store.load_state(run.folder)
        if run.state is None:
            raise store.Damaged("NOT SET UP: run the evening update first.")
        store.tidy(run.folder, run.state)
        _update(run, upto, holidays)

    return _job("update", folder, clock, work, keep=True)


# ---------------------------------------------------------------- the morning list


def _splits_of(get: nse.Get, day: int) -> dict[str, str]:
    """symbol -> NSE's words for the splits, bonuses and demergers of that day."""
    status, body = get(nse.actions_url(day))
    if status != 200:
        raise ValueError(f"HTTP {status}")
    rows, actions = nse._actions(body)
    found = {}
    for symbol, ex in actions:
        if ex == day:
            found[symbol] = next((r["subject"] for r in rows if r["symbol"] == symbol), "")
    return found


def morning(folder: Path, clock: Callable[[], datetime], get: nse.Get = nse.get) -> int:
    """ex-today.json: the stocks that the chart updates leave out today."""

    def work(run: Run) -> None:
        day = _number(run.now().date())
        try:
            symbols = _splits_of(get, day)
        except Exception as failure:
            print(f"{SPLITS_UNKNOWN} ({type(failure).__name__})")
            return
        files.write(files.ex_today(run.folder), files.dump({"day": day, "symbols": symbols}))
        print(f"{len(symbols)} split(s), bonus(es) or demerger(s) today.")

    return _job("morning", folder, clock, work, keep=True)


# ---------------------------------------------------------------- the backtest


def backtest(folder: Path, clock: Callable[[], datetime],
             charts: tuple[str, ...] = files.CHARTS) -> int:
    """BACKTEST of both versions on the charts named. Needs the store."""

    def work(run: Run) -> None:
        run.state = store.load_state(run.folder)
        if run.state is None:
            raise store.Damaged("NOT SET UP: run the evening update first.")
        store.tidy(run.folder, run.state)
        m = store.load_prices(run.folder, run.state)
        R.prepare(m)
        backtests.run(run.folder, m, run.state, run.now(), charts)

    return _job("backtest", folder, clock, work, keep=True)
