"""Shared data types, session times, trading days and candle building."""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
from enum import Enum

IST = timezone(timedelta(hours=5, minutes=30))

SESSION_OPEN = time(9, 15)
SESSION_CLOSE = time(15, 30)


class Timeframe(str, Enum):
    # Declared shortest first; this order breaks ties between charts.
    M15 = "15m"
    H1 = "1h"
    D1 = "1d"


class State(str, Enum):
    # Declared in the order the states are printed.
    SIGNAL = "Confirmed signal"
    BREAKOUT_CLOSED = "Breakout closed, waiting for the next open"
    ENTRY_UNKNOWN = "Entry price unknown, data missing"
    SETUP_FORMED = "Setup formed, waiting for breakout"
    SKIPPED = "Skipped, do not buy"


@dataclass(frozen=True)
class Candle:
    start: datetime
    end: datetime
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    complete: bool
    # Only for a 1-hour candle built from 15-minute ones:
    built: bool = False
    open_known: bool = True  # False if its first 15-minute candle is missing
    close_known: bool = True  # False if its last one is missing
    parts_missing: bool = False  # True if any of its 15-minute candles is missing


@dataclass(frozen=True)
class Company:
    symbol: str
    name: str
    listing_date: date | None
    board: str | None
    qib: Decimal | None


CandleSet = dict[Timeframe, list[Candle]]


@dataclass(frozen=True)
class Breakout:
    timeframe: Timeframe
    start: datetime
    end: datetime
    open: Decimal
    close: Decimal


@dataclass(frozen=True)
class ExitPlan:
    """How a strategy sells. Targets and stops are in per cent of the buy price."""

    name: str
    targets: tuple[tuple[Decimal, Decimal], ...]  # (gain in per cent, share of the position)
    raise_at_pct: Decimal
    raised_stop_pct: Decimal
    trail_pct: Decimal  # below the highest price since buying
    max_days: int | None  # trading days after the buy day


@dataclass(frozen=True)
class Event:
    """Something that happened to a stock. Prices are not rounded."""

    kind: str
    day: date
    chart: Timeframe | None = None  # of the candle that `start` names
    start: datetime | None = None  # for a touched level: filled in later, if it is known
    price: Decimal | None = None
    level: Decimal | None = None
    before: Decimal | None = None
    high: Decimal | None = None  # the day's, as the rules read it: to check a looked-up candle
    low: Decimal | None = None
    at: datetime | None = None
    at_open: bool = False
    both: bool = False  # the stop and a target were both touched that day
    text: str = ""
    exact: bool = False  # for a breakout: only the shortest wait had passed, not more


# (from this day on, raise at per cent), oldest first; None is from the start.
Steps = tuple[tuple[date | None, Decimal], ...]


@dataclass(frozen=True)
class Match:
    company: Company
    strategy: str
    state: State
    listing_day_high: Decimal
    trading_day: int
    last_breakout_day: date
    setup_timeframe: Timeframe
    setup_done_at: datetime
    deepest_fall_pct: Decimal
    data_through: datetime
    breakouts: list[Breakout]
    buy_low: Decimal | None
    buy_high: Decimal | None
    stop_loss: Decimal | None
    entry_expected_at: datetime | None
    entry_at: datetime | None
    entry_price: Decimal | None
    raise_triggers: tuple[Decimal, ...] | None  # one for each of the strategy's EXIT_PLANS
    raised_stop: Decimal | None
    target_25: Decimal | None
    target_50: Decimal | None
    stop_hit_at: datetime | None
    skip_reason: str | None
    notes: list[str]
    breakout_day: int | None = None  # trading day of the first breakout
    shown_until: date | None = None  # its last shown day
    last_price: Decimal | None = None  # close of the newest completed candle
    last_price_at: datetime | None = None
    below_high_pct: Decimal | None = None  # of the last price; negative if above
    story: tuple[Event, ...] = ()  # how it came to the entry


def session_open(d: date) -> datetime:
    return datetime.combine(d, SESSION_OPEN, IST)


def session_close(d: date) -> datetime:
    return datetime.combine(d, SESSION_CLOSE, IST)


