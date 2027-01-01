"""The paper trades of one version on one chart: make, follow, compare and mark them.

A record holds prices as R gives them, never rounded. Times are ints: yyyymmdd on DAILY,
yyyymmddhhmm (the start of the candle) on the short charts.
"""

from __future__ import annotations

import copy
from collections.abc import Callable
from dataclasses import replace
from datetime import datetime, time, timedelta
from math import floor

import numpy as np

from scanner.cup import cup_handle_rules as R
from scanner.cup import events, files, words
from scanner.cup.five_minute import FIVE
from scanner.market import IST

FRAMES = {"DAILY": R.DAILY, "HOUR": R.HOUR, "QUARTER": R.QUARTER, "FIVE": FIVE}
START = 20260101  # of the paper trades; 15 MIN and 5 MIN start with their first candle
EARLY = time(9, 0)  # a daily signal saved before this on the buy day is LIVE
CAPITAL = float(R.PLACES * R.ONE_LAKH)
STOPPED_AFTER = 10  # trading days without a candle
# The parts of a record that a split changes, by the time they belong to.
OF_SIGNAL = ("line", "cup_low", "handle_low", "signal_close", "target")
OF_BUY = ("price", "stop", "low_since")
FACT_PRICES = ("line", "low", "handle_low", "close", "ath", "ath_rim", "avg50", "avg150", "avg200",
               "first_close", "ready_low")

Book = dict
NextDay = Callable[[int], int]  # the next regular day after a day


def chart_of(m: R.Market) -> str:
    return next(name for name, frame in FRAMES.items() if frame == m.frame)


def day_of(at: int) -> int:
    return at // 10000 if at > 99_999_999 else at


def moment(day: int, at: time) -> datetime:
    return datetime.combine(datetime.strptime(str(day), "%Y%m%d").date(), at, IST)


def row_of(m: R.Market, s: R.Stock, at: int | None) -> int | None:
    """The row of the stock with that time, None if there is none."""
    if at is None:
        return None
    i = int(np.searchsorted(m.days, at))
    if i >= len(m.days) or m.days[i] != at:
        return None
    row = int(np.searchsorted(s.day, i))
    return row if row < len(s.day) and s.day[row] == i else None


def time_of(m: R.Market, s: R.Stock, row: int) -> int | None:
    return None if row < 0 else int(m.days[s.day[row]])


def key_of(m: R.Market, s: R.Stock, x: R.Line) -> str:
    return f"{s.id}~{time_of(m, s, x.rim)}"


def _num(value: float) -> float | None:
    return None if value != value else float(value)


