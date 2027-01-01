"""All texts of the cup and handle strategy, and the view files that the page reads."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime, timedelta
from math import floor

import numpy as np

from scanner.cup import cup_handle_rules as R
from scanner.cup import files

VERSION_NAMES = {"FINAL": "FINAL RULES", "RAW": "RAW PLAN"}
STORY_KINDS = {
    "left rim, the line": "rim",
    "cup low": "cup_low",
    "cup complete, price back at the line": "cup_complete",
    "handle formed": "handle_formed",
    "first green close above the line": "first_close",
    "second green close above the line": "second_close",
    "first green close above the line, signal": "signal",
    "bought at the retest": "bought",
    "bought at the open": "bought",
    "closed below the 100-day average": "below_average",
    "closed below the 100-day average, sell at the next open": "below_average",
    "sold at the stop": "stop",
    "sold at the open": "sold",
    "sold at the target": "target",
}
SIGNAL_TEXT = {"FINAL": "First green close above the line, signal.",
               "RAW": "Second green close above the line."}
ORDER_LABEL = ("More buys than free places: highest 12-month return ÷ average daily range first. "
               "This order is the app's choice, and another order gives quite different yearly "
               "results.")
PAPER_LABELS = [
    "PAPER TRADES: nothing is bought or sold for real.",
    "LIVE: the signal was saved in time to have bought. REBUILT: worked out afterwards.",
    f"{R.COST * 100:g}% costs of the buy amount are counted.",
]
ENDED_STATUS = {"open": "OPEN", "stop": "STOP", "target": "TARGET",
                "average": "BELOW THE {} AVERAGE"}


# ---------------------------------------------------------------- words and figures


def money(x: float | None) -> str | None:
    return None if x is None or x != x else f"{x:,.2f}"


def percent(x: float | None) -> str | None:
    return None if x is None or x != x else f"{x * 100:.2f}%"


def gain(x: float | None) -> str | None:
    """A fraction as per cent, with a sign for gains."""
    return None if x is None or x != x else f"{x * 100:+,.2f}%" if x > 0 else f"{x * 100:,.2f}%"


def gain_rs(x: float) -> str:
    return f"+{x:,.2f}" if x > 0.005 else f"{x:,.2f}"


def date(day: int) -> str:
    return f"{datetime.strptime(str(day), '%Y%m%d'):%d %b %Y}"


def when(at: int | None) -> str | None:
    """A day, or on the short charts the start of a candle."""
    if at is None:
        return None
    if at <= 99_999_999:
        return date(at)
    return f"{date(at // 10000)} {at % 10000 // 100:02d}:{at % 100:02d}"


def candle_over(at: int, chart: str) -> datetime:
    """When the candle that starts at `at` ends, never after the close."""
    start = datetime.strptime(str(at), "%Y%m%d%H%M")
    end = start + timedelta(minutes=files.MINUTES[chart])
    return min(end, start.replace(hour=15, minute=30))


def candle_end(at: int, chart: str) -> str:
    return f"{candle_over(at, chart):%d %b %Y, %H:%M}"


def size(x: float) -> str:
    """A size of a frame as per cent, also with half per cents: 0.035 is 3.5%."""
    return f"{round(x * 100, 2):g}%"


def shares(q: float) -> str:
    return f"{round(q):,}" if abs(q - round(q)) < 1e-6 else f"{q:,.2f}"


def unit(chart: str) -> str:
    return "days" if chart == "DAILY" else "candles"


def hundred(chart: str) -> str:
    return "100-day" if chart == "DAILY" else "100-candle"


def story_text(chart: str, what: str, count: str | None) -> str:
    text = what.replace("100-day", hundred(chart))
    text = text[0].upper() + text[1:]
    if STORY_KINDS[what] == "bought" and count:
        text += f", {count} shares"
    return text + "."


def split_note(day: int, factor: float) -> str:
    return (f"Split or bonus on {date(day)}: prices x {factor:.4g}, "
            f"shares x {1 / factor:.4g}.")


def unexplained(day: int) -> str:
    return f"CHECK PRICES: prices were rescaled on {date(day)} and NSE's list gives no reason."


def differs_line(new: float, saved: float) -> str:
    return (f"CHECK PRICES: the new calculation has the line at {money(new)}, saved is "
            f"{money(saved)}.")


def differs(chart: str, does: str, new: float | None, new_at: int | None, saved: float | None,
            saved_at: int | None) -> str:
    what = "buy" if does == "buys" else "sale"
    if new_at is None:
        return (f"CHECK PRICES: the new calculation has no {what}, saved is {money(saved)} on "
                f"{when(saved_at)}.")
    text = f"CHECK PRICES: the new calculation {does} at {money(new)} on {when(new_at)}"
    if saved_at is None:
        return f"{text}, saved has no {what}."
    on = "" if saved_at == new_at else f" on {when(saved_at)}"
    return f"{text}, saved is {money(saved)}{on}."


def table(title: str, columns: list, rows: list, note: str = "", live: bool = False) -> dict:
    return {"title": title, "note": note, "live": live, "columns": columns, "rows": rows}


def row(key: str, tone: str, cells: list) -> dict:
    return {"key": key, "tone": tone, "cells": cells}


# ---------------------------------------------------------------- one trade


def bought(rec: dict) -> bool:
    return rec["buy"] is not None


def price_of(rec: dict) -> float:
    return rec["sold"] if rec["state"] == "closed" else rec["last"]


def pnl(rec: dict, q: float) -> float:
    return q * (price_of(rec) - rec["price"]) - R.COST * q * rec["price"]


def result(rec: dict) -> float:
    return price_of(rec) / rec["price"] - 1 - R.COST


def check_of(rec: dict) -> str:
    return rec["check"] or rec["split_check"]


def status(rec: dict, version: str, chart: str) -> tuple[str, str]:
    """(STATUS, tone), the first that fits."""
    state = rec["state"]
    if not bought(rec):
        if check_of(rec):
            return "CHECK PRICES", "warn"
        if state == "not bought":
            return rec["why"], "out"
        if rec["stopped"]:
            return "STOPPED TRADING", "warn"
        return ("BUY AT THE NEXT OPEN" if version == "FINAL" else "WAITING FOR THE RETEST"), "wait"
    if check_of(rec):
        text, tone = "CHECK PRICES", "warn"
    elif state == "open":
        if rec["stopped"]:
            text, tone = "STOPPED TRADING", "warn"
        elif rec["due"]:
            text, tone = "SELL AT THE NEXT OPEN", "warn"
        else:
            text, tone = "HOLD", "signal"
    else:
        tone = "out"
        text = {"stop": "STOP", "target": "TARGET",
                "average": f"BELOW THE {hundred(chart).upper()} AVERAGE"}[rec["why"]]
    if rec["buy_locked"] or rec["sell_locked"]:
        text += ", LOCKED, you may not get this price"
    return text, tone


def mark_text(rec: dict) -> str:
    return rec["mark"] or "SET AT THE BUY"


# ---------------------------------------------------------------- ENTRY and EXIT


def _state(failed: list[str], start: str) -> str:
    return "FAILED" if any(text.startswith(start) for text in failed) else "PASSED"


def _top(rank: float | None) -> str:
    if rank is None:
        return "no figure (must be in the top 20%)"
    return f"in the top {(1 - rank) * 100:.1f}% (must be in the top 20%)"


def entry(version: str, chart: str, frame: R.Frame, f: dict, rec: dict | None) -> list[list]:
    """Every buying rule with its real figure. `f`: the saved facts, `rec`: None before a signal."""
    u = unit(chart)
    line, low, handle_low = f["line"], f["low"], f["handle_low"]
    depth = (line - low) / line
    floor_ = low + .4 * (line - low)
    signal = None if rec is None else rec["signal"]
    failed = f["failed"]
    done = "PASSED" if f["done"] else "WAITING"
    rim = [f"Left rim, the line: above the {8 if version == 'FINAL' else 10} body tops before it",
           f"{money(line)} on {when(f['rim'])}", "PASSED"]
    ready_text = (f"low {money(f['ready_low'])} on {when(f['ready'])}" if f["ready"]
                  else "no such low yet")
    ready = "PASSED" if f["ready"] else "WAITING"
    if version == "FINAL":
        rows = [
            rim,
            ["Cup depth", f"{depth:.1%} ({size(frame.depth)} to {size(frame.deepest)})", "PASSED"],
            [f"Cup complete: a high at 97% of the line, 20 {u} or more after the rim",
             f"{f['cup_days']} {u} after the rim, on {when(f['done'])}", done],
            [f"Handle ready: a low at or below the line and {frame.dip:g} x the highest price",
             ready_text, ready],
            ["Handle low not below the cup low + 40% of the depth",
             f"{money(handle_low)} (at least {money(floor_)})", "PASSED"],
            ["Green close above the line after one at or below it, from the 3rd "
             f"{u[:-1]} after the cup was complete",
             f"close {money(rec['signal_close'])} on {when(signal)}" if signal
             else f"close {money(f['close'])}, line {money(line)}",
             "PASSED" if signal else "WAITING"],
            ["Nifty 50 above its 200-day average",
             f"{money(f['nifty'])}, average {money(f['nifty_avg'])}", _state(failed, "Nifty 50")],
            ["Among the 750 most traded stocks", "yes" if f["top"] else "no",
             _state(failed, "not one of the 750")],
            ["6-month return in the top 20%", _top(f["s6"]), _state(failed, "6-month return")],
            ["12-month return in the top 20%", _top(f["s12"]), _state(failed, "12-month return")],
            ["50, 150 and 200-day averages in order",
             f"{money(f['avg50'])}, {money(f['avg150'])}, {money(f['avg200'])}",
             _state(failed, "the 50, 150")],
            ["Line at least 75% of the all-time high",
             f"line {money(line)}, all-time high {money(f['ath'])} ({line / f['ath']:.1%})",
             _state(failed, "the line is more than")],
            ["Cup length", f"{f['cup_days']} {u} (35 to 250)", _state(failed, "the cup is ")],
            ["Handle length", f"{f['handle_days']} {u} (at most 25)",
             _state(failed, "the handle is ")],
            ["Handle low below the line",
             f"{(line - handle_low) / line:.1%} (at most {size(frame.handle)})",
             _state(failed, "the handle low is more than")],
        ]
        if not signal:  # only the signal day decides
            rows[-2][2] = "WAITING"
        return rows
    first, second = f["first"], signal
    rows = [
        rim,
        ["Line at least 10% below the all-time high",
         f"{1 - line / f['ath_rim']:.1%} below {money(f['ath_rim'])}", "PASSED"],
        ["Cup depth", f"{depth:.1%} (at least {size(frame.raw_depth)})", "PASSED"],
        [f"Cup complete: a high at 98% of the line, 30 {u} or more after the rim",
         f"{f['cup_days']} {u} after the rim, on {when(f['done'])}", done],
        [f"Handle formed: a low at or below {frame.raw_dip:g} x the line", ready_text, ready],
        ["Handle low not below the cup low + 40% of the depth",
         f"{money(handle_low)} (at least {money(floor_)})", "PASSED"],
        [f"First green close above the line, from the 5th {u[:-1]} after the cup was complete",
         f"{money(f['first_close'])} on {when(first)}" if first else "not yet",
         "PASSED" if first else "WAITING"],
        [f"Second green close within 7 {u}",
         f"{money(rec['signal_close'])} on {when(second)}" if second else "not yet",
         "PASSED" if second else "WAITING"],
        ["Among the 750 most traded stocks on that day", "yes" if f["top"] else "no",
         ("PASSED" if f["top"] else "FAILED") if second else "WAITING"],
    ]
    name = "Retest: a low at or below 1.01 x the line, before the target"
    if rec is not None and bought(rec):
        rows.append([name, f"bought at {money(rec['price'])} on {when(rec['buy'])}", "PASSED"])
    elif rec is not None and rec["state"] == "not bought":
        rows.append([name, rec["why"], "FAILED"])
    else:
        rows.append([name, f"buy price {money(1.01 * line)}", "WAITING"])
    return rows


def exit_rows(version: str, chart: str, frame: R.Frame, rec: dict | None) -> list[list]:
    """Each selling rule with its real price, as waiting, done or not used."""
    if rec is None:
        return []
    got, why = bought(rec), rec["why"]
    skipped = rec["state"] == "not bought"
    buy_state = "done" if got else "not used" if skipped else "waiting"

    def state(reason: str) -> str:
        if got and rec["state"] == "closed":
            return "done" if why == reason else "not used"
        return "not used" if skipped else "waiting"

    if version == "FINAL":
        close = rec["signal_close"]
        return [
            [f"Buy at the next open; skip above {frame.gap:g} x the signal close or at or below "
             "the handle low",
             money(rec["price"] if got else frame.gap * close), buy_state],
            [f"Stop {round((1 - frame.stop) * 100)}% below the buy price",
             money(rec["stop"] if got else frame.stop * close), state("stop")],
            [f"Sell at the next open after a close below the {hundred(chart)} average",
             money(rec["average"]), state("average")],
        ]
    return [
        ["Buy at the retest, at 1.01 x the line or a lower open",
         money(rec["price"] if got else 1.01 * rec["line"]), buy_state],
        ["Sell at the target: line + cup depth, from the candle after the buy"
         if chart != "DAILY" else "Sell at the target: line + cup depth, from the day after "
         "the buy", money(rec["target"]), state("target")],
        ["Stop", "NO STOP, by the plan", "not used"],
    ]


# ---------------------------------------------------------------- one book on one chart


@dataclass
class Page:
    """What the view files of one version on one chart are made from."""

    version: str
    chart: str
    m: R.Market  # of the chart
    daily: R.Market
    book: dict
    found: dict  # lists.groups
    names: dict

    def name(self, symbol: str) -> str:
        return self.names.get(symbol) or symbol


def _head(p: Page) -> tuple[str, str]:
    last = int(p.m.days[-1])
    up = bool(p.m.up()[-1])
    known = ~np.isnan(p.daily.nifty50)
    days, x = p.daily.days[known], p.daily.nifty50[known]
    if p.chart == "DAILY":
        start = f"PRICES UP TO {date(last)}"
        i, of = len(x) - 1, ""
    else:
        start = f"CANDLES UP TO {candle_end(last, p.chart)}"
        i = int(np.searchsorted(days, last // 10000)) - 1
        of = f" ({date(int(days[i]))})"
    average = R.average(x[: i + 1], 200, 200)[-1]
    text = (f"{start} · NIFTY 50 {money(float(x[i]))} · 200-DAY AVERAGE {money(float(average))}"
            f"{of} · {'BUYING ALLOWED' if up else 'NO NEW BUYS'}")
    if p.version == "RAW":
        text += " · THE RAW PLAN IGNORES THE MARKET"
    return text, "signal" if up else "warn"


def upto(p: Page) -> str:
    last = int(p.m.days[-1])
    return date(last) if p.chart == "DAILY" else candle_end(last, p.chart)


def _away(x: float) -> str:
    return f"{x * 100:.2f}% below" if x >= 0 else f"{-x * 100:.2f}% above"


def _live_columns(p: Page, left: bool, extra: list) -> list:
    u = unit(p.chart).upper()
    columns = [["SYMBOL", "symbol"], ["STATUS", "status"], ["CLOSE", "num"], ["LINE", "num"],
               ["TO THE LINE", ""], ["CUP LOW", "num"], ["CUP DEPTH", "num"],
               ["HANDLE LOW", "num"], [f"{u} IN CUP", "num"], [f"{u} IN HANDLE", "num"]]
    if left:
        columns.append([f"{u} LEFT", "num"])
    if p.version == "RAW":
        columns.append(["TARGET", "num"])
    return columns + extra + [["COMPANY", "wrap"]]


def _live_cells(symbol: str, text: str, close: float, line: float, low: float, handle_low: float,
                cup: int, handle: int) -> list:
    return [symbol, text, money(close), money(line), _away(line / close - 1), money(low),
            percent((line - low) / line), money(handle_low), f"{cup:,}", f"{handle:,}"]


def _signal_rows(p: Page) -> tuple[list, list]:
    frame, rows = p.m.frame, []
    for order, rec in enumerate(p.found["SIGNAL"], 1):
        f = rec["facts"]
        text, tone = status(rec, p.version, p.chart)
        cells = _live_cells(rec["symbol"], text, rec["last"], rec["line"], rec["cup_low"],
                            rec["handle_low"], f["cup_days"], f["handle_days"])
        if p.version == "FINAL":
            close = rec["signal_close"]
            cells += [str(order), when(rec["signal"]), money(frame.gap * close),
                      money(rec["handle_low"]), money(frame.stop * close),
                      f"{floor(R.ONE_LAKH / close):,}"]
        else:
            buy = 1.01 * rec["line"]
            s = p.m.stocks.get(rec["id"])
            since = None if s is None else int(
                len(s.day) - np.searchsorted(p.m.days[s.day], rec["signal"], side="right"))
            cells += [money(rec["target"]), money(buy), _away(buy / rec["last"] - 1),
                      None if since is None else f"{since:,}"]
        rows.append(row(rec["key"], "signal" if tone == "wait" else tone,
                        cells + [p.name(rec["symbol"])]))
    if p.version == "FINAL":
        extra = [["ORDER", "num"], ["SIGNAL ON", ""], ["HIGHEST PRICE TO PAY", "num"],
                 ["MUST OPEN ABOVE", "num"], ["STOP IF BOUGHT AT THE CLOSE", "num"],
                 ["SHARES FOR RS 1,00,000", "num"]]
    else:
        extra = [["BUY PRICE", "num"], ["HOW FAR AWAY", ""],
                 [f"{unit(p.chart).upper()} SINCE THE SECOND CLOSE", "num"]]
    return _live_columns(p, False, extra), rows


def _radar_rows(p: Page, group: str) -> list:
    rows = []
    for r in p.found[group]:
        if group == "FIRST GREEN CLOSE":
            text, tone = "FIRST GREEN CLOSE", "watch"
        elif p.version == "FINAL" and r["close"] > r["line"]:
            text, tone = "ABOVE THE LINE, must first close back at or below it", "warn"
        else:
            text = "HANDLE FORMED" if r["handle_formed"] else "WAITING FOR THE HANDLE"
            tone = "watch" if group == "NEAR THE LINE" else "wait"
        cells = _live_cells(r["symbol"], text, r["close"], r["line"], r["cup_low"],
                            r["handle_low"], r["cup_days"], r["handle_days"])
        cells.append(f"{r['days_left']:,}")
        if p.version == "RAW":
            cells.append(money(r["target"]))
        rows.append(row(r["key"], tone, cells + [p.name(r["symbol"])]))
    return rows


def _crossed_status(p: Page, g: R.Signal, rec: dict | None, trade: R.Trade) -> tuple[str, str]:
    if g.failed:
        return f"REJECTED: {'; '.join(g.failed)}", "out"
    if rec is not None:
        state, why = rec["state"], rec["why"]
        price = rec["price"]
    else:
        state = ("waiting" if trade.waiting else "not bought" if trade.buy < 0 else "open")
        why, price = trade.why, trade.price
    if state == "waiting":
        return ("BUY AT THE NEXT OPEN" if p.version == "FINAL"
                else "WAITING FOR THE RETEST"), "signal"
    if state == "not bought":
        if why.startswith("reached the target"):
            return "RAN AWAY", "out"
        return f"SKIPPED: {why}", "out"
    return f"BOUGHT AT {money(price)}", "signal"


def _crossed_rows(p: Page) -> list:
    rows = []
    for item in p.found["JUST CROSSED"]:
        g, key = item["signal"], item["key"]
        s, x, i = g.stock, g.line, g.row
        rec = p.book["trades"].get(key)
        trade = (R.final_trade if p.version == "FINAL" else R.raw_trade)(g)
        text, tone = _crossed_status(p, g, rec, trade)
        cells = _live_cells(s.symbol, text, float(s.c[-1]), float(x.line), float(x.low),
                            float(x.handle_low), x.done - x.rim, i - x.done)
        if p.version == "RAW":
            cells.append(money(float(x.target)))
        cells += [when(int(p.m.days[s.day[i]])), p.name(s.symbol)]
        rows.append(row(key, tone, cells))
    return rows


def live_view(p: Page) -> dict:
    head, tone = _head(p)
    columns, rows = _signal_rows(p)
    tables = [table(f"SIGNAL ({len(rows)})", columns, rows, live=True)]
    for group in ("FIRST GREEN CLOSE", "NEAR THE LINE", "RADAR"):
        if group == "FIRST GREEN CLOSE" and p.version == "FINAL":
            continue
        rows = _radar_rows(p, group)
        tables.append(table(f"{group} ({len(rows)})", _live_columns(p, True, []), rows,
                            live=group != "RADAR"))
    rows = _crossed_rows(p)
    tables.append(table(f"JUST CROSSED ({len(rows)})",
                        _live_columns(p, False, [["SIGNAL ON", ""]]), rows))
    return _view(p, "live", "LIVE", head, tone, [ORDER_LABEL], tables)


def stock_count(found: dict) -> int:
    """How many stocks are in SIGNAL, FIRST GREEN CLOSE and NEAR THE LINE."""
    return len({r["id"] for g in ("SIGNAL", "FIRST GREEN CLOSE", "NEAR THE LINE")
                for r in found[g]})


def _view(p: Page, view: str, title: str, head: str, tone: str, labels: list,
          tables: list) -> dict:
    return {"version": p.version, "chart": p.chart, "view": view, "title": title, "head": head,
            "tone": tone, "count": stock_count(p.found), "labels": labels, "tables": tables}


def _trade_columns(p: Page) -> list:
    return [["SYMBOL", "symbol"], ["STATUS", "status"], ["P&L RS", "gain"], ["P&L %", "gain"],
            ["COMPANY", "wrap"], ["MARK", ""], ["LINE", "num"], ["SIGNAL ON", ""],
            ["BOUGHT", ""], ["BUY", "num"], ["SHARES", "num"], ["AMOUNT", "num"],
            ["STOP" if p.version == "FINAL" else "TARGET", "num"], ["PRICE", "num"],
            ["SOLD ON", ""], ["SOLD AT", "num"],
            [f"{unit(p.chart).upper()} HELD", "num"]]


def _trade_row(p: Page, key: str, rec: dict) -> dict:
    text, tone = status(rec, p.version, p.chart)
    got = bought(rec)
    q = rec["shares"]
    level = rec["stop"] if p.version == "FINAL" else rec["target"]
    return row(key, tone, [
        rec["symbol"], text,
        gain_rs(pnl(rec, q)) if got else None, gain(result(rec)) if got else None,
        p.name(rec["symbol"]), mark_text(rec), money(rec["line"]), when(rec["signal"]),
        when(rec["buy"]), money(rec["price"]), shares(q) if got else None,
        money(q * rec["price"]) if got else None, money(level),
        None if rec["state"] == "closed" else money(rec["last"]),  # not the price of today
        when(rec["sell"]), money(rec["sold"]),
        f"{rec['held']:,}" if rec["held"] else None,
    ])


def setups_view(p: Page) -> dict:
    trades = p.book["trades"]

    def total(name: str, mark: str | None) -> dict:
        T = [r for r in trades.values() if bought(r) and (mark is None or r["mark"] == mark)]
        closed = [r for r in T if r["state"] == "closed"]
        won = sum(result(r) > 0 for r in closed)
        money_ = sum(pnl(r, r["shares"]) for r in T)
        return row("", "wait", [name, f"{len(T):,}", f"{len(T) - len(closed):,}",
                                f"{len(closed):,}",
                                percent(won / len(closed)) if closed else None, gain_rs(money_)])

    tables = [table("TOTALS", [["TRADES OF", ""], ["TRADES", "num"], ["OPEN", "num"],
                               ["CLOSED", "num"], ["WIN RATE", "num"], ["P&L RS", "gain"]],
                    [total("ALL TRADES", None), total("LIVE ONLY", "LIVE")])]
    for name, state in (("WAITING", "waiting"), ("OPEN", "open"), ("CLOSED", "closed"),
                        ("NOT BOUGHT", "not bought")):
        chosen = [(k, r) for k, r in trades.items() if r["state"] == state]
        chosen.sort(key=lambda kr: (-kr[1]["signal"], kr[1]["symbol"]))
        rows = [_trade_row(p, k, r) for k, r in chosen]
        tables.append(table(f"{name} ({len(rows)})", _trade_columns(p), rows,
                            live=state in ("waiting", "open")))
    head, tone = _head(p)
    return _view(p, "setups", "TRADE SETUPS", head, tone, PAPER_LABELS, tables)


def portfolio_view(p: Page) -> dict:
    trades, account = p.book["trades"], p.book["account"]
    held, taken = account["held"], account["taken"]
    closed = [k for k in taken if k not in held]
    won = sum(result(trades[k]) > 0 for k in closed)
    tables = [table(
        "ACCOUNT", [["ACCOUNT VALUE", "num"], ["CASH", "num"], ["PROFIT OR LOSS RS", "gain"],
                    ["PLACES USED", ""], ["TRADES CLOSED", "num"], ["WON", "num"]],
        [row("", "wait", [money(account["value"]), money(account["cash"]),
                          gain_rs(account["value"] - R.PLACES * R.ONE_LAKH),
                          f"{len(held)} of {R.PLACES}", f"{len(closed):,}", f"{won:,}"])])]
    columns = [["SYMBOL", "symbol"], ["STATUS", "status"], ["P&L RS", "gain"], ["P&L %", "gain"],
               ["BOUGHT ON", ""], [f"{unit(p.chart).upper()} HELD", "num"], ["SHARES", "num"],
               ["BUY", "num"], ["PRICE", "num"]]
    if p.version == "FINAL":
        columns += [["STOP", "num"], ["TO THE STOP", ""],
                    [f"{hundred(p.chart).upper()} AVERAGE", "num"], ["TO THE AVERAGE", ""]]
    else:
        columns += [["TARGET", "num"], ["TO THE TARGET", ""], ["DEEPEST FALL SINCE BUYING", "gain"]]
    columns.append(["COMPANY", "wrap"])

    def to(level: float | None, price: float) -> str | None:
        return None if not level else _away(level / price - 1)

    rows = []
    for k, q in held.items():
        r = trades[k]
        text, tone = status(r, p.version, p.chart)
        cells = [r["symbol"], text, gain_rs(pnl(r, q)), gain(result(r)), when(r["buy"]),
                 f"{r['held']:,}" if r["held"] else None, shares(q), money(r["price"]),
                 money(r["last"])]
        if p.version == "FINAL":
            cells += [money(r["stop"]), to(r["stop"], r["last"]), money(r["average"]),
                      to(r["average"], r["last"])]
        else:
            fall = None if r["low_since"] is None else min(0.0, r["low_since"] / r["price"] - 1)
            cells += [money(r["target"]), to(r["target"], r["last"]), gain(fall)]
        rows.append(row(k, tone, cells + [p.name(r["symbol"])]))
    tables.append(table(f"OPEN ({len(rows)})", columns, rows, live=True))
    rows = []
    for k in sorted(closed, key=lambda k: -(trades[k]["sell"] or 0)):
        r, q = trades[k], taken[k]
        text, tone = status(r, p.version, p.chart)
        rows.append(row(k, tone, [r["symbol"], text, gain_rs(pnl(r, q)), gain(result(r)),
                                  when(r["buy"]), shares(q), money(r["price"]), when(r["sell"]),
                                  money(r["sold"]), p.name(r["symbol"])]))
    tables.append(table(f"CLOSED ({len(rows)})", [
        ["SYMBOL", "symbol"], ["STATUS", "status"], ["P&L RS", "gain"], ["P&L %", "gain"],
        ["BOUGHT ON", ""], ["SHARES", "num"], ["BUY", "num"], ["SOLD ON", ""], ["SOLD AT", "num"],
        ["COMPANY", "wrap"]], rows))
    rows = []
    for k, why in sorted(account["left"].items(), key=lambda kw: -trades[kw[0]]["buy"]):
        r = trades[k]
        rows.append(row(k, "out", [r["symbol"], why, when(r["signal"]), when(r["buy"]),
                                   money(r["price"]), p.name(r["symbol"])]))
    tables.append(table(f"LEFT OUT ({len(rows)})", [
        ["SYMBOL", "symbol"], ["STATUS", "status"], ["SIGNAL ON", ""], ["BOUGHT", ""],
        ["BUY", "num"], ["COMPANY", "wrap"]], rows))
    head, tone = _head(p)
    return _view(p, "portfolio", "PORTFOLIO", head, tone, PAPER_LABELS, tables)


def levels(p: Page) -> dict:
    """What the live prices are compared with."""
    frame, found = p.m.frame, {}

    def add(key: str, ident: str, symbol: str, kind: str, line: float, **more) -> None:
        s = p.daily.stocks.get(ident)
        day = None if s is None else [float(x[-1]) for x in (s.o, s.h, s.l, s.c)]
        found[key] = {"symbol": symbol, "kind": kind, "line": float(line), "low": None,
                      "high": None, "buy": None, "stop": None, "target": None, "since": None,
                      **more, "day": day}

    for kind, group in (("first", "FIRST GREEN CLOSE"), ("near", "NEAR THE LINE")):
        for r in p.found[group]:
            add(r["key"], r["id"], r["symbol"], kind, r["line"],
                target=float(r["target"]) if p.version == "RAW" else None)
    for rec in p.found["SIGNAL"]:
        final = p.version == "FINAL"
        add(rec["key"], rec["id"], rec["symbol"], "signal", rec["line"],
            low=rec["handle_low"] if final else None,
            high=frame.gap * rec["signal_close"] if final else None,
            buy=None if final else 1.01 * rec["line"], target=rec["target"], since=rec["signal"])
    for key, rec in p.book["trades"].items():
        if rec["state"] == "open":
            add(key, rec["id"], rec["symbol"], "open", rec["line"], stop=rec["stop"],
                target=rec["target"], since=rec["buy"])
    return {"rows": found}


def _details_line(key: str, symbol: str, name: str, more: dict) -> str:
    return json.dumps({"key": key, "symbol": symbol, "name": name, **more}, ensure_ascii=False,
                      separators=(",", ":"))


def details(p: Page, shown: list[str], facts_of) -> str:
    """One line for each row of live, setups and portfolio. `facts_of(stock, line, row, up)`."""
    frame, trades = p.m.frame, p.book["trades"]
    radar = {r["key"]: r for g in ("FIRST GREEN CLOSE", "NEAR THE LINE", "RADAR")
             for r in p.found[g]}
    crossed = {item["key"]: item["signal"] for item in p.found["JUST CROSSED"]}
    lines = []
    for key in dict.fromkeys(k for k in shown if k):
        rec = trades.get(key)
        if rec is not None:
            notes = rec["notes"] + ([check_of(rec)] if check_of(rec) else [])
            lines.append(_details_line(key, rec["symbol"], p.name(rec["symbol"]), {
                "entry": entry(p.version, p.chart, frame, rec["facts"], rec),
                "exit": exit_rows(p.version, p.chart, frame, rec), "notes": notes}))
            continue
        if key in radar:
            r = radar[key]
            s = p.m.stocks[r["id"]]
            x = next(x for x in R.lines(s, p.version, r["rim_row"], frame)
                     if x.rim == r["rim_row"])
            i, notes = len(s.c) - 1, []
        elif key in crossed:
            g = crossed[key]
            s, x, i = g.stock, g.line, g.row
            notes = [f"Rejected: {'; '.join(g.failed)}."] if g.failed else []
        else:
            continue
        facts = facts_of(s, x, i)
        signal = None
        if key in crossed:
            signal = {"signal": int(p.m.days[s.day[i]]), "signal_close": float(s.c[i]),
                      "state": "not bought" if notes else "waiting", "buy": None,
                      "why": "rejected on the signal day"}
        lines.append(_details_line(key, s.symbol, p.name(s.symbol), {
            "entry": entry(p.version, p.chart, frame, facts, signal), "exit": [],
            "notes": notes}))
    return "".join(line + "\n" for line in lines)


def dump(data: dict) -> bytes:
    return json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def write_views(folder, p: Page, facts_of) -> None:
    views = {"live": live_view(p), "setups": setups_view(p), "portfolio": portfolio_view(p)}
    shown = [r["key"] for view in views.values() for t in view["tables"] for r in t["rows"]]
    for name, view in views.items():
        files.write(files.view(folder, p.version, p.chart, f"{name}.json"), dump(view))
    files.write(files.view(folder, p.version, p.chart, "levels.json"), dump(levels(p)))
    files.write(files.view(folder, p.version, p.chart, "details.jsonl"),
                details(p, shown, facts_of).encode("utf-8"))


# ---------------------------------------------------------------- BACKTEST

CHART_ORDER = ("FIVE", "QUARTER", "HOUR", "DAILY")


def _figure_rows(results: dict, columns: list) -> list:
    """Every figure, one row each; `columns` are (result or None, is it the Nifty 500)."""
    def cells(of, nifty=None) -> list:
        found = []
        for result_, index in columns:
            if result_ is None:
                found.append(None)
            elif index:
                found.append(nifty(result_) if nifty else None)
            else:
                found.append(of(result_))
        return found

    def figure(name: str, show):
        return cells(lambda r: show(r["figures"][name]) if r["figures"] else None)

    def account(name: str, show, nifty: str | None = None):
        get = lambda r, key: (show(r["account"][key])
                              if r["account"] and key in r["account"] else None)
        return cells(lambda r: get(r, name),
                     (lambda r: get(r, nifty)) if nifty else None)

    count = lambda x: f"{int(x):,}"
    first = next(r for r, _ in columns if r is not None)
    reasons = sorted({why for r, _ in columns if r for why in r["never"]})
    rows = [
        ["From", cells(lambda r: date(r["start"]), lambda r: date(r["start"]))],
        ["Signals", cells(lambda r: count(r["signals"]))],
        *[[f"Not bought: {why}", cells(lambda r, why=why: count(r["never"].get(why, 0)))]
          for why in reasons],
        ["Still waiting for a buy", cells(lambda r: count(r["waiting"]))],
        ["Trades", figure("trades", count)],
        ["Won", figure("won", percent)],
        ["Average trade", figure("average", gain)],
        ["Middle trade", figure("middle", gain)],
        ["Average winner", figure("average_winner", gain)],
        ["Average loser", figure("average_loser", gain)],
        ["Best trade", figure("best", gain)],
        ["Worst trade", figure("worst", gain)],
        ["Worst 1 in 100", figure("worst_1_in_100", gain)],
        [f"Average {'days' if first['chart'] == 'DAILY' else 'candles'} held",
         figure("days_held", lambda x: f"{x:,.0f}")],
        ["Still open", figure("still_open", count)],
        ["8-stock account at the end, Rs", account("end", money)],
    ]
    if any(r and r["account"] and "a_year" in r["account"] for r, _ in columns):
        rows.append(["8-stock account, a year", account("a_year", gain, "nifty500_a_year")])
    if any(r and r["account"] and "whole" in r["account"] for r, _ in columns):
        rows.append(["8-stock account, whole time", account("whole", gain, "nifty500")])
    rows.append(["Deepest fall of the account",
                 account("deepest_fall", gain, "nifty500_deepest_fall")])
    return [row("", "wait", [name] + found) for name, found in rows]


def _lines_under(version: str, result_: dict) -> list[str]:
    """The two lines under the DAILY result, worked out from it."""
    f = result_["figures"]
    if not f:
        return []
    if version == "FINAL":
        recent = result_["recent"]
        if recent is None:
            return []
        did = "lost" if recent < 0 else "made"
        return ["The rules were chosen on 2012 to 2022, so those years look better than real life.",
                f"Trades bought since January 2024 {did} {abs(recent) * 100:.1f}% on average."]
    return [f"No stop: the worst 1 in 100 trades lost {floor(abs(f['worst_1_in_100']) * 100)}% "
            "or more.", "Open trades are counted at their last price."]


def backtest_view(version: str, chart: str, results: dict, head: str, names: dict) -> dict:
    """`results[(version, chart)]` as backtest.run makes them."""
    own = results[(version, chart)]
    columns = [["FIGURE", ""], ["RAW PLAN", "num"], ["FINAL RULES", "num"], ["NIFTY 500", "num"]]
    of = [(results.get(("RAW", chart)), False), (results.get(("FINAL", chart)), False),
          (own, True)]
    since = f"From {date(own['start'])}."
    tables = [table(f"{files.NAMES[chart]}: RAW PLAN, FINAL RULES AND NIFTY 500", columns,
                    _figure_rows(results, of), since)]
    columns = [["FIGURE", ""]] + [[files.NAMES[c], "num"] for c in CHART_ORDER]
    starts = ", ".join(f"{files.NAMES[c]} from {date(results[(version, c)]['start'])}"
                       for c in CHART_ORDER if (version, c) in results)
    tables.append(table(f"{VERSION_NAMES[version]} ON THE FOUR CHARTS", columns, _figure_rows(
        results, [(results.get((version, c)), False) for c in CHART_ORDER]), f"{starts}."))
    tables.append(table("BY YEAR OF BUYING", [["YEAR", ""], ["TRADES", "num"], ["WON", "num"],
                                              ["AVERAGE", "gain"]],
                        [row("", "wait", [str(y), f"{n:,}", percent(won), gain(mean)])
                         for y, n, won, mean in own["by_year"]], since))
    years = own["account"]["years"] if own["account"] else {}
    tables.append(table("8-STOCK ACCOUNT BY YEAR",
                        [["YEAR", ""], ["ACCOUNT", "gain"], ["NIFTY 500", "gain"]],
                        [row("", "wait", [str(y), gain(a), gain(b)])
                         for y, (a, b) in years.items()], since))
    tables.append(table("HOW TRADES ENDED", [["ENDED", ""], ["TRADES", "num"]],
                        [row("", "wait", [name, f"{n:,}"]) for name, n in own["ended"]], since))
    rows = []
    for t in own["shown"]:
        rows.append(row(t["key"], "signal" if t["why"] == "open" else "out", [
            t["symbol"], ENDED_STATUS[t["why"]].format(hundred(chart).upper()),
            gain(t["result"]), when(t["signal"]), when(t["buy"]),
            money(t["price"]), when(t["sell"]), money(t["sold"]), f"{t['held']:,}",
            money(t["line"]), shares(t["taken"]) if t["taken"] else None,
            names.get(t["symbol"]) or t["symbol"]]))
    total = own["total"]
    title = (f"TRADES (newest {len(rows):,} of {total:,})" if total > len(rows)
             else f"TRADES ({total:,})")
    tables.append(table(title, [
        ["SYMBOL", "symbol"], ["STATUS", "status"], ["P&L %", "gain"], ["SIGNAL ON", ""],
        ["BOUGHT", ""], ["BUY", "num"], ["SOLD ON", ""], ["SOLD AT", "num"],
        [f"{unit(chart).upper()} HELD", "num"], ["LINE", "num"], ["SHARES IN THE ACCOUNT", "num"],
        ["COMPANY", "wrap"]], rows, since))
    labels = _lines_under(version, own) if chart == "DAILY" else []
    return {"version": version, "chart": chart, "view": "backtest", "title": "BACKTEST",
            "head": head, "tone": "signal", "count": total, "labels": labels, "tables": tables}
