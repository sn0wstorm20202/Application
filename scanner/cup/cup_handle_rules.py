"""Cup and handle: the tested reference code for both versions. Needs numpy only.

RAW    their own plan: two green closes above the line, buy at the retest, sell at the target, no stop.
FINAL  first green close above the line, buy at the next open, 10% stop, sell after a close below the 100-day average.

The rules in words are in CUP-AND-HANDLE.md. If the words and this code ever differ, this code is what was backtested.
Days are positions in Market.days (0 is the first day), prices are adjusted for splits, bonuses and demergers.

Three time frames: DAILY, HOUR and QUARTER (15 minutes). The pattern is the same and is counted in candles of the chart.
load() gives the daily market. intraday() turns stored 1-hour or 15-minute candles into a market of the same shape, so that
final_signals(), raw_signals(), final_trade(), raw_trade(), account(), figures() and radar() work on all three.
"""
from __future__ import annotations

import csv, io, json, re, zipfile
from dataclasses import dataclass, field
from math import floor
from pathlib import Path

import numpy as np

COST = 0.004          # of the buy amount, for one buy and one sale together
MOST_TRADED = 750
ONE_LAKH = 100_000    # paper amount of every trade
PLACES = 8            # stocks held at one time by the 8-stock account
FIRST_DAY = 20120101  # backtest signals start here; prices start in 2010


# ---------------------------------------------------------------- time frames

@dataclass(frozen=True)
class Frame:
    """The sizes that differ between the charts. Every count (8 candles, 35 to 250 candles, 100-candle average) is the same."""
    name: str
    raw_depth: float      # RAW: smallest cup, part of the line
    raw_dip: float        # RAW: the handle is formed at or below this x line
    depth: float          # FINAL: smallest cup
    deepest: float        # FINAL: deepest cup
    dip: float            # FINAL: the handle is ready at or below this x the highest price
    handle: float         # FINAL: the handle low is at most this far below the line
    gap: float            # FINAL: skip the buy above this x the signal close
    stop: float           # FINAL: stop = this x the buy price
    near: float           # both: NEAR THE LINE is at most this far below the line
    unit: str = "candles"


DAILY = Frame("DAILY", .20, .95, .12, .60, .97, .20, 1.08, .90, .08, "days")
HOUR = Frame("1 HOUR", .12, .97, .07, .36, .98, .12, 1.05, .94, .05)
QUARTER = Frame("15 MIN", .06, .98, .04, .18, .99, .06, 1.025, .97, .025)


# ---------------------------------------------------------------- prices

@dataclass
class Stock:
    id: str               # today's symbol; it joins the older symbols of a renamed company
    symbol: str           # symbol of the last trading day
    day: np.ndarray       # positions in Market.days, only days on which it traded
    raw: np.ndarray       # 4 rows: open, high, low, close in paise as they were traded
    value: np.ndarray     # traded value in thousand rupees, kept for about the last 260 days only
    top: np.ndarray       # was it one of the 750 most traded that day
    steps: list = field(default_factory=list)   # (row, factor): prices before this row are multiplied by the factor
    old: list = field(default_factory=list)     # (first row of the newer symbol, older symbol)
    # worked out by adjust() and prepare():
    o: np.ndarray = None      # adjusted prices in rupees
    h: np.ndarray = None
    l: np.ndarray = None
    c: np.ndarray = None
    s6: np.ndarray = None     # rank of the 126-day return among those 750, 0 to 1 (nan = not one of them)
    s12: np.ndarray = None    # the same for 252 days
    r12: np.ndarray = None    # 252-day return
    range20: np.ndarray = None   # average of (true range / close) over 20 days
    avg: dict = field(default_factory=dict)     # simple averages of the close: 50, 100, 150, 200
    ath: np.ndarray = None    # highest high so far (from 2010)

    def adjust(self) -> None:
        f = np.ones(len(self.day))
        for row, x in self.steps: f[:row] *= x
        self.o, self.h, self.l, self.c = self.raw / 100 * f


@dataclass
class Market:
    days: np.ndarray      # yyyymmdd
    nifty50: np.ndarray   # nan where the index value of that day is not known
    nifty500: np.ndarray
    stocks: dict
    frame: Frame = DAILY
    rising: np.ndarray = None  # 1 HOUR and 15 MIN: up() of the last trading day before each candle

    def up(self) -> np.ndarray:
        """True where Nifty 50 closes above its own 200-day average. A day without an index value takes the day before."""
        if self.rising is not None: return self.rising
        k = ~np.isnan(self.nifty50); x = self.nifty50[k]
        return (x > average(x, 200, 200))[np.maximum(np.cumsum(k) - 1, 0)]


def average(x: np.ndarray, n: int, least: int = 20) -> np.ndarray:
    """Simple average of the last n values, or of all so far if there are fewer (nan below `least`)."""
    s = np.cumsum(np.r_[0.0, x.astype(float)]); i = np.arange(1, len(x) + 1); k = np.minimum(i, n)
    r = (s[i] - s[i - k]) / k; r[i < min(least, n)] = np.nan
    return r


