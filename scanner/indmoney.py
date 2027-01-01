"""Live candles from the INDmoney (INDstocks) API. Read-only: no order call exists here.

API documentation: https://api-docs.indstocks.com/
"""

from __future__ import annotations

import csv
import http.client
import io
import json
import os
import re
import threading
import time as clock
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from email.utils import parsedate_to_datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path

from scanner import nse_daily
from scanner.feed import FeedDown, make_candle
from scanner.market import (
    IST,
    SESSION_CLOSE,
    SESSION_OPEN,
    Candle,
    Company,
    Timeframe,
    candle_end,
    session_close,
    session_open,
)
from scanner.nse_daily import SERIES, NseDaily

BASE_URL = "https://api.indstocks.com"
ENV_FILE = Path(__file__).resolve().parent.parent / ".env"
TOKEN_NAME = "INDSTOCKS_TOKEN"
TOKEN_PAGE = "https://www.indstocks.com/app/api-trading/access-tokens"

INTERVALS = {Timeframe.M15: "15minute", Timeframe.H1: "60minute", Timeframe.D1: "1day"}
# One day under the API's limits: a window that is too wide is cut short without an error.
WINDOWS = {
    Timeframe.M15: timedelta(days=6),
    Timeframe.H1: timedelta(days=14),
    Timeframe.D1: timedelta(days=364),
}
SLOTS = {Timeframe.M15: timedelta(minutes=15), Timeframe.H1: timedelta(hours=1)}
CHART_NAMES = {Timeframe.M15: "15-minute", Timeframe.H1: "1-hour", Timeframe.D1: "daily"}

SECONDS_BETWEEN_CALLS = 0.25  # the API allows 5 a second
TIMEOUT_SECONDS = 15
ATTEMPTS = 3

CLOCK_FAST_LIMIT = 10  # seconds; a faster clock would make unfinished candles look finished
CLOCK_SLOW_LIMIT = 60  # seconds; with a slower clock signals would come late
SETTLE = timedelta(seconds=20)  # a live scan looks this far back, so finished candles are final
DAILY_FINAL = time(15, 45)  # NSE's official close can come after 15:30
EARLIER_DAYS = timedelta(days=10)  # daily candles before the listing date reveal a wrong date
# Calendar days. They must cover the strategy's LAST_BREAKOUT_DAY + SHOWN_DAYS +
# report.MISSED_CLOSURES trading days: 72, which take up to 111 days with nse_holidays.csv.
FOLLOWED_FOR = timedelta(days=115)

INSTRUMENTS_FILE = "indmoney_instruments.csv"
INSTRUMENTS_MAX_AGE = timedelta(hours=2)
INSTRUMENTS_RETRY_AGE = timedelta(minutes=10)  # when a symbol is not in the saved list
QUOTES_PER_CALL = 1000

Fetch = Callable[[str, str], tuple[int, bytes]]


@dataclass(frozen=True)
class Quote:
    """One share now. A quote has no date, so before the first trade it may be of the day before."""

    price: Decimal
    open: Decimal | None
    high: Decimal | None
    low: Decimal | None
    prev_close: Decimal | None


def read_token(path: Path = ENV_FILE) -> str:
    """The access token from .env, else from the environment. Never print it."""
    token = ""
    try:
        for line in path.read_text(encoding="utf-8-sig").splitlines():
            name, _, value = line.partition("=")
            if name.strip() == TOKEN_NAME:
                token = value.strip().strip("\"'")
    except FileNotFoundError:
        pass
    except (OSError, UnicodeDecodeError):
        raise FeedDown(f"{path} cannot be read. Save it as a plain UTF-8 text file.") from None
    token = token or os.environ.get(TOKEN_NAME, "").strip()
    if not token:
        raise FeedDown(
            f"no access token. Create one at {TOKEN_PAGE} and save it in {path} "
            f"as {TOKEN_NAME}=your-token"
        )
    if not re.fullmatch(r"[\x21-\x7e]+", token):
        raise FeedDown(f"the access token in {path} has a space or an invalid character in it.")
    return token


def _flat(row: dict) -> bool:
    """True if a price stands for all four, as in a candle in which nothing traded."""
    try:
        prices = {Decimal(str(row[name])) for name in "ohlc"}
        return len(prices) == 1 and min(prices) > 0
    except (KeyError, InvalidOperation, TypeError):
        return False


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None  # a redirect could carry the token to another site


_opener = urllib.request.build_opener(_NoRedirect)


