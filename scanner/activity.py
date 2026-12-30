"""What happened to a stock, in words: ENTRY, EXIT and ACTIVITY of its details.

The events come from `find_match` (the entry) and `backtest.simulate` (the exits); nothing here
decides a price, a sale or a result. `backtest` and `paper` import this module, so it must not
import them.
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Iterable
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from fractions import Fraction
from pathlib import Path

from scanner import history, ipo_breakout, report
from scanner.feed import FeedDown
from scanner.history import INTRADAY_FROM, DayFeed
from scanner.indmoney import DAILY_FINAL
from scanner.market import (
    SESSION_OPEN,
    Candle,
    Event,
    ExitPlan,
    Match,
    State,
    Steps,
    Timeframe,
    TradingCalendar,
    session_open,
    session_starts,
)

FOLDER = "event_candles"  # in the data folder
SAME_DAY = Decimal(2)  # per cent by which a day's 15-minute candles may miss its daily one
FEED_PAUSE = timedelta(seconds=60)  # after no token or no internet
SHARE_PAUSE = timedelta(minutes=15)  # after another failure of one share
ONE_LAKH = Decimal(100_000)
NOT_BOUGHT = "Not bought, so there is nothing to sell yet."
NOT_KEPT = "More was not kept, because an older version saved this trade."

_PRICES = ("price", "level", "before", "high", "low")
_TIMES = ("start", "at")


def dump_event(event: Event) -> dict:
    """What is saved of an event. Missing and empty fields are not written."""
    made: dict = {"kind": event.kind, "day": event.day.isoformat()}
    if event.chart is not None:
        made["chart"] = event.chart.value
    for name in _TIMES:
        if getattr(event, name) is not None:
            made[name] = getattr(event, name).isoformat()
    for name in _PRICES:
        value = getattr(event, name)
        if value is not None:
            made[name] = f"{value.normalize():f}"  # a split and no split give the same text
    for name in ("at_open", "both", "text", "exact"):
        if getattr(event, name):
            made[name] = getattr(event, name)
    return made


def load_event(data: dict) -> Event:
    """Raises if anything is not as `dump_event` writes it."""
    found: dict = {}
    for name in _TIMES:
        if name in data:
            found[name] = datetime.fromisoformat(data[name])
            if found[name].tzinfo is None:
                raise ValueError("a time without its zone")
    for name in _PRICES:
        if name in data:
            if not isinstance(data[name], str):
                raise ValueError("a price must be text")
            found[name] = Decimal(data[name])
            if not found[name].is_finite():
                raise ValueError("not a price")
    for name in ("at_open", "both", "exact"):
        if type(data.get(name, False)) is not bool:
            raise ValueError("not a mark")
    if not isinstance(data["kind"], str) or not isinstance(data.get("text", ""), str):
        raise ValueError("not a text")
    return Event(
        data["kind"], date.fromisoformat(data["day"]),
        Timeframe(data["chart"]) if "chart" in data else None,
        at_open=data.get("at_open", False), both=data.get("both", False),
        text=data.get("text", ""), exact=data.get("exact", False), **found)


# What the details are made of


@dataclass(frozen=True)
class Bought:
    at: datetime
    price: Decimal
    first_stop: Decimal
    breakout_day: int
    chart: Timeframe
    breakout_start: datetime
    size: str  # "78 shares for Rs 98,790.90" or "" in the backtest
    how: str


@dataclass(frozen=True)
class Held:
    """One trade under one plan, every price on today's scale."""

    plan: ExitPlan
    steps: Steps
    events: tuple[Event, ...]
    ended: date | None
    held: int
    last_day: date | None
    parts: tuple[str, ...]  # for each sale: "39 shares" or "half"
    left: tuple[str, ...]  # after each sale: "39 shares left", "Half left", ""
    gains: tuple[str, ...]  # shown profit of each sale
    result: str  # "+17,644.46 (+17.86%) after costs of 493.95", "" while open
    touched: tuple[Event, ...] = ()  # of today, provisional
    status: str = ""  # of the paper trade's row, so that the details never say otherwise
    tone: str = ""
    final: bool = True  # False while the sale can still be corrected
    kept: bool = True  # False: an older version saved the sales only
    after: tuple[tuple[date, int], ...] = ()  # (day, shares as bought left) of each sale
    highest: Decimal | None = None  # of an open trade as its row has it, today included
    running: date | None = None  # the day of the running price that `highest` rests on


@dataclass(frozen=True)
class Details:
    symbol: str
    name: str
    story: tuple[Event, ...]
    bought: Bought | None
    waiting: tuple[str, ...]  # ENTRY lines if it is not bought
    holds: tuple[Held, ...]
    diary: tuple[Event, ...]
    notes: tuple[str, ...]
    calendar: TradingCalendar
    shares: int = 0  # as bought, for a split in the diary
    factor: Fraction = Fraction(1)  # today's price / the price as bought


# Words


def _money(value: Decimal) -> str:
    return report.money(value.quantize(Decimal("0.01"), ROUND_HALF_UP))