class TradingCalendar:
    """A weekday that is not a holiday, or any date that has a candle."""

    def __init__(self, holidays: set[date], dates_with_candles: set[date]) -> None:
        self.holidays = holidays
        self.dates_with_candles = dates_with_candles

    def is_trading_day(self, d: date) -> bool:
        if d in self.dates_with_candles:
            return True
        return self.is_regular_day(d)

    def is_regular_day(self, d: date) -> bool:
        """Not a special session on a weekend or holiday, which may last only an hour."""
        return d.weekday() < 5 and d not in self.holidays

    def day_number(self, listing: date, d: date) -> int:
        """Trading days from the listing day (1) up to and including d."""
        days = (listing + timedelta(days=i) for i in range((d - listing).days + 1))
        return sum(1 for day in days if self.is_trading_day(day))

    def nth_day(self, listing: date, n: int) -> date:
        d = listing
        for _ in range(n - 1):
            d = self.next_trading_day(d)
        return d

    def next_trading_day(self, d: date) -> date:
        d += timedelta(days=1)
        while not self.is_trading_day(d):
            d += timedelta(days=1)
        return d

    def previous_trading_day(self, d: date) -> date:
        d -= timedelta(days=1)
        while not self.is_trading_day(d):
            d -= timedelta(days=1)
        return d


def candle_end(start: datetime, tf: Timeframe) -> datetime:
    if tf is Timeframe.M15:
        return start + timedelta(minutes=15)
    close = session_close(start.date())
    if tf is Timeframe.H1:
        # The 15:15 candle is cut short by the session close.
        return min(start + timedelta(hours=1), close)
    return close


def session_starts(d: date, tf: Timeframe) -> list[datetime]:
    """Start times of every candle in a normal session."""
    starts = [session_open(d)]
    while candle_end(starts[-1], tf) < session_close(d):
        starts.append(candle_end(starts[-1], tf))
    return starts


def _build_hours(
    m15: list[Candle], now: datetime, untraded: set[tuple[Timeframe, datetime]]
) -> list[Candle]:
    groups: dict[datetime, list[Candle]] = {}
    for candle in m15:
        opening = session_open(candle.start.date())
        hours = (candle.start - opening) // timedelta(hours=1)
        groups.setdefault(opening + timedelta(hours=hours), []).append(candle)

    built = []
    for start, parts in groups.items():
        end = candle_end(start, Timeframe.H1)
        final_slot = end - timedelta(minutes=15)
        # A missing last slot with nothing after it may just be a late feed.
        closed = m15[-1].start >= final_slot
        # A 15-minute candle in which nothing traded is not missing.
        known = {c.start for c in parts}
        slots = (
            start + timedelta(minutes=15 * i)
            for i in range((end - start) // timedelta(minutes=15))
        )
        built.append(
            Candle(
                start=start,
                end=end,
                open=parts[0].open,
                high=max(c.high for c in parts),
                low=min(c.low for c in parts),
                close=parts[-1].close,
                complete=now >= end and closed,
                built=True,
                open_known=parts[0].start == start,
                close_known=parts[-1].start == final_slot,
                parts_missing=any(
                    s not in known and (Timeframe.M15, s) not in untraded for s in slots
                ),
            )
        )
    return built


def build_candle_set(
    raw: dict[Timeframe, list[Candle]],
    now: datetime,
    untraded: set[tuple[Timeframe, datetime]] = frozenset(),
) -> CandleSet:
    """Cut the data off at `now` and fill 1-hour gaps from 15-minute candles.

    Daily candles are never built: the official close can differ from the last
    15-minute price. `untraded` holds the starts of candles in which nothing traded.
    """
    supplied: CandleSet = {}
    for tf in Timeframe:
        candles = []
        for c in sorted(raw.get(tf, []), key=lambda c: c.start):
            if c.start > now:
                continue
            if now < c.end:
                # Still forming: keep only the open so a replay cannot see ahead.
                c = replace(c, high=c.open, low=c.open, close=c.open, complete=False)
            else:
                c = replace(c, complete=True)
            candles.append(c)
        supplied[tf] = candles

    hours = {c.start: c for c in _build_hours(supplied[Timeframe.M15], now, untraded)}
    hours.update({c.start: c for c in supplied[Timeframe.H1]})
    return {**supplied, Timeframe.H1: [hours[start] for start in sorted(hours)]}