def load(path) -> Market:
    """The price pack (a folder with one file for each price), or a file written by save()."""
    z = {}
    for f in sorted(Path(path).glob("*.npz")) if Path(path).is_dir() else [path]:
        with np.load(f) as part: z.update(part)
    st = z["start"].tolist(); day, value, top = z["day"], z["value"], z["top"]; stocks = {}
    raw = z["prices"] if "prices" in z else np.array([z[k] for k in ("open", "high", "low", "close")])
    for name, sym, s, e in zip(z["ids"].tolist(), z["symbols"].tolist(), st, st[1:]):
        stocks[name] = Stock(name, sym, day[s:e].astype(np.int64), raw[:, s:e].astype(np.int64), value[s:e].astype(float), top[s:e].copy())
    names = list(stocks); of = lambda row: int(np.searchsorted(st, row, side="right")) - 1
    for row, x in zip(z["step_row"].tolist(), z["step"].tolist()): k = of(row); stocks[names[k]].steps.append((row - st[k], x))
    for row, sym in zip(z["old_row"].tolist(), z["old_symbol"].tolist()): k = of(row); stocks[names[k]].old.append((row - st[k], sym))
    for s in stocks.values(): s.adjust()
    return Market(z["days"].astype(np.int64), z["nifty50"].astype(float), z["nifty500"].astype(float), stocks)


def save(m: Market, path) -> None:
    """One file that load() reads. Write to a new file first and then replace the old one."""
    S = list(m.stocks.values()); st = np.cumsum([0] + [len(s.day) for s in S]); steps = [(st[k] + r, x) for k, s in enumerate(S) for r, x in s.steps]; old = [(st[k] + r, x) for k, s in enumerate(S) for r, x in s.old]
    np.savez_compressed(path, days=m.days.astype(np.int32), nifty50=m.nifty50, nifty500=m.nifty500, ids=np.array([s.id for s in S]), symbols=np.array([s.symbol for s in S]), start=st.astype(np.int64),
        day=np.concatenate([s.day for s in S]).astype(np.uint16), prices=np.concatenate([s.raw for s in S], axis=1).astype(np.int32), value=np.concatenate([np.where(s.day >= len(m.days) - 260, s.value, 0) for s in S]).astype(np.int32),
        top=np.concatenate([s.top for s in S]).astype(bool), step_row=np.array([r for r, _ in steps], np.int64), step=np.array([x for _, x in steps], float), old_row=np.array([r for r, _ in old], np.int64), old_symbol=np.array([x for _, x in old]) if old else np.array([], "U1"))


def prepare(m: Market) -> None:
    """Everything the limits need. Uses only prices up to each day."""
    r6, r12 = [], []
    for s in m.stocks.values():
        c = s.c; n = len(c)
        a = np.full(n, np.nan); b = np.full(n, np.nan)
        a[126:] = c[126:] / c[:-126] - 1; b[252:] = c[252:] / c[:-252] - 1
        s.r12 = b; r6.append(a); r12.append(b)
        pc = np.r_[c[0], c[:-1]]
        s.range20 = average((np.maximum(s.h, pc) - np.minimum(s.l, pc)) / c, 20, 20)
        s.avg = {k: average(c, k) for k in (50, 100, 150, 200)}
        s.ath = np.maximum.accumulate(s.h)
    day = np.concatenate([s.day for s in m.stocks.values()]); top = np.concatenate([s.top for s in m.stocks.values()])
    for name, r in (("s6", np.concatenate(r6)), ("s12", np.concatenate(r12))):
        p = np.full(len(r), np.nan); w = np.flatnonzero(top & ~np.isnan(r)); w = w[np.lexsort((r[w], day[w]))]
        d = day[w]; x = r[w]; new = np.r_[True, d[1:] != d[:-1]]; g = np.cumsum(new) - 1; first = np.flatnonzero(new)
        size = np.diff(np.r_[first, len(w)]); place = np.arange(len(w)) - first[g] + 1.0
        tie = np.r_[True, new[1:] | (x[1:] != x[:-1])]; t = np.cumsum(tie) - 1    # equal returns share the average place
        place = (np.bincount(t, place) / np.bincount(t))[t]; p[w] = place / size[g]
        i = 0
        for s in m.stocks.values(): setattr(s, name, p[i:i + len(s.c)]); i += len(s.c)


# ---------------------------------------------------------------- the pattern

@dataclass
class Line:
    """One left rim and what became of it. Row numbers are rows of the stock, not days."""
    rim: int
    line: float
    low: float                # cup low
    state: str                # see below
    row: int                  # row of the last change of state
    low_row: int = -1         # day of the cup low
    done: int = -1            # cup complete (price back at the line)
    ready: int = -1           # handle formed
    handle_low: float = 0.0
    first: int = -1           # RAW: first green close
    signal: int = -1          # FINAL: signal day. RAW: second green close
    why: str = ""             # why it was dropped

    @property
    def target(self): return 2 * self.line - self.low

# States of both: "cup" still forming, "handle" cup complete but the handle has not dipped enough, "ready" handle formed,
# "signal", "dropped". RAW also has "first close": waiting for the second green close.