def _day(day: date) -> str:
    return f"{day:%d %b %Y}"


def _number(value: Decimal) -> str:
    return f"{value.normalize():f}"


def _below(high: Decimal, price: Decimal) -> str:
    return f"{(high - price) / high * 100:.1f}"


def _first(events: Iterable[Event], kind: str) -> Event | None:
    return next((e for e in events if e.kind == kind), None)


def _why(story: tuple[Event, ...]) -> str:
    broke, listed, fell = (_first(story, kind) for kind in ("breakout", "listed", "fell"))
    if broke is None or listed is None or fell is None:
        return ""
    daily = broke.chart is Timeframe.D1
    candle = (
        f"the daily candle of {_day(broke.day)}" if daily
        else f"the {report.CHART_NAMES[broke.chart]} candle of {broke.start:%H:%M}")
    hours = ipo_breakout.SETUP_MIN_INTRADAY // timedelta(hours=1)
    waited = (
        "a full day had passed" if daily
        else f"{'' if broke.exact else 'more than '}{hours} hours had passed")
    return (
        f"Why: {candle} closed green at {_money(broke.price)}, above the listing-day high of "
        f"{_money(listed.price)}. Before that, price had fallen "
        f"{_below(listed.price, fell.price)}% below that high, and {waited}.")


def _trading_day(number: int) -> str:
    main = ipo_breakout.MAIN_WINDOW_LAST_DAY
    if number <= main:
        return f"Trading day {number} of {main}."
    return (
        f"Trading day {number} of {ipo_breakout.LAST_BREAKOUT_DAY}. The main window ended on "
        f"day {main}.")


def waiting(match: Match | None, story: tuple[Event, ...], trading_day: int) -> tuple[str, ...]:
    """The ENTRY lines of a stock that is not bought. () if there is nothing to say."""
    listed = _first(story, "listed")
    if match is not None and match.state is State.SETUP_FORMED:
        below = match.below_high_pct
        return (
            f"Waiting: needs a green close above {_money(match.listing_day_high)}. Now "
            f"{abs(below):.1f}% {'above' if below < 0 else 'below'}. "
            f"{_trading_day(match.trading_day)}",)
    if match is not None and match.state is State.SKIPPED:
        broke = _first(story, "breakout")
        reason = match.skip_reason[:1].upper() + match.skip_reason[1:]
        return (
            f"Skipped: the {report.CHART_NAMES[broke.chart]} candle of "
            f"{report.when(broke.start)} broke out. {reason}",)
    if match is not None and match.state is State.BREAKOUT_CLOSED:
        return (
            _why(story),
            f"Waiting for the next open, expected {report.when(match.entry_expected_at)}. It is "
            f"bought up to {_money(match.buy_high)}, {ipo_breakout.MAX_ENTRY_ABOVE_PCT}% above "
            f"the listing-day high, and only above the stop of {_money(match.stop_loss)}.")
    if match is not None and match.state is State.ENTRY_UNKNOWN:
        return (
            _why(story),
            f"Entry price unknown, no candle for {report.when(match.entry_expected_at)}.")
    if match is not None or listed is None:
        return ()
    if sum(event.kind == "finished" for event in story) == len(Timeframe):
        return ()  # no chart can signal any more; the IPO list's words are used
    hours = ipo_breakout.SETUP_MIN_INTRADAY // timedelta(hours=1)
    lowest = _first(story, "lowest")
    line = listed.price * (100 - ipo_breakout.SETUP_FALL_PCT) / 100
    if lowest is not None and lowest.price <= line:
        text = f"Waiting: at least {hours} hours must pass after the high."
    else:
        text = (
            f"Waiting: price must first fall to {_money(line)} or lower, "
            f"{ipo_breakout.SETUP_FALL_PCT}% below the listing-day high of "
            f"{_money(listed.price)}, and at least {hours} hours must pass.")
    if lowest is not None:
        text += f" Lowest so far {_money(lowest.price)}."
    return (f"{text} {_trading_day(trading_day)}",)


def _entry(details: Details) -> list[str]:
    bought = details.bought
    if bought is None:
        return [line for line in details.waiting if line]
    # The buy day is the day of the breakout, or the trading day after it.
    day = bought.breakout_day + (bought.at.date() > bought.breakout_start.date())
    first = (
        f"Bought at {_money(bought.price)} on {_day(bought.at.date())}, {bought.at:%H:%M}, "
        f"trading day {day}.")
    why = _why(details.story)
    if not why:
        return [
            first,
            f"Breakout: {report.CHART_NAMES[bought.chart]} candle of "
            f"{report.when(bought.breakout_start)}, trading day {bought.breakout_day}.",
            f"First stop {_money(bought.first_stop)}.",
            NOT_KEPT,
        ]
    return [
        first, why,
        f"First stop {_money(bought.first_stop)}, which is {ipo_breakout.STOP_BELOW_PCT}% below "
        "the listing-day high.",
    ]


# EXIT


