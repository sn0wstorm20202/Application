"""5-minute, 15-minute and 1-hour candles of the cup and handle stocks from INDmoney. No numpy.

Its requests go after every other one (indmoney.LAST), so an IPO scan never waits for them.
"""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path

from scanner import indmoney
from scanner.feed import make_candle
from scanner.history import CODES_PER_CALL
from scanner.indmoney import (
    LAST,
    Fetch,
    IndmoneyFeed,
    _epoch_ms,
    _flat,
    _reason,
    http_get,
)
from scanner.market import IST, SESSION_CLOSE, SESSION_OPEN, Candle, Timeframe, session_open
from scanner.paper import CODE_RETRY

# Slots without trades (volume 0 and one flat price): IndmoneyFeed leaves them out and lists them
# in `untraded`. No flat candle is added for them: in the pack's 15-minute candles only 66,325 of
# 67,894 stock-days (97.7%) have exactly 25 candles, so the pack left such slots out too.
#
# Volume 0 with moving prices: INDmoney often sends such a 15-minute candle, and here its prices
# are used as they are. Measured with real answers on 1 Jan 2027: 158 such candles were within a
# median of 0.008% of the pack's candles, and 105 of 105 lay inside NSE's high and low of the day.
# The cup rules use no volume, and without these candles 49 of 868 stocks were left out. The IPO
# feeds keep rejecting them.

NO_CANDLES = "INDmoney returned no candles"

# The cup feed's own 5-minute interval. It is not a Timeframe, so the IPO strategy, which loops
# over them, gets no 5-minute chart.
FIVE = "5m"
FIVE_SLOT = timedelta(minutes=5)
INTERVALS = {FIVE: "5minute", Timeframe.M15: "15minute", Timeframe.H1: "60minute"}
# One day under the API's limits: a window that is too wide is cut short without an error.
WINDOWS = {FIVE: timedelta(days=6), Timeframe.M15: indmoney.WINDOWS[Timeframe.M15],
           Timeframe.H1: indmoney.WINDOWS[Timeframe.H1]}
CHART_OF = {"five": FIVE, "quarter": Timeframe.M15, "hour": Timeframe.H1}  # by candle store


def moment(at: int) -> datetime:
    return datetime.strptime(str(at), "%Y%m%d%H%M").replace(tzinfo=IST)


def number(start: datetime) -> int:
    return int(f"{start.astimezone(IST):%Y%m%d%H%M}")


def _paise(price: Decimal) -> int:
    return int(price * 100)