def rims(hi: np.ndarray, each: int, left_must_be_lower: bool = True) -> list[int]:
    """Rows whose body top is above the `each` body tops before it and not below the `each` after it."""
    n = len(hi)
    if n < 2 * each + 1: return []
    w = np.lib.stride_tricks.sliding_window_view(hi, each).max(axis=1)     # w[i] = max of hi[i : i + each]
    r = np.arange(each, n - each)
    return r[(w[r - each] < hi[r]) & (w[r + 1] <= hi[r])].tolist()


def final_line(o, h, l, c, hi, lo, r, F=DAILY) -> Line:
    """Follow one rim by the FINAL rules, day by day. All arguments are plain lists."""
    n = len(c); B = hi[r]; low = float("inf"); done = -1; L = Line(r, B, B, "cup", r)
    for t in range(r + 1, n):
        if t - r > 500: L.state, L.row, L.why = "dropped", t, f"the cup took more than 500 {F.unit}"; return L
        if h[t] >= .97 * B and t - r >= 20 and (B - low) / B >= F.depth: done = t; break
        if hi[t] > B: L.state, L.row, L.why = "dropped", t, "price went above the line before the cup was complete"; return L
        if lo[t] < low:
            low = L.low = lo[t]; L.low_row = t
            if (B - low) / B > F.deepest: L.state, L.row, L.why = "dropped", t, f"the cup is deeper than {F.deepest:.0%}"; return L
    if done < 0: return L
    L.state, L.row, L.done = "handle", done, done; hl = float("inf"); ready = False; peak = max(B, h[done]); L.handle_low = l[done]
    for t in range(done + 1, n):
        if t - done > 120: L.state, L.row, L.why = "dropped", t, f"the handle took more than 120 {F.unit}"; return L
        hl = min(hl, l[t]); L.handle_low = hl
        if hl < low + .4 * (B - low): L.state, L.row, L.why = "dropped", t, "the handle gave back more than 60% of the cup"; return L
        if h[t] >= 2 * B - low: L.state, L.row, L.why = "dropped", t, "price ran up by the whole cup depth first"; return L
        if not ready and l[t] <= B and l[t] <= F.dip * peak: ready = True; L.ready = t; L.state, L.row = "ready", t
        peak = max(peak, h[t])
        if ready and t - done >= 3 and c[t] > B and c[t] > o[t] and c[t - 1] <= B: L.state, L.row, L.signal = "signal", t, t; return L
    return L


def raw_line(o, h, l, c, hi, lo, r, F=DAILY) -> Line:
    """Follow one rim by the RAW plan, day by day."""
    n = len(c); B = hi[r]; low = float("inf"); done = -1; L = Line(r, B, B, "cup", r)
    for t in range(r + 1, n):
        if t - r >= 30 and (B - low) / B >= F.raw_depth and h[t] >= .98 * B: done = t; break
        if hi[t] > B: L.state, L.row, L.why = "dropped", t, "price went above the line before the cup was complete"; return L
        if t - r > 500: L.state, L.row, L.why = "dropped", t, f"the cup took more than 500 {F.unit}"; return L
        if lo[t] < low: low = L.low = lo[t]; L.low_row = t
    if done < 0: return L
    L.state, L.row, L.done = "handle", done, done; hl = float("inf"); ready = False; target = 2 * B - low; L.handle_low = l[done]
    for t in range(done + 1, n):
        if h[t] >= target: L.state, L.row, L.why = "dropped", t, "price reached the target before the two green closes"; return L
        if t - done > 250: L.state, L.row, L.why = "dropped", t, f"the handle took more than 250 {F.unit}"; return L
        hl = min(hl, l[t]); L.handle_low = hl
        if hl < low + .4 * (B - low): L.state, L.row, L.why = "dropped", t, "the handle gave back more than 60% of the cup"; return L
        if not ready and l[t] <= F.raw_dip * B: ready = True; L.ready = t; L.state, L.row = "ready", t
        if ready and t - done >= 5 and c[t] > B and c[t] > o[t]:
            if L.first >= 0 and t - L.first <= 7: L.state, L.row, L.signal = "signal", t, t; return L
            L.first = t; L.state, L.row = "first close", t
        elif L.state == "first close" and t - L.first >= 7: L.first = -1; L.state, L.row = "ready", t
    return L


def lines(s: Stock, version: str, since: int = 0, F: Frame = DAILY) -> list[Line]:
    """Every line of a stock whose rim is at row `since` or later."""
    hi = np.maximum(s.o, s.c); each = 8 if version == "FINAL" else 10; R = [r for r in rims(hi, each) if r >= since]
    if version == "RAW": R = [r for r in R if hi[r] <= .90 * s.ath[r]]      # at least 10% below the all-time high of that day
    if not R: return []
    a = [x.tolist() for x in (s.o, s.h, s.l, s.c, hi, np.minimum(s.o, s.c))]; f = final_line if version == "FINAL" else raw_line
    return [f(*a, r, F) for r in R]


# ---------------------------------------------------------------- the limits