def _check_clock(asked_at: float, server_date: str | None) -> None:
    """Raises FeedDown if this computer's clock is clearly wrong by the server's."""
    try:
        answered_at = parsedate_to_datetime(server_date).timestamp()
    except (TypeError, ValueError):
        return  # no usable date in the answer
    ahead, behind = asked_at - answered_at, answered_at - clock.time()
    if ahead > CLOCK_FAST_LIMIT:
        raise FeedDown(
            f"this computer's clock is {ahead:.0f} seconds fast, so unfinished candles would look "
            "finished. Turn on 'Set time automatically' in Windows and sync the time."
        )
    if behind > CLOCK_SLOW_LIMIT:
        raise FeedDown(
            f"this computer's clock is {behind:.0f} seconds slow, so signals would come late. "
            "Turn on 'Set time automatically' in Windows and sync the time."
        )


def http_get(url: str, token: str | None = None) -> tuple[int, bytes]:
    """(status, body). Raises OSError or HTTPException if there is no usable answer."""
    headers = {"User-Agent": "candle-scanner/1.0"}
    if token:
        headers["Authorization"] = token
    request = urllib.request.Request(url, headers=headers)
    asked_at = clock.time()
    try:
        with _opener.open(request, timeout=TIMEOUT_SECONDS) as response:
            if token:
                _check_clock(asked_at, response.headers.get("Date"))
            return response.status, response.read()
    except urllib.error.HTTPError as error:
        with error:
            return error.code, error.read()


def _reason(body: bytes, token: str) -> str:
    """The server's own explanation, short and without the token."""
    try:
        answer = json.loads(body)
        found = [answer.get(key) for key in ("debug_info", "message", "error")]
        text = next(str(value) for value in found if value)
    except (ValueError, AttributeError, StopIteration):
        text = "no reason given"
    return " ".join(text.replace(token, "[token]").split())[:200]


def _epoch_ms(moment: datetime) -> int:
    return int(moment.timestamp() * 1000)


LAST = 2  # a third kind of `background`: its requests go after all others