def _share_words(share: Decimal) -> str:
    if share == Decimal("0.5"):
        return "Half"
    return "One third" if share == Decimal(1) / 3 else f"{share * 100:.0f}%"


def _rule(rule: str, text: str, state: str, state_text: str) -> dict:
    return {"rule": rule, "text": text, "state": state, "state_text": state_text}


def _touched_on(event: Event, today: date) -> str:
    when = "today" if event.day == today else f"on {_day(event.day)}"
    return f"Touched {when}, provisional"


def _exit(held: Held, bought: Bought, calendar: TradingCalendar, today: date) -> list[dict]:
    plan, buy = held.plan, bought.price
    open_ = held.ended is None
    rest = ("waiting", "Waiting") if open_ else ("not used", "Not reached")
    sales = [e for e in held.events if e.kind == "sale"]
    raised = _first(held.events, "raise")
    reasons = {e.text: e for e in sales}
    due = {e.text: e for e in held.events if e.kind == "due"}
    # A trade saved by an older version has its sales only.
    old_raise = raised is None and "raised stop" in reasons
    rows = []

    stop = bought.first_stop
    new_stop = (buy * (100 + plan.raised_stop_pct) / 100).quantize(Decimal("0.01"), ROUND_HALF_UP)
    if raised is not None:
        stop = raised.level
        said = f"Raised once, on {_day(raised.day)}. It was {_money(raised.before)}."
        if raised.day == today:
            said += " Works from the next trading day."
    elif old_raise:
        stop = new_stop
        said = f"Raised before the sale. It was {_money(bought.first_stop)}."
    else:
        said = "The first stop."
    stopped = raised is not None or old_raise or "stop" in reasons
    hit = next((e for e in held.touched if e.text == "stop"), None)
    if hit is not None:
        said += f" {_touched_on(hit, today)}."
    if held.status.startswith("CHECK PRICES"):
        said += " Nothing is counted as sold while CHECK PRICES stands."
    if held.kept:
        rows.append(_rule(
            "Stop now", f"{_money(stop)}. Sells everything if touched.",
            "done" if stopped else rest[0] if open_ else "not used", said))
    else:
        rows.append(_rule(
            "Stop now", f"First stop {_money(bought.first_stop)}. Later changes were not kept.",
            "not used", "Not kept"))

    pct = held.steps[-1][1]
    if raised is not None:
        level = raised.price
        pct = (level / buy * 100 - 100).quantize(Decimal("0.01"), ROUND_HALF_UP)
    else:
        level = buy * (100 + pct) / 100
    text = (
        f"At {_money(level)} (+{_number(pct)}%), to {_money(new_stop)} "
        f"(+{_number(plan.raised_stop_pct)}%).")
    if len(held.steps) > 1:
        text += f" Until {_day(held.steps[-1][0])} it was +{_number(held.steps[-2][1])}%."
    moving = next((e for e in held.touched if e.text == "raise"), None)
    if not held.kept:  # nor under which per cent it was sold
        rows.append(_rule(
            "Stop moves up", "Not kept, because an older version saved this trade.", "not used",
            "Not kept"))
    elif raised is not None:
        done = f"Done on {_day(raised.day)}"
        if _by_new_rule(raised):
            done += ", when the new rule began"
        rows.append(_rule("Stop moves up", text, "done", done))
    else:
        state = rest if moving is None else (rest[0], _touched_on(moving, today))
        rows.append(_rule("Stop moves up", text, *state))

    for number, name in enumerate(("First profit", "Second profit")):
        if number >= len(plan.targets):
            rows.append(_rule(name, "None. The rest follows the trail.", "not used", "Not used"))
            continue
        gain, share = plan.targets[number]
        goal = buy * (100 + gain) / 100
        words = _share_words(share)
        if number and share == Decimal("0.5"):
            words = "The other half"
        sale = reasons.get(f"+{gain}%")
        touch = next(
            (e for e in held.touched if e.text == "target" and _money(e.price) == _money(goal)),
            None)
        if sale is None:
            state = rest if touch is None else (rest[0], _touched_on(touch, today))
        else:
            done = f"Done on {_day(sale.day)}"
            if _money(sale.price) != _money(goal):
                done += f", at the open of {_money(sale.price)}"
            state = "done", done
        rows.append(_rule(name, f"{words} at {_money(goal)} (+{_number(gain)}%).", *state))

    trail = f"{plan.trail_pct}% trail"
    until = due[trail].day if trail in due else date.max
    highs = [e.price for e in held.events if e.kind == "high" and e.day <= until]
    highest = highs[-1] if highs else buy
    reached = ""
    if open_ and trail not in due and held.highest is not None:
        highest = held.highest  # as in the row, with today's high so far
        if held.running is not None:
            day = "today" if held.running == today else f"on {_day(held.running)}"
            reached = f", reached {day}, provisional"
    if trail in due:
        state = "done", f"Done on {_day(due[trail].day)}"
    elif trail in reasons:
        state = "done", f"Done, sold on {_day(reasons[trail].day)}"
    else:
        state = rest
    if held.kept:
        text = (
            f"Sell if a day closes below {_money(highest * (100 - plan.trail_pct) / 100)}, "
            f"{_number(plan.trail_pct)}% under the highest high of {_money(highest)}{reached}.")
    else:
        text = (
            f"Sell if a day closes {_number(plan.trail_pct)}% under the highest high. The highest "
            "high was not kept.")
    rows.append(_rule("Trail", text, *state))

    if plan.max_days is None:
        rows.append(_rule("Time limit", "None.", "not used", "Not used"))
    else:
        counted = held.held if open_ and held.held >= 0 and held.last_day else 0
        day = held.last_day if counted else bought.at.date()
        for _ in range(plan.max_days - counted):
            day = calendar.next_trading_day(day)
        if "time limit" in due:
            state = "done", f"Done on {_day(due['time limit'].day)}"
        elif "time limit" in reasons:
            state = "done", f"Done, sold on {_day(reasons['time limit'].day)}"
        else:
            state = rest
        rows.append(_rule(
            "Time limit", f"{plan.max_days} trading days after the buy, {_day(day)}.", *state))
    return rows


