"""BACKTEST: both versions on the four charts, as check.py of the pack calls the rules."""

from __future__ import annotations

import csv
import io
import warnings
from collections import Counter
from collections.abc import Callable
from datetime import datetime
from pathlib import Path

import numpy as np

from scanner.cup import books, files, store, words
from scanner.cup import cup_handle_rules as R

HEAD = ["symbol", "signal_day", "line", "cup_low", "handle_low", "buy_day", "buy_price", "stop",
        "target", "sell_day", "sell_price", "why", "result_percent", "days_held",
        "in_8_stock_account"]
SHOWN = 500
RECENT = 20240101
ENDINGS = {"stop": "Sold at the stop", "average": "Sold after a close below the average",
           "target": "Sold at the target"}


def trade_rows(m: R.Market, trades: list, taken: dict) -> list[list]:
    """The rows of check.py."""
    d = lambda t, i: int(m.days[t.stock.day[i]])
    out = []
    for k, t in enumerate(trades):
        if t.buy < 0:
            continue
        end = t.sell if t.sell >= 0 else len(t.stock.day) - 1
        out.append([t.stock.symbol, d(t, t.signal), f"{t.line.line:.2f}", f"{t.line.low:.2f}",
                    f"{t.line.handle_low:.2f}", d(t, t.buy), f"{t.price:.2f}",
                    f"{t.stop:.2f}" if t.stop else "", f"{t.target:.2f}" if t.target else "",
                    d(t, t.sell) if t.sell >= 0 else "",
                    f"{t.sold if t.sell >= 0 else t.stock.c[-1]:.2f}", t.why or "open",
                    f"{t.result() * 100:.2f}", end - t.buy + 1, taken.get(k, "")])
    return out


def _one(q: R.Market, daily: R.Market, version: str, chart: str,
         names: dict) -> tuple[dict, list, str]:
    """(figures and rows of one version on one chart, its CSV rows, its details)."""
    first = books.first_position(q)
    T = [books.make(q, version, g) for g in books.signals(q, version, first)]
    curve, taken, _ = R.account(q, T, first)
    rows = trade_rows(q, T, taken)
    bought = [(k, t) for k, t in enumerate(T) if t.buy >= 0]
    figures = None
    if bought:
        with warnings.catch_warnings(), np.errstate(invalid="ignore"):
            warnings.simplefilter("ignore", RuntimeWarning)  # no loser yet: there is no average
            figures = R.figures(T)
    account = None
    if len(curve) > 1:
        if chart != "DAILY":
            account = R.period(q, daily, curve, first)
        elif first >= 1:
            account = R.yearly(q, curve, first)
    at = lambda t, i: int(q.days[t.stock.day[i]])
    years: dict[int, list] = {}
    for _, t in bought:
        years.setdefault(books.day_of(at(t, t.buy)) // 10000, []).append(float(t.result()))
    ended = Counter(ENDINGS[t.why] if t.sell >= 0 else "Still open" for _, t in bought)
    ended.update(f"Not bought: {t.why}" for t in T if t.buy < 0 and not t.waiting)
    recent = None
    if chart == "DAILY":
        late = [float(t.result()) for _, t in bought if at(t, t.buy) >= RECENT]
        recent = float(np.mean(late)) if late else None
    newest = sorted(bought, key=lambda kt: (-at(kt[1], kt[1].buy), kt[1].stock.symbol))[:SHOWN]
    shown, details = [], []
    for k, t in newest:
        s = t.stock
        key = books.key_of(q, s, t.line)
        shown.append({
            "key": key, "symbol": s.symbol, "why": t.why or "open", "result": float(t.result()),
            "signal": at(t, t.signal), "buy": at(t, t.buy), "price": float(t.price),
            "sell": at(t, t.sell) if t.sell >= 0 else None,
            "sold": float(t.sold if t.sell >= 0 else s.c[-1]),
            "held": (t.sell if t.sell >= 0 else len(s.day) - 1) - t.buy + 1,
            "line": float(t.line.line), "taken": taken.get(k),
        })
        details.append((t, key, at(t, t.signal)))
    up = q.up()
    lines = []
    for t, key, signal in details:
        s, i = t.stock, t.signal
        rec = books.record(q, daily, t, bool(up[s.day[i]]), datetime(2000, 1, 1))
        story = [{"at": words.when(day), "kind": words.STORY_KINDS[what], "price":
                  words.money(price), "text": words.story_text(chart, what, None)}
                 for day, what, price in R.story(q, version, t)]
        lines.append(words._details_line(key, s.symbol, names.get(s.symbol) or s.symbol, {
            "entry": words.entry(version, chart, q.frame, rec["facts"], rec),
            "exit": words.exit_rows(version, chart, q.frame, rec), "notes": [],
            "story": story}))
    start = R.FIRST_DAY if chart == "DAILY" else books.day_of(int(q.days[0]))
    result = {
        "chart": chart, "start": start, "figures": figures, "account": account,
        "signals": len(T), "waiting": sum(t.waiting for t in T),
        "never": dict(Counter(t.why for t in T if t.buy < 0 and not t.waiting)),
        "by_year": [(y, len(r), sum(x > 0 for x in r) / len(r), float(np.mean(r)))
                    for y, r in sorted(years.items())],
        "ended": sorted(ended.items()), "recent": recent, "shown": shown, "total": len(bought),
    }
    return result, rows, "".join(line + "\n" for line in lines)


def _csv(rows: list[list]) -> bytes:
    text = io.StringIO(newline="")
    writer = csv.writer(text)
    writer.writerow(HEAD)
    writer.writerows([[str(x) for x in r] for r in rows])
    return text.getvalue().encode("utf-8")


def run(folder: Path, daily: R.Market, state: dict, now: datetime,
        charts: tuple[str, ...] = files.CHARTS, done: Callable[[str], None] = print) -> dict:
    """Write the view, the details and the CSV of each book. Returns the results."""
    results, names = {}, state.get("names", {})
    through = state["days_through"]
    candles_end = None
    for chart in files.CHARTS:
        if chart not in charts:
            continue
        q = daily
        if chart != "DAILY":
            key = files.key_of(chart)
            if not state.get(key):
                continue
            candles = store.load_candles(folder, state[key])
            # period() needs the Nifty 500 of every candle day
            candles = R.until(candles, through * 10000 + 2359)
            q = R.intraday(daily, books.FRAMES[chart], candles)
            del candles
            end = words.candle_over(int(q.days[-1]), chart)
            candles_end = max(candles_end or end, end)
        for version in files.VERSIONS:
            result, rows, details = _one(q, daily, version, chart, names)
            results[(version, chart)] = result
            files.write(files.view(folder, version, chart, "backtest.csv"), _csv(rows))
            files.write(files.view(folder, version, chart, "backtest-details.jsonl"),
                        details.encode("utf-8"))
            done(f"{words.VERSION_NAMES[version]} on {files.NAMES[chart]}: "
                 f"{result['total']} trades")
        del q
    head = (f"Run on {now:%d %b %Y %H:%M}. Prices up to {words.date(int(daily.days[-1]))}")
    if candles_end:
        head += f", candles up to {candles_end:%d %b %Y, %H:%M}"
    for version, chart in results:
        view = words.backtest_view(version, chart, results, head + ".", names)
        files.write(files.view(folder, version, chart, "backtest.json"), words.dump(view))
    return results
