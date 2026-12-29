"""Daily candles from NSE's official file of each trading day, for a day that INDmoney lacks.

NSE's prices are as traded. INDmoney rescales old prices after a split or bonus. No token is sent.
"""

from __future__ import annotations

import csv
import http.client
import io
import time as clock
from collections.abc import Callable
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import NoReturn

from scanner.feed import make_candle
from scanner.market import Candle, Timeframe, session_open

URL = "https://nsearchives.nseindia.com/products/content/sec_bhavdata_full_{:%d%m%Y}.csv"
FOLDER = "nse_daily"             # in the feed's data folder
SERIES = ("EQ", "BE", "BZ")      # NSE mainboard shares, best first
RETRY = timedelta(hours=1)       # after a failure
SECONDS_BETWEEN_CALLS = 1.0
PRICES = ("OPEN_PRICE", "HIGH_PRICE", "LOW_PRICE", "CLOSE_PRICE")  # never LAST_PRICE

Fetch = Callable[[str], tuple[int, bytes]]

# Every scan makes a new feed, so failures are remembered here: (when, reason) by the day's
# file, or by the folder if nothing at all is to be asked for.
_failed: dict[Path, tuple[float, str]] = {}


def _rows(text: str, day: date) -> dict[str, list[str]]:
    """symbol -> open, high, low, close as text. Raises ValueError if the layout is not right."""
    best: dict[str, tuple[int, list[str]]] = {}
    try:
        rows = csv.DictReader(io.StringIO(text, newline=""))
        rows.fieldnames = [name.strip() for name in rows.fieldnames or ()]
        if not {"SYMBOL", "SERIES", "DATE1", *PRICES} <= set(rows.fieldnames):
            raise ValueError("a needed column is missing")
        for row in rows:
            symbol = (row["SYMBOL"] or "").strip()
            series = (row["SERIES"] or "").strip()
            if series not in SERIES or not symbol:
                continue
            try:
                of = datetime.strptime((row["DATE1"] or "").strip(), "%d-%b-%Y").date()
            except ValueError:
                of = None
            if of != day:
                raise ValueError("it is not for that day")
            rank = SERIES.index(series)
            if symbol not in best or rank < best[symbol][0]:
                best[symbol] = rank, [(row[name] or "").strip() for name in PRICES]
    except csv.Error:
        raise ValueError("not a CSV file") from None
    if not best:
        raise ValueError("it has no usable rows")
    return {symbol: prices for symbol, (_, prices) in best.items()}


def _fail(key: Path, reason: str) -> NoReturn:
    _failed[key] = clock.monotonic(), reason
    raise ValueError(reason)


class NseDaily:
    """The daily files of one feed, each kept in `folder` once it has been read."""

    def __init__(self, folder: Path, fetch: Fetch, most: int) -> None:
        self._folder = Path(folder)
        self._fetch = fetch
        self._most = most  # files asked for by this object
        self._asked = 0
        self._last: float | None = None
        self._days: dict[date, dict[str, list[str]]] = {}

    def candle(self, symbol: str, day: date) -> Candle:
        """The daily candle of `day`. Raises ValueError with a plain reason if it cannot be had."""
        prices = self._day(day).get(symbol)
        if prices is None:
            raise ValueError("it does not list this share")
        return make_candle(session_open(day), Timeframe.D1, *prices)

    def _day(self, day: date) -> dict[str, list[str]]:
        if day not in self._days:
            path = self._folder / f"{day:%Y-%m-%d}.csv"
            try:
                self._days[day] = _rows(path.read_text(encoding="utf-8-sig"), day)
            except (OSError, ValueError):  # not kept yet, or damaged
                self._days[day] = self._download(day, path)
        return self._days[day]

    def _download(self, day: date, path: Path) -> dict[str, list[str]]:
        for key in (self._folder, path):
            failed = _failed.get(key)
            if failed and clock.monotonic() - failed[0] < RETRY.total_seconds():
                raise ValueError(failed[1])
        if self._asked >= self._most:
            raise ValueError("not fetched yet")
        if self._last is not None:
            clock.sleep(max(0.0, self._last + SECONDS_BETWEEN_CALLS - clock.monotonic()))
        self._last = clock.monotonic()
        self._asked += 1
        try:
            status, body = self._fetch(URL.format(day))
        except (OSError, http.client.HTTPException) as error:
            _fail(self._folder, type(getattr(error, "reason", None) or error).__name__)
        if status != 200:  # 404: this day's file is not there. Else NSE may be refusing us.
            _fail(path if status == 404 else self._folder, f"HTTP {status}")
        text = body.decode("utf-8-sig", "replace")
        try:
            rows = _rows(text, day)
        except ValueError as error:
            _fail(path, f"its layout has changed: {error}")
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            part = path.with_suffix(".part")
            part.write_text(text, encoding="utf-8", newline="")
            part.replace(path)
        except OSError as error:
            _fail(path, f"it could not be saved ({type(error).__name__})")
        return rows