class CupFeed(IndmoneyFeed):
    """One round of requests. Make a new one each time, so that a new token is picked up.

    `unknown` is kept by the caller: symbols without a code, and when they were looked up.
    """

    background = LAST
    use_moving_without_volume = True

    def __init__(
        self,
        folder: Path,
        now: datetime,
        fetch: Fetch = http_get,
        token: str | None = None,
        unknown: dict[str, tuple[datetime, str]] | None = None,
    ) -> None:
        super().__init__(Path(folder), now, wall=now, fetch=fetch, token=token)
        self.unknown = {} if unknown is None else unknown

    def code(self, symbol: str) -> str:
        """Raises ValueError. A symbol that has no code is not looked up again for a while."""
        asked = self.unknown.get(symbol)
        if asked is not None and self._now - asked[0] < CODE_RETRY:
            raise ValueError(asked[1])
        try:
            found = self._scrip_code(symbol)
        except ValueError as error:
            self.unknown[symbol] = self._now, str(error)
            raise
        self.unknown.pop(symbol, None)
        return found

    def batch(
        self, tf: Timeframe, symbols: list[str], start: datetime, end: datetime
    ) -> dict[str, list | str]:
        """By symbol: candles [start, open, high, low, close] with prices in paise, or why not.

        At most CODES_PER_CALL symbols and WINDOWS[tf] in one request. Raises FeedDown.
        """
        if len(symbols) > CODES_PER_CALL or end - start > WINDOWS[tf]:
            raise ValueError("too much for one request")
        found: dict[str, list | str] = {}
        codes: dict[str, str] = {}  # symbol by code
        for symbol in symbols:
            try:
                codes[self.code(symbol)] = symbol
            except ValueError as error:
                found[symbol] = str(error)
        if not codes:
            return found
        try:
            body = self._get(
                f"/market/historical/{INTERVALS[tf]}",
                **{"scrip-codes": ",".join(codes), "start_time": _epoch_ms(start),
                   "end_time": _epoch_ms(end)},
            )
            data, errors = self._answer(body)
        except ValueError as error:  # of this request only
            return found | dict.fromkeys(codes.values(), str(error))
        for code, symbol in codes.items():
            try:
                rows = None if code in errors else data[code]["candles"]
                if not isinstance(rows, list):
                    found[symbol] = NO_CANDLES
                    continue
                found[symbol] = [
                    [number(c.start), *map(_paise, (c.open, c.high, c.low, c.close))]
                    for c in self._candles(symbol, tf, rows)
                ]
            except (KeyError, TypeError):
                found[symbol] = NO_CANDLES
        return found

    def _candles(self, symbol: str, tf: Timeframe, rows: list[dict]) -> list[Candle]:
        if tf != FIVE:
            return super()._candles(symbol, tf, rows)
        return self._five_candles(symbol, rows)

    def _five_candles(self, symbol: str, rows: list[dict]) -> list[Candle]:
        """The checks of IndmoneyFeed._candles, in the same order, for slots of 5 minutes."""
        candles: dict[datetime, Candle] = {}
        bad: list[str] = []
        for row in rows:
            try:
                start = datetime.fromtimestamp(int(row["ts"]), IST)
                if not SESSION_OPEN <= start.time() < SESSION_CLOSE:
                    continue  # pre-open or after-close trades
                start -= (start - session_open(start.date())) % FIVE_SLOT
                over = start + FIVE_SLOT <= self._now
                if not float(row["v"]):  # nothing traded, or INDmoney left the volume out
                    if _flat(row):
                        self.untraded.setdefault(symbol, set()).add((FIVE, start))
                        continue
                    if not self.use_moving_without_volume or not over:
                        continue
                # While a candle forms its values can briefly disagree. Only its open is used.
                names = "ohlc" if over else "oooo"
                candle = make_candle(start, Timeframe.M15, *(str(row[name]) for name in names))
                candle = replace(candle, end=start + FIVE_SLOT)
                if start in candles:
                    raise ValueError(f"two candles for {start:%d %b %Y %H:%M}")
            except (KeyError, TypeError, OverflowError, OSError):
                bad.append("a value is missing or invalid")
            except ValueError as error:
                bad.append(str(error))
            else:
                candles[start] = candle
        if bad:
            self.problems.append(
                f"{symbol}: {len(bad)} 5-minute candle(s) from INDmoney "
                f"could not be used, first: {bad[0]}.")
        return [candles[start] for start in sorted(candles)]

    def _answer(self, body: bytes) -> tuple[dict, list]:
        try:
            answer = json.loads(body, parse_float=str)  # exact prices, no binary rounding
            if answer.get("success") is not True:
                raise ValueError(f"INDmoney reported a failure: {_reason(body, self._token)}")
            data, errors = answer["data"], answer.get("errors") or []
            if not isinstance(data, dict) or not isinstance(errors, list):
                raise TypeError
            return data, [str(e) for e in errors]
        except (KeyError, TypeError, AttributeError, json.JSONDecodeError):
            raise ValueError("INDmoney's answer was not in the documented format") from None

    def untraded_of(self, symbol: str, tf: Timeframe) -> set[int]:
        """Starts of the slots in which nothing traded, so they have no candle."""
        return {number(at) for of, at in self.untraded.get(symbol, ()) if of == tf}