def limits(s: Stock, x: Line, i: int, market_up: bool, whole: bool = True, F: Frame = DAILY) -> list[str]:
    """FINAL: the checks that fail at row i, in plain words. Empty = all pass. whole=False leaves out what only the signal day decides."""
    bad = []; long = "trading days" if F is DAILY else "candles"
    if not market_up: bad.append("Nifty 50 is not above its 200-day average")
    if not s.top[i]: bad.append("not one of the 750 most traded stocks")
    if not s.s6[i] >= .80: bad.append("6-month return is not in the top 20%")
    if not s.s12[i] >= .80: bad.append("12-month return is not in the top 20%")
    if not (s.avg[50][i] > s.avg[150][i] > s.avg[200][i]): bad.append("the 50, 150 and 200-day averages are not in order")
    if not x.line >= .75 * s.ath[i]: bad.append("the line is more than 25% below the all-time high")
    if x.done >= 0:
        if not 35 <= x.done - x.rim <= 250: bad.append(f"the cup is {x.done - x.rim} {long} long, not 35 to 250")
        if whole and not i - x.done <= 25: bad.append(f"the handle is {i - x.done} {long} long, more than 25")
        if not (x.line - x.handle_low) / x.line <= F.handle: bad.append(f"the handle low is more than {F.handle:.0%} below the line")
    return bad


def score(s: Stock, i: int) -> float:
    """Which signal comes first when places are short: 12-month return / average daily range."""
    v = s.r12[i] / s.range20[i]
    return float(v) if v == v else -1e9


@dataclass
class Signal:
    stock: Stock
    line: Line
    row: int
    failed: list
    frame: Frame = DAILY


def final_signals(m: Market, since: int, rejected: bool = False) -> list[Signal]:
    """FINAL signals from day `since` on. One for each stock and day: the line with the deepest cup, then the limits."""
    up = m.up(); out = []
    for s in m.stocks.values():
        first = int(np.searchsorted(s.day, since))
        good = s.top & (s.s6 >= .80) & (s.s12 >= .80)
        if first >= len(s.c) or not (rejected or good[first:].any()): continue
        best = {}
        for x in lines(s, "FINAL", first - 700, m.frame):
            if x.signal >= first and (x.signal not in best or x.low / x.line < best[x.signal].low / best[x.signal].line): best[x.signal] = x
        for i, x in sorted(best.items()):
            bad = limits(s, x, i, bool(up[s.day[i]]), F=m.frame)
            if rejected or not bad: out.append(Signal(s, x, i, bad, m.frame))
    return sorted(out, key=lambda g: (g.stock.day[g.row], -score(g.stock, g.row)))


def raw_signals(m: Market, since: int) -> list[Signal]:
    """RAW: second green closes of the 750 most traded. Almost the same line twice within 5 days counts once (the higher line)."""
    out = []
    for s in m.stocks.values():
        first = int(np.searchsorted(s.day, since))
        if len(s.c) < 60 or first >= len(s.c) or not s.top[first:].any(): continue
        last = []
        for x in sorted((x for x in lines(s, "RAW", first - 1100, m.frame) if x.signal >= 0), key=lambda x: (x.signal, -x.line)):
            i = x.signal
            if i < first - 10 or not s.top[i] or any(abs(i - j) <= 5 and abs(x.line / b - 1) < .05 for j, b in last): continue
            last.append((i, x.line))
            if i >= first: out.append(Signal(s, x, i, [], m.frame))
    return sorted(out, key=lambda g: (g.stock.day[g.row], -score(g.stock, g.row)))


# ---------------------------------------------------------------- buying and selling

@dataclass
class Trade:
    stock: Stock
    line: Line
    signal: int               # row of the signal
    buy: int = -1             # row of the buy day
    price: float = 0.0
    stop: float = 0.0         # 0 = no stop
    target: float = 0.0       # 0 = no target
    sell: int = -1            # row of the sale; -1 = still held
    sold: float = 0.0
    why: str = ""             # "stop", "average", "target"; for a trade that was never bought: the reason
    due: bool = False         # FINAL: closed below the average on the last row, so sell at the next open
    waiting: bool = False     # no buy day yet

    def result(self) -> float:
        """After costs, as a fraction. An open trade, or a share that no longer trades, counts at its last close."""
        return (self.sold if self.sell >= 0 else self.stock.c[-1]) / self.price - 1 - COST


def final_trade(g: Signal) -> Trade:
    s, i, F = g.stock, g.row, g.frame; t = Trade(s, g.line, i); j = i + 1; n = len(s.c)
    if j >= n: t.waiting = True; return t
    if s.o[j] > F.gap * s.c[i]: t.why = f"opened more than {(F.gap - 1) * 100:.3g}% above the signal close"; return t
    if s.o[j] <= g.line.handle_low: t.why = "opened at or below the handle low"; return t
    t.buy, t.price, t.stop = j, s.o[j], F.stop * s.o[j]; a = s.avg[100]
    for q in range(j, n):
        if s.l[q] <= t.stop: t.sell, t.sold, t.why = q, t.stop if q == j else min(s.o[q], t.stop), "stop"; return t
        if s.c[q] < a[q]:
            if q + 1 < n: t.sell, t.sold, t.why = q + 1, s.o[q + 1], "average"
            else: t.due = True
            return t
    return t