class Limiter:
    """Spaces the requests of the whole program. Background work waits while a live scan runs,
    and work that is LAST also while any other request waits."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._idle = threading.Condition()
        self._scans = 0
        self._waiting = 0  # requests that are not LAST and wait for their turn
        self._last = 0.0

    @contextmanager
    def live_scan(self) -> Iterator[None]:
        with self._idle:
            self._scans += 1
        try:
            yield
        finally:
            with self._idle:
                self._scans -= 1
                self._idle.notify_all()

    def wait(self, background: bool | int = False) -> None:
        """Return when the next request may be sent."""
        if background == LAST:
            self._wait_last()
            return
        if background:
            with self._idle:
                self._idle.wait_for(lambda: not self._scans)
        with self._idle:
            self._waiting += 1
        counted = True
        try:
            with self._lock:
                self._count_out()
                counted = False
                self._space()
                self._last = clock.monotonic()
        finally:
            if counted:
                self._count_out()

    def _count_out(self) -> None:
        with self._idle:
            self._waiting -= 1
            self._idle.notify_all()

    def _space(self) -> None:
        clock.sleep(max(0.0, self._last + SECONDS_BETWEEN_CALLS - clock.monotonic()))

    def _free(self) -> bool:
        return not self._scans and not self._waiting

    def _wait_last(self) -> None:
        while True:
            with self._idle:
                self._idle.wait_for(self._free)
            with self._lock:
                self._space()
                with self._idle:  # something may have come meanwhile: then give the turn back
                    if self._free():
                        self._last = clock.monotonic()
                        return


LIMITER = Limiter()


class IndmoneyFeed:
    """Candles for one scan. `now` is the scan time, `wall` the real time."""

    label = "INDMONEY DATA"
    background = False  # True: its requests give way to a live scan
    nse_files = 8  # NSE daily files that one feed may ask for
    # True: a finished 15-minute or 1-hour candle with volume 0 and moving prices is used.
    use_moving_without_volume = False

    def __init__(
        self,
        data_dir: Path | str,
        now: datetime,
        wall: datetime | None = None,
        fetch: Fetch = http_get,
        token: str | None = None,
        nse_fetch: nse_daily.Fetch = http_get,  # called with the address only, so no token
    ) -> None:
        self.problems: list[str] = []
        self.daily_notes: dict[str, str] = {}  # by symbol: daily candles from elsewhere
        # By symbol: the starts of intraday candles in which nothing traded.
        self.untraded: dict[str, set[tuple[Timeframe, datetime]]] = {}
        self._nse = NseDaily(Path(data_dir) / nse_daily.FOLDER, nse_fetch, self.nse_files)
        self._now = now
        self._wall = wall or datetime.now(IST)
        self._fetch = fetch
        self._token = token or read_token()
        self._instruments_path = Path(data_dir) / INSTRUMENTS_FILE
        self._instruments: dict[str, dict[str, str]] | None = None
        self._last_call = 0.0
        self._charts: dict[tuple[str, Timeframe], list[Candle]] = {}

    # Requests

    def _get(self, path: str, **query: object) -> bytes:
        """The body of a successful answer. Raises FeedDown, or ValueError for this request only."""
        url = f"{BASE_URL}{path}?{urllib.parse.urlencode(query)}"
        for attempt in range(ATTEMPTS):
            if attempt:
                clock.sleep(max(0.0, self._last_call + 2.0**attempt - clock.monotonic()))
            LIMITER.wait(self.background)
            self._last_call = clock.monotonic()
            try:
                status, body = self._fetch(url, self._token)
            except (OSError, http.client.HTTPException) as error:
                status, body = 0, b""
                failure = type(getattr(error, "reason", None) or error).__name__
            if status == 200:
                return body
            if status and status != 429 and status < 500:
                break
        if status == 0:
            raise FeedDown(f"INDmoney cannot be reached ({failure}). Check the internet connection.")
        reason = _reason(body, self._token)
        if status in (401, 403) or "access_token" in reason:
            raise FeedDown(
                f"INDmoney refused the access token (HTTP {status}: {reason}). A token ends at "
                f"07:00 IST each day. Create a new one at {TOKEN_PAGE} and put it in {ENV_FILE}"
            )
        if status == 429:
            raise FeedDown(f"INDmoney's request limit was reached ({reason}). Scan less often.")
        raise ValueError(f"INDmoney answered HTTP {status}: {reason}")

    # Instrument list

    def _load_instruments(self, max_age: timedelta) -> None:
        path = self._instruments_path
        try:
            age = clock.time() - path.stat().st_mtime
            fresh = -1 < age < max_age.total_seconds()  # a new file can seem to be from the future
        except OSError:
            fresh = False
        if fresh:
            text = path.read_text(encoding="utf-8")
        else:
            text = self._get("/market/instruments", source="equity").decode("utf-8-sig", "replace")
        rows = csv.DictReader(io.StringIO(text, newline=""))
        needed = {"EXCH", "SECURITY_ID", "TRADING_SYMBOL", "SERIES"}
        if not needed <= set(rows.fieldnames or ()):
            path.unlink(missing_ok=True)
            raise FeedDown("INDmoney's instrument list does not have the expected columns.")

        self._instruments = {}
        for row in rows:
            if row["EXCH"] != "NSE":
                continue
            series = (row["SERIES"] or "").strip()
            symbol = (row["TRADING_SYMBOL"] or "").strip().upper().removesuffix(f"-{series}")
            self._instruments.setdefault(symbol, {})[series] = (row["SECURITY_ID"] or "").strip()
        if not fresh:
            path.parent.mkdir(parents=True, exist_ok=True)
            part = path.with_suffix(".part")
            part.write_text(text, encoding="utf-8", newline="")
            part.replace(path)

    def _scrip_code(self, symbol: str) -> str:
        """Raises ValueError if the symbol is not a mainboard share on NSE."""
        if self._instruments is None:
            self._load_instruments(INSTRUMENTS_MAX_AGE)
        if symbol not in self._instruments:
            self._load_instruments(INSTRUMENTS_RETRY_AGE)  # it may have been added since
        by_series = self._instruments.get(symbol, {})
        for series in SERIES:
            if by_series.get(series):
                return f"NSE_{by_series[series]}"
        if by_series:
            raise ValueError(
                f"INDmoney lists it only in NSE series {', '.join(sorted(by_series))}, "
                f"not as a mainboard share ({', '.join(SERIES)})"
            )
        raise ValueError("not in INDmoney's NSE list. Check the symbol in companies.csv")

    # Quotes

    def market_caps(self, symbols: list[str]) -> dict[str, Decimal]:
        """Market capitalisation in rupees by NSE symbol, where INDmoney has a figure."""
        codes: dict[str, str] = {}
        for symbol in symbols:
            try:
                codes[self._scrip_code(symbol)] = symbol
            except ValueError:
                continue
            if len(codes) == QUOTES_PER_CALL:
                break
        if not codes:
            return {}
        quotes = self._quotes(list(codes))
        try:
            caps = {}
            for code, symbol in codes.items():
                value = quotes[code].get("market_cap")
                if value is None:
                    continue
                if type(value) not in (int, Decimal) or value < 0:
                    raise TypeError
                if value:
                    caps[symbol] = Decimal(value)
            return caps
        except (TypeError, AttributeError):
            raise ValueError("INDmoney's answer was not in the documented format") from None

    def live_quotes(self, codes: dict[str, str]) -> dict[str, Quote]:
        """The quote by symbol of `codes` (scrip code by symbol). A share without a price is
        left out."""
        found: dict[str, Quote] = {}
        symbols = list(codes)
        for i in range(0, len(symbols), QUOTES_PER_CALL):
            batch = symbols[i:i + QUOTES_PER_CALL]
            quotes = self._quotes([codes[symbol] for symbol in batch])
            for symbol in batch:
                quote = quotes[codes[symbol]]
                if not isinstance(quote, dict):
                    continue
                values = [
                    Decimal(value) if type(value) in (int, Decimal) and value > 0 else None
                    for value in map(quote.get, (
                        "live_price", "day_open", "day_high", "day_low", "prev_close"))
                ]
                if values[0] is not None:
                    found[symbol] = Quote(*values)
        return found

    def _quotes(self, codes: list[str]) -> dict:
        """The quote of each scrip code, {} where INDmoney has none."""
        body = self._get("/market/quotes/full", **{"scrip-codes": ",".join(codes)})
        try:
            answer = json.loads(body, parse_float=Decimal)
            if answer.get("status") != "success":
                raise ValueError(f"INDmoney reported a failure: {_reason(body, self._token)}")
            return {code: answer["data"].get(code) or {} for code in codes}
        except (KeyError, TypeError, AttributeError, json.JSONDecodeError):
            raise ValueError("INDmoney's answer was not in the documented format") from None

    def _quoted_candle(self, symbol: str) -> Candle:
        """Today's daily candle from the quote, which has no date of its own."""
        code = self._scrip_code(symbol)
        quote = self._quotes([code])[code]
        try:
            prices = [quote[name] for name in ("day_open", "day_high", "day_low", "live_price")]
        except (KeyError, TypeError):
            prices = [None]
        if any(type(price) not in (int, Decimal) for price in prices):
            raise ValueError("it lacks a price of the day")
        today = session_open(self._wall.date())
        return make_candle(today, Timeframe.D1, *map(str, prices))

    # Daily candles that INDmoney lacks

    def add_missing_days(self, symbol: str, daily: list[Candle], days: set[date]) -> list[Candle]:
        """`daily`, in order, with those of `days` that it lacks: from NSE's file, today's from the quote."""
        have = {candle.start.date() for candle in daily}
        official: list[Candle] = []
        quoted: list[Candle] = []
        failed: list[tuple[date, str]] = []
        for day in sorted(days):
            if day in have or session_close(day) > self._now:
                continue
            today = day == self._wall.date()
            if today and self._wall.time() < DAILY_FINAL:
                continue  # the official close is not known yet
            try:
                if today:
                    quoted.append(self._quoted_candle(symbol))
                else:
                    official.append(self._nse.candle(symbol, day))
            except ValueError as error:
                source = "INDmoney's quote" if today else "NSE's daily file"
                failed.append((day, f"{source}: {error}"))
        if failed:
            day, reason = failed[0]
            self.problems.append(
                f"{symbol}: {len(failed)} daily candle(s) that INDmoney lacks could not be "
                f"replaced, first {day:%d %b %Y} ({reason})."
            )
        notes = []
        if official:
            notes.append(
                f"Daily candles of {len(official)} day(s), first "
                f"{official[0].start:%d %b %Y}, come from NSE's official daily file, "
                "because INDmoney has none."
            )
        if quoted:
            notes.append(
                "Today's daily candle comes from INDmoney's quote, because its chart has none."
            )
        if notes:
            self.daily_notes[symbol] = " ".join(notes)
        return sorted(daily + official + quoted, key=lambda candle: candle.start)

    # Candles

    def get_candles(self, company: Company, tf: Timeframe) -> list[Candle]:
        key = (company.symbol, tf)
        if key not in self._charts:
            self._charts[key] = []  # after a failure, do not ask again in this scan
            self._charts[key] = self._chart(company, tf)
        return self._charts[key]

    def _chart(self, company: Company, tf: Timeframe) -> list[Candle]:
        listing = company.listing_date
        if listing is None or company.board is None:
            return []  # the strategy reports what is missing
        if self._now.date() - listing > FOLLOWED_FOR:
            return []
        if listing > self._now.date():
            return []

        candles = self._candles(company.symbol, tf, self._rows(company, tf))
        if tf is Timeframe.D1:
            # A day on which the share traded must have a daily candle.
            traded = {
                c.start.date()
                for other in (Timeframe.M15, Timeframe.H1)
                for c in self.get_candles(company, other)
            }
            candles = self.add_missing_days(
                company.symbol, candles, {day for day in traded if day >= listing}
            )
        due = session_close(listing) + timedelta(minutes=15)
        if not candles and self._now >= due:
            self.problems.append(
                f"{company.symbol}: INDmoney returned no {CHART_NAMES[tf]} candles, "
                "so a breakout on that chart cannot be seen."
            )
        return candles

    def _rows(self, company: Company, tf: Timeframe) -> list[dict]:
        """Every row of one chart from the listing on (daily: from a little before it)."""
        code = self._scrip_code(company.symbol)
        first_day = company.listing_date
        if tf is Timeframe.D1:
            first_day -= EARLIER_DAYS
        return self._span(code, tf, first_day, self._now + timedelta(seconds=1))

    def _span(self, code: str, tf: Timeframe, first_day: date, until: datetime) -> list[dict]:
        rows: list[dict] = []
        start = datetime.combine(first_day, time(0), IST)
        while start < until:
            rows += self._window(code, tf, start, min(start + WINDOWS[tf], until))
            start = start + WINDOWS[tf]
        return rows

    def _window(self, code: str, tf: Timeframe, start: datetime, end: datetime) -> list[dict]:
        body = self._get(
            f"/market/historical/{INTERVALS[tf]}",
            **{"scrip-codes": code, "start_time": _epoch_ms(start), "end_time": _epoch_ms(end)},
        )
        try:
            answer = json.loads(body, parse_float=str)  # exact prices, no binary rounding
            if answer.get("success") is not True:
                raise ValueError(f"INDmoney reported a failure: {_reason(body, self._token)}")
            if code not in answer["data"]:
                raise ValueError(f"INDmoney has no {CHART_NAMES[tf]} data for {code}")
            return answer["data"][code]["candles"] or []
        except (KeyError, TypeError, AttributeError, json.JSONDecodeError):
            raise ValueError("INDmoney's answer was not in the documented format") from None

    def _candles(self, symbol: str, tf: Timeframe, rows: list[dict]) -> list[Candle]:
        candles: dict[datetime, Candle] = {}
        bad: list[str] = []
        for row in rows:
            try:
                start = datetime.fromtimestamp(int(row["ts"]), IST)
                if tf is Timeframe.D1:
                    start = session_open(start.date())
                elif not SESSION_OPEN <= start.time() < SESSION_CLOSE:
                    continue  # pre-open or after-close trades
                else:
                    # A day's first candle carries the time of its first trade (09:38 after
                    # a listing auction), but still ends with its normal slot.
                    start -= (start - session_open(start.date())) % SLOTS[tf]
                if not float(row["v"]):  # nothing traded, or INDmoney left the volume out
                    # One flat price: the share was locked. Moving prices with no volume are a
                    # fault of INDmoney, so those stay missing, unless the class uses them.
                    if tf is not Timeframe.D1 and _flat(row):
                        self.untraded.setdefault(symbol, set()).add((tf, start))
                        continue
                    if (tf is Timeframe.D1 or not self.use_moving_without_volume
                            or candle_end(start, tf) > self._now):
                        continue
                # While a candle forms its values can briefly disagree. Only its open is used.
                names = "oooo" if candle_end(start, tf) > self._now else "ohlc"
                candle = make_candle(start, tf, *(str(row[name]) for name in names))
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
                f"{symbol}: {len(bad)} {CHART_NAMES[tf]} candle(s) from INDmoney "
                f"could not be used, first: {bad[0]}."
            )
        if tf is Timeframe.D1 and self._wall < datetime.combine(
            self._wall.date(), DAILY_FINAL, IST
        ):
            today = session_open(self._wall.date())
            if today in candles and self._wall >= session_close(self._wall.date()):
                del candles[today]  # its close may still change
        return [candles[start] for start in sorted(candles)]
