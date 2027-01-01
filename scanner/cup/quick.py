"""quick-*.npz: what a chart update needs, without the whole price history.

The candles of both short charts, cut to the newest ones, and of the daily market only what
R.intraday and the views use.
"""

from __future__ import annotations

from pathlib import Path

import numpy as np

from scanner.cup import cup_handle_rules as R
from scanner.cup import files

KEPT = 1300  # candles of each stock: they give the same lists as the whole history
BEFORE_SIGNAL = 130
RECENT_DAYS = 10
DAILY = ("s6", "s12", "r12", "range20")
AVERAGES = (50, 150, 200)


def _first_kept(t: np.ndarray, trades: list[dict]) -> int:
    """The row from which the candles of a stock are kept."""
    start = len(t) - KEPT
    for rec in trades:
        start = min(start, int(np.searchsorted(t, rec["signal"])) - BEFORE_SIGNAL,
                    int(np.searchsorted(t, rec["rim"])))
    return max(0, start)


def build(folder: Path, run: int, m: R.Market, stores: dict, books: dict) -> str:
    """`stores`: key -> candles, `books`: key -> the books of that chart. Returns the name."""
    last = len(m.days) - 1
    trades: dict[str, dict[str, list]] = {}  # key -> stock id -> waiting and open trades
    for key, found in books.items():
        by = trades.setdefault(key, {})
        for book in found:
            for rec in book["trades"].values():
                if rec["state"] in ("waiting", "open"):
                    by.setdefault(rec["id"], []).append(rec)
    held = {ident for by in trades.values() for ident in by}
    chosen = [s for s in m.stocks.values()
              if s.id in held or (s.top & (s.day > last - RECENT_DAYS)).any()]
    data: dict[str, np.ndarray] = {}
    first_day: dict[str, int] = {}  # by symbol: of its first kept candle
    for key, candles in stores.items():
        symbols, times, prices, peaks = [], [], [], []
        for s in chosen:
            if s.symbol not in candles:
                continue
            t, p = candles[s.symbol]
            a = _first_kept(t, trades.get(key, {}).get(s.id, []))
            symbols.append(s.symbol)
            times.append(t[a:])
            prices.append(p[:, a:])
            peaks.append(p[1, :a].max() / 100 if a else 0.0)
            if len(t) > a:
                day = int(t[a]) // 10000
                first_day[s.symbol] = min(day, first_day.get(s.symbol, day))
        data[f"{key}_symbols"] = np.array(symbols, str)
        data[f"{key}_start"] = np.cumsum([0] + [len(t) for t in times])
        data[f"{key}_times"] = np.concatenate(times) if times else np.zeros(0, np.int64)
        data[f"{key}_prices"] = (np.concatenate(prices, axis=1).astype(np.int32) if prices
                                 else np.zeros((4, 0), np.int32))
        data[f"{key}_peaks"] = np.array(peaks, float)
    rows = []
    for s in chosen:
        days = m.days[s.day]
        day = first_day.get(s.symbol, int(days[-1]))
        rows.append(slice(max(0, int(np.searchsorted(days, day)) - 1), len(days)))

    def joined(values) -> np.ndarray:
        return np.concatenate(list(values)) if chosen else np.zeros(0)

    data.update(
        days=m.days, nifty50=m.nifty50, nifty500=m.nifty500,
        ids=np.array([s.id for s in chosen], str),
        symbols=np.array([s.symbol for s in chosen], str),
        start=np.cumsum([0] + [r.stop - r.start for r in rows]),
        day=joined(s.day[r] for s, r in zip(chosen, rows)).astype(np.int64),
        top=joined(s.top[r] for s, r in zip(chosen, rows)).astype(bool),
        ath=joined(s.ath[r] for s, r in zip(chosen, rows)),
        last=np.array([s.raw[:, -1] for s in chosen], np.int64).reshape(-1, 4),
        price=np.array([[x[-1] for x in (s.o, s.h, s.l, s.c)] for s in chosen],
                       float).reshape(-1, 4),
        **{name: joined(getattr(s, name)[r] for s, r in zip(chosen, rows)) for name in DAILY},
        **{f"avg{n}": joined(s.avg[n][r] for s, r in zip(chosen, rows)) for n in AVERAGES},
    )
    name = f"quick-{run:05d}.npz"
    part = Path(folder) / f"quick-{run:05d}.part.npz"  # numpy insists on the ending
    np.savez(part, **data)
    files.flush(part)
    files.replace(part, Path(folder) / name)
    return name


def load(path: Path) -> tuple[R.Market, dict, dict]:
    """(the daily market, key -> candles, key -> symbol -> highest price before them)."""
    with np.load(path) as z:
        data = {name: z[name] for name in z.files}
    stocks = {}
    start = data["start"].tolist()
    for i, (ident, symbol) in enumerate(zip(data["ids"].tolist(), data["symbols"].tolist())):
        r = slice(start[i], start[i + 1])
        s = R.Stock(ident, symbol, data["day"][r], data["last"][i].reshape(4, 1), np.zeros(0),
                    data["top"][r])
        s.o, s.h, s.l, s.c = data["price"][i].reshape(4, 1)
        for name in DAILY:
            setattr(s, name, data[name][r])
        s.avg = {n: data[f"avg{n}"][r] for n in AVERAGES}
        s.ath = data["ath"][r]
        stocks[ident] = s
    daily = R.Market(data["days"], data["nifty50"], data["nifty500"], stocks)
    candles, peaks = {}, {}
    for key in ("quarter", "hour"):
        if f"{key}_symbols" not in data:
            continue
        symbols = data[f"{key}_symbols"].tolist()
        at = data[f"{key}_start"].tolist()
        t, p = data[f"{key}_times"], data[f"{key}_prices"].astype(np.int64)
        candles[key] = {s: (t[a:b], p[:, a:b]) for s, a, b in zip(symbols, at, at[1:]) if b > a}
        peaks[key] = dict(zip(symbols, data[f"{key}_peaks"].tolist()))
    return daily, candles, peaks


def intraday(daily: R.Market, frame: R.Frame, candles: dict, peaks: dict) -> R.Market:
    """R.intraday on the cut candles, with the all-time high of the ones that were left out."""
    q = R.intraday(daily, frame, candles)
    for s in q.stocks.values():
        s.ath = np.maximum(s.ath, peaks.get(s.symbol, 0.0))
    return q