# The time of day


def _by_new_rule(event: Event) -> bool:
    """A raise on a day whose high is under the level: the rule changed, not the price."""
    return event.kind == "raise" and event.high is not None and event.high < event.price


def _touch(event: Event) -> tuple[Decimal, bool] | None:
    """(the level that was touched, whether from below), for an event whose time can be found."""
    if event.at_open or _by_new_rule(event):
        return None
    if event.kind == "raise" and event.high is not None:
        return event.price, True
    if event.kind == "sale" and event.level is not None and event.high is not None:
        return event.level, event.text.startswith("+")
    return None


def time_of(
    event: Event, quarters: Iterable[tuple[datetime, Decimal, Decimal]], after: datetime | None
) -> datetime | None:
    """The start of the first 15-minute candle of the day that touched the level.

    `quarters` are (start, high, low), the two prices None where nothing traded. None if they do
    not fit the day's candle that the rules read, or if a candle before the found one is missing:
    it may have been the first.
    """
    touched = _touch(event)
    if touched is None:
        return None
    level, up = touched
    of_day = sorted(
        q for q in quarters
        if q[0].date() == event.day and (after is None or q[0] >= after))
    if not of_day:
        return None
    traded = [q for q in of_day if q[1] is not None]
    if not traded:
        return None
    found = max(q[1] for q in traded) if up else min(q[2] for q in traded)
    expected = event.high if up else event.low
    if abs(found - expected) * 100 > expected * SAME_DAY:
        return None
    first = next((q[0] for q in traded if (q[1] >= level if up else q[2] <= level)), None)
    if first is None:
        return None
    at_hand = {q[0] for q in of_day}
    earlier = (
        slot for slot in session_starts(event.day, Timeframe.M15)
        if (after is None or slot >= after) and slot < first)
    return first if all(slot in at_hand for slot in earlier) else None


def with_times(
    events: tuple[Event, ...], charts: Iterable[list[Candle]], bought_at: datetime
) -> tuple[Event, ...]:
    """The events with the times that the 15-minute candles at hand give."""
    charts = list(charts)

    def timed(event: Event) -> Event:
        if event.start is not None or _touch(event) is None:
            return event
        after = bought_at if event.day == bought_at.date() else None
        for chart in charts:
            start = time_of(event, ((c.start, c.high, c.low) for c in chart), after)
            if start is not None:
                return replace(event, start=start, chart=Timeframe.M15)
        return event

    return tuple(map(timed, events))