def raw_trade(g: Signal) -> Trade:
    s, i, x = g.stock, g.row, g.line; t = Trade(s, x, i, target=x.target); n = len(s.c); limit = 1.01 * x.line
    for j in range(i + 1, n):
        if s.l[j] <= limit: break
        if s.h[j] >= t.target: t.why = "reached the target without a retest"; return t
    else: t.waiting = True; return t
    p = min(s.o[j], limit)
    if p >= t.target or p <= x.handle_low or p <= .80 * x.line: t.why = "opened at or below the handle low"; return t
    t.buy, t.price = j, p
    for q in range(j + 1, n):
        if s.h[q] >= t.target: t.sell, t.sold, t.why = q, max(s.o[q], t.target), "target"; return t
    return t


# ---------------------------------------------------------------- the 8-stock account

def account(m: Market, trades: list[Trade], first: int, last: int = None, capital: float = PLACES * ONE_LAKH):
    """Day by day. Money and places from a sale can be used from the next trading day. Whole shares.
    Returns the value after each day, the trades taken {index: shares} and why others were left out {index: reason}."""
    last = len(m.days) - 1 if last is None else last; by = {}
    for k, t in enumerate(trades):
        if t.buy >= 0: by.setdefault(int(t.stock.day[t.buy]), []).append(k)
    cash = value = float(capital); held = {}; taken = {}; left = {}; curve = []
    for d in range(first, last + 1):
        ready = cash; room = PLACES - len(held)
        for k in sorted(by.get(d, ()), key=lambda k: -score(trades[k].stock, trades[k].signal)):
            t = trades[k]; size = min(value / PLACES, ready)
            if any(trades[x].stock is t.stock for x in held): left[k] = "already held"; continue
            if room <= 0: left[k] = "8 stocks held"; continue
            if size < .5 * value / PLACES: left[k] = "not enough cash"; continue
            q = floor(size / t.price)
            if q < 1: left[k] = "one share costs more than the amount"; continue
            held[k] = taken[k] = q; cash -= q * t.price; ready -= q * t.price; room -= 1
        value = 0.0
        for k in list(held):
            t = trades[k]; s = t.stock; q = held[k]
            if t.sell >= 0 and s.day[t.sell] <= d: cash += q * t.sold - COST * q * t.price; del held[k]
            else: value += q * s.c[int(np.searchsorted(s.day, d, side="right")) - 1]
        value += cash; curve.append(value)
    return np.array(curve), taken, left


# ---------------------------------------------------------------- the figures of the BACKTEST view

def figures(trades: list[Trade]) -> dict:
    """Of the trades that were bought. Fractions, not per cent."""
    T = [t for t in trades if t.buy >= 0]; r = np.array([t.result() for t in T]); w, b = r[r > 0], r[r <= 0]
    held = [(t.sell if t.sell >= 0 else len(t.stock.day) - 1) - t.buy + 1 for t in T]
    return dict(trades=len(T), won=len(w) / len(r), average=r.mean(), middle=float(np.median(r)), average_winner=w.mean(), average_loser=b.mean(), best=r.max(), worst=r.min(),
                worst_1_in_100=float(np.percentile(r, 1)), days_held=float(np.mean(held)), still_open=sum(t.sell < 0 for t in T))


def yearly(m: Market, curve: np.ndarray, first: int, capital: float = PLACES * ONE_LAKH) -> dict:
    """Of the 8-stock account: return a year, deepest fall, and each calendar year beside the Nifty 500."""
    v = np.r_[capital, curve]; n5 = m.nifty500[first - 1:first + len(curve)]; y = m.days[first:first + len(curve)] // 10000; out = {}
    for k in np.unique(y): i = np.flatnonzero(y == k); out[int(k)] = (v[i[-1] + 1] / v[i[0]] - 1, n5[i[-1] + 1] / n5[i[0]] - 1)
    a_year = lambda x: (x[-1] / x[0]) ** (247.5 / (len(x) - 1)) - 1; fall = lambda x: (x / np.maximum.accumulate(x) - 1).min()
    return dict(end=v[-1], a_year=a_year(v), deepest_fall=fall(v), nifty500_a_year=a_year(n5), nifty500_deepest_fall=fall(n5), years=out)


def story(m: Market, version: str, t: Trade) -> list[tuple]:
    """What happened, oldest first: (yyyymmdd, kind, price)."""
    s, x = t.stock, t.line; d = lambda i: int(m.days[s.day[i]]); E = [(x.rim, "left rim, the line", x.line), (x.low_row, "cup low", x.low), (x.done, "cup complete, price back at the line", s.h[x.done])]
    if x.ready >= 0: E.append((x.ready, "handle formed", s.l[x.ready]))
    if version == "RAW": E.append((x.first, "first green close above the line", s.c[x.first]))
    E.append((t.signal, "second green close above the line" if version == "RAW" else "first green close above the line, signal", s.c[t.signal]))
    if t.buy >= 0: E.append((t.buy, "bought at the retest" if version == "RAW" else "bought at the open", t.price))
    if t.sell >= 0:
        if t.why == "average": E.append((t.sell - 1, "closed below the 100-day average", s.c[t.sell - 1]))
        E.append((t.sell, {"stop": "sold at the stop", "average": "sold at the open", "target": "sold at the target"}[t.why], t.sold))
    elif t.due: E.append((len(s.c) - 1, "closed below the 100-day average, sell at the next open", s.c[-1]))
    return [(d(i), k, float(p)) for i, k, p in E]


