"""The groups of the LIVE view, and the lines that are watched for the activity."""

from __future__ import annotations

from datetime import datetime

from scanner.cup import cup_handle_rules as R
from scanner.cup import books, events, words
from scanner.cup import five_minute

BACK = {"DAILY": 9, "HOUR": 34, "QUARTER": 49, "FIVE": five_minute.BACK}
RADAR_GROUPS = ("FIRST GREEN CLOSE", "NEAR THE LINE", "RADAR")


def _radar(m: R.Market, version: str) -> list[dict]:
    """R.radar, each row with the key of its line."""
    last = len(m.days) - 1
    by = {s.symbol: s for s in m.stocks.values() if len(s.day) and s.day[-1] == last}
    rows = []
    for row in R.radar(m, version):
        s = by[row["symbol"]]
        done = len(s.c) - 1 - row["handle_days"]
        rim = done - row["cup_days"]
        key = f"{s.id}~{books.time_of(m, s, rim)}"
        rows.append({**row, "id": s.id, "rim_row": rim, "key": key})
    return rows


def groups(m: R.Market, version: str, book: dict) -> dict[str, list[dict]]:
    """SIGNAL, FIRST GREEN CLOSE, NEAR THE LINE, RADAR and JUST CROSSED, in their order."""
    waiting = [{"key": key, **rec} for key, rec in book["trades"].items()
               if rec["state"] == "waiting"]
    if version == "FINAL":
        waiting.sort(key=lambda r: -r["score"])
    else:
        waiting.sort(key=lambda r: abs(r["last"] / (1.01 * r["line"]) - 1))
    found = {"SIGNAL": waiting, **{name: [] for name in RADAR_GROUPS}, "JUST CROSSED": []}
    for row in _radar(m, version):
        found[row["group"]].append(row)
    since = max(0, len(m.days) - 1 - BACK[book["chart"]])
    if version == "FINAL":
        crossed = [g for g in R.final_signals(m, since, True)
                   if g.stock.top[g.row] and len(g.failed) <= 2]
    else:
        crossed = R.raw_signals(m, since)
    found["JUST CROSSED"] = [{"key": books.key_of(m, g.stock, g.line), "signal": g}
                             for g in crossed]
    return found


def count(found: dict) -> int:
    return words.stock_count(found)


def without(found: dict, left: frozenset[str]) -> dict:
    """The groups without the stocks that a chart update leaves out: they are in no list."""
    if not left:
        return found
    return {name: [row for row in rows if (row["signal"].stock.symbol if name == "JUST CROSSED"
                                           else row["symbol"]) not in left]
            for name, rows in found.items()}


def _line_of(m: R.Market, s: R.Stock, version: str, rim: int) -> R.Line | None:
    return next((x for x in R.lines(s, version, rim, m.frame) if x.rim == rim), None)


def watch(m: R.Market, book: dict, found: dict, now: datetime, next_day: books.NextDay,
          left: frozenset[str] = frozenset()) -> list[dict]:
    """Compare the radar rows with the watched lines of the book. Changes `book["watch"]`.

    A line that left the lists but is still alive stays with the group "", so that its events
    are not written again when it comes back. The lines of a stock in `left` stay as they are.
    """
    version, chart = book["version"], book["chart"]
    before, after, told = book["watch"], {}, []

    def tell(key: str, symbol: str, line: float, at: int, kind: str, price: float | None,
             text: str) -> None:
        mark = books.event_mark(chart, at, now, book["filled_through"], next_day)
        told.append(events.make(f"{version}|{chart}|{key}", symbol, line, at, kind, price, text,
                                mark, now.isoformat()))

    last = int(m.days[-1])
    for row in [r for name in RADAR_GROUPS for r in found[name]]:
        key, s = row["key"], m.stocks[row["id"]]
        old = before.get(key)
        formed = bool(row["handle_formed"])
        after[key] = {"group": row["group"], "formed": formed}
        x = _line_of(m, s, version, row["rim_row"])
        if x is None:
            continue
        at = lambda i: books.time_of(m, s, i)
        line = float(x.line)
        if old is None:
            tell(key, s.symbol, line, at(x.done), "cup_complete", float(s.h[x.done]),
                 "Cup complete, price back at the line.")
        if formed and x.ready >= 0 and (old is None or not old["formed"]):
            tell(key, s.symbol, line, at(x.ready), "handle_formed", float(s.l[x.ready]),
                 "Handle formed.")
        if row["group"] == "NEAR THE LINE" and (old is None or old["group"] != row["group"]):
            tell(key, s.symbol, line, last, "near", float(s.c[-1]), "Near the line.")
        if row["group"] == "FIRST GREEN CLOSE" and x.first >= 0:
            tell(key, s.symbol, line, at(x.first), "first_close", float(s.c[x.first]),
                 "First green close above the line.")
    up = m.up()
    for key, old in before.items():
        if key in after:
            continue
        name, _, rim_at = key.rpartition("~")
        s = m.stocks.get(name)
        if s is None or s.symbol in left or not len(s.day) or s.day[-1] != len(m.days) - 1:
            after[key] = old  # no candle now, or left out: it stays watched
            continue
        rim = books.row_of(m, s, int(rim_at))
        x = None if rim is None else _line_of(m, s, version, rim)
        if x is None:
            continue
        line = float(x.line)
        if x.state == "dropped":
            tell(key, s.symbol, line, books.time_of(m, s, x.row), "dropped", None,
                 f"Line dropped: {x.why}.")
        elif x.state == "signal":
            if key in book["trades"]:
                continue  # the events of the trade tell it
            at = books.time_of(m, s, x.signal)
            bad = (R.limits(s, x, x.signal, bool(up[s.day[x.signal]]), F=m.frame)
                   if version == "FINAL" else
                   [] if s.top[x.signal] else ["not one of the 750 most traded stocks"])
            price = float(s.c[x.signal])
            if bad:
                tell(key, s.symbol, line, at, "rejected", price, f"Rejected: {'; '.join(bad)}.")
            else:
                tell(key, s.symbol, line, at, "signal", price, words.SIGNAL_TEXT[version])
        elif not old["group"]:
            after[key] = old  # it left before, and that is told
        else:
            after[key] = {"group": "", "formed": old["formed"]}
            i = len(s.c) - 1
            if version == "FINAL":
                bad = R.limits(s, x, i, True, F=m.frame)
            else:
                bad = [] if s.top[i] else ["not one of the 750 most traded stocks"]
            why = "; ".join(bad) or "another line of this stock is nearer"
            tell(key, s.symbol, line, last, "left", float(s.c[i]), f"Left the list: {why}.")
    book["watch"] = after
    return told