class Times:
    """Looks up the time of day of old events, one day of one share at a time, and keeps it.

    For display only: no price, sale, status or result reads it.
    """

    def __init__(
        self, data_dir: Path, clock: Callable[[], datetime],
        make_feed: Callable[[Path, datetime], DayFeed] = DayFeed,
    ) -> None:
        self._folder = Path(data_dir) / FOLDER
        self._clock = clock
        self._make_feed = make_feed
        self._lock = threading.Lock()
        self._wake = threading.Event()
        self._queue: dict[tuple[str, date], tuple[Decimal, Decimal]] = {}  # the day's high, low
        # (quarter hours, (high, low) when they were asked for)
        self._days: dict[tuple[str, date], tuple[list, tuple[Decimal, Decimal]]] = {}
        self._failed: dict[tuple[str, date], datetime] = {}  # not asked again before this

    @staticmethod
    def _rescaled(event: tuple, asked: tuple) -> bool:
        """Whether INDmoney's prices changed their scale since the day was asked for."""
        return any(abs(now - then) * 100 > then * SAME_DAY for now, then in zip(event, asked))

    def find(
        self, symbol: str, event: Event, after: datetime | None
    ) -> tuple[str, datetime | None]:
        """("known", "looking", "unknown" or "failed", the start). From memory only."""
        now = self._clock()
        day = event.day
        if day < INTRADAY_FROM or (day == now.date() and now.time() < DAILY_FINAL):
            return "unknown", None
        key = symbol, day
        with self._lock:
            kept = self._days.get(key)
            if kept is not None:
                start = time_of(event, kept[0], after)
                if start is not None:
                    return "known", start
                if not self._rescaled((event.high, event.low), kept[1]):
                    return "unknown", None
            until = self._failed.get(key)
            if until is not None and timedelta(0) <= until - now <= SHARE_PAUSE:
                return "failed", None
            self._queue[key] = event.high, event.low
        self._wake.set()
        return "looking", None

    def work(self) -> None:
        """Everything in the queue. Never raises."""
        feed = None
        while True:
            with self._lock:
                if not self._queue:
                    return
                key = next(iter(self._queue))
                prices = self._queue[key]
            symbol, day = key
            path = self._folder / f"{symbol}.json"
            try:
                saved = self._saved(path)
                found = saved.get(day.isoformat())
                if found is None or self._rescaled(prices, found[1]):
                    now = self._clock()
                    if feed is None:
                        feed = self._make_feed(self._folder, now)  # anew, for a new token
                    candles = feed.quarter_hours(symbol, day)
                    rows = [(c.start, c.high, c.low) for c in candles]
                    # A slot in which nothing traded is not missing.
                    rows += [
                        (start, None, None)
                        for tf, start in getattr(feed, "untraded", {}).get(symbol, ())
                        if tf is Timeframe.M15 and start.date() == day
                    ]
                    found = sorted(rows, key=lambda row: row[0]), prices
                    saved[day.isoformat()] = found
                    self._save(path, saved)
                with self._lock:
                    self._days[key] = found
                    self._failed.pop(key, None)
                    self._queue.pop(key, None)
            except FeedDown:
                with self._lock:
                    until = self._clock() + FEED_PAUSE
                    self._failed.update(dict.fromkeys(self._queue, until))
                    self._queue.clear()
                return
            except Exception:
                with self._lock:
                    self._failed[key] = self._clock() + SHARE_PAUSE
                    self._queue.pop(key, None)

    @staticmethod
    def _saved(path: Path) -> dict:
        """The kept days of a share; {} if there is no usable file."""
        try:
            data = history.load(path)
            return {
                day: (
                    [
                        (datetime.fromisoformat(start),
                         None if high is None else Decimal(high),
                         None if low is None else Decimal(low))
                        for start, high, low in entry["rows"]
                    ],
                    (Decimal(entry["for"][0]), Decimal(entry["for"][1])),
                )
                for day, entry in (data or {}).items()
            }
        except Exception:
            return {}  # asked for again

    @staticmethod
    def _save(path: Path, days: dict) -> None:
        try:
            history.save(path, {
                day: {
                    "rows": [
                        [start.isoformat(), None if high is None else str(high),
                         None if low is None else str(low)]
                        for start, high, low in rows
                    ],
                    "for": [str(value) for value in prices],
                }
                for day, (rows, prices) in days.items()
            })
        except OSError:
            pass  # it is in memory, and asked for again after a restart

    def run_forever(self) -> None:
        while True:
            self._wake.wait(5)
            self._wake.clear()
            self.work()


# ACTIVITY

UNKNOWN_TIME = {
    "unknown": "during the day, time not known",
    "looking": "during the day, time is being looked up",
    "failed": "during the day, time not looked up yet (INDmoney does not answer)",
}
RANKS = (
    "listed", "fell", "finished", "red", "breakout", "bought", "skipped", "unknown", "split",
    "check", "check_live", "corrected", "check_over", "stop sale", "raise", "sale", "locked",
    "high", "due",
    "final", "touched",
)
AT_CLOSE = (2, 0)


@dataclass
class _Line:
    order: tuple
    event: Event
    item: dict


def _item(
    when: str, where: str, what: str, price: str = "", gain: str = "", means: str = "",
    tone: str = "",
) -> dict:
    return {
        "key": "", "when": when, "where": where, "what": what, "price": price, "gain": gain,
        "means": means, "tone": tone, "provisional": False, "days": [],
    }


def _clock_order(moment: datetime) -> tuple[int, int]:
    return 0, moment.hour * 60 + moment.minute