# ---------------------------------------------------------------- the lists for the page (LIVE view)

def radar(m: Market, version: str) -> list[dict]:
    """What to watch after the last day: at most one row for each stock, the line nearest to a buy."""
    last = len(m.days) - 1; up = bool(m.up()[last]); rows = []; F = m.frame
    order = {"first close": 0, "ready": 1, "handle": 2}
    for s in m.stocks.values():
        i = len(s.c) - 1
        if s.day[i] != last or not s.top[i] or i < 60: continue
        if version == "FINAL" and limits(s, Line(0, s.ath[i], 0, "", 0), i, True, F=F): continue      # strength and trend only
        found = []
        for x in lines(s, version, i - (640 if version == "FINAL" else 760), F):
            if x.state not in order: continue
            if version == "FINAL" and (limits(s, x, i, True, F=F) or i + 1 - x.done > 25): continue     # it could not signal tomorrow
            away = x.line / s.c[i] - 1
            near = x.state in ("ready", "first close") and 0 <= away <= F.near
            found.append(((0 if x.state == "first close" else 1 if near else 2, abs(away)), dict(symbol=s.symbol, group="FIRST GREEN CLOSE" if x.state == "first close" else "NEAR THE LINE" if near else "RADAR",
                         close=s.c[i], line=x.line, away=away, cup_low=x.low, handle_low=x.handle_low, target=x.target, cup_days=x.done - x.rim, handle_days=i - x.done,
                         days_left=7 - (i - x.first) if x.state == "first close" else (25 if version == "FINAL" else 250) - (i - x.done), handle_formed=x.state != "handle", buying_allowed=up or version == "RAW")))
        if found: rows.append(min(found, key=lambda f: f[0])[1])
    return sorted(rows, key=lambda r: (["FIRST GREEN CLOSE", "NEAR THE LINE", "RADAR"].index(r["group"]), abs(r["away"])))


# ---------------------------------------------------------------- 1-hour and 15-minute candles

def load_candles(path) -> dict:
    """symbol -> (start of each candle as yyyymmddhhmm, 4 rows of prices in paise: open, high, low, close), already adjusted for splits."""
    z = {}
    for f in sorted(Path(path).glob("*.npz")):
        with np.load(f) as part: z.update(part)
    st = z["start"].tolist(); t = z["times"][z["time"]]; c = z["close"].astype(np.int64); out = {}
    for sym, a, b in zip(z["symbols"].tolist(), st, st[1:]):
        k = np.cumsum(c[a:b]); o = np.r_[0, k[:-1]] + z["open"][a:b]      # stored as steps, which makes the files small
        out[sym] = (t[a:b].astype(np.int64), np.array([o, np.maximum(o, k) + z["high"][a:b], np.minimum(o, k) - z["low"][a:b], k], np.int64))
    return out


def save_candles(candles: dict, path) -> None:
    """The folder that load_candles() reads, one file for each price."""
    S = list(candles); times = np.unique(np.concatenate([candles[s][0] for s in S])); d = {k: [] for k in ("open", "high", "low", "close", "time")}
    for s in S:
        t, (o, h, l, c) = candles[s]; p = np.r_[0, c[:-1]]
        for k, x in (("open", o - p), ("high", h - np.maximum(o, c)), ("low", np.minimum(o, c) - l), ("close", c - p), ("time", np.searchsorted(times, t))): d[k].append(x)
    Path(path).mkdir(parents=True, exist_ok=True); d = {k: np.concatenate(v) for k, v in d.items()}
    for n, k in enumerate(("open", "high", "low", "close"), 1):
        more = dict(symbols=np.array(S), start=np.cumsum([0] + [len(candles[s][0]) for s in S]), times=times, time=d["time"].astype(np.uint16)) if k == "close" else {}
        np.savez_compressed(Path(path) / f"{n}-{k}.npz", **{k: d[k].astype(np.int32)}, **more)