def deadline(chart: str, at: int, next_day: NextDay) -> datetime:
    """A signal of time `at` is LIVE if it was saved before this."""
    if chart == "DAILY":
        return moment(next_day(at), EARLY)
    length = timedelta(minutes=files.MINUTES[chart])
    final = time(15, 25) if chart == "FIVE" else time(15, 15)  # the start of the last candle
    start = moment(at // 10000, time(at % 10000 // 100, at % 100))
    if start.time() >= final:
        start = moment(next_day(at // 10000), time(9, 15))
    else:
        start += length
    return min(start + length, moment(int(f"{start:%Y%m%d}"), time(15, 30)))


def mark(chart: str, signal: int, state: str, buy: int | None, saved_at: datetime,
         filled_through: int, market: R.Market, next_day: NextDay) -> str:
    """LIVE, REBUILT, or "" for a daily signal that still waits and was saved late."""
    if signal <= filled_through:
        return "REBUILT"
    if chart != "DAILY":
        return "LIVE" if saved_at < deadline(chart, signal, next_day) else "REBUILT"
    if state == "waiting":
        last = int(market.days[-1])
        return "LIVE" if saved_at < moment(next_day(last), EARLY) else ""
    if buy is None:  # not bought: the trading day after the signal day counts
        after = int(np.searchsorted(market.days, signal, side="right"))
        day = int(market.days[after]) if after < len(market.days) else next_day(signal)
    else:
        day = buy
    return "LIVE" if saved_at < moment(day, EARLY) else "REBUILT"


def event_mark(chart: str, at: int, saved: datetime, filled_through: int,
               next_day: NextDay) -> str:
    if at <= filled_through or saved >= deadline(chart, at, next_day):
        return "REBUILT"
    return "LIVE"


def signals(m: R.Market, version: str, since: int) -> list[R.Signal]:
    return (R.final_signals if version == "FINAL" else R.raw_signals)(m, since)


def make(m: R.Market, version: str, signal: R.Signal) -> R.Trade:
    return (R.final_trade if version == "FINAL" else R.raw_trade)(signal)


def first_position(m: R.Market) -> int:
    """Where the signals of the whole calculation start, exactly as check.py."""
    return int(np.searchsorted(m.days, R.FIRST_DAY)) if m.frame == R.DAILY else 0


def nifty_of(daily: R.Market, day: int) -> tuple[float | None, float | None]:
    """Nifty 50 and its 200-day average on the last day up to `day` that has them."""
    known = ~np.isnan(daily.nifty50)
    x = daily.nifty50[known]
    i = int(np.searchsorted(daily.days[known], day, side="right")) - 1
    if i < 0:
        return None, None
    return float(x[i]), _num(R.average(x[: i + 1], 200, 200)[-1])


def facts_of(m: R.Market, daily: R.Market, s: R.Stock, x: R.Line, i: int, up: bool) -> dict:
    """What the ENTRY rules need, as it was on row `i`."""
    day = day_of(int(m.days[s.day[i]]))
    if m.frame != R.DAILY:  # the checks of the stock and the market use the day before
        day = int(daily.days[max(0, int(np.searchsorted(daily.days, day)) - 1)])
    nifty, average = nifty_of(daily, day)
    return {
        "rim": time_of(m, s, x.rim), "low_at": time_of(m, s, x.low_row),
        "done": time_of(m, s, x.done), "ready": time_of(m, s, x.ready),
        "first": time_of(m, s, x.first), "row": time_of(m, s, i),
        "line": float(x.line), "low": float(x.low), "handle_low": float(x.handle_low),
        "cup_days": x.done - x.rim if x.done >= 0 else None,
        "handle_days": i - x.done if x.done >= 0 else None,
        "close": float(s.c[i]), "ath": float(s.ath[i]), "ath_rim": float(s.ath[x.rim]),
        "first_close": float(s.c[x.first]) if x.first >= 0 else None,
        "ready_low": float(s.l[x.ready]) if x.ready >= 0 else None,
        "top": bool(s.top[i]), "s6": _num(s.s6[i]), "s12": _num(s.s12[i]),
        "avg50": _num(s.avg[50][i]), "avg150": _num(s.avg[150][i]),
        "avg200": _num(s.avg[200][i]), "nifty": nifty, "nifty_avg": average,
        "failed": R.limits(s, x, i, up, F=m.frame),
    }


def _locked(s: R.Stock, row: int) -> bool:
    return bool(s.o[row] == s.h[row] == s.l[row] == s.c[row])


def take(rec: dict, m: R.Market, t: R.Trade) -> None:
    """Take over from R's trade what is new: the buy, why not, the sale. A saved buy stays."""
    s = t.stock
    if rec["buy"] is None:
        if t.waiting:
            rec["state"], rec["why"] = "waiting", ""
        elif t.buy < 0:
            rec["state"], rec["why"] = "not bought", t.why
        else:
            price = float(t.price)
            rec.update(state="open", why="", buy=time_of(m, s, t.buy), price=price,
                       stop=float(t.stop) or None, shares=floor(R.ONE_LAKH / price),
                       buy_locked=_locked(s, t.buy))
    # A saved buy: `follow` has made R buy on that candle, so only the sale is taken here.
    if rec["buy"] is None or t.buy < 0 or time_of(m, s, t.buy) != rec["buy"]:
        return
    if t.sell >= 0:
        rec.update(state="closed", sell=time_of(m, s, t.sell), sold=float(t.sold), why=t.why,
                   due=False,
                   sell_locked=rec["buy_locked"] if t.sell == t.buy else _locked(s, t.sell))
    else:
        rec["due"] = bool(t.due)


def stopped_trading(m: R.Market, s: R.Stock) -> bool:
    days = m.days // 10000 if m.frame != R.DAILY else m.days
    return len(np.unique(days[days > days[s.day[-1]]])) >= STOPPED_AFTER


def _reaches(m: R.Market, s: R.Stock, at: int | None) -> bool:
    """True if the stock's candles go up to that time."""
    return at is None or time_of(m, s, len(s.c) - 1) >= at


def _newest_saved(rec: dict) -> int:
    """What a new calculation must have candles up to, to be compared with the record. A record
    that was not bought has no saved time of the reason, so its last candle counts."""
    last = ("last_at",) if rec["state"] == "not bought" else ()
    return max(rec[name] for name in ("signal", "buy", "sell", *last) if rec[name] is not None)


def refresh(rec: dict, m: R.Market, s: R.Stock) -> None:
    """The figures that move with the last candle. They never go back to an older candle."""
    reaches = _reaches(m, s, rec["last_at"])
    if reaches:
        rec["last"], rec["last_at"] = float(s.c[-1]), time_of(m, s, len(s.c) - 1)
        rec["average"] = _num(s.avg[100][-1])
    if rec["buy"] is not None and (reaches or rec["sell"] is not None):
        m, s = _whole(m, s, rec)  # the candle of the buy may be gone
        buy = row_of(m, s, rec["buy"])
        end = row_of(m, s, rec["sell"]) if rec["sell"] is not None else len(s.c) - 1
        if end >= buy:
            low = float(s.l[buy: end + 1].min())
            rec["low_since"] = low if rec["low_since"] is None else min(low, rec["low_since"])
            rec["held"] = end - buy + 1
    rec["stopped"] = rec["state"] in ("open", "waiting") and stopped_trading(m, s)


def record(m: R.Market, daily: R.Market, t: R.Trade, up: bool, now: datetime) -> dict:
    s, x, i = t.stock, t.line, t.signal
    rec = {
        "id": s.id, "symbol": s.symbol, "rim": time_of(m, s, x.rim), "line": float(x.line),
        "cup_low": float(x.low), "cup_low_at": time_of(m, s, x.low_row),
        "done": time_of(m, s, x.done), "ready": time_of(m, s, x.ready),
        "first": time_of(m, s, x.first), "handle_low": float(x.handle_low),
        "signal": time_of(m, s, i), "signal_close": float(s.c[i]), "score": R.score(s, i),
        "saved_at": now.isoformat(), "mark": "", "state": "waiting", "why": "",
        "buy": None, "price": None, "stop": None, "target": float(t.target) or None,
        "shares": None, "sell": None, "sold": None, "due": False, "last": None, "last_at": None,
        "average": None, "low_since": None, "held": None, "buy_locked": False,
        "sell_locked": False, "stopped": False, "late": False, "check": "", "split_check": "",
        "notes": [], "told": [], "facts": facts_of(m, daily, s, x, i, up),
    }
    take(rec, m, t)
    refresh(rec, m, s)
    return rec


# The saved times of a record, each with the record's own price of that candle. Where two have
# the same time, the first one counts.
SAVED = (("buy", "price"), ("sell", "sold"), ("signal", "signal_close"), ("rim", "line"),
         ("cup_low_at", "cup_low"), ("done", "line"), ("ready", "handle_low"), ("first", "line"))


def _whole(m: R.Market, s: R.Stock, rec: dict) -> tuple[R.Market, R.Stock]:
    """The market and the stock with a candle at every saved time of the record.

    A candle that is gone from the data is put back, flat at the record's own price and without
    an average, so that nothing is sold on it. Both are only for R to follow this one record.
    """
    gone: dict[int, float] = {}
    for name, price in SAVED:
        if rec[name] is not None and row_of(m, s, rec[name]) is None:
            gone.setdefault(rec[name], rec[price])
    if not gone:
        return m, s
    at = np.array(sorted(gone), np.int64)
    flat = np.array([gone[t] for t in at.tolist()], float)
    times = m.days[s.day]
    where = np.searchsorted(times, at)
    days = np.union1d(m.days, at)
    o, h, low, c = (np.insert(x, where, flat) for x in (s.o, s.h, s.l, s.c))
    s = replace(s, day=np.searchsorted(days, np.insert(times, where, at)), o=o, h=h, l=low, c=c,
                avg={100: np.insert(s.avg[100], where, np.nan)})
    return replace(m, days=days, stocks={s.id: s}), s


def _rows(m: R.Market, s: R.Stock, rec: dict) -> dict:
    """The rows of the saved times, -1 for a time that the record does not have."""
    return {name: -1 if rec[name] is None else row_of(m, s, rec[name]) for name, _ in SAVED}


def _line(rec: dict, rows: dict) -> R.Line:
    return R.Line(rows["rim"], rec["line"], rec["cup_low"], "signal", rows["signal"],
                  low_row=rows["cup_low_at"], done=rows["done"], ready=rows["ready"],
                  handle_low=rec["handle_low"], first=rows["first"], signal=rows["signal"])


def as_trade(m: R.Market, rec: dict) -> tuple[R.Market, R.Trade] | None:
    """The record as R's trade, for R.story, with its market. None without candles of it."""
    s = m.stocks.get(rec["id"])
    if s is None:
        return None
    m, s = _whole(m, s, rec)
    rows = _rows(m, s, rec)
    return m, R.Trade(
        s, _line(rec, rows), rows["signal"], buy=rows["buy"], price=rec["price"] or 0.0,
        stop=rec["stop"] or 0.0, target=rec["target"] or 0.0, sell=rows["sell"],
        sold=rec["sold"] or 0.0, why=rec["why"], due=rec["due"],
        waiting=rec["state"] == "waiting")


def follow(m: R.Market, version: str, rec: dict) -> tuple[R.Market, R.Trade] | None:
    """R's trade of the saved line, with its market. None without candles of the stock.

    Once the record has a buy, R is not asked for the buy again, as candles can arrive late,
    change or disappear. It gets a signal on the row before the saved buy, and a copy of the
    stock and of the line with which it must buy on that row. So only the sale is worked out,
    from the saved buy on: FINAL with the saved stop, RAW with the saved target.
    """
    s = m.stocks.get(rec["id"])
    if s is None:
        return None
    m, s = _whole(m, s, rec)
    rows = _rows(m, s, rec)
    line, i, frame = _line(rec, rows), rows["signal"], m.frame
    if rec["buy"] is not None:
        buy = rows["buy"]
        i = buy - 1
        o, low, c = s.o.copy(), s.l.copy(), s.c.copy()
        if version == "FINAL":
            # R sets the stop to frame.stop x the open of the buy: here 1.0 x the saved stop.
            # The close before passes the gap check, and no handle low can reject the buy.
            o[buy] = c[i] = rec["stop"]
            frame = replace(frame, stop=1.0)
            line = replace(line, handle_low=0.0)
        else:
            # A line with exactly the saved target (2 x line - low), and a buy candle that is a
            # retest of it. Neither depends on how the saved price was rounded.
            line = replace(line, line=rec["target"] / 2, low=0.0, handle_low=0.0)
            o[buy] = low[buy] = line.line
        s = replace(s, o=o, l=low, c=c)
    return m, make(m, version, R.Signal(s, line, i, [], frame))


def _scale(book: Book, steps: dict, next_through: int) -> list[tuple]:
    """Apply each split after `scaled_through` once. Returns (key, record, day, note)."""
    told = []
    for key, rec in book["trades"].items():
        for day, factor, why in steps.get(rec["id"], ()):
            if day <= book["scaled_through"]:
                continue
            before = {name: rec[name] is not None and day_of(rec[name]) < day
                      for name in ("signal", "buy", "sell", "last_at")}
            if not any(before.values()):
                continue

            def times(names: tuple, of: str) -> None:
                for name in names:
                    if before[of] and rec[name] is not None:
                        rec[name] = rec[name] * factor

            times(OF_SIGNAL, "signal")
            times(OF_BUY, "buy")
            times(("sold",), "sell")
            times(("last", "average"), "last_at")
            if before["signal"]:
                for name in FACT_PRICES:
                    if rec["facts"].get(name) is not None:
                        rec["facts"][name] *= factor
            if before["buy"]:
                rec["shares"] = rec["shares"] / factor
                for part in ("held", "taken"):
                    if key in book["account"][part]:
                        book["account"][part][key] /= factor
                if rec["state"] == "open":
                    note = words.split_note(day, factor)
                    rec["notes"].append(note)
                    told.append((key, rec, day, note))
            if not why:
                rec["split_check"] = words.unexplained(day)
    book["scaled_through"] = max(book["scaled_through"], next_through)
    return told


def _differs(rec: dict, new: dict | None, chart: str, scaled: bool) -> str:
    """What the new calculation says otherwise than the saved record, "" if they agree."""
    most = (0.02 if scaled and chart != "DAILY" else 0.01) + 1e-9
    if new is None:
        return "CHECK PRICES: the new calculation does not find this signal any more."
    far = lambda a, b: abs(a - b) > most
    if far(new["line"], rec["line"]):
        return words.differs_line(new["line"], rec["line"])
    for part, price, does in (("buy", "price", "buys"), ("sell", "sold", "sells")):
        a, b = new[part], rec[part]
        if a is None and b is None:
            continue
        if a is None or b is None or a != b or far(new[price], rec[price]):
            return words.differs(chart, does, new[price], a, rec[price], b)
    if new["state"] != rec["state"]:
        return f"CHECK PRICES: the new calculation says {new['state']}, saved is {rec['state']}."
    return ""


def _plain(m: R.Market, t: R.Trade) -> dict:
    """Only what is compared."""
    s = t.stock
    bought, sold = t.buy >= 0, t.sell >= 0
    state = ("waiting" if t.waiting else "not bought" if not bought
             else "closed" if sold else "open")
    return {"line": float(t.line.line), "state": state,
            "buy": time_of(m, s, t.buy) if bought else None,
            "price": float(t.price) if bought else None,
            "sell": time_of(m, s, t.sell) if sold else None,
            "sold": float(t.sold) if sold else None}


def _belongs(m: R.Market, t: R.Trade, start: int) -> bool:
    """Bought at or after the start, still waiting, or not bought with a signal since then."""
    first = start * 10000 if m.frame != R.DAILY else start
    if t.waiting:
        return True
    return time_of(m, t.stock, t.buy if t.buy >= 0 else t.signal) >= first


def new_book(m: R.Market, version: str, now: datetime, through: int) -> Book:
    chart = chart_of(m)
    start = day_of(int(m.days[0])) if chart in ("QUARTER", "FIVE") else START
    first = start * 10000 if chart != "DAILY" else start
    return {"format": 1, "version": version, "chart": chart, "start": start,
            "filled_at": now.isoformat(), "filled_through": int(m.days[-1]),
            "through": int(m.days[-1]), "scaled_through": through, "trades": {},
            "account": {"through": first - 1, "cash": CAPITAL, "value": CAPITAL, "held": {},
                        "taken": {}, "left": {}},
            "watch": {}}


def stamp(book: Book, found: list[dict], known: set[str], saved: datetime, m: R.Market,
          next_day: NextDay) -> None:
    """Give what this run made the time at which it is saved, and the marks of that time.

    `found` are the events of the run; `known` the keys that the book had before it. Records
    of earlier runs keep their `saved_at`, and so their mark.
    """
    for key, rec in book["trades"].items():
        if key not in known:
            rec["saved_at"] = saved.isoformat()
            rec["mark"] = mark(book["chart"], rec["signal"], rec["state"], rec["buy"], saved,
                               book["filled_through"], m, next_day)
            rec["late"] = rec["mark"] != "LIVE" and rec["signal"] > book["filled_through"]
    for event in found:
        event["saved"] = saved.isoformat()
        event["mark"] = event_mark(book["chart"], event["at"], saved, book["filled_through"],
                                   next_day)


def trade_events(m: R.Market, book: Book, key: str, rec: dict, now: datetime,
                 next_day: NextDay) -> list[dict]:
    """The events of a trade that are not written yet. `told` remembers them."""
    version, chart = book["version"], book["chart"]
    of = f"{version}|{chart}|{key}"
    found = []

    def tell(kind: str, at: int, price: float | None, text: str, tag: str = "") -> None:
        tag = tag or kind
        if tag in rec["told"]:
            return
        rec["told"].append(tag)
        found.append(events.make(
            of, rec["symbol"], rec["line"], at, kind, price, text,
            event_mark(chart, at, now, book["filled_through"], next_day), now.isoformat()))

    known = as_trade(m, rec)
    if known is not None:
        w, t = known
        shares = None if rec["shares"] is None else words.shares(rec["shares"])
        for at, what, price in R.story(w, version, t):
            kind = words.STORY_KINDS[what]
            tell(kind, at, price, words.story_text(chart, what, shares))
        if rec["state"] == "waiting" and version == "RAW":
            tell("waiting", rec["signal"], 1.01 * rec["line"], "Waiting for the retest.")
        if rec["state"] == "not bought":
            s, i = t.stock, t.signal
            ran = rec["why"].startswith("reached the target")
            if ran:
                touched = np.flatnonzero(s.h[i + 1:] >= rec["target"])
                row = i + 1 + int(touched[0]) if len(touched) else len(s.c) - 1
            else:
                row = min(i + 1, len(s.c) - 1)
            tell("ran_away" if ran else "skipped", time_of(w, s, row), None,
                 f"{'Ran away' if ran else 'Skipped'}: {rec['why']}.")
    if rec["stopped"]:
        tell("stopped", rec["last_at"], rec["last"],
             "Stopped trading, counted at its last price.")
    if rec["check"]:
        tell("check", int(m.days[-1]), None, rec["check"])
    elif "check" in rec["told"]:
        rec["told"].remove("check")
    return found


def update(book: Book | None, m: R.Market, version: str, now: datetime, next_day: NextDay,
           full: bool, steps: dict, daily: R.Market | None = None, through: int | None = None,
           since: int | None = None) -> tuple[Book, list[dict]]:
    """Bring a book up to the market's last candle. Returns the changed copy and its events.

    `steps` is stock id -> (day, factor, why); `through` the day up to which prices are now
    adjusted; `since` the position from which signals are looked for (the whole time if None).
    """
    daily = m if daily is None else daily
    through = int(daily.days[-1]) if through is None else through
    filling = book is None
    found: list[dict] = []
    chart = chart_of(m)
    up = m.up()
    since = first_position(m) if since is None else since

    def trades() -> dict:
        return {key_of(m, g.stock, g.line): (g, make(m, version, g))
                for g in signals(m, version, since)}

    if filling:
        book = new_book(m, version, now, through)
        scaled = []
    else:
        book = copy.deepcopy(book)
        book["through"] = max(book["through"], int(m.days[-1]))
        scaled = _scale(book, steps, through)
        for key, rec in book["trades"].items():
            if rec["id"] in m.stocks:
                rec["symbol"] = m.stocks[rec["id"]].symbol
            if rec["state"] not in ("waiting", "open"):
                continue
            found_trade = follow(m, version, rec)
            if found_trade is not None:
                s, due = m.stocks[rec["id"]], rec["due"]
                take(rec, *found_trade)
                if rec["state"] == "open" and not _reaches(m, s, rec["last_at"]):
                    rec["due"] = due  # the candle that made it due is not here
                refresh(rec, m, s)
    new = trades()
    for key, (g, t) in new.items():
        if key not in book["trades"] and _belongs(m, t, book["start"]):
            book["trades"][key] = record(m, daily, t, bool(up[g.stock.day[g.row]]), now)
    for key, rec in book["trades"].items():
        # Without the candles up to what is saved, the mark stays as it is.
        if (full and not filling and rec["id"] in m.stocks
                and _reaches(m, m.stocks[rec["id"]], _newest_saved(rec))):
            other = _plain(m, new[key][1]) if key in new else None
            after = day_of(max(rec["signal"], book["filled_through"]))
            split = any(day > after for day, _, _ in steps.get(rec["id"], ()))
            rec["check"] = _differs(rec, other, chart, split)
        if rec["mark"] not in ("LIVE", "REBUILT"):
            rec["mark"] = mark(chart, rec["signal"], rec["state"], rec["buy"],
                               datetime.fromisoformat(rec["saved_at"]), book["filled_through"],
                               m, next_day)
            rec["late"] = rec["mark"] != "LIVE" and rec["signal"] > book["filled_through"]
        found.extend(trade_events(m, book, key, rec, now, next_day))
    for key, rec, day, note in scaled:
        of = f"{version}|{chart}|{key}"
        found.append(events.make(
            of, rec["symbol"], rec["line"], day, "split", None, note,
            event_mark(chart, day, now, book["filled_through"], next_day), now.isoformat()))
    return book, found