class _Writer:
    """The lines of one hold."""

    def __init__(self, details: Details, held: Held | None, times: Times | None) -> None:
        self.details, self.held, self.times = details, held, times
        self.lines: list[_Line] = []
        self.pending = False
        self.failed = False
        self.sales = 0

    def add(self, event: Event, item: dict, time: tuple, rank: str = "") -> None:
        order = (event.day, time, RANKS.index(rank or event.kind), event.price or Decimal(0))
        self.lines.append(_Line(order, event, item))

    def candle(self, event: Event) -> tuple[str, str, tuple]:
        """(when, where, order) of an event that names its candle."""
        if event.chart is None or event.start is None:
            return _day(event.day), "daily candle", AT_CLOSE
        where = f"{report.CHART_NAMES[event.chart]} candle"
        if event.chart is Timeframe.D1:
            return _day(event.day), where, _clock_order(event.start)
        return (
            f"{_day(event.day)}, {event.start:%H:%M}", f"{where} {event.start:%H:%M}",
            _clock_order(event.start))

    def touched_at(self, event: Event) -> tuple[str, str, tuple]:
        """(when, where, order) of a level touched during a day, or of a sale at an open."""
        if event.at_open:
            return f"{_day(event.day)}, 09:15", "open of the day", _clock_order(
                session_open(event.day))
        state, start = ("known", event.start) if event.start else ("unknown", None)
        if start is None and self.times is not None and _touch(event) is not None:
            bought = self.details.bought
            after = bought.at if bought and event.day == bought.at.date() else None
            state, start = self.times.find(self.details.symbol, event, after)
            self.pending = self.pending or state == "looking"
            self.failed = self.failed or state == "failed"
        if start is None:
            return _day(event.day), UNKNOWN_TIME[state], (1, 0)
        return (
            f"{_day(event.day)}, {start:%H:%M}", f"15-minute candle {start:%H:%M}",
            _clock_order(start))

    def entry(self) -> None:
        story = self.details.story
        for event in story:
            if event.kind == "listed":
                when, where, order = self.candle(event)
                self.add(event, _item(
                    when, where, "Listed. The listing-day high was made.", _money(event.price)),
                    order)
            elif event.kind == "fell":
                self.fell(event, _first(story, "ready"), _first(story, "listed"))
            elif event.kind == "finished":
                when, where, order = self.candle(event)
                chart = report.CHART_NAMES[event.chart]
                self.add(event, _item(
                    when, where,
                    f"The {chart} chart is finished: it closed above the high {event.text}.",
                    _money(event.price), means="The other charts still count."), order)
            elif event.kind == "red":
                when, where, order = self.candle(event)
                colour = "Flat" if event.text == "flat" else "Red"
                self.add(event, _item(
                    when, where, f"{colour} close above the high, so no breakout.",
                    _money(event.price), means="The setup stays ready."), order)
            elif event.kind == "breakout":
                when, where, order = self.candle(event)
                self.add(event, _item(
                    when, where,
                    f"Breakout on trading day {event.text}: green close above the high.",
                    _money(event.price), tone="signal"), order)
            elif event.kind in ("skipped", "unknown"):
                skipped = event.kind == "skipped"
                reason = event.text[:1].upper() + event.text[1:]
                self.add(event, _item(
                    f"{_day(event.day)}, {event.at:%H:%M}", "expected candle",
                    "Skipped, not bought." if skipped else "Entry price unknown.",
                    _money(event.price) if skipped else "",
                    means=reason if skipped else f"No candle for {report.when(event.at)}.",
                    tone="out" if skipped else "warn"), _clock_order(event.at))

    def fell(self, event: Event, ready: Event | None, listed: Event | None) -> None:
        when, where, order = self.candle(event)
        lowest = f"The lowest was {_money(event.price)}"
        if event.chart is Timeframe.D1:
            lowest += f" on {_day(event.at.date())}"
        else:
            lowest += f" at {event.at:%H:%M}"
            if event.at.date() != event.day:
                lowest += f" on {_day(event.at.date())}"
        if listed is not None:
            lowest += f", {_below(listed.price, event.price)}% below"
        means = f"{lowest}."
        if ready is not None:
            at = f"{ready.at:%H:%M}" if ready.day == event.day else report.when(ready.at)
            means += f" Setup ready from {at}."
        self.add(event, _item(
            when, where,
            f"Price fell {ipo_breakout.SETUP_FALL_PCT}% below the high, to "
            f"{_money(event.level)} or lower.", _money(event.price), means=means), order)

    def bought(self) -> None:
        bought = self.details.bought
        event = Event("bought", bought.at.date(), price=bought.price)
        what = f"Bought {bought.size}." if bought.size else "Bought."
        self.add(event, _item(
            f"{_day(event.day)}, {bought.at:%H:%M}", "open of the next candle", what,
            _money(bought.price),
            means=f"First stop {_money(bought.first_stop)}. {bought.how}".strip(),
            tone="signal"), _clock_order(bought.at))

    def hold(self) -> None:
        held = self.held
        buy = self.details.bought.price
        for event in held.events:
            if event.kind == "raise" and _by_new_rule(event):
                self.raised_by_rule(event, buy)
            elif event.kind == "raise":
                when, where, order = self.touched_at(event)
                pct = (event.price / buy * 100 - 100).quantize(Decimal("0.01"), ROUND_HALF_UP)
                following = self.details.calendar.next_trading_day(event.day)
                self.add(event, _item(
                    when, where,
                    f"+{_number(pct)}% reached. Stop moved from {_money(event.before)} to "
                    f"{_money(event.level)}.", _money(event.price),
                    means=f"From {_day(following)}.", tone="signal"), order)
            elif event.kind == "sale":
                self.sale(event)
            elif event.kind == "high":
                self.add(event, _item(
                    _day(event.day), "daily candle", "New highest high.", _money(event.price),
                    means=f"Trail level now {_money(event.level)}."), AT_CLOSE)
            elif event.kind == "due":
                if event.text == "time limit":
                    what = "Time limit reached."
                elif event.text == "raised stop":
                    what = "Closed at or below the raised stop."
                else:
                    what = f"Closed below the trail level of {_money(event.level)}."
                self.add(event, _item(
                    _day(event.day), "daily candle", what, _money(event.price),
                    means="Will be sold at the next open.", tone="wait"), AT_CLOSE)
            elif event.kind == "locked":
                self.add(event, _item(
                    _day(event.day), "whole day",
                    "Locked at the circuit, so nothing could be sold.", _money(event.price),
                    means="The sale stays due." if event.text else "", tone="wait"), AT_CLOSE)
        for event in held.touched:
            if event.text == "raise":
                continue  # said in EXIT: the list names the stop and the targets only
            what = "Stop touched" if event.text == "stop" else "Target touched"
            item = _item(
                _day(event.day), "live price", what, _money(event.price),
                means="Provisional. Only today's completed candle counts.",
                tone="warn" if event.text == "stop" else "signal")
            item["provisional"] = True
            self.add(event, item, AT_CLOSE)

    def raised_by_rule(self, event: Event, buy: Decimal) -> None:
        """The stop moved on a day that did not reach the level: it was reached before."""
        pct = (event.price / buy * 100 - 100).quantize(Decimal("0.01"), ROUND_HALF_UP)
        reached = next(
            (e.day for e in self.held.events if e.kind == "high" and e.price >= event.price), None)
        following = self.details.calendar.next_trading_day(event.day)
        before = "before" if reached is None else f"on {_day(reached)}"
        self.add(event, _item(
            _day(event.day), "daily candle",
            f"New rule: stop moved from {_money(event.before)} to {_money(event.level)}.",
            _money(event.price),
            means=(
                f"+{_number(pct)}% had been reached {before}, under the older rule. From "
                f"{_day(following)}."),
            tone="signal"), AT_CLOSE, "raise")

    def sale(self, event: Event) -> None:
        held, number = self.held, self.sales
        self.sales += 1
        part, left, gain = held.parts[number], held.left[number], held.gains[number]
        when, where, order = self.touched_at(event)
        last = held.ended is not None and number == len(held.parts) - 1
        means = f"Trade closed, {held.result}." if last else (f"{left}." if left else "")
        stop = False
        if event.text.startswith("+"):
            targets = sum(
                1 for e in held.events if e.kind == "sale" and e.text.startswith("+")
                and held.events.index(e) <= held.events.index(event))
            what = f"{'First' if targets == 1 else 'Second'} profit booked: sold {part}."
        elif event.level is not None and event.text in ("stop", "raised stop"):
            stop = True
            name = "Stop" if event.text == "stop" else "Raised stop"
            what = f"{name} touched, sold {part}."
        else:
            what = f"Sold {part}: {event.text}."
        if event.both:
            means += " A target was touched on the same day. The stop is counted first."
        if last and not held.final:
            means += " Not final yet: the daily candle is read again."
        item = _item(
            when, where, what, _money(event.price), gain, means.strip(),
            "warn" if gain.startswith("-") else "signal")
        item["provisional"] = last and not held.final
        self.add(event, item, order, "stop sale" if stop else "sale")

    def diary(self) -> None:
        details, bought = self.details, self.details.bought
        raised = None if self.held is None else _first(self.held.events, "raise")
        about = ""  # why the last CHECK PRICES appeared
        ended = None if self.held is None else self.held.ended
        for event in details.diary:
            if ended is not None and event.day > ended and event.kind != "final":
                continue  # of the other hold's time: this one holds nothing any more
            seen = event.at
            order = _clock_order(seen) if seen and seen.date() == event.day else AT_CLOSE
            if seen is None and event.kind == "check":
                order = (0, 0)  # before whatever ended it on the same day
            when = (
                f"{_day(event.day)}, {seen:%H:%M}" if seen and seen.date() == event.day
                else _day(event.day))
            prices = "INDmoney's old prices"
            if event.kind == "split":
                old, new = (Fraction(part) for part in event.text.split(">"))
                ratio = new / old

                def before(value: Decimal) -> Decimal:
                    return value * ratio.denominator / ratio.numerator

                def then(value: Decimal) -> Decimal:
                    """A price of today, on the scale right after this change."""
                    scale = new / details.factor
                    return value * scale.numerator / scale.denominator

                stop = bought.first_stop
                if raised is not None and raised.day < event.day:
                    stop = raised.level
                left = details.shares  # as bought: what was held when the change was seen
                for day, after in () if self.held is None else self.held.after:
                    if day < event.day:
                        left = after
                shares = [left * f.denominator // f.numerator for f in (old, new)]
                price, stop = then(bought.price), then(stop)
                means = f"Buy price {_money(before(price))} to {_money(price)}"
                if left:
                    means += (
                        f", shares {shares[0]:,} to {shares[1]:,}, stop {_money(before(stop))} to "
                        f"{_money(stop)}")
                self.add(event, _item(
                    when, prices, f"Bonus or split: prices x {ratio}.", _money(price),
                    means=means + ".", tone="wait"), order)
            elif event.kind in ("check", "check_live", "check_over"):
                began = event.kind != "check_over"
                about = event.text if began else about
                item = _item(
                    when, prices if "INDmoney" in about else "daily candle",
                    "CHECK PRICES appeared." if began else "CHECK PRICES ended.",
                    means=event.text, tone="warn" if began else "")
                item["provisional"] = event.kind == "check_live"
                self.add(event, item, order)
            elif self.held is None or event.text != self.held.plan.name:
                continue
            elif event.kind == "corrected":
                self.add(event, _item(
                    _day(event.day), f"daily candle of {_day(event.day)}",
                    "A candle was corrected later.", _money(event.price),
                    means=(
                        f"Close {_money(event.price)} instead of {_money(event.before)}. This "
                        "changed the trade."), tone="wait"), order)
            elif event.kind == "final":
                self.add(event, _item(
                    when, "", "The sale became final.",
                    means="The daily candle was read again and still shows it."), order)

    def done(self) -> list[dict]:
        """Newest first, with highest highs that follow each other joined into one line."""
        self.lines.sort(key=lambda line: line.order)
        joined: list[list[_Line]] = []
        for line in self.lines:
            if line.event.kind == "high" and joined and joined[-1][-1].event.kind == "high":
                joined[-1].append(line)
            else:
                joined.append([line])
        items = []
        for number, group in enumerate(joined):
            last = group[-1]
            item = last.item
            if len(group) > 1:
                first, newest = group[0].event, last.event
                item = dict(
                    item,
                    what=(
                        f"Highest high rose on {len(group)} days, from {_money(first.price)} to "
                        f"{_money(newest.price)}."),
                    days=[
                        [_day(x.event.day), _money(x.event.price), _money(x.event.level)]
                        for x in group
                    ])
            key = f"{group[0].event.kind} {group[0].event.day.isoformat()} {number}"
            items.append(dict(item, key=key))
        return items[::-1]


def answer(details: Details, times: Times | None, now: datetime) -> dict:
    """The details as the page shows them. Only here are texts made of them."""
    holds, pending, retry = [], False, False
    for held in details.holds:
        writer = _Writer(details, held, times)
        writer.entry()
        exit_rows = []
        if details.bought is not None:
            writer.bought()
            writer.hold()
            writer.diary()
            exit_rows = _exit(held, details.bought, details.calendar, now.date())
        items = writer.done()
        pending = pending or writer.pending
        retry = retry or writer.failed
        holds.append({
            "name": held.plan.name, "status": held.status, "status_tone": held.tone,
            "exit_text": "" if details.bought is not None else NOT_BOUGHT,
            "exit": exit_rows, "activity": items,
        })
    notes = list(details.notes)
    if details.factor != 1:
        notes.append("Prices from before the bonus or split are shown in today's prices.")
    return {
        "symbol": details.symbol, "name": details.name, "pending": pending, "retry": retry,
        "entry": _entry(details), "notes": notes, "holds": holds,
    }


def not_held(plans: tuple[ExitPlan, ...]) -> tuple[Held, ...]:
    """One hold for each plan of a stock that is not bought."""
    return tuple(
        Held(plan, ((None, plan.raise_at_pct),), (), None, -1, None, (), (), (), "")
        for plan in plans)


# Parts of a position, for a trade that is not counted in whole shares


def _part(value: Decimal) -> Decimal:
    return value.quantize(Decimal("0.01"))  # as the returns in the tables are rounded


def in_parts(sales: tuple, buy: Decimal, ended: bool) -> tuple[tuple, tuple, tuple]:
    """(parts, what is left, gains) of `backtest.Sale`s. The gains less costs add up to the
    return that the table shows."""
    parts, left, gains = [], [], []
    got, remaining, counted = Decimal(0), Decimal(1), Decimal(0)
    for number, sale in enumerate(sales, 1):
        last = ended and number == len(sales)
        share = remaining if last else sale.share
        got, remaining = got + share * sale.price, Decimal(0) if last else remaining - share
        total = _part((got + remaining * buy) / buy * 100 - 100)
        gain, counted = total - counted, total
        if last:
            words, after = ("everything" if len(sales) == 1 else "the rest"), ""
        else:
            words = _share_words(share).lower()
            if remaining == Decimal("0.5"):
                after = "Half left"
            elif remaining > Decimal("0.6"):
                after = "Two thirds left"
            else:
                after = f"{remaining * 100:.0f}% left"
        parts.append(words)
        left.append(after)
        gains.append(f"{gain:+.2f}% (Rs {gain * ONE_LAKH / 100:+,.2f} on Rs 1,00,000)")
    return tuple(parts), tuple(left), tuple(gains)