def hours(quarters: dict) -> dict:
    """1-hour candles built from 15-minute ones: 09:15, 10:15, ... 14:15, and 15:15 with only the last 15 minutes of the day.
    The last hour may still be running. Leave it out until it is over."""
    out = {}
    for sym, (t, (o, h, l, c)) in quarters.items():
        k = (t % 10000 // 100 * 60 + t % 100 - 555) // 60; a = np.flatnonzero(np.r_[True, (t[1:] // 10000 != t[:-1] // 10000) | (k[1:] != k[:-1])]); z = np.r_[a[1:], len(t)] - 1
        out[sym] = (t[a] // 10000 * 10000 + (9 + k[a]) * 100 + 15, np.array([o[a], np.maximum.reduceat(h, a), np.minimum.reduceat(l, a), c[z]]))
    return out


def add_candles(candles: dict, new: dict) -> dict:
    """Stored candles with newer ones behind them. Candles that are already there are kept as they were."""
    out = dict(candles)
    for sym, (t, p) in new.items():
        if sym in out: a, b = out[sym]; k = t > a[-1]; t, p = np.r_[a, t[k]], np.concatenate([b, p[:, k]], axis=1)
        out[sym] = (t, p)
    return out


def rescale(candles: dict, factors: dict, day: int) -> None:
    """After a split or bonus: older candles times the factor of add_day(). `factors` is symbol -> factor, `day` the day that was added."""
    for sym, x in factors.items():
        if sym in candles: t, p = candles[sym]; candles[sym] = (t, np.where(t // 10000 < day, np.rint(p * x).astype(np.int64), p))


def until(candles: dict, start: int) -> dict:
    """Only the candles that start at `start` (yyyymmddhhmm) or earlier."""
    out = {s: (t[t <= start], p[:, t <= start]) for s, (t, p) in candles.items()}
    return {s: v for s, v in out.items() if len(v[0])}


def intraday(m: Market, frame: Frame, candles: dict) -> Market:
    """A market of 1-hour or 15-minute candles. Needs prepare(m). The checks of the stock and of Nifty 50 use the last trading day BEFORE
    the candle's own day, so they are fixed before 09:15. Only the pattern, the stop and the 100-candle average use the candles."""
    by = {}
    for s in m.stocks.values():
        if s.symbol not in by or s.day[-1] > by[s.symbol].day[-1]: by[s.symbol] = s
    use = {k: v for k, v in candles.items() if k in by and len(v[0])}; times = np.unique(np.concatenate([v[0] for v in use.values()])); before = np.searchsorted(m.days, times // 10000) - 1
    up = m.up(); out = Market(times, m.nifty50[before], m.nifty500[before], {}, frame, up[before])
    for sym, (t, p) in use.items():
        d = by[sym]; n = len(t); r = np.searchsorted(m.days[d.day], t // 10000) - 1; ok = r >= 0; r0 = np.maximum(r, 0)      # row of the day before
        take = lambda x: np.where(ok, x[r0], np.nan)
        s = Stock(d.id, sym, np.searchsorted(times, t), p, np.zeros(n), d.top[r0] & ok); s.adjust()
        s.s6, s.s12, s.r12, s.range20 = (take(x) for x in (d.s6, d.s12, d.r12, d.range20))
        s.avg = {50: take(d.avg[50]), 150: take(d.avg[150]), 200: take(d.avg[200]), 100: average(s.c, 100)}
        s.ath = np.maximum(np.where(ok, d.ath[r0], 0), np.maximum.accumulate(s.h)); out.stocks[d.id] = s
    return out


def period(m: Market, daily: Market, curve: np.ndarray, first: int, capital: float = PLACES * ONE_LAKH) -> dict:
    """1 HOUR and 15 MIN: the 8-stock account over the whole time and by calendar year, beside the Nifty 500 at the daily closes."""
    v = np.r_[capital, curve]; day = m.days[first:first + len(curve)] // 10000; close = lambda d, k: daily.nifty500[np.searchsorted(daily.days, d) + k]; out = {}
    for y in np.unique(day // 10000): i = np.flatnonzero(day // 10000 == y); out[int(y)] = (v[i[-1] + 1] / v[i[0]] - 1, close(day[i[-1]], 0) / close(day[i[0]], -1) - 1)
    return dict(end=v[-1], whole=v[-1] / capital - 1, deepest_fall=(v / np.maximum.accumulate(v) - 1).min(), nifty500=close(day[-1], 0) / close(day[0], -1) - 1, years=out)


# ---------------------------------------------------------------- one new day

RATIOS = [1/2, 1/3, 1/4, 1/5, 1/6, 1/10, 2/3, 3/5, 1/20, 2/5, 1/8, 1/11, 1/15, 1/100, 1/25, 1/12, 1/7, 1/9]
PRICES_URL = "https://nsearchives.nseindia.com/content/cm/BhavCopy_NSE_CM_0_0_0_{yyyymmdd}_F_0000.csv.zip"
INDEX_URL = "https://nsearchives.nseindia.com/content/indices/ind_close_all_{ddmmyyyy}.csv"
RENAMED_URL = "https://nsearchives.nseindia.com/content/equities/symbolchange.csv"
ACTIONS_URL = "https://www.nseindia.in/api/corporates-corporateActions?index=equities&from_date={dd-mm-yyyy}&to_date={dd-mm-yyyy}"


def read_prices(zipped: bytes) -> dict:
    """NSE's price file of one day: symbol -> (open, high, low, close, traded value, ISIN). Shares only, no funds."""
    with zipfile.ZipFile(io.BytesIO(zipped)) as z: text = z.read(z.namelist()[0]).decode("utf-8-sig")
    out = {}
    for r in csv.DictReader(io.StringIO(text)):
        if r["SctySrs"].strip() not in ("EQ", "BE", "BZ") or r["ISIN"].startswith("INF"): continue
        x = tuple(float(r[k]) for k in ("OpnPric", "HghPric", "LwPric", "ClsPric", "TtlTrfVal")) + (r["ISIN"],); s = r["TckrSymb"].strip()
        if s not in out or x[4] > out[s][4]: out[s] = x
    return out


def read_index(text: str) -> tuple[float, float]:
    v = {r["Index Name"].strip().lower(): float(r["Closing Index Value"]) for r in csv.DictReader(io.StringIO(text)) if r["Index Name"].strip().lower() in ("nifty 50", "nifty 500")}
    return v["nifty 50"], v["nifty 500"]


def read_actions(rows: list[dict]) -> dict:
    """(symbol, yyyymmdd of the ex-date) -> (factor for older prices, is it a demerger)."""
    ev = {}; months = "jan feb mar apr may jun jul aug sep oct nov dec".split()
    for x in rows:
        if x["series"] not in ("EQ", "BE", "BZ"): continue
        t = x["subject"].lower(); f = 1.0
        if not re.search(r"ncrps|debent|deb\b|deb\d|pref|dvr", t):
            b = re.search(r"bonus[^0-9]{0,8}(\d+)\s*:\s*(\d+)", t)
            if b: f *= int(b[2]) / (int(b[1]) + int(b[2]))
        q = re.search(r"(?:split|sub-div|consolid).*?r[se]\.?\s*(\d+\.?\d*).*?to.*?r[se]\.?\s*(\d+\.?\d*)", t)
        if q and float(q[1]) > 0: f *= float(q[2]) / float(q[1])
        apart = bool(re.search("demerg|arrange|arangement|spin", t))
        if f == 1 and not apart: continue
        d, mon, y = x["exDate"].split("-"); k = (x["symbol"], int(y) * 10000 + (months.index(mon.lower()) + 1) * 100 + int(d)); old = ev.get(k)
        ev[k] = (f if old is None else old[0] if abs(old[0] - f) < 1e-9 else old[0] * f, apart or bool(old and old[1]))
    return ev


def read_renamed(raw: bytes, after: int, upto: int) -> dict:
    """New symbol -> old symbol for the changes with a date after `after` and up to `upto` (yyyymmdd)."""
    out = {}; months = "jan feb mar apr may jun jul aug sep oct nov dec".split()
    for r in csv.reader(io.StringIO(raw.decode("latin1")), skipinitialspace=True):
        try: d, mon, y = r[3].strip().split("-"); day = int(y) * 10000 + (months.index(mon.lower()) + 1) * 100 + int(d)
        except (ValueError, IndexError): continue
        if after < day <= upto: out[r[2].strip()] = r[1].strip()
    return out


def add_day(m: Market, day: int, prices: dict, index: tuple, actions: dict, renamed: dict) -> dict:
    """Append one trading day; call prepare() after the last one. `renamed` is from read_renamed(). Returns {id: factor} of the stocks whose older prices were
    rescaled: multiply the buy price, stop and target of their paper trades by it and divide the shares by it."""
    if day <= m.days[-1]: raise ValueError("this day is already in")
    p = len(m.days); m.days = np.append(m.days, day); m.nifty50 = np.append(m.nifty50, index[0]); m.nifty500 = np.append(m.nifty500, index[1])
    by = {}
    for s in m.stocks.values():
        if s.symbol not in by or s.day[-1] > by[s.symbol].day[-1]: by[s.symbol] = s
    scaled = {}
    for sym, (o, h, l, c, v, _) in prices.items():
        s = by.get(renamed[sym]) if sym in renamed and renamed[sym] not in prices else None
        if s is not None: s.old.append((len(s.day), s.symbol)); s.symbol = sym
        else: s = by.get(sym)
        if s is None:
            name = sym if sym not in m.stocks else f"{sym}-{day}"
            s = m.stocks[name] = Stock(name, sym, np.array([], np.int64), np.zeros((4, 0), np.int64), np.array([]), np.array([], bool))
        if len(s.day):
            gap = o / (s.raw[3, -1] / 100); f, apart = actions.get((sym, day), (1.0, False)); k = 1.0; away = p - s.day[-1]
            if f != 1 and .72 < gap / f < 1.35: k = f                                   # a split or bonus, and the price shows it
            elif apart and gap < .95: k = gap                                           # a demerger
            elif gap < .6: k = min((r for r in RATIOS if abs(gap / r - 1) < .12), key=lambda r: abs(gap / r - 1), default=gap if away > 14 else 1.0)
            elif gap > 1.9 and away > 3: k = gap
            if k != 1.0: s.steps.append((len(s.day), k)); scaled[s.id] = k
        s.raw = np.concatenate([s.raw, np.rint(np.array([[o], [h], [l], [c]]) * 100).astype(np.int64)], axis=1)
        s.day = np.append(s.day, p); s.value = np.append(s.value, round(v / 1000)); s.top = np.append(s.top, False); s.adjust()
    today = [s for s in m.stocks.values() if len(s.day) >= 60 and s.day[-1] == p]; middle = np.array([np.median(s.value[-126:]) for s in today])
    for i in np.argsort(-middle, kind="stable")[:MOST_TRADED]: today[i].top[-1] = True
    return scaled
