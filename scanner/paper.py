"""The paper trades: nothing is bought or sold for real.

Saved is only what was bought, and each hold that has finished. The state of an open trade is
worked out again from its daily candles with `backtest.simulate`, so the exit rules are the
backtest's. Quotes are never saved and never sell anything. All texts for the page are made here.

`Monitor` calls `after_round`; two threads call `follow` and `refresh_quotes`. The lock is held
only for work in memory and for saving the small file, never during a request.
"""

from __future__ import annotations

import os
import shutil
import threading
import time as clock
from collections.abc import Callable, Iterator
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass, field, replace
from datetime import date, datetime, time, timedelta
from decimal import ROUND_FLOOR, ROUND_HALF_UP, Decimal
from fractions import Fraction
from pathlib import Path
from types import ModuleType, SimpleNamespace

from scanner import history, ipos, report
from scanner.activity import (
    Bought,
    Details,
    Held,
    dump_event,
    load_event,
    with_times,
)
from scanner.backtest import (
    COSTS_PCT,
    FOLDER as BACKTEST_FOLDER,
    JUMP_UP,
    Backtester,
    Exit,
    Position,
    Sale,
    _charts,
    _gaps,
    _judge,
    _jump,
    _last_day,
    _load_all,
    _slug,
    simulate,
    universe,
)
from scanner.feed import HISTORY_FILE, FeedDown, load_companies
from scanner.history import CHECK_AT, PAPER_FOLDER, HistoryFeed, PaperFeed
from scanner.indmoney import DAILY_FINAL, IndmoneyFeed, Quote
from scanner.ipo_breakout import MAX_RANGE_GAP_PCT
from scanner.market import (
    IST,
    SESSION_OPEN,
    Candle,
    CandleSet,
    Company,
    Event,
    ExitPlan,
    Match,
    State,
    Steps,
    Timeframe,
    TradingCalendar,
    candle_end,
    session_close,
    session_open,
)
from scanner.report import Inputs, Scan, money, when

VERSION = 2
OLD_RAISE_PCT = Decimal(20)  # both holds, before a trade said which rule it uses
BACKUP = "paper-backup"  # in the data folder, with the day
AMOUNT = Decimal(100_000)  # for each trade and hold
PAISE = Decimal("0.01")
SHARE_PLACES = Decimal("0.0001")  # 1/3 is held a little short, so 27 x 1/3 is 8.999...
SAME_SCALE = Decimal("0.02")  # a change of old prices up to this is a small correction
RATIO_GAP = Decimal("0.06")  # rupees a rescaled price may lie beside old price x ratio
RATIOS = sorted(
    {(a + b, Fraction(b, a + b)) for a in range(1, 11) for b in range(1, 11)}
)  # a new shares for b held: (a + b, new price / old price), the simplest first
PREV_CLOSE_GAP = Decimal("0.05")
NEAR = Decimal(3)  # per cent
FALL = Decimal("0.82")  # an open this far under the close before may be a bonus or split
YOUNG_JUMP = 10  # trading days for which an overnight jump may still be a split not worked in
SCAN_REACHES = 8  # trading days back for which a live scan still shows every signal
FOLLOW_EVERY, QUOTES_EVERY = 30, 15  # seconds
AGAIN_AFTER = timedelta(minutes=15)  # after a failure of one company, or of the filling-in
MARKET_RETRY = timedelta(minutes=2)  # after a failure of one company while the market is open
MISSING_RETRY = timedelta(minutes=15)  # for a missing daily candle while the market is open
CODE_RETRY = timedelta(minutes=30)  # for a share that INDmoney's list does not have
MARKET_WATCHED = time(9, 0), time(15, 30)
LOCK_FILE = "book.lock"
LOCK_WAIT = 5  # seconds for the other copy to finish its save
HALF_PAISA = Decimal("0.005")  # what rounding may have done to a rescaled price
CHECK_EVERY = timedelta(hours=1)
FEED_PAUSE = timedelta(seconds=60)  # after FeedDown
PRICE_FRESH = timedelta(seconds=60)
QUOTES_FROM, QUOTES_UNTIL = time(9, 16), time(15, 30)
CLOSE_LATE = time(16, 30)
CODES_KEPT = timedelta(hours=2)

NEEDS_LIVE = "Paper trades need live INDmoney data. Start the scanner with --live --web."
NO_PLANS = "No paper trades are defined for this strategy."
FILLING = "The past paper trades are being filled in. Wait until that is done."
LAST_FAILED = "The last scan did not work, so the signal cannot be checked."
OTHER_COPY = (
    "Another copy of the scanner changed the paper trades, so nothing is saved here. Close one "
    "and restart."
)
ADD_HOLIDAY = "If NSE was closed, add it to nse_holidays.csv."
NOBODY_TRADED = time(9, 30)  # from then on a market that is open has traded
LABELS = [
    "PAPER TRADES: nothing is bought or sold for real. Rs 1,00,000 for each trade and hold.",
    f"{COSTS_PCT}% costs of the buy amount are taken from the start.",
    "REBUILT: worked out later from old candles. LIVE: saved by the app on the buy day.",
    "Only a completed daily candle sells or raises a stop. What says provisional can still change.",
]


# What is saved


@dataclass(frozen=True)
class Closed:
    """A hold that is finished. Prices are in as-bought units."""

    reason: str
    day: date
    days: int  # calendar days from the buy day
    note: str
    sales: tuple[Sale, ...]
    raise_at: Decimal = OLD_RAISE_PCT  # the per cent in force on the day of the sale
    events: tuple[Event, ...] = ()  # as bought


@dataclass(frozen=True)
class Price:
    """One day's prices, as a daily candle or the live quote gave them."""

    day: date
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    quoted: bool = False  # from the live quote
    whole: bool = True  # it has seen the end of the day


@dataclass(frozen=True)
class Changed:
    """What is known since INDmoney's old prices of a trade stopped fitting.

    Saved, so that a start later shows the same. It serves the text at CHECK PRICES only and
    decides nothing else.
    """

    since: date  # the day it was first seen: prices from then on were traded after the change
    note: str
    good: tuple[Price, ...]  # the daily candles from before, on the scale of the stop
    anchor: tuple[Decimal, ...] | None  # the buy day's candle as first seen after the change
    raw: tuple[Price, ...] = ()  # the days after the last good one, as given
    mixed: bool = False  # the old prices changed once more, so nothing more is added


@dataclass(frozen=True)
class Trade:
    symbol: str
    name: str
    origin: str  # "LIVE" or "REBUILT"
    saved_at: datetime
    by_hand: bool
    breakout_day: int
    first_chart: Timeframe
    breakout_start: datetime
    buy_at: datetime
    buy_price: Decimal  # as bought, like first_stop and shares
    first_stop: Decimal
    shares: int
    notes: tuple[str, ...] = ()
    factor: Fraction = Fraction(1)  # today's price / the price as bought
    witness: tuple[Decimal, ...] | None = None  # the buy day's daily candle, to see a rescaling
    closed: dict[str, Closed] = field(default_factory=dict)  # by the plan's name
    # Highest and lowest price of the scan's candles after the buy, on the buy day, as bought.
    after_buy: tuple[Decimal, Decimal] | None = None
    changed: Changed | None = None  # while the trade is at CHECK PRICES for old prices
    # The last official daily candle that the loaded chart has not reached, so that a restart
    # does not lose it. It never makes a sale final.
    evening: Price | None = None
    raises: dict[str, Steps] = field(default_factory=dict)  # by the plan's name
    story: tuple[Event, ...] = ()  # how it came to the buy, as bought
    diary: tuple[Event, ...] = ()  # what cannot be worked out again, as bought


@dataclass(frozen=True)
class Book:
    """The trades of one strategy. Changed only by saving a changed copy."""

    filled_through: date | None = None
    unfilled: tuple[str, ...] = ()
    trades: dict[str, Trade] = field(default_factory=dict)  # by symbol
    universe: str = ""  # the companies among which past trades were looked for


def _price(value: object) -> Decimal:
    if not isinstance(value, str):
        raise ValueError("a price must be text")
    price = Decimal(value)
    if not price.is_finite() or price <= 0:
        raise ValueError("not a price")
    return price


def _text(value: object) -> str:
    if not isinstance(value, str):
        raise ValueError("not a text")
    return value


def _universe(strategy: ModuleType) -> str:
    return getattr(strategy, "UNIVERSE", "")


def _whole(value: object) -> int:
    if type(value) is not int or value < 0:
        raise ValueError("not a whole number")
    return value


def _moment(value: str) -> datetime:
    moment = datetime.fromisoformat(value)
    if moment.tzinfo is None:
        raise ValueError("a time without its zone")
    return moment


def _sale(data: dict) -> Sale:
    return Sale(
        date.fromisoformat(data["day"]), _price(data["price"]), _price(data["share"]),
        _text(data["reason"]))


def _events(data: list) -> tuple[Event, ...]:
    if not isinstance(data, list):
        raise ValueError("not a list")
    return tuple(map(load_event, data))


def _step(data: list) -> tuple[date | None, Decimal]:
    since, pct = data
    return None if since is None else date.fromisoformat(since), _price(pct)


def _closed(data: dict) -> Closed:
    sales = tuple(map(_sale, data["sales"]))
    if not sales:
        raise ValueError("a finished hold without a sale")
    return Closed(
        _text(data["reason"]), date.fromisoformat(data["day"]), _whole(data["days"]),
        _text(data["note"]), sales,
        _price(data["raise_at"]) if "raise_at" in data else OLD_RAISE_PCT,
        _events(data.get("events", [])))


def _day_price(data: list) -> Price:
    day, opened, high, low, close, quoted, whole = data
    if type(quoted) is not bool or type(whole) is not bool:
        raise ValueError("not a day's prices")
    return Price(
        date.fromisoformat(day), _price(opened), _price(high), _price(low), _price(close),
        quoted, whole)


def _changed_data(data: dict) -> Changed:
    anchor = data["anchor"]
    if anchor is not None:
        anchor = tuple(map(_price, anchor))
        if len(anchor) != 4:
            raise ValueError("not a candle")
    if type(data["mixed"]) is not bool:
        raise ValueError("not a mark")
    return Changed(
        date.fromisoformat(data["since"]), _text(data["note"]),
        tuple(map(_day_price, data["good"])), anchor, tuple(map(_day_price, data["raw"])),
        data["mixed"])


def _day_data(d: Price) -> list:
    return [
        d.day.isoformat(), str(d.open), str(d.high), str(d.low), str(d.close), d.quoted, d.whole]


def _changed_dump(changed: Changed) -> dict:
    def days(found: tuple[Price, ...]) -> list:
        return [_day_data(d) for d in found]

    return {
        "since": changed.since.isoformat(), "note": changed.note, "good": days(changed.good),
        "anchor": None if changed.anchor is None else [str(value) for value in changed.anchor],
        "raw": days(changed.raw), "mixed": changed.mixed,
    }


def _trade(symbol: str, data: dict) -> Trade:
    if data["origin"] not in ("LIVE", "REBUILT") or type(data["by_hand"]) is not bool:
        raise ValueError("not a trade")
    witness = data["witness"]
    if witness is not None:
        witness = tuple(map(_price, witness))
        if len(witness) != 4:
            raise ValueError("not a candle")
    factor = Fraction(_text(data["factor"]))
    if factor <= 0:
        raise ValueError("not a factor")
    after_buy = data.get("after_buy")  # a file from before this has none
    if after_buy is not None:
        if not isinstance(after_buy, list) or len(after_buy) != 2:
            raise ValueError("not a high and a low")
        after_buy = tuple(map(_price, after_buy))
    changed = data.get("changed")
    if changed is not None:
        changed = _changed_data(changed)
    evening = data.get("evening")
    if evening is not None:
        evening = _day_price(evening)
    raises = {name: tuple(map(_step, steps)) for name, steps in data.get("raises", {}).items()}
    if not all(raises.values()):
        raise ValueError("no step")
    return Trade(
        symbol, _text(data["name"]), data["origin"], _moment(data["saved_at"]), data["by_hand"],
        _whole(data["breakout_day"]), Timeframe(data["first_chart"]),
        _moment(data["breakout_start"]), _moment(data["buy_at"]), _price(data["buy_price"]),
        _price(data["first_stop"]), _whole(data["shares"]), tuple(map(_text, data["notes"])),
        factor, witness, {name: _closed(entry) for name, entry in data["closed"].items()},
        after_buy, changed, evening, raises, _events(data.get("story", [])),
        _events(data.get("diary", [])),
    )


def parse(data: dict) -> Book:
    """Raises if anything is not as `dump` writes it."""
    if data["version"] not in (1, VERSION):
        raise ValueError("another version")
    through = data["filled_through"]
    return Book(
        None if through is None else date.fromisoformat(through),
        tuple(map(_text, data["unfilled"])),
        {symbol: _trade(symbol, entry) for symbol, entry in data["trades"].items()},
        _text(data.get("universe", "")),  # a file from before this has none
    )


def dump(book: Book) -> dict:
    def trade(t: Trade) -> dict:
        return {
            "name": t.name, "origin": t.origin, "saved_at": t.saved_at.isoformat(),
            "by_hand": t.by_hand, "breakout_day": t.breakout_day,
            "first_chart": t.first_chart.value, "breakout_start": t.breakout_start.isoformat(),
            "buy_at": t.buy_at.isoformat(), "buy_price": str(t.buy_price),
            "first_stop": str(t.first_stop), "shares": t.shares, "notes": list(t.notes),
            "factor": f"{t.factor.numerator}/{t.factor.denominator}",
            "witness": None if t.witness is None else [str(value) for value in t.witness],
            "after_buy": None if t.after_buy is None else [str(value) for value in t.after_buy],
            "changed": None if t.changed is None else _changed_dump(t.changed),
            "evening": None if t.evening is None else _day_data(t.evening),
            "raises": {
                name: [
                    [None if since is None else since.isoformat(), str(pct)]
                    for since, pct in steps
                ]
                for name, steps in t.raises.items()
            },
            "story": [dump_event(e) for e in t.story],
            "diary": [dump_event(e) for e in t.diary],
            "closed": {
                name: {
                    "reason": c.reason, "day": c.day.isoformat(), "days": c.days, "note": c.note,
                    "sales": [
                        {"day": s.day.isoformat(), "price": str(s.price), "share": str(s.share),
                         "reason": s.reason}
                        for s in c.sales
                    ],
                    "raise_at": str(c.raise_at),
                    "events": [dump_event(e) for e in c.events],
                }
                for name, c in t.closed.items()
            },
        }

    return {
        "version": VERSION,
        "filled_through": None if book.filled_through is None else book.filled_through.isoformat(),
        "unfilled": list(book.unfilled),
        "universe": book.universe,
        "trades": {symbol: trade(t) for symbol, t in book.trades.items()},
    }


def new_trade(
    match: Match, now: datetime, by_hand: bool = False, notes: list[str] = (),
    plans: tuple[ExitPlan, ...] = (),
) -> Trade:
    """What `match` bought, saved at `now`. LIVE only if that is its buy day."""
    trigger = match.breakouts[0]
    return Trade(
        match.company.symbol, match.company.name,
        "LIVE" if now.date() == match.entry_at.date() else "REBUILT", now, by_hand,
        match.breakout_day, trigger.timeframe, trigger.start, match.entry_at, match.entry_price,
        match.stop_loss, int(AMOUNT // match.entry_price), (*match.notes, *notes),
        raises={plan.name: ((None, plan.raise_at_pct),) for plan in plans},
        story=match.story,
    )


# The rule that each trade uses


def _steps(plan: ExitPlan, trade: Trade) -> Steps:
    return trade.raises.get(plan.name, ((None, OLD_RAISE_PCT),))


def _raise_at(steps: Steps, day: date) -> Decimal:
    """The per cent in force on `day`."""
    return next(pct for since, pct in reversed(steps) if since is None or since <= day)


def _raises_from(steps: Steps, day: date) -> set[Decimal]:
    """The per cent in force on `day` and all later ones: they can still judge its high."""
    return {_raise_at(steps, day), *(pct for since, pct in steps if since and since > day)}


def with_new_rule(book: Book, plans: tuple[ExitPlan, ...], now: datetime) -> Book:
    """The book with the steps of today's rule. A sale that is final in LIVE keeps its rule."""
    today = now.date()
    since = today if now < session_close(today) else today + timedelta(days=1)
    trades = {}
    for symbol, trade in book.trades.items():
        raises = dict(trade.raises)
        for plan in plans:
            steps = _steps(plan, trade)
            if trade.origin == "REBUILT":  # worked out again for its whole life
                steps = ((None, plan.raise_at_pct),)
            elif steps[-1][1] != plan.raise_at_pct and plan.name not in trade.closed:
                steps = (*steps, (since, plan.raise_at_pct))
            raises[plan.name] = steps
        trades[symbol] = replace(trade, raises=raises)
    return replace(book, trades=trades)


def _stale(trade: Trade, plan: ExitPlan) -> bool:
    """A rebuilt hold that was finished under another rule, so it is worked out again."""
    closed = trade.closed.get(plan.name)
    return (
        trade.origin == "REBUILT" and closed is not None and closed.raise_at != plan.raise_at_pct)


def _rescale_events(
    events: tuple[Event, ...], scale: Callable[[Decimal, Fraction], Decimal], factor: Fraction
) -> tuple[Event, ...]:
    """The events with every price moved to the other scale."""
    return tuple(
        replace(event, **{
            name: scale(value, factor)
            for name in ("price", "level", "before", "high", "low")
            if (value := getattr(event, name)) is not None
        })
        for event in events)


# Money and the scale of prices


def _scaled(value: Decimal, factor: Fraction) -> Decimal:
    """A price as bought, on today's scale. Not rounded."""
    return value * factor.numerator / factor.denominator


def _as_bought(value: Decimal, factor: Fraction) -> Decimal:
    return value * factor.denominator / factor.numerator


def _shares_now(shares: int, factor: Fraction) -> int:
    return shares * factor.denominator // factor.numerator


def _paise(value: Decimal) -> Decimal:
    return value.quantize(PAISE, ROUND_HALF_UP)


@dataclass(frozen=True)
class Money:
    """One trade and hold, in as-bought units. Costs, booked and open are rounded to paise."""

    amount: Decimal
    sold: tuple[int, ...]  # shares of each sale
    left: int
    costs: Decimal
    booked: Decimal
    open: Decimal

    @property
    def pnl(self) -> Decimal:
        return self.booked + self.open - self.costs

    @property
    def pct(self) -> Decimal | None:
        return self.pnl / self.amount * 100 if self.amount else None


def money_of(
    shares: int, buy: Decimal, sales: tuple[Sale, ...], ended: bool, price: Decimal
) -> Money:
    """`sales` and `price` as bought. With `ended` the last sale sells every share left."""
    sold: list[int] = []
    left = shares
    booked = Decimal(0)
    for number, sale in enumerate(sales, 1):
        if ended and number == len(sales):
            part = left
        else:
            exact = (shares * sale.share).quantize(SHARE_PLACES)
            part = min(int(exact.to_integral_value(ROUND_FLOOR)), left)
        sold.append(part)
        left -= part
        booked += part * (sale.price - buy)
    amount = shares * buy
    return Money(
        _paise(amount), tuple(sold), left, _paise(amount * COSTS_PCT / 100), _paise(booked),
        _paise(left * (price - buy)),
    )


def _ohlc(candle: Candle) -> tuple[Decimal, ...]:
    return candle.open, candle.high, candle.low, candle.close


def _ratio(old: tuple[Decimal, ...], new: tuple[Decimal, ...]) -> Fraction | None:
    """1 for the same scale, the ratio of a split or bonus, or None if it is neither."""
    if all(abs(b - a) <= a * SAME_SCALE for a, b in zip(old, new)):
        return Fraction(1)
    for _, ratio in RATIOS:
        if all(abs(b - _scaled(a, ratio)) <= RATIO_GAP for a, b in zip(old, new)):
            return ratio
    return None


def _changed(by: Decimal) -> str:
    return (
        f"INDmoney changed the old prices of this share by {by:+.0f}%, which is no clear split or "
        "bonus. Nothing is counted as sold until this is solved."
    )


def _settled(day: date, read_at: datetime | None) -> bool:
    """Whether the candle of `day` was read late enough to be believed for good."""
    return read_at is not None and read_at >= datetime.combine(
        day + timedelta(days=1), CHECK_AT, IST)


def _rescaled(
    trade: Trade, candles: CandleSet, today: date, read_at: datetime | None
) -> tuple[Trade, str]:
    """(the trade as these candles show it, "" or why nothing can be counted on them)."""
    bought_on = trade.buy_at.date()
    day = next((c for c in candles[Timeframe.D1] if c.start.date() == bought_on), None)
    if trade.witness is not None:
        if day is None:
            return trade, (
                "INDmoney no longer gives the daily candle of the buy day. Nothing is counted as "
                "sold until this is solved."
            )
        ratio = _ratio(trade.witness, _ohlc(day))
        if ratio is None:
            return trade, _changed((day.close / trade.witness[3] - 1) * 100)
    else:
        charts = sorted((Timeframe.M15, Timeframe.H1), key=lambda tf: tf is not trade.first_chart)
        if trade.buy_at == session_open(bought_on):
            charts.append(Timeframe.D1)
        buy = _scaled(trade.buy_price, trade.factor)
        first = next(
            (c for tf in charts for c in candles[tf] if c.start == trade.buy_at), None)
        ratio = Fraction(1)
        if first is not None:
            ratio = _ratio((buy,), (first.open,))
            if ratio is None:
                return trade, _changed((first.open / buy - 1) * 100)
        elif day is not None and not (
            day.low * (100 - MAX_RANGE_GAP_PCT) / 100
            <= buy
            <= day.high * (100 + MAX_RANGE_GAP_PCT) / 100
        ):
            return trade, _changed((day.close / buy - 1) * 100)
    if ratio != 1:
        note = (
            f"Split or bonus found on {today:%d %b %Y}: prices x {ratio}, shares x {1 / ratio}. "
            "The amount is unchanged. Check it."
        )
        trade = replace(trade, factor=trade.factor * ratio, notes=(*trade.notes, note))
    if day is not None and _settled(bought_on, read_at):
        trade = replace(trade, witness=_ohlc(day))
    return trade, ""


# The diary: what cannot be worked out again


def _open_check(trade: Trade) -> Event | None:
    """The CHECK PRICES that has not ended."""
    last = next((e for e in reversed(trade.diary) if e.kind in ("check", "check_over")), None)
    return last if last is not None and last.kind == "check" else None


def _noted(trade: Trade, *events: Event) -> Trade:
    return replace(trade, diary=(*trade.diary, *events)) if events else trade


def _why_over(trade: Trade, began: Event, daily: list[Candle]) -> str:
    if any(e.kind == "split" and e.day >= began.day for e in trade.diary):
        return "INDmoney worked in the bonus or split."
    if any(
        candle.start.date() == began.day and _jumps(before.close, candle.open)
        for before, candle in zip(daily, daily[1:])
    ):
        return (
            f"Nothing was worked in within {YOUNG_JUMP} trading days, so the prices count as "
            "they are.")
    return "The old prices fit again."


# The state of an open trade


def _no_candles() -> CandleSet:
    return {tf: [] for tf in Timeframe}


def _as_price(candle: Candle, quoted: bool = False, whole: bool = True) -> Price:
    return Price(candle.start.date(), *_ohlc(candle), quoted, whole)


def _candle(price: Price) -> Candle:
    return Candle(
        session_open(price.day), session_close(price.day), price.open, price.high, price.low,
        price.close, complete=True)


def _good_candles(changed: Changed) -> CandleSet | None:
    if not changed.good:
        return None
    return {**_no_candles(), Timeframe.D1: [_candle(d) for d in changed.good]}


def _apart(old: tuple[Decimal, ...], new: tuple[Decimal, ...]) -> bool:
    return any(abs(b - a) > a * SAME_SCALE for a, b in zip(old, new))


def _change_ratio(trade: Trade, changed: Changed) -> Decimal | None:
    """New price / old price of the buy day, if all four prices changed alike."""
    old = trade.witness or next(
        ((d.open, d.high, d.low, d.close) for d in changed.good if d.day == trade.buy_at.date()),
        None)
    if old is None or changed.anchor is None:
        return None
    ratios = [new / was for was, new in zip(old, changed.anchor)]
    if max(ratios) - min(ratios) > min(ratios) * SAME_SCALE:
        return None
    return ratios[3]


def _after_good(trade: Trade, changed: Changed) -> date:
    """The first day that no good candle covers."""
    if changed.good:
        return changed.good[-1].day + timedelta(days=1)
    bought_on = trade.buy_at.date()
    at_open = trade.buy_at == session_open(bought_on)
    return bought_on if at_open else bought_on + timedelta(days=1)


def _merged(changed: Changed, price: Price) -> Changed:
    """With one more day's prices. A candle replaces the quote, never the other way round."""
    days = {d.day: d for d in changed.raw}
    before = days.get(price.day)
    if price.quoted and before is not None:
        if not before.quoted:
            return changed
        price = replace(
            price, open=before.open, high=max(before.high, price.high),
            low=min(before.low, price.low), whole=before.whole or price.whole)
    days[price.day] = price
    return replace(changed, raw=tuple(days[day] for day in sorted(days)))


def _loaded(trade: Trade, changed: Changed, candles: CandleSet) -> Changed:
    """With the completed days of a load that does not fit."""
    bought_on = trade.buy_at.date()
    daily = candles[Timeframe.D1]
    anchor = next((_ohlc(c) for c in daily if c.start.date() == bought_on), None)
    if changed.anchor is not None and anchor is not None and _apart(changed.anchor, anchor):
        return replace(changed, mixed=True)
    if changed.anchor is None:
        changed = replace(changed, anchor=anchor)
    if changed.mixed:
        return changed
    first = _after_good(trade, changed)
    for candle in daily:
        if candle.start.date() >= first:
            changed = _merged(changed, _as_price(candle))
    return changed


def _bought(trade: Trade) -> SimpleNamespace:
    """What `simulate` and the backtest's notes read of a match, on today's scale."""
    return SimpleNamespace(
        entry_at=trade.buy_at, entry_price=_scaled(trade.buy_price, trade.factor),
        stop_loss=_scaled(trade.first_stop, trade.factor))


def _jumps(close: Decimal, opened: Decimal) -> bool:
    """An overnight move too large to be believed at once."""
    return opened <= close * FALL or opened > close * JUMP_UP


def _days_since(day: date, today: date, calendar: TradingCalendar) -> int:
    """Trading days after `day` up to `today`."""
    return sum(
        calendar.is_trading_day(day + timedelta(days=i))
        for i in range(1, (today - day).days + 1)
    )


def _young_jump(
    trade: Trade, daily: list[Candle], today: date, calendar: TradingCalendar
) -> date | None:
    """The day of an overnight jump while held that is too new to be believed."""
    bought_on = trade.buy_at.date()
    for before, candle in zip(daily, daily[1:]):
        day = candle.start.date()
        if day <= bought_on or not _jumps(before.close, candle.open):
            continue
        if _days_since(day, today, calendar) < YOUNG_JUMP:
            return day
    return None


def _with_buy_day(
    trade: Trade, candles: CandleSet, today: date, calendar: TradingCalendar
) -> tuple[CandleSet, str]:
    """(candles, a note) with which `simulate` counts nothing from before the buy.

    It reads the whole day where no intraday candle from after the buy is at hand, so one is
    made of what is known of the prices after it.
    """
    bought_on = trade.buy_at.date()
    day = next((c for c in candles[Timeframe.D1] if c.start.date() == bought_on), None)
    if (
        trade.buy_at <= session_open(bought_on)
        or day is None
        or any(
            c.start.date() == bought_on and c.start >= trade.buy_at
            for tf in (Timeframe.M15, Timeframe.H1)
            for c in candles[tf]
        )
    ):
        return candles, ""
    buy = _scaled(trade.buy_price, trade.factor)
    seen = [buy, day.close]  # neither can be from before the buy
    if trade.after_buy is not None:
        seen += [_scaled(value, trade.factor) for value in trade.after_buy]
        note = (
            "INDmoney has no candle of the buy day from after the buy, so the prices the app saw "
            "that day count."
        )
    elif _days_since(bought_on, today, calendar) < YOUNG_JUMP:
        note = (
            "No prices of the buy day from after the buy are known, so its high and low are not "
            "counted. Check it."
        )
    else:
        return candles, (
            "No prices of the buy day from after the buy are known, so its whole range counts. "
            "The exit may be wrong."
        )
    made = Candle(
        trade.buy_at, candle_end(trade.buy_at, Timeframe.M15), buy, max(seen), min(seen),
        day.close, complete=True)
    return {**candles, Timeframe.M15: [*candles[Timeframe.M15], made]}, note


def _simulate(
    plan: ExitPlan, trade: Trade, candles: CandleSet, today: date, calendar: TradingCalendar
) -> tuple[Exit, str]:
    """`simulate` for a paper trade, with the note on its buy day. The only call of it here."""
    candles, note = _with_buy_day(trade, candles, today, calendar)
    return simulate(plan, _bought(trade), candles, _steps(plan, trade)), note


def _before(candles: CandleSet, day: date) -> CandleSet:
    return {tf: [c for c in chart if c.start.date() < day] for tf, chart in candles.items()}


def _hold(
    plan: ExitPlan, trade: Trade, candles: CandleSet, today: date, calendar: TradingCalendar
) -> tuple[Exit, date | None, str]:
    """(where the rules bring the trade, a jump that stops them, the note on the buy day)."""
    jump = _young_jump(trade, candles[Timeframe.D1], today, calendar)
    if jump is not None:
        found, note = _simulate(plan, trade, _before(candles, jump), today, calendar)
        return found, None if found.day else jump, note  # a hold that had ended is not affected
    found, note = _simulate(plan, trade, candles, today, calendar)
    return found, None, note


def _sales_as_bought(sales: tuple[Sale, ...], factor: Fraction) -> tuple[Sale, ...]:
    return tuple(replace(sale, price=_as_bought(sale.price, factor)) for sale in sales)


def _closing(plan: ExitPlan, trade: Trade, found: Exit, daily: list[Candle],
             calendar: TradingCalendar, yesterday: date, buy_day: str,
             quarters: list[list[Candle]]) -> Closed:
    match = _bought(trade)
    note = " ".join(filter(None, (
        buy_day, _jump(match, [found], daily, _jumps),
        _gaps(match, [found], daily, calendar, yesterday))))
    return Closed(
        found.reason, found.day, found.days, note,
        _sales_as_bought(found.state.sales, trade.factor),
        _raise_at(_steps(plan, trade), found.day),
        _rescale_events(
            with_times(found.events, quarters, trade.buy_at), _as_bought, trade.factor))


def _open(trade: Trade, plans: tuple[ExitPlan, ...]) -> bool:
    return any(plan.name not in trade.closed for plan in plans)


def _company(trade: Trade) -> Company:
    """As if listed on the buy day, so the candles are those that the exits need."""
    return Company(trade.symbol, trade.name, trade.buy_at.date(), "mainboard", None)


@dataclass(frozen=True)
class Track:
    """What is in memory about the candles of one open trade. Replaced whole."""

    candles: CandleSet | None = None  # completed days, on the scale of the trade's factor
    through: date | None = None  # the day up to which they were loaded from INDmoney
    failed_at: datetime | None = None
    checked_at: datetime | None = None  # the last repeated check
    today: Candle | None = None  # today's official daily candle
    today_tried: datetime | None = None
    unclean: str = ""  # why nothing can be counted
    problem: str = ""
    read_at: datetime | None = None  # when the daily candles were read from INDmoney
    standin: Candle | None = None  # today's prices from the quote: a price, not a candle
    officials: tuple[Candle, ...] = ()  # official candles that the loaded chart has not reached
    changed: Changed | None = None  # as saved with the trade, also if that save failed


@dataclass(frozen=True)
class Seen:
    """The last usable quote of a share."""

    quote: Quote
    at: datetime
    high: Decimal  # of the live prices seen that day
    low: Decimal


@dataclass(frozen=True)
class Doubt:
    """A quote that does not fit the saved candles."""

    day: date
    quote: Quote
    at: datetime
    jumped: bool  # its open is a jump, not only its close of the day before differs


@dataclass(frozen=True)
class _Now:
    """The moment and what is known about it."""

    now: datetime
    calendar: TradingCalendar  # holidays only
    trading: bool  # today
    open: bool  # the market
    unsure: frozenset[date] = frozenset()  # no share followed has a candle of them yet


# The page


def _money(value: Decimal) -> str:
    return money(_paise(value))  # halves go up, as in the scanner's own prices


def _signed(value: Decimal) -> str:
    return f"{value:+,.2f}"


def _signed_pct(value: Decimal | None) -> str | None:
    return None if value is None else f"{value:+.2f}%"


def _day_text(day: date) -> str:
    return f"{day:%d %b %Y}"


def _distance(price: Decimal, level: Decimal) -> str:
    """Where the price stands against a level."""
    if price >= level:
        return f"price {(price / level - 1) * 100:.2f}% above"
    return f"price {(1 - price / level) * 100:.2f}% below"


@dataclass
class _Look:
    """One open or finished trade under one plan, ready to be put into rows."""

    trade: Trade
    money: Money
    status: str
    rank: int
    tone: str
    notes: list[str]
    near: Decimal = Decimal(0)
    exit: str | None = None  # of a finished hold
    closed: bool = False
    check: bool = False  # not counted, see CHECK PRICES
    sales: list[str] = field(default_factory=list)
    row: dict = field(default_factory=dict)  # what only the portfolio shows
    advice: str | None = None  # the text at CHECK PRICES
    lacking: bool = False  # a daily candle is missing: not counted either
    redo: bool = False  # finished under an older rule and not yet worked out again
    # For the details of the stock only:
    entry: Closed | None = None  # of a finished hold
    found: Exit | None = None  # of an open one, on today's scale
    touched: tuple[Event, ...] = ()
    jumped: str = ""  # why it is at CHECK PRICES
    highest: Decimal | None = None  # as the row has it
    running: date | None = None  # today, if `highest` rests on the running price


def _sales_lines(trade: Trade, sales: tuple[Sale, ...], counted: Money) -> list[str]:
    return [
        f"{_day_text(sale.day)}: {_shares_now(sold, trade.factor):,} shares at "
        f"{_money(_scaled(sale.price, trade.factor))}, {sale.reason}"
        for sale, sold in zip(sales, counted.sold)
    ]


def _notes_of(trade: Trade) -> list[str]:
    notes = list(trade.notes)
    if not trade.shares:
        notes.append("One share costs more than Rs 1,00,000, so 0 shares.")
    elif (trade.shares * trade.factor.denominator) % trade.factor.numerator:
        notes.append("A fraction of a share is part of the value.")
    return notes


def _finished(plan: ExitPlan, trade: Trade, closed: Closed) -> _Look:
    counted = money_of(trade.shares, trade.buy_price, closed.sales, True, trade.buy_price)
    look = _Look(
        trade, counted, "CLOSED", 7, "out",
        _notes_of(trade) + ([closed.note] if closed.note else []),
        exit=f"{closed.reason}, {_day_text(closed.day)}", closed=True,
        sales=_sales_lines(trade, closed.sales, counted), entry=closed,
    )
    if closed.raise_at != plan.raise_at_pct:
        older = f"+{closed.raise_at.normalize():f}%"
        if trade.origin == "REBUILT":
            look.status, look.tone, look.redo = "CLOSED, OLDER RULE", "wait", True
            look.notes.append(
                f"Worked out with the older rule ({older}). It is being worked out again.")
        else:
            look.notes.append(f"Sold under the older rule ({older})")
    return look


def _quote_candle(
    day: date, seen: Seen | None, doubt: Doubt | None, standin: Candle | None
) -> Candle | None:
    """Today's prices from the live quote, of all that is at hand. The newest gives the close."""
    found: list[tuple[Decimal, Decimal, Decimal, Decimal]] = []  # open, high, low, close
    if standin is not None:
        found.append(_ohlc(standin))
    if seen is not None:
        quote = seen.quote
        found.append((quote.open or quote.price, max(quote.high or quote.price, seen.high),
                      min(quote.low or quote.price, seen.low), quote.price))
    if doubt is not None:
        quote = doubt.quote
        found.append((quote.open or quote.price, quote.high or quote.price,
                      quote.low or quote.price, quote.price))
    if not found:
        return None
    return Candle(
        session_open(day), session_close(day), found[-1][0], max(f[1] for f in found),
        min(f[2] for f in found), found[-1][3], complete=True)


# The text at CHECK PRICES


def _verdict(
    stop: Decimal, certain: list[Price], either: list[Price], ratio: Decimal | None, known: bool
) -> str | None:
    """"hit", "not hit", or None if the app cannot tell.

    `certain` days are on the scale of the stop. The `either` days may or may not have been
    rescaled by `ratio`, so each is read both ways. `known` says that no needed day, nor the stop,
    is lacking.
    """
    if any(d.low <= stop for d in certain):
        return "hit"
    if ratio is not None and any(d.low <= stop and d.low / ratio <= stop for d in either):
        return "hit"
    # "Not hit" needs a clear margin over what rounding to paise can do.
    if not known or (either and ratio is None) or any(
        d.low <= stop or d.low / ratio <= stop + HALF_PAISA / ratio for d in either
    ):
        return None
    return "not hit"


def _all_known(days: list[Price], first: date, moment: _Now, stale: bool) -> bool:
    """Whether every trading day from `first` on is among `days`, and today as far as it is over.

    In market hours that needs a price of today that is not `stale`.
    """
    today = moment.now.date()
    candled = {d.day for d in days if not d.quoted}
    day = first
    while day < today:
        if moment.calendar.is_trading_day(day) and day not in candled:
            return False
        day += timedelta(days=1)
    if not moment.trading or today in candled or today < first:
        return True
    clock_time = moment.now.time()
    if clock_time >= QUOTES_UNTIL:  # the day is over, so a quote must have seen its end
        return any(d.day == today and d.whole for d in days)
    return clock_time < SESSION_OPEN or (not stale and any(d.day == today for d in days))


def _whole_days(days: list[Price], first: date, moment: _Now, until: date | None = None) -> bool:
    """Whether each trading day from `first` to before `until`, else today, is there with its
    highest price."""
    had = {d.day for d in days if d.whole or not d.quoted}
    day = first
    while day < (until or moment.now.date()):
        if moment.calendar.is_trading_day(day) and day not in had:
            return False
        day += timedelta(days=1)
    return True


def _first_hole(days: set[date], first: date, calendar: TradingCalendar) -> date | None:
    """The first trading day from `first` on without a candle, while later days have one."""
    day, last = first, max(days, default=date.min)
    while day < last:
        if calendar.is_trading_day(day) and day not in days:
            return day
        day += timedelta(days=1)
    return None


def _rescaled_day(price: Price, ratio: Decimal) -> Price:
    """A day read as one that INDmoney has rescaled, back on the scale of the stop."""
    return replace(price, **{
        name: _paise(getattr(price, name) / ratio) for name in ("open", "high", "low", "close")})


def _state_on(
    plan: ExitPlan, trade: Trade, stood: CandleSet, days: list[Price], today: date,
    calendar: TradingCalendar,
) -> Exit:
    """Where `simulate` brings the trade on the candles from before the change and `days`."""
    read = stood[Timeframe.D1]
    later = [_candle(d) for d in days if not read or d.day > read[-1].start.date()]
    raw = {**stood, Timeframe.D1: read + sorted(later, key=lambda c: c.start)}
    return _simulate(plan, trade, raw, today, calendar)[0]


def _stops_by_day(
    plan: ExitPlan, trade: Trade, stood: CandleSet, days: list[Price], wanted: list[date],
    today: date, calendar: TradingCalendar,
) -> dict[date, Decimal]:
    """The stop in force on each of `wanted`: the one after the days before it."""
    stops: dict[date, Decimal] = {}
    state = None
    for day in sorted(set(wanted)):
        if state is None or not state.raised:  # a raised stop does not move again
            state = _state_on(
                plan, trade, stood, [d for d in days if d.day < day], today, calendar).state
        stops[day] = state.stop
    return stops


def _raised_stop(plan: ExitPlan, trade: Trade) -> Decimal:
    """The stop that `simulate` sets once the price has reached the trigger."""
    level = _scaled(trade.buy_price, trade.factor) * (100 + plan.raise_at_pct) / 100
    bought_on = trade.buy_at.date()
    reached = _candle(Price(bought_on, level, level, level, level))  # locked: nothing is sold
    return simulate(plan, _bought(trade), {**_no_candles(), Timeframe.D1: [reached]}).state.stop


def _advice(
    plan: ExitPlan, trade: Trade, position: Position, stood: CandleSet, certain: list[Price],
    either: list[Price], ratio: Decimal | None, known: bool, complete: bool, restarted: bool,
    stop_known: bool, first: date, moment: _Now,
) -> str:
    """What to check at CHECK PRICES: would the stop be hit if it is no bonus or split?

    `position` and `stood` are the state before the change. `known` and `complete` say that no
    day is lacking for "not hit" and for the stop.
    """
    today, calendar = moment.now.date(), moment.calendar
    candles = [d for d in certain if not d.quoted]
    # The ways the days can be read; without a ratio only the certain ones can be.
    readings = [certain + either] if ratio is not None or not either else [certain]
    if either and ratio is not None:
        readings.append(certain + [_rescaled_day(d, ratio) for d in either])
    states = [
        _state_on(plan, trade, stood, [d for d in days if d.day < today], today, calendar).state
        for days in readings
    ]
    raised = all(state.raised for state in states)
    buy = _scaled(trade.buy_price, trade.factor)
    borderline = ratio is not None and any(  # rounding to paise may hide that it was reached
        level - HALF_PAISA / ratio <= d.high / ratio < level
        for d in either if d.day < today
        for pct in _raises_from(_steps(plan, trade), d.day)
        for level in [buy * (100 + pct) / 100])
    differ = len({state.stop for state in states}) > 1
    unsure = differ or not raised and (not complete or borderline or not stop_known)

    def stops(days: list[date]) -> list[dict[date, Decimal]]:
        return [
            _stops_by_day(plan, trade, stood, read, days, today, calendar) for read in readings
        ]

    def sold_at(read: list[Price]) -> Decimal | None:
        """The stop of a certain day that reached it while all before that day was known: the
        trade ended there, so nothing unknown later can change it."""
        if not stop_known or borderline:
            return None
        for day in sorted(read, key=lambda d: d.day):
            before = [d for d in either if d.day < day.day]
            if not _whole_days(read + either, first, moment, day.day) or before and ratio is None:
                return None
            found = {by_day[day.day] for by_day in stops([day.day])}
            if len(found) == 1 and day.low <= min(found):
                return min(found)
        return None

    sold = sold_at(certain)
    if sold is not None:
        said = f"{_money(sold)} ({'raised' if sold > _scaled(trade.first_stop, trade.factor) else 'first'})."
    elif not raised and not stop_known and not differ:
        said = f"{_money(position.stop)} (first; a raised stop is not known after a restart)."
    elif unsure:
        said = (
            f"{_money(min(state.stop for state in states))} (first), or "
            f"{_money(_raised_stop(plan, trade))} if it was raised before the change.")
    else:
        said = f"{_money(states[0].stop)} ({'raised' if states[0].raised else 'first'})."

    def verdict(read: list[Price]) -> str | None:
        if sold_at(read) is not None:
            return "hit"
        in_force = stops([d.day for d in read])
        if any(d.low <= min(s[d.day] for s in in_force) for d in read):
            return "hit"  # under every stop that can have been in force that day
        if unsure:
            return None
        by_day = stops([d.day for d in read + either])
        pairs = [([d], []) for d in read] + [([], [d]) for d in either]
        # Hit under the lowest stop that can have been in force, not hit under the highest.
        if any(
            _verdict(min(s[(a or b)[0].day] for s in by_day), a, b, ratio, False) == "hit"
            for a, b in pairs
        ):
            return "hit"
        if not known or either and ratio is None or any(
            _verdict(max(s[(a or b)[0].day] for s in by_day), a, b, ratio, True) != "not hit"
            for a, b in pairs
        ):
            return None
        return "not hit"

    found = verdict(certain)
    text = [
        f"Stop price {said}",
        "Check for a bonus or split. " + {
            "hit": "If there is none, your stop was hit.",
            "not hit": "If there is none, your stop was not hit.",
            None: "The app cannot tell if the stop was hit, so compare the price with your "
                  "stop yourself.",
        }[found],
    ]

    def other_rule(days: list[Price]) -> str | None:
        found = _state_on(plan, trade, stood, days, today, calendar)
        return found.reason if found.day else found.state.pending

    other = None
    if position.pending:
        text.append(f"A sale was already due before that: {position.pending}.")
    elif found != "hit" and not restarted:
        other = other_rule(certain)
        if other:
            text.append(f"Another rule would sell: {other}.")
    elif not restarted:
        stop = position.stop
        earlier = _state_on(plan, trade, stood, certain, today, calendar)
        if (
            earlier.day is not None and "stop" not in earlier.reason
            and all(  # no day before it may have reached the stop unseen
                d.low > stop and (ratio is None or d.low / ratio > stop)
                for d in either if d.day < earlier.day
            )
        ):
            text.append(f"Before the stop was reached another rule had sold: {earlier.reason}.")
    if (found == "hit" and verdict(candles) != "hit") or (other and not other_rule(candles)):
        text.append("Provisional, from the live quote.")
    return " ".join(text)


@contextmanager
def _folder_lock(folder: Path) -> Iterator[None]:
    """One process at a time. The system frees the lock when a process ends, however it ends."""
    folder.mkdir(parents=True, exist_ok=True)
    with open(folder / LOCK_FILE, "a+b") as file:
        if os.name == "nt":
            import msvcrt

            def take() -> None:
                file.seek(0)
                msvcrt.locking(file.fileno(), msvcrt.LK_NBLCK, 1)

            def free() -> None:
                file.seek(0)
                msvcrt.locking(file.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            def take() -> None:
                fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)

            def free() -> None:
                fcntl.flock(file, fcntl.LOCK_UN)

        until = clock.monotonic() + LOCK_WAIT
        while True:
            try:
                take()
                break
            except OSError:
                if clock.monotonic() > until:
                    raise
                clock.sleep(0.02)
        try:
            yield
        finally:
            free()


def _checksum(path: Path) -> bytes | None:
    """The first line of a saved file, or None without one."""
    try:
        return path.read_bytes().partition(b"\n")[0]
    except FileNotFoundError:
        return None


class Paper:
    def __init__(
        self,
        data_dir: Path | None,
        clock: Callable[[], datetime],
        backtester: Backtester | None = None,
        history_file: Path = HISTORY_FILE,
        make_feed: Callable[..., PaperFeed] = PaperFeed,
        make_quotes: Callable[[Path, datetime], IndmoneyFeed] = IndmoneyFeed,
        make_history: Callable[[Path, datetime], HistoryFeed] = HistoryFeed,
    ) -> None:
        self._data = None if data_dir is None else Path(data_dir)
        self._folder = None if data_dir is None else self._data / PAPER_FOLDER
        self._clock = clock
        self._backtester = backtester
        self._history_file = Path(history_file)
        self._make_feed = make_feed
        self._make_quotes = make_quotes
        self._make_history = make_history
        self._lock = threading.RLock()
        self._books: dict[str, Book] = {}  # by slug, each replaced whole
        self._damaged: dict[str, str] = {}
        self._unsaved: dict[str, str] = {}  # why the last save failed
        self._on_disk: dict[str, bytes | None] = {}  # each book as last read or written
        self._lost: dict[str, str] = {}  # said when a book is gone though its candles are there
        self._unknown: dict[str, datetime] = {}  # symbols without a scrip code, when last asked
        self._scan_days: dict[str, tuple[set[date], date]] = {}  # of the live scan's daily charts
        self._off_scale: dict[str, date] = {}  # another close of yesterday in today's quote
        self._idle_day: date | None = None  # no share followed had traded at the last refresh
        self._tracks: dict[tuple[str, str], Track] = {}  # by slug and symbol
        self._seen: dict[str, Seen] = {}  # by symbol
        self._missed: set[str] = set()  # no usable price at the last refresh
        self._unanswered: set[str] = set()  # no quote at all at the last refresh
        self._started_at: datetime | None = None  # the first pass of the candles
        self._followed = False  # the candles were loaded once
        self._asked_late: date | None = None  # the one request after the close
        self._doubt: dict[str, Doubt] = {}  # quote and candles on different scales
        self._codes: dict[str, tuple[str, datetime]] = {}
        self._inputs: Inputs | None = None
        self._qibs: dict[str, Decimal | None] = {}  # by symbol, only to be shown
        self._scan: Scan | None = None  # the last good one
        self._worked = False  # the last round's scan
        self._started = False  # the kept candles were read
        self._filling = ""
        self._problem = ""  # of the candles
        self._fill_problem = ""
        self._quote_problem = ""
        self._feed_down_at: datetime | None = None
        self._quotes_down_at: datetime | None = None
        self._fill_failed_at: datetime | None = None
        self._retried: set[str] = set()  # slugs whose unfilled companies were tried
        if self._folder is not None:
            for strategy in report.STRATEGIES:
                if getattr(strategy, "EXIT_PLANS", None):
                    self._load(strategy)

    # The saved file

    def _path(self, slug: str) -> Path:
        return self._folder / f"{slug}.json"

    def _load(self, strategy: ModuleType) -> None:
        slug = _slug(strategy)
        path = self._path(slug)
        try:
            self._on_disk[slug] = _checksum(path)
            saved = history.load(path)
            if saved is None and not path.exists():
                self._books[slug] = Book()
                if any((self._folder / "candles").glob("*.json")):
                    self._lost[slug] = (
                        f"{path.name} is missing although candles of paper trades are kept. The "
                        "trades are rebuilt, but LIVE marks and trades added with ADD are lost. "
                        "Put back a copy if you have one."
                    )
                return
            book = parse(saved)
        except Exception:
            self._damaged[slug] = (
                f"{path.name} is damaged or cannot be read, so no paper trade is shown or saved. "
                "The file was not changed. Put back a good copy, or move it away and restart to "
                "rebuild the trades."
            )
            return
        self._bring_up_to_date(strategy, slug, book, saved["version"])

    def _bring_up_to_date(
        self, strategy: ModuleType, slug: str, book: Book, version: int
    ) -> None:
        """The first start with a new rule: a backup, then the changed book is saved at once."""
        new = with_new_rule(book, strategy.EXIT_PLANS, self._clock())
        if new == book and version == VERSION:
            self._books[slug] = book
            return
        failed = "copied to a backup"
        try:
            self._back_up(self._path(slug))
            failed = "saved with the new rule"
            if self._save(slug, new):
                return
            reason = "OSError"
        except OSError as error:
            reason = type(error).__name__
        unsaved = self._unsaved.pop(slug, None)
        if unsaved == OTHER_COPY:
            reason = "another copy of the scanner"
        elif unsaved:
            reason = unsaved.partition("(")[2].rstrip(").") or reason
        self._damaged[slug] = (
            f"The paper trades could not be {failed} ({reason}), so nothing was changed and they "
            "are not shown. Free some space and restart.")

    def _back_up(self, book: Path) -> None:
        """A copy of the paper folder, once for each switch. Raises OSError."""
        name = f"{BACKUP}-{self._clock():%Y-%m-%d}"
        present = book.read_bytes()
        number = 1
        while (target := self._data / (name if number == 1 else f"{name}-{number}")).exists():
            kept = target / book.name
            if kept.is_file() and kept.read_bytes() == present:
                return  # an earlier start that broke off has made it already
            number += 1
        part = target.with_name(f"{target.name}.part")
        with _folder_lock(self._folder):
            if part.exists():
                shutil.rmtree(part)
            shutil.copytree(self._folder, part, ignore=shutil.ignore_patterns(LOCK_FILE))
            part.rename(target)

    def _save(self, slug: str, book: Book) -> bool:
        """Save the changed copy, and only then put it in place. Never over what another
        process has written."""
        path = self._path(slug)
        try:
            with _folder_lock(self._folder):
                if _checksum(path) != self._on_disk.get(slug):
                    self._unsaved[slug] = OTHER_COPY
                    return False
                history.save(path, dump(book))
                self._on_disk[slug] = _checksum(path)
        except OSError as error:
            self._unsaved[slug] = f"The paper trades could not be saved ({type(error).__name__})."
            return False
        self._unsaved.pop(slug, None)
        self._books[slug] = book
        return True

    def _look_at_the_files(self) -> None:
        """Say early that another process writes the books."""
        with self._lock:
            for _, slug in self._strategies():
                try:
                    with _folder_lock(self._folder):
                        changed = _checksum(self._path(slug)) != self._on_disk.get(slug)
                except OSError:
                    continue
                if changed:
                    self._unsaved[slug] = OTHER_COPY

    def _read_qibs(self, inputs: Inputs) -> dict[str, Decimal | None]:
        """The typed row wins, then the IPO list, then the history file, as in the scan."""
        past, _ = load_companies(self._history_file)
        found = {company.symbol: company.qib for company in past}
        found |= {
            ipo.nse_symbol: qib for ipo in inputs.book.ipos
            if ipo.nse_symbol and (qib := ipos.final_qib(ipo)) is not None}
        return found | {
            symbol: company.qib for symbol, company in inputs.typed.items()
            if company.qib is not None}

    def _strategies(self) -> list[tuple[ModuleType, str]]:
        """Those whose paper trades can be worked on."""
        return [
            (strategy, _slug(strategy)) for strategy in report.STRATEGIES
            if _slug(strategy) in self._books
        ]

    def _open_trades(self) -> list[tuple[ModuleType, str, Trade]]:
        with self._lock:
            return [
                (strategy, slug, trade)
                for strategy, slug in self._strategies()
                for trade in self._books[slug].trades.values()
                if _open(trade, strategy.EXIT_PLANS)
            ]

    def _followed_trades(self) -> list[tuple[ModuleType, str, Trade]]:
        """Those whose candles are needed: the open ones, and those to be worked out again."""
        with self._lock:
            return [
                (strategy, slug, trade)
                for strategy, slug in self._strategies()
                for trade in self._books[slug].trades.values()
                if _open(trade, strategy.EXIT_PLANS)
                or any(_stale(trade, plan) for plan in strategy.EXIT_PLANS)
            ]

    def _track(self, slug: str, symbol: str, **changes) -> Track:
        with self._lock:
            found = replace(self._tracks.get((slug, symbol), Track()), **changes)
            self._tracks[slug, symbol] = found
            return found

    def _days_without_candles(self, today: date, holidays: set[date]) -> dict[date, str]:
        """Weekdays since the oldest open buy of which no share followed has a candle.

        "closed": two or more charts that were read past the day lack it, so it is taken as one
        NSE was closed. "unsure": two or more lack it, but no later candle exists yet. "weak":
        only one share says so, which may as well be a candle that is missing.
        """
        with self._lock:
            trades = self._open_trades()
            if not trades:
                return {}
            charts: dict[str, tuple[set[date], set[date], date]] = {}  # loaded, any, read up to
            for symbol, (days, through) in self._scan_days.items():
                charts[symbol] = days, days, through
            for _, slug, trade in trades:
                track = self._tracks.get((slug, trade.symbol))
                if track is None or track.candles is None:
                    continue
                loaded = {c.start.date() for c in track.candles[Timeframe.D1]}
                have = loaded | {c.start.date() for c in track.officials}
                charts[trade.symbol] = loaded, have, track.through or date.min
        traded = set().union(*(have for _, have, _ in charts.values())) if charts else set()
        latest = max(traded, default=date.min)
        calendar = TradingCalendar(holidays, set())
        found: dict[date, str] = {}
        day = min(trade.buy_at.date() for _, _, trade in trades)
        while day < today:
            if calendar.is_trading_day(day) and day not in traded:
                lacking = sum(
                    1 for loaded, _, through in charts.values()
                    if loaded and min(loaded) < day and (through >= day or max(loaded) > day)
                )
                if lacking:
                    found[day] = (
                        "weak" if lacking < 2 else "closed" if day < latest else "unsure")
            day += timedelta(days=1)
        return found

    def _closed_note(self, moment: _Now) -> str:
        """One line on the days that the holiday file may lack."""
        holidays = self._inputs.holidays if self._inputs else set()
        lines = []
        if self._inputs is not None:
            for day, how in self._days_without_candles(moment.now.date(), holidays).items():
                said = {
                    "closed": "it is taken as a day NSE was closed.",
                    "unsure": "the statuses may be old.",
                    "weak": "a status may be old.",
                }[how]
                lines.append(
                    f"No share followed has a daily candle of {_day_text(day)}, so {said} "
                    f"{ADD_HOLIDAY}")
        if self._idle_day == moment.now.date():
            lines.append(
                "No share followed has traded today so far. If NSE is closed today, add it to "
                "nse_holidays.csv.")
        return " ".join(lines)

    def _moment(self, now: datetime) -> _Now:
        holidays = self._inputs.holidays if self._inputs else set()
        today = now.date()
        days = self._days_without_candles(today, holidays) if self._inputs else {}
        holidays = holidays | {day for day, how in days.items() if how == "closed"}
        calendar = TradingCalendar(holidays, set())
        is_open = report.in_session(now, holidays, self._scan)
        special = bool(self._scan and self._scan.now.date() == today and self._scan.market_open)
        unsure = frozenset(day for day, how in days.items() if how == "unsure")
        return _Now(now, calendar, calendar.is_trading_day(today) or special, is_open, unsure)

    # After each round of the scan

    def after_round(self, inputs: Inputs | None, scan: Scan | None) -> None:
        """Add the signals of a scan and keep what the views need of it. No request, never raises."""
        if self._folder is None:
            return
        try:
            with self._lock:
                if inputs is not None:
                    self._inputs = inputs
                    self._qibs = self._read_qibs(inputs)
                if scan is not None and not self._worked:
                    self._fill_failed_at = None
                self._worked = scan is not None
                if scan is None:
                    return
                self._scan = scan
                now = self._clock()
                self._keep_scan_days(scan, now.date())
                for strategy, slug in self._strategies():
                    self._add_signals(strategy, slug, scan, now)
                self._keep_intraday(scan, now.date())
        except Exception as error:
            self._problem = f"The signals could not be looked at ({type(error).__name__}: {error})."

    def _add_signals(self, strategy: ModuleType, slug: str, scan: Scan, now: datetime) -> None:
        book = self._books[slug]
        trades = dict(book.trades)
        for match in scan.matches:
            if (
                match.strategy == strategy.NAME
                and match.state is State.SIGNAL
                and match.breakout_day <= strategy.MAIN_WINDOW_LAST_DAY
                and match.company.symbol not in trades
            ):
                trades[match.company.symbol] = new_trade(match, now, plans=strategy.EXIT_PLANS)
        through = book.filled_through
        yesterday = now.date() - timedelta(days=1)
        # The scan still shows every signal since, so nothing has to be filled in.
        if through is not None and self._gap(through, yesterday) <= SCAN_REACHES:
            through = max(through, yesterday)
        if len(trades) != len(book.trades) or through != book.filled_through:
            self._save(slug, replace(book, trades=trades, filled_through=through))

    def _keep_scan_days(self, scan: Scan, today: date) -> None:
        """The days of the daily charts that the scan holds. No request: only what it loaded."""
        for (symbol, tf), candles in list(getattr(scan.feed, "_charts", {}).items()):
            days = {c.start.date() for c in candles if c.start.date() < today}
            if tf is Timeframe.D1 and days:
                known = self._scan_days.get(symbol, (set(), date.min))[0]
                self._scan_days[symbol] = known | days, today - timedelta(days=1)

    def _gap(self, after: date, until: date) -> int:
        """Trading days after `after` up to `until`."""
        calendar = TradingCalendar(self._inputs.holidays if self._inputs else set(), set())
        return sum(
            calendar.is_trading_day(after + timedelta(days=i))
            for i in range(1, (until - after).days + 1)
        )

    def _keep_intraday(self, scan: Scan, today: date) -> None:
        """Widen `after_buy` of the trades bought today. What was seen is never taken back."""
        for strategy, slug in self._strategies():
            book = self._books[slug]
            trades = dict(book.trades)
            for match in scan.matches:
                trade = trades.get(match.company.symbol)
                if (
                    match.strategy != strategy.NAME
                    or trade is None
                    or trade.buy_at.date() != today
                ):
                    continue
                chart: list[Candle] = []
                for tf in (Timeframe.M15, Timeframe.H1):
                    try:
                        found = scan.feed.get_candles(match.company, tf)  # the scan holds them
                    except Exception:
                        continue
                    chart = [
                        c for c in found
                        if c.start.date() == today and c.start >= trade.buy_at
                    ]
                    if chart:
                        break
                if not chart:
                    continue
                high = _as_bought(max(c.high for c in chart), trade.factor)
                low = _as_bought(min(c.low for c in chart), trade.factor)
                if trade.after_buy is not None:
                    high, low = max(high, trade.after_buy[0]), min(low, trade.after_buy[1])
                if (high, low) != trade.after_buy:
                    trades[trade.symbol] = replace(trade, after_buy=(high, low))
            if trades != book.trades:
                self._save(slug, replace(book, trades=trades))

    # ADD

    def add(self, number: int, symbol: str) -> str:
        """"" if added, else the reason."""
        strategy = report.STRATEGIES[number - 1]
        if not getattr(strategy, "EXIT_PLANS", None):
            return NO_PLANS
        if self._folder is None:
            return NEEDS_LIVE
        slug = _slug(strategy)
        with self._lock:
            if slug in self._damaged:
                return self._damaged[slug]
            if not self._worked:
                return LAST_FAILED
            book = self._books[slug]
            if symbol in book.trades:
                return f"{symbol} is already a paper trade."
            match = next(
                (
                    m for m in self._scan.matches
                    if m.strategy == strategy.NAME and m.company.symbol == symbol
                    and m.state is State.SIGNAL
                    and m.breakout_day > strategy.MAIN_WINDOW_LAST_DAY
                ),
                None,
            )
            if match is None:
                return f"{symbol} has no late signal that can be added."
            now = self._clock()
            bought_on = match.entry_at.date()
            if now.date() != bought_on or now > session_close(bought_on):
                return f"{symbol} could be added only until the close of {_day_text(bought_on)}."
            made = new_trade(match, now, by_hand=True, plans=strategy.EXIT_PLANS)
            trades = {**book.trades, symbol: made}
            if not self._save(slug, replace(book, trades=trades)):
                return self._unsaved[slug]
            self._keep_intraday(self._scan, now.date())
        return ""

    # Candles

    def follow_forever(self) -> None:
        while True:
            self.follow()
            clock.sleep(FOLLOW_EVERY)

    def follow(self) -> None:
        """One pass: kept candles, completed days, today's candle, checks, filling in."""
        if self._folder is None:
            return
        try:
            if not self._started:
                self._started_at = self._clock()
                self._read_kept()
                self._started = True
            self._look_at_the_files()
            try:
                self._follow_candles()
            finally:
                self._followed = True
            if self._fill():
                self._follow_candles()  # of the trades just found
        except FeedDown as error:
            self._problem = str(error)
            self._feed_down_at = self._clock()
        except Exception as error:
            self._problem = f"The candles could not be followed ({type(error).__name__}: {error})."

    def _read_kept(self) -> None:
        """Judge the open trades on the files already kept: no request, no token."""
        now = self._clock()
        try:
            # The token is never used: nothing is asked for.
            feed = self._make_feed(self._folder, now, token="none")
        except Exception:
            return
        for _, slug, trade in self._followed_trades():
            if trade.changed is not None:  # what was known before the change, not the new files
                self._track(
                    slug, trade.symbol, unclean=trade.changed.note, changed=trade.changed,
                    candles=_good_candles(trade.changed))
                continue
            try:
                candles = feed.kept(_company(trade))
                if candles[Timeframe.D1]:
                    self._take(
                        slug, trade.symbol, candles, None, feed.read_at(_company(trade)))
            except Exception:
                candles = None  # the load reports it
            self._restore_evening(slug, trade.symbol, now.date())
        for strategy, slug in self._strategies():
            self._close(strategy, slug)

    def _restore_evening(self, slug: str, symbol: str, today: date) -> None:
        with self._lock:
            evening = self._books[slug].trades[symbol].evening
            track = self._track(slug, symbol)
            if evening is None or track.unclean:
                return
            reached = date.min if track.candles is None else max(
                (c.start.date() for c in track.candles[Timeframe.D1]), default=date.min)
            if evening.day > reached:
                candle = _candle(evening)
                self._track(
                    slug, symbol, officials=(candle,),
                    today=candle if evening.day == today else track.today)

    def _follow_candles(self) -> None:
        now = self._clock()
        if self._feed_down_at and timedelta(0) <= now - self._feed_down_at < FEED_PAUSE:
            return
        moment = self._moment(now)
        today = now.date()
        yesterday = today - timedelta(days=1)
        feed = None

        def get_feed() -> PaperFeed:
            nonlocal feed
            if feed is None:
                feed = self._make_feed(self._folder, now)  # anew, to pick up a new token
            return feed

        def waited(since: datetime | None, pause: timedelta) -> bool:
            return since is None or not timedelta(0) <= now - since < pause

        watched = moment.trading and MARKET_WATCHED[0] <= now.time() < MARKET_WATCHED[1]

        morning = datetime.combine(today, CHECK_AT, IST)
        asked = False
        for _, slug, trade in self._followed_trades():
            track = self._track(slug, trade.symbol)
            # What was read before CHECK_AT can still be corrected, also without a new day.
            unread = now >= morning and (track.read_at is None or track.read_at < morning)
            if trade.buy_at.date() > yesterday or (track.through == yesterday and not unread):
                continue
            if not waited(track.failed_at, MARKET_RETRY if watched else AGAIN_AFTER):
                continue
            asked = True
            self._load_candles(get_feed(), slug, trade, moment)

        if moment.trading and now.time() >= DAILY_FINAL:
            wanted = [
                (slug, trade) for _, slug, trade in self._open_trades()
                if (track := self._track(slug, trade.symbol)).today is None
                or track.today.start.date() != today
                if waited(track.today_tried, AGAIN_AFTER)
            ]
            if wanted:
                asked = True
                official, quoted = get_feed().today(
                    list(dict.fromkeys(t.symbol for _, t in wanted)))
                for slug, trade in wanted:
                    changes: dict = {"today_tried": now}
                    doubted = self._off_scale.get(trade.symbol) == today
                    if trade.symbol in official and doubted:
                        changes.update(today=official[trade.symbol], standin=None)
                    elif trade.symbol in official:
                        earlier = tuple(
                            c for c in self._track(slug, trade.symbol).officials
                            if c.start.date() != today)
                        changes.update(
                            today=official[trade.symbol], standin=None,
                            officials=(*earlier, official[trade.symbol]))
                    elif trade.symbol in quoted:
                        changes["standin"] = quoted[trade.symbol]
                    self._track(slug, trade.symbol, **changes)
                    if trade.symbol in official and not doubted:
                        candle = official[trade.symbol]
                        self._keep_evening(slug, trade.symbol, _as_price(candle))
                        changed = self._track(slug, trade.symbol).changed
                        if changed is not None and not changed.mixed:
                            self._remember(slug, trade.symbol, _merged(changed, _as_price(candle)))
                    elif trade.symbol in quoted:
                        self._see_quote(
                            slug, trade.symbol, _as_price(quoted[trade.symbol], quoted=True))

        for _, slug, trade in self._open_trades():
            track = self._track(slug, trade.symbol)
            missing = watched and not track.unclean and self._missing_day(track, trade, moment)
            if missing in moment.unsure:
                missing = None  # every share lacks it: hourly is enough
            if trade.buy_at.date() > yesterday or not waited(
                track.checked_at, MISSING_RETRY if missing else CHECK_EVERY
            ):
                continue
            if not self._doubtful(trade, track, moment):
                continue
            asked = True
            self._track(slug, trade.symbol, checked_at=now)
            self._load_candles(get_feed(), slug, trade, moment, recheck=True)

        for strategy, slug in self._strategies():
            self._close(strategy, slug)
        if asked:
            self._problem, self._feed_down_at = "", None

    def _load_candles(
        self, feed: PaperFeed, slug: str, trade: Trade, moment: _Now, recheck: bool = False
    ) -> None:
        now = moment.now
        yesterday = now.date() - timedelta(days=1)
        company = _company(trade)
        try:
            if recheck:
                feed.recheck(company)
            candles = _charts(feed, company, moment.calendar, 1, yesterday)
        except FeedDown:
            self._keep_known(feed, slug, trade)
            raise
        except Exception as error:
            reason = str(error).split(". ")[0]
            self._track(
                slug, trade.symbol, failed_at=now,
                problem=f"Its candles could not be had ({reason}).")
            self._keep_known(feed, slug, trade)
            return
        self._take(slug, trade.symbol, candles, yesterday, feed.read_at(company))

    def _keep_evening(self, slug: str, symbol: str, evening: Price) -> None:
        """Save today's official candle with the trade: the chart has it only tomorrow."""
        with self._lock:
            if self._track(slug, symbol).unclean:
                return  # it is part of what is known since the change
            book = self._books[slug]
            trade = book.trades[symbol]
            if trade.evening != evening:
                trades = {**book.trades, symbol: replace(trade, evening=evening)}
                self._save(slug, replace(book, trades=trades))

    def _drop_today(self, slug: str, symbol: str, today: date) -> None:
        """Today's candle does not fit the saved ones, so it is not kept beyond today."""
        with self._lock:
            track = self._track(slug, symbol)
            self._track(
                slug, symbol,
                officials=tuple(c for c in track.officials if c.start.date() != today))
            book = self._books[slug]
            trade = book.trades[symbol]
            if trade.evening is not None and trade.evening.day == today:
                trades = {**book.trades, symbol: replace(trade, evening=None)}
                self._save(slug, replace(book, trades=trades))

    def _remember(self, slug: str, symbol: str, changed: Changed) -> None:
        """Keep what is known since a change, and save it with the trade if it differs."""
        with self._lock:
            self._track(slug, symbol, changed=changed)
            book = self._books[slug]
            trade = book.trades[symbol]
            if self._meaning(slug, trade, trade.changed) != self._meaning(slug, trade, changed):
                trades = {**book.trades, symbol: replace(trade, changed=changed)}
                self._save(slug, replace(book, trades=trades))

    def _meaning(self, slug: str, trade: Trade, changed: Changed | None) -> tuple | None:
        """What of the record can change the text after a restart.

        Of a quoted day the last price counts only where it changes what the rules would do.
        """
        if changed is None:
            return None
        moment = self._moment(self._clock())
        today = moment.now.date()
        days = tuple(
            (d.day, d.high, d.low, d.quoted, d.whole, None if d.quoted else (d.open, d.close))
            for d in changed.raw)
        ratio = _change_ratio(trade, changed)
        readings = [list(changed.raw)]
        if ratio is not None:
            readings.append(
                [_rescaled_day(d, ratio) if d.day < changed.since else d for d in changed.raw])
        stood = _good_candles(changed) or _no_candles()
        states = []
        for strategy, found_slug in self._strategies():
            if found_slug != slug:
                continue
            for plan in strategy.EXIT_PLANS:
                for read in readings:
                    found = _state_on(plan, trade, stood, read, today, moment.calendar)
                    states.append((found.reason, found.day, found.state.pending))
        return (
            changed.since, changed.note, changed.good, changed.anchor, changed.mixed, days,
            tuple(states))

    def _see_quote(self, slug: str, symbol: str, price: Price) -> None:
        """Add today's quote to what is known since a change."""
        with self._lock:
            changed = self._track(slug, symbol).changed
            if changed is None or changed.mixed:
                return
            past = [d for d in (*changed.good, *changed.raw) if d.day < price.day]
            last = max(past, key=lambda d: d.day, default=None)
            if last is not None and (price.open, price.high, price.low) == (
                last.open, last.high, last.low
            ):
                return  # the figures of the day before: it has not traded today
            self._remember(slug, symbol, _merged(changed, price))

    def _keep_known(self, feed: PaperFeed, slug: str, trade: Trade) -> None:
        if self._track(slug, trade.symbol).candles is None and trade.changed is None:
            candles = feed.kept(_company(trade))
            if candles[Timeframe.D1]:
                self._take(slug, trade.symbol, candles, None, feed.read_at(_company(trade)))

    def _take(
        self, slug: str, symbol: str, candles: CandleSet, through: date | None,
        read_at: datetime | None,
    ) -> None:
        """Put loaded candles in place, after seeing on which scale they are."""
        with self._lock:
            book = self._books[slug]
            trade = book.trades[symbol]
            found, unclean = _rescaled(trade, candles, self._clock().date(), read_at)
            if unclean:  # what was known before stays
                track = self._track(slug, symbol)
                changed = track.changed or trade.changed
                if changed is None:
                    today = self._clock().date()
                    known = self._with_officials(track, trade, today)
                    moment = self._moment(self._clock())
                    hole = _first_hole(
                        {c.start.date() for c in known} | moment.unsure, trade.buy_at.date(),
                        moment.calendar)
                    if hole is not None:  # what follows is compared like any unread day
                        known = [c for c in known if c.start.date() < hole]
                    changed = Changed(
                        today, unclean, tuple(_as_price(c) for c in known), None)
                changed = _loaded(trade, replace(changed, note=unclean), candles)
                if trade.evening is not None:  # now part of the record, or older than it
                    trades = {**book.trades, symbol: replace(trade, evening=None)}
                    self._save(slug, replace(book, trades=trades))
                self._track(
                    slug, symbol, unclean=unclean, through=through, problem="", read_at=read_at,
                    candles=_good_candles(changed))
                self._remember(slug, symbol, changed)
                return
            daily = candles[Timeframe.D1]
            reached = daily[-1].start.date() if daily else date.min
            if found.evening is not None and (
                reached >= found.evening.day or found.factor != trade.factor
            ):
                found = replace(found, evening=None)
            now = self._clock()
            if found.factor != trade.factor:
                found = _noted(found, Event(
                    "split", now.date(), at=now, text=f"{trade.factor}>{found.factor}"))
            elif through is not None:
                found = _noted(found, *self._corrected(slug, found, daily, now))
            ended = self._track(slug, symbol).changed or trade.changed
            if through is not None and ended is not None and _open_check(found) is None:
                # While it stood, `changed` saved it. From here on the diary does.
                began = Event("check", ended.since, text=ended.note)
                found = _noted(found, began)
                found = _noted(found, Event(
                    "check_over", now.date(), at=now, text=_why_over(found, began, daily)))
            if through is not None:  # the prices fit again, as INDmoney gives them now
                found = replace(found, changed=None)
            elif trade.changed is not None:
                return
            if found != trade and not self._save(
                slug, replace(book, trades={**book.trades, symbol: found})
            ):
                return  # candles and factor must be on one scale, so the next pass tries again
            changes: dict = {}
            changes["officials"] = tuple(
                c for c in self._track(slug, symbol).officials if c.start.date() > reached)
            if found.factor != trade.factor:
                self._doubt.pop(symbol, None)  # the candles are on the quote's scale now
                changes.update(officials=(), today=None, today_tried=None)  # of the old scale
            self._track(
                slug, symbol, candles=candles, through=through, unclean="", problem="",
                failed_at=None, read_at=read_at, changed=None, **changes)

    def _corrected(
        self, slug: str, trade: Trade, daily: list[Candle], now: datetime
    ) -> list[Event]:
        """A candle that was in memory has other prices now, and that changes a trade."""
        strategy = next(s for s, found in self._strategies() if found == slug)
        track = self._tracks.get((slug, trade.symbol), Track())
        old = {c.start.date(): c for c in track.officials}
        if track.candles is not None:
            old.update((c.start.date(), c) for c in track.candles[Timeframe.D1])
        today = now.date()
        new = [c for c in daily if c.start.date() < today]
        calendar = self._moment(now).calendar
        made = []
        for number, candle in enumerate(new):
            day = candle.start.date()
            was = old.get(day)
            if was is None or day < trade.buy_at.date() or _ohlc(was) == _ohlc(candle):
                continue
            for plan in strategy.EXIT_PLANS:
                if plan.name in trade.closed:
                    continue
                states = []
                for read in (new, [*new[:number], was, *new[number + 1:]]):
                    state = _simulate(
                        plan, trade, {**_no_candles(), Timeframe.D1: read}, today, calendar
                    )[0].state
                    states.append(
                        (state.sales, state.stop, state.raised, state.pending, state.highest))
                if states[0] != states[1]:
                    made.append(Event(
                        "corrected", day, price=_as_bought(candle.close, trade.factor),
                        before=_as_bought(was.close, trade.factor), at=now, text=plan.name))
        return made

    def _close(self, strategy: ModuleType, slug: str) -> None:
        """Save the holds that finished on completed days before today."""
        with self._lock:
            if self._inputs is None:
                return  # without the holidays the notes on missing days would be wrong
            now = self._clock()
            today = now.date()
            moment = self._moment(now)
            book = self._books[slug]
            trades = dict(book.trades)
            for symbol, trade in book.trades.items():
                track = self._tracks.get((slug, symbol))
                if track is None or track.candles is None or track.unclean:
                    continue
                candles = {
                    tf: [c for c in chart if c.start.date() < today]
                    for tf, chart in track.candles.items()
                }
                daily = candles[Timeframe.D1]
                calendar = TradingCalendar(
                    self._inputs.holidays, {c.start.date() for c in daily})
                closed = dict(trade.closed)
                for plan in strategy.EXIT_PLANS:
                    stale = _stale(trade, plan)
                    if plan.name in closed and not stale:
                        continue
                    # An older result is only replaced by candles that reach its sale.
                    if stale and (not daily or daily[-1].start.date() < closed[plan.name].day):
                        continue
                    found, jump, buy_day = _hold(plan, trade, candles, today, moment.calendar)
                    if found.day is not None and _settled(found.day, track.read_at):
                        closed[plan.name] = _closing(
                            plan, trade, found, daily, calendar, today - timedelta(days=1),
                            buy_day, self._quarters(symbol, track))
                    elif stale and found.day is None and jump is None:
                        del closed[plan.name]  # under the new rule it is still open
                noted = []
                known = self._with_officials(track, trade, today)
                jumped = None
                if _open(trade, strategy.EXIT_PLANS):
                    jumped = _young_jump(trade, known, today, moment.calendar)
                began = _open_check(trade)
                if jumped and began is None:
                    noted.append(Event(
                        "check", jumped, at=now,
                        text=f"The price jumped overnight on {_day_text(jumped)}."))
                elif began is not None and not jumped:
                    noted.append(Event(
                        "check_over", today, at=now, text=_why_over(trade, began, known)))
                if trade.origin == "LIVE":
                    noted += [
                        Event("final", today, at=now, text=name)
                        for name in closed if name not in trade.closed
                    ]
                if closed != trade.closed or noted:
                    trades[symbol] = _noted(replace(trade, closed=closed), *noted)
            if trades != book.trades:
                self._save(slug, replace(book, trades=trades))

    def _there_was(self, day: date) -> bool:
        """Whether any share followed has a candle of `day`."""
        return any(day in days for days, _ in self._scan_days.values()) or any(
            c.start.date() == day
            for track in self._tracks.values()
            for c in (*track.officials, *(track.candles or _no_candles())[Timeframe.D1])
        )

    def _with_officials(self, track: Track, trade: Trade, today: date) -> list[Candle]:
        """The completed daily candles: the loaded ones, and official ones of later days."""
        daily = [] if track.candles is None else [
            c for c in track.candles[Timeframe.D1] if c.start.date() < today]
        if track.unclean:
            return daily
        for candle in sorted(track.officials, key=lambda c: c.start):
            day = candle.start.date()
            if (
                trade.buy_at.date() <= day < today
                and (not daily or day > daily[-1].start.date())
                and (not daily or _ohlc(candle)[:3] != _ohlc(daily[-1])[:3])  # it traded
            ):
                daily.append(candle)
        return daily

    def _lacking(self, daily: list[Candle], trade: Trade, moment: _Now) -> date | None:
        """The latest completed trading day since the buy without a daily candle."""
        if self._inputs is None:
            return None
        have = {c.start.date() for c in daily}
        day = moment.now.date() - timedelta(days=1)
        while day >= trade.buy_at.date():
            if (
                moment.calendar.is_trading_day(day) and day not in have
                and day not in moment.unsure  # said once, in the message line
            ):
                return day
            day -= timedelta(days=1)
        return None

    def _missing_day(self, track: Track, trade: Trade, moment: _Now) -> date | None:
        """The last completed trading day, if it has no daily candle."""
        if track.candles is None or self._inputs is None:
            return None
        day = moment.calendar.previous_trading_day(moment.now.date())
        if day < trade.buy_at.date() or any(
            c.start.date() == day for c in track.candles[Timeframe.D1]
        ):
            return None
        return day

    def _doubtful(self, trade: Trade, track: Track, moment: _Now) -> bool:
        today = moment.now.date()
        doubt = self._doubt.get(trade.symbol)
        return bool(
            track.unclean
            or (doubt is not None and doubt.day == today)
            or self._missing_day(track, trade, moment)
            or (
                track.candles is not None
                and _young_jump(trade, track.candles[Timeframe.D1], today, moment.calendar)
            )
        )

    # Filling in the trades of the past

    def _fill(self) -> bool:
        """Find the buys of the days on which no scan ran. True if trades may have been added."""
        now = self._clock()
        if self._inputs is None or (
            self._fill_failed_at and timedelta(0) <= now - self._fill_failed_at < AGAIN_AFTER
        ):
            return False
        filled = False
        yesterday = now.date() - timedelta(days=1)
        for strategy, slug in self._strategies():
            book = self._books[slug]
            through = book.filled_through
            everything = (
                through is None or self._gap(through, yesterday) > SCAN_REACHES
                or book.universe != _universe(strategy))
            if not everything and (not book.unfilled or slug in self._retried):
                continue
            borrowed = nullcontext(True) if self._backtester is None else (
                self._backtester.borrow(FILLING))
            with borrowed as free:
                if not free:
                    continue  # a backtest runs, so the next pass tries again
                try:
                    self._fill_in(strategy, slug, everything, now)
                    filled = True
                    self._fill_problem, self._fill_failed_at = "", None
                except Exception as error:
                    known = isinstance(error, FeedDown)
                    reason = str(error) if known else f"{type(error).__name__}: {error}"
                    self._fill_problem = f"The past trades could not be filled in: {reason}"
                    self._fill_failed_at = self._clock()
                finally:
                    self._filling = ""
        return filled

    def _fill_in(self, strategy: ModuleType, slug: str, everything: bool, now: datetime) -> None:
        """The backtest's own way from the listing to the trade, saved all together at the end."""
        today = now.date()
        yesterday = today - timedelta(days=1)
        inputs = self._inputs
        weekdays = TradingCalendar(inputs.holidays, set())
        book = self._books[slug]
        companies, _ = universe(self._history_file, strategy, inputs.book, today)
        unfilled = set(book.unfilled)
        if not everything:
            companies = [c for c in companies if c.symbol in unfilled]
        elif book.filled_through is not None and book.universe == _universe(strategy):
            companies = [
                c for c in companies
                if c.symbol in unfilled or c.listing_date is None
                or weekdays.nth_day(c.listing_date, _last_day(strategy)) > book.filled_through
            ]
        companies = [c for c in companies if c.symbol not in book.trades]
        feed = self._make_history(self._data / BACKTEST_FOLDER, now)

        def progress(text: str) -> None:
            self._filling = f"Filling in the past trades: {text}"

        progress(f"0 of {len(companies)} companies, 0 requests sent.")
        if everything:
            loaded, untested = _load_all(
                strategy, companies, feed, weekdays, yesterday, progress)
        else:  # a few that failed before, so failures in a row say nothing
            loaded, untested = [], []
            for company in companies:
                found, failed = _load_all(
                    strategy, [company], feed, weekdays, yesterday, progress)
                loaded += found
                untested += failed
        failed_symbols = [line.partition(":")[0] for line in untested]
        dates = {c.start.date() for _, raw in loaded for chart in raw.values() for c in chart}
        if everything and loaded and not dates:
            raise FeedDown("INDmoney returned no candles for any company.")
        calendar = TradingCalendar(inputs.holidays, dates)

        results = []
        for company, raw in loaded:
            def judged(raw: CandleSet):
                problems: list[str] = []
                untraded = feed.untraded.get(company.symbol, frozenset())
                trade, why = _judge(
                    strategy, company, raw, raw, calendar, yesterday, problems, untraded)
                return trade, why, problems, raw

            result = judged(raw)
            trade, why, problems, _ = result
            if problems or why or (trade and trade.note):
                feed.forget(company.symbol)  # one faulty answer must not fix a wrong buy for good
                try:
                    result = judged(_charts(
                        feed, company, weekdays, _last_day(strategy), yesterday))
                except ValueError:
                    failed_symbols.append(company.symbol)
                    continue
            trade, why, problems, raw = result
            if why:
                failed_symbols.append(company.symbol)
            elif trade:
                results.append((trade, problems, raw))

        with self._lock:
            book = self._books[slug]  # a scan may have added trades meanwhile
            trades = dict(book.trades)
            moment = self._clock()
            for trade, problems, raw in results:
                symbol = trade.match.company.symbol
                if symbol in trades:
                    continue
                prefix = f"{symbol}: "
                made = new_trade(
                    trade.match, moment, notes=[line.removeprefix(prefix) for line in problems],
                    plans=strategy.EXIT_PLANS)
                made = replace(made, origin="REBUILT")
                # As if read at midnight: a sale of yesterday waits for the morning's candle.
                midnight = datetime.combine(today, time(0), IST)
                made, unclean = _rescaled(made, raw, today, midnight)
                daily = raw[Timeframe.D1]
                if not unclean:
                    closed = {}
                    for plan in strategy.EXIT_PLANS:
                        found, _, buy_day = _hold(plan, made, raw, today, weekdays)
                        if found.day is not None and _settled(found.day, midnight):
                            closed[plan.name] = _closing(
                                plan, made, found, daily, calendar, yesterday, buy_day,
                                [raw[Timeframe.M15]])
                    made = replace(made, closed=closed)
                trades[symbol] = made
            tried = {c.symbol for c in companies} | set(trades)
            still = tuple(sorted((set(book.unfilled) - tried) | (set(failed_symbols) - set(trades))))
            through = yesterday if everything else book.filled_through
            searched = _universe(strategy) if everything else book.universe
            if self._save(slug, Book(through, still, trades, searched)):
                self._retried.add(slug)
            else:
                raise OSError(self._unsaved[slug])

    # Quotes

    def quotes_forever(self) -> None:
        while True:
            self.refresh_quotes()
            clock.sleep(QUOTES_EVERY)

    def refresh_quotes(self) -> None:
        """One pass: a price for every open trade, in one request."""
        if self._folder is None:
            return
        try:
            self._refresh_quotes()
        except FeedDown as error:
            self._quote_problem = str(error)
            self._quotes_down_at = self._clock()
            self._missed = {trade.symbol for _, _, trade in self._open_trades()}
            self._unanswered = set(self._missed)
        except Exception as error:
            self._quote_problem = f"The prices could not be had ({type(error).__name__}: {error})."
            self._missed = {trade.symbol for _, _, trade in self._open_trades()}
            self._unanswered = set(self._missed)

    def _refresh_quotes(self) -> None:
        now = self._clock()
        moment = self._moment(now)
        today = now.date()
        late = False
        if self._inputs is None:
            return
        if not (moment.open and QUOTES_FROM <= now.time() <= QUOTES_UNTIL):
            # Once after the close, for an app started in market hours or later: to see a jump
            # of today that no price in memory can show.
            started = self._started_at
            if not (
                moment.trading and now.time() >= QUOTES_UNTIL and self._followed
                and self._asked_late != today and started is not None
                and started.date() == today and started.time() >= SESSION_OPEN
            ):
                return
            late = True
        if self._quotes_down_at and timedelta(0) <= now - self._quotes_down_at < FEED_PAUSE:
            return
        trades = {trade.symbol: (slug, trade) for _, slug, trade in self._open_trades()}
        if late:
            self._asked_late = today
            trades = {
                symbol: (slug, trade) for symbol, (slug, trade) in trades.items()
                if trade.buy_at.date() < today and not self._priced(slug, symbol, today)
            }
        if not trades:
            return
        feed = self._make_quotes(self._folder / "quotes", now)  # its own instrument list
        codes: dict[str, str] = {}
        for symbol in trades:
            code, at = self._codes.get(symbol, ("", None))
            if at is None or not timedelta(0) <= now - at < CODES_KEPT:
                asked = self._unknown.get(symbol)
                if asked is not None and timedelta(0) <= now - asked < CODE_RETRY:
                    continue  # the whole list would be read and fetched again
                try:
                    code = feed._scrip_code(symbol)
                except ValueError:
                    self._unknown[symbol] = now
                    continue
                self._codes[symbol] = code, now
            codes[symbol] = code
        quotes = feed.live_quotes(codes) if codes else {}
        at = self._clock()
        if late:
            self._judge_late(trades, quotes, moment)
            self._quote_problem, self._quotes_down_at = "", None
            return
        with self._lock:
            missed = set()
            if now.time() >= NOBODY_TRADED:
                figures = [
                    (quote.open, quote.high, quote.low) == (
                        daily[-1].open, daily[-1].high, daily[-1].low)
                    for symbol, (slug, trade) in trades.items()
                    if (quote := quotes.get(symbol)) is not None
                    and (daily := self._with_officials(self._track(slug, symbol), trade, today))
                ]
                self._idle_day = today if figures and all(figures) else None
            for symbol, (slug, trade) in trades.items():
                quote = quotes.get(symbol)
                if quote is not None:
                    self._see_quote(slug, symbol, Price(
                        at.date(), quote.open or quote.price,
                        max(quote.high or quote.price, quote.price),
                        min(quote.low or quote.price, quote.price), quote.price, True,
                        at >= session_close(at.date()) - PRICE_FRESH))
                if quote is None or not self._usable(slug, trade, quote, moment):
                    missed.add(symbol)
                    continue
                before = self._seen.get(symbol)
                if before is None or before.at.date() != at.date():
                    before = Seen(quote, at, quote.price, quote.price)
                self._seen[symbol] = Seen(
                    quote, at, max(before.high, quote.price), min(before.low, quote.price))
            self._missed = missed
            self._unanswered = set(trades) - set(quotes)
        self._quote_problem, self._quotes_down_at = "", None

    def _priced(self, slug: str, symbol: str, today: date) -> bool:
        """Whether a quote of today is in memory. An official candle alone does not say whether
        yesterday's close still fits."""
        seen, doubt = self._seen.get(symbol), self._doubt.get(symbol)
        track = self._tracks.get((slug, symbol), Track())
        return (
            seen is not None and seen.at.date() == today
            or doubt is not None and doubt.day == today
            or (track.standin is not None and track.standin.start.date() == today)
        )

    def _judge_late(
        self, trades: dict[str, tuple[str, Trade]], quotes: dict[str, Quote], moment: _Now
    ) -> None:
        """Only whether the open of today was a jump. Nothing else is kept, nothing is saved."""
        with self._lock:
            missed = set(self._missed)
            for symbol, (slug, trade) in trades.items():
                quote = quotes.get(symbol)
                usable = quote is not None and self._usable(slug, trade, quote, moment)
                doubt = self._doubt.get(symbol)
                if doubt is not None and not doubt.jumped:
                    del self._doubt[symbol]
                elif not usable and doubt is None:
                    missed.add(symbol)
            self._missed = missed
            self._unanswered |= set(trades) - set(quotes)

    def _day_before(self, moment: _Now) -> date:
        """The trading day before today, passing over days that no share has a candle of."""
        day = moment.calendar.previous_trading_day(moment.now.date())
        while day in moment.unsure:
            day = moment.calendar.previous_trading_day(day)
        return day

    def _usable(self, slug: str, trade: Trade, quote: Quote, moment: _Now) -> bool:
        """False for yesterday's figures, or a price on another scale than the candles."""
        track = self._tracks.get((slug, trade.symbol))
        self._doubt.pop(trade.symbol, None)
        today = moment.now.date()
        daily = [] if track is None else self._with_officials(track, trade, today)
        if not daily:
            return True
        last = daily[-1]
        if (quote.open, quote.high, quote.low) == (last.open, last.high, last.low):
            return False  # it has not traded today
        if last.start.date() != self._day_before(moment):
            return True
        jumped = quote.open is not None and _jumps(last.close, quote.open)
        if jumped or (
            quote.prev_close is not None
            and abs(quote.prev_close / last.close - 1) > PREV_CLOSE_GAP
        ):
            self._doubt[trade.symbol] = Doubt(today, quote, moment.now, jumped)
            if not jumped:
                self._off_scale[trade.symbol] = today
                self._drop_today(slug, trade.symbol, today)
            return False
        self._off_scale.pop(trade.symbol, None)
        return True

    # What the page shows

    def _look(self, plan: ExitPlan, slug: str, trade: Trade, moment: _Now) -> _Look:
        """One trade under one plan now. From memory only."""
        if plan.name in trade.closed:
            return _finished(plan, trade, trade.closed[plan.name])
        now = moment.now
        today = now.date()
        symbol = trade.symbol
        bought_on = trade.buy_at.date()
        factor = trade.factor
        buy = _scaled(trade.buy_price, factor)
        track = self._tracks.get((slug, symbol), Track())
        notes = _notes_of(trade)
        doubt = self._doubt.get(symbol)
        if doubt is not None and doubt.day != today:
            doubt = None
        at_open = trade.buy_at == session_open(bought_on)
        calendar = moment.calendar

        confirmed = _before(track.candles or _no_candles(), today)
        loaded_to = max((c.start.date() for c in confirmed[Timeframe.D1]), default=date.min)
        confirmed = {**confirmed, Timeframe.D1: self._with_officials(track, trade, today)}
        candles = confirmed
        official = None
        final = now.time() >= DAILY_FINAL
        todays = track.today if (
            final and track.today is not None and track.today.start.date() == today) else None
        daily = confirmed[Timeframe.D1]
        last = daily[-1] if daily else None
        if todays is not None and (doubt is None or doubt.jumped) and not track.unclean:
            if last is None or _ohlc(todays)[:3] != _ohlc(last)[:3]:  # else it did not trade
                official = todays
                candles = {**confirmed, Timeframe.D1: [*daily, official]}

        found, jump, buy_day = _hold(plan, trade, candles, today, calendar)
        change = jump  # the day from which the prices cannot be taken as they are
        if track.unclean:
            if found.day is not None:  # a sale that is not saved: shown as before it
                change = found.day
                candles = _before(candles, change)
                found, jump, buy_day = _hold(plan, trade, candles, today, calendar)
            elif change is None and last is not None:
                change = last.start.date() + timedelta(days=1)
        position = found.state
        if found.day is not None:
            closed = _closing(
                plan, trade, found, candles[Timeframe.D1],
                TradingCalendar(
                    calendar.holidays, {c.start.date() for c in candles[Timeframe.D1]}),
                today - timedelta(days=1), buy_day, self._quarters(symbol, track))
            look = _finished(plan, trade, closed)
            held_back = loaded_to < found.day < today  # the chart has not reached that day
            if held_back or not _settled(found.day, track.read_at):
                look.status, look.tone = "CLOSED, not final", "wait"
                look.notes.append(
                    "Not final: the loaded daily chart has not reached that day yet."
                    if held_back else
                    "Not final: the daily candle is read again after 09:00 on "
                    f"{_day_text(found.day + timedelta(days=1))}.")
            return look

        daily = candles[Timeframe.D1]
        last = daily[-1] if daily else None
        follows = last is not None and last.start.date() == self._day_before(moment)
        seen = self._seen.get(symbol)
        if seen is not None and (seen.at.date() != today or official is not None):
            seen = None
        standin = track.standin if (
            final and official is None and track.standin is not None
            and track.standin.start.date() == today) else None

        # A jump that only the quote shows so far.
        opened = None
        if official is None and not track.unclean and last is not None:
            if doubt is not None and doubt.jumped:
                opened = doubt.quote.open
            elif standin is not None and follows and _jumps(last.close, standin.open):
                opened = standin.open
                change = today
            elif (  # a quote that came before the candles to judge it by
                seen is not None and follows and seen.quote.open is not None
                and _jumps(last.close, seen.quote.open)
            ):
                opened = seen.quote.open
                change = today
        quoted = _quote_candle(today, seen, doubt, standin) if official is None else None
        if standin is not None and (
            track.unclean or doubt is not None or opened is not None
            or (last is not None and _ohlc(standin)[:3] == _ohlc(last)[:3])
        ):
            standin = None
        if opened is not None:
            change, seen = today, None

        # The price, and what may be said about it.
        old = False
        if official is not None:
            price, price_text = official.close, f"CLOSE of {_day_text(today)}"
        elif opened is not None:
            old, price = True, last.close
            price_text = f"PRICE OLD, close of {_day_text(last.start.date())}"
        elif standin is not None:
            price = standin.close
            price_text = (
                f"LAST QUOTE of {_day_text(today)}, provisional, official close awaited")
        elif seen is not None:
            price, stamp = seen.quote.price, f"{seen.at:%H:%M:%S}"
            if moment.open:
                old = symbol in self._missed or not timedelta(0) <= now - seen.at <= PRICE_FRESH
                price_text = f"PRICE OLD {stamp}" if old else f"LIVE {stamp}"
            elif (
                now.time() >= CLOSE_LATE
                or symbol in self._missed
                or seen.at < session_close(today) - PRICE_FRESH
            ):
                old, price_text = True, f"PRICE OLD {stamp}"
            else:
                price_text = f"LAST PRICE {stamp}, official close awaited"
        elif last is not None:
            day = last.start.date()
            since = day + timedelta(days=1)
            behind = False
            while since < today:
                behind = behind or calendar.is_trading_day(since)
                since += timedelta(days=1)
            # From the opening on, today's price or candle is lacking.
            started = moment.trading and now.time() >= SESSION_OPEN
            old = behind or (day < today and started)
            price = last.close
            price_text = f"{'PRICE OLD, close' if old else 'CLOSE'} of {_day_text(day)}"
        else:
            old = bought_on < today or (moment.trading and now.time() >= SESSION_OPEN)
            price = buy
            price_text = "PRICE OLD, the buy price" if old else "The buy price, no candle yet"

        # Today's prices so far, only from after the buy.
        high = low = None
        if official is None and opened is None and not (track.unclean or jump):
            highs, lows = [], []
            whole = bought_on != today or at_open
            if bought_on == today and trade.after_buy is not None:
                highs.append(_scaled(trade.after_buy[0], factor))
                lows.append(_scaled(trade.after_buy[1], factor))
            if standin is not None:
                highs.append(standin.high if whole else standin.close)
                lows.append(standin.low if whole else standin.close)
            if seen is not None:
                if whole:
                    highs.append(seen.quote.high or seen.quote.price)
                    lows.append(seen.quote.low or seen.quote.price)
                highs.append(seen.high)
                lows.append(seen.low)
            high = max(highs, default=None)
            low = min(lows, default=None)

        highest, highest_on = position.highest, position.highest_on
        if position.held < 0 and highest < buy:
            highest, highest_on = buy, bought_on
        running = None
        if high is not None and high > highest:
            highest, highest_on, running = high, today, today
        trail = highest * (100 - plan.trail_pct) / 100
        target = buy * (100 + position.targets[0][0]) / 100 if position.targets else None
        stop = position.stop

        near: list[tuple[Decimal, str]] = []
        for name, distance in (
            ("stop", (price / stop - 1) * 100),
            ("trail level", (price / trail - 1) * 100),
            ("target", None if target is None else (target / price - 1) * 100),
        ):
            if distance is not None and distance <= NEAR:
                near.append((distance, name))
        near.sort()

        check = bool(track.unclean or jump or opened is not None)
        lacking = None if check else self._lacking(candles[Timeframe.D1], trade, moment)
        locked = (  # below the stop at one price all day: nothing could be sold
            last is not None and last.high == last.low and last.low <= stop and price <= stop)
        key = Decimal(0)
        if check:
            status, rank, tone = "CHECK PRICES", 0, "warn"
        elif position.pending:
            status, rank, tone = f"SELL AT NEXT OPEN: {position.pending}", 1, "warn"
            due = None if last is None else calendar.next_trading_day(last.start.date())
            if due is not None and (
                due < today and due not in moment.unsure and self._there_was(due)
                or due == today and moment.trading and now.time() >= QUOTES_UNTIL
                and (seen is not None or todays is not None or standin is not None)
            ):
                status = f"SELL WAS DUE ON {due:%d %b}: {position.pending}"
            if seen is not None and seen.quote.open is not None:
                status += f", opened at {_money(seen.quote.open)}, provisional"
        elif low is not None and low <= stop:
            status, rank, tone = "STOP TOUCHED TODAY, provisional", 2, "warn"
        elif locked and position.held >= 0:
            status, rank, tone = "BELOW STOP, locked, not sold", 2, "warn"
        elif official is None and (seen is not None or standin or old) and price < trail:
            status = f"BELOW TRAIL LEVEL, sold only if today's close is below {_money(trail)}"
            rank, tone = 3, "wait"
        elif high is not None and target is not None and high >= target:
            status, rank, tone = "TARGET TOUCHED TODAY, provisional", 4, "signal"
        elif near and (position.held >= 0 or seen is not None or standin is not None):
            status = "NEAR " + ", ".join(f"{name} {distance:.2f}%" for distance, name in near)
            rank, tone, key = 5, "wait", near[0][0]
        else:
            status, rank, tone = "HOLD", 6, ""
        if standin is not None and rank >= 2:
            status = f"{status.removesuffix(', provisional')}, provisional (live quote)"
        if lacking:
            status += f", CANDLE OF {lacking:%d %b} MISSING"
            tone = tone if tone == "warn" else "wait"  # red stays red
        if old and not check:
            status += ", PRICE OLD"

        if buy_day:
            notes.append(buy_day)
        if track.unclean:
            notes.append(track.unclean)
        moved = None  # (from, to, day) of a jump
        if jump:
            moved = (
                next(c for c in reversed(daily) if c.start.date() < jump).close,
                next(c for c in daily if c.start.date() == jump).open, jump)
        elif opened is not None:
            moved = last.close, opened, today
        if moved:
            close, after, on = moved
            notes.append(
                f"Price jumped {(after / close - 1) * 100:+.0f}% overnight on {_day_text(on)}. "
                "A split? Nothing is counted as sold because of it while INDmoney may still work "
                f"it in, for {YOUNG_JUMP} trading days.")
        else:
            jumped = _jump(_bought(trade), [found], daily, _jumps)
            if jumped:
                notes.append(jumped)
        if self._inputs is not None and daily:
            gaps = _gaps(
                _bought(trade), [found], daily,
                TradingCalendar(moment.calendar.holidays, {c.start.date() for c in daily}),
                daily[-1].start.date())
            if gaps:
                notes.append(gaps)
        if not daily:
            notes.append("Waiting for its first daily candle.")
        if lacking:
            notes.append(
                f"The daily candle of {_day_text(lacking)} is missing, so the status may be old.")
            notes.append("This trade is left out of the P&L totals until the candle is there.")
        if (
            symbol in self._missed and moment.trading and now.time() >= QUOTES_FROM
            and official is None and standin is None and doubt is None and bought_on < today
            and (self._seen.get(symbol) is None or self._seen[symbol].at.date() != today)
        ):
            notes.append("No price of today can be had, so a jump of today cannot be seen.")
        if standin is not None:
            notes.append(
                "INDmoney has no daily candle of today for this share, so today's prices come from "
                "the live quote and decide nothing.")
        if doubt:
            notes.append("The quote and the saved candles are on different scales. A split or bonus?")
        if track.problem:
            notes.append(track.problem)

        touched = []
        if not check:
            if low is not None and low <= stop:
                touched.append(Event("touched", today, price=stop, text="stop"))
            if high is not None:
                if not position.raised:
                    level = buy * (100 + _raise_at(_steps(plan, trade), today)) / 100
                    if highest >= level:
                        touched.append(Event("touched", today, price=level, text="raise"))
                for gain, _ in position.targets:
                    if high >= buy * (100 + gain) / 100:
                        touched.append(Event(
                            "touched", today, price=buy * (100 + gain) / 100, text="target"))
        jumped = "" if not check else track.unclean or (
            f"The price jumped overnight on {_day_text(moved[2])}." if moved else "")

        advice = None
        if check:
            advice = self._advice_of(
                plan, trade, track, moment, position, candles, confirmed, change, todays, quoted,
                seen, doubt)

        sales = _sales_as_bought(position.sales, factor)
        counted = money_of(trade.shares, trade.buy_price, sales, False, _as_bought(price, factor))

        held = position.held
        if official is None and moment.trading and now.time() >= SESSION_OPEN and (
            held >= 0 or bought_on == today
        ):
            held += 1
        if held < 0 and bought_on >= today:
            held = 0
        done = len(position.targets) < len(plan.targets)
        first_gain = f"+{plan.targets[0][0]}% done, " if done else ""
        if target is None:
            next_target = f"{first_gain}none, trail only"
        else:
            next_target = f"{first_gain}{_money(target)}, {(target / price - 1) * 100:+.2f}%"
        stop_text = f"{_money(stop)} {'raised' if position.raised else 'first'} stop, {_distance(price, stop)}"
        if position.raised and official is not None and not _hold(
            plan, trade, confirmed, today, calendar
        )[0].state.raised:
            stop_text += ", from the next trading day"
        row = {
            "days": None if held < 0 else str(held),
            "shares": f"{_shares_now(counted.left, factor):,} of "
                      f"{_shares_now(trade.shares, factor):,}",
            "price": _money(price),
            "price_text": price_text,
            "price_old": old,
            "target": next_target,
            "highest": f"{_money(highest)}, {_day_text(highest_on)}" if highest_on else None,
            "drop": f"{(highest - price) / highest * 100:.2f}%" if highest else None,
            "trail": f"{_money(trail)}, {_distance(price, trail)}" if highest else None,
            "stop": stop_text,
            "days_left": None if plan.max_days is None or held < 0 else str(plan.max_days - held),
        }
        return _Look(
            trade, counted, status, rank, tone, notes, near=key, check=check, row=row,
            sales=_sales_lines(trade, sales, counted), advice=advice, lacking=bool(lacking),
            found=found, touched=tuple(touched), jumped=jumped, highest=highest,
            running=running)

    # The details of a stock

    def _quarters(self, symbol: str, track: Track) -> list[list[Candle]]:
        """The 15-minute candles at hand, for the times of day in the activity."""
        read = {} if self._scan is None else self._scan.read.get(symbol, {})
        return [
            [] if track.candles is None else track.candles[Timeframe.M15],
            read.get(Timeframe.M15, []),
        ]

    def details(self, number: int, symbol: str) -> Details | None:
        """What is known of a paper trade, from memory only. None if it is not one."""
        strategy = report.STRATEGIES[number - 1]
        slug = _slug(strategy)
        if not getattr(strategy, "EXIT_PLANS", None) or self._folder is None:
            return None
        with self._lock:
            book = self._books.get(slug)
            trade = None if book is None else book.trades.get(symbol)
            if trade is None:
                return None
            now = self._clock()
            moment = self._moment(now)
            track = self._tracks.get((slug, symbol), Track())
            quarters = self._quarters(symbol, track)
            factor = trade.factor
            looks = [self._look(plan, slug, trade, moment) for plan in strategy.EXIT_PLANS]
            holds = [
                self._held(plan, look, quarters)
                for plan, look in zip(strategy.EXIT_PLANS, looks)
            ]
            diary = _rescale_events(trade.diary, _scaled, factor)
            notes = []
            if any(look.entry is not None and not look.entry.events for look in looks):
                notes.append(
                    "The other events were not kept, because an older version saved this trade.")
            jumped = next((look.jumped for look in looks if look.jumped), "")
            if _open_check(trade) is None:
                stood = track.changed or trade.changed
                if stood is not None:  # old prices that do not fit, see `changed`
                    diary = (*diary, Event("check", stood.since, text=stood.note))
                elif jumped:  # only a quote shows it so far, so nothing is saved
                    diary = (*diary, Event("check_live", now.date(), text=jumped))
            # Any share's candle marks a special session, which counts towards the time limit.
            dates = set().union(*(days for days, _ in self._scan_days.values()), *(
                {c.start.date() for c in found.candles[Timeframe.D1]}
                for found in self._tracks.values() if found.candles is not None))
            size = (
                f"{_shares_now(trade.shares, factor):,} shares for Rs "
                f"{_money(trade.shares * trade.buy_price)}")
            how = (
                f"Added {'by you with ADD' if trade.by_hand else 'by the app itself'}. "
                + (f"LIVE: saved on {when(trade.saved_at)}." if trade.origin == "LIVE"
                   else f"REBUILT: worked out on {when(trade.saved_at)} from old candles."))
            return Details(
                symbol, trade.name, _rescale_events(trade.story, _scaled, factor),
                Bought(
                    trade.buy_at, _scaled(trade.buy_price, factor),
                    _scaled(trade.first_stop, factor), trade.breakout_day, trade.first_chart,
                    trade.breakout_start, size, how),
                (), tuple(holds), diary, tuple(notes),
                TradingCalendar(moment.calendar.holidays, dates), trade.shares, factor)

    def _held(self, plan: ExitPlan, look: _Look, quarters: list[list[Candle]]) -> Held:
        """One hold of a trade, as `_look` sees it, so that the list and the row agree."""
        trade, factor = look.trade, look.trade.factor
        entry = look.entry
        if entry is not None:
            sales = entry.sales
            events = _rescale_events(entry.events, _scaled, factor) or tuple(
                # A sale for a close below the trail, or for the time, is always at an open.
                Event("sale", s.day, price=_scaled(s.price, factor), text=s.reason,
                      at_open=s.reason.endswith("trail") or s.reason == "time limit")
                for s in sales)
            ended, held, last_day = entry.day, 0, None
        else:
            position = look.found.state
            sales = _sales_as_bought(position.sales, factor)
            events = look.found.events
            ended, held, last_day = None, position.held, position.last_day
        counted = money_of(
            trade.shares, trade.buy_price, sales, ended is not None, trade.buy_price)
        parts, left, gains, after = [], [], [], []
        remaining, booked, shown = trade.shares, Decimal(0), Decimal(0)
        for sale, sold in zip(sales, counted.sold):
            remaining -= sold
            after.append((sale.day, remaining))
            booked += sold * (sale.price - trade.buy_price)
            number = _shares_now(sold, factor)
            words = f"{number:,} share{'' if number == 1 else 's'}"
            if not sold:
                words += (
                    f", because {'half' if sale.share == Decimal('0.5') else 'one third'} of "
                    f"{_shares_now(trade.shares, factor):,} is no whole share")
            parts.append(words)
            number = _shares_now(remaining, factor)
            left.append(f"{number:,} share{'' if number == 1 else 's'} left" if number else "")
            gains.append(_signed(_paise(booked) - shown))
            shown = _paise(booked)
        result = ""
        if ended is not None:
            pct = "" if counted.pct is None else f" ({_signed_pct(counted.pct)})"
            result = f"{_signed(counted.pnl)}{pct} after costs of {_money(counted.costs)}"
        return Held(
            plan, _steps(plan, trade), with_times(events, quarters, trade.buy_at), ended, held,
            last_day, tuple(parts), tuple(left), tuple(gains), result, look.touched,
            look.status, look.tone, look.status != "CLOSED, not final",
            entry is None or bool(entry.events), tuple(after), look.highest, look.running)

    def _advice_of(
        self, plan: ExitPlan, trade: Trade, track: Track, moment: _Now, position: Position,
        candles: CandleSet, confirmed: CandleSet, change: date | None, todays: Candle | None,
        quoted: Candle | None, seen: Seen | None, doubt: Doubt | None,
    ) -> str:
        """The days that count for the text at CHECK PRICES, and how sure each is."""
        today = moment.now.date()
        bought_on = trade.buy_at.date()
        stood = candles if change is None else _before(candles, change)
        either: list[Price] = []
        ratio = None
        restarted, stop_known, mixed = False, True, False
        if track.unclean:
            changed = track.changed or Changed(today, track.unclean, (), None)
            ratio, mixed = _change_ratio(trade, changed), changed.mixed
            restarted = not confirmed[Timeframe.D1]
            certain = [d for d in changed.good if change is not None and d.day >= change]
            certain += [d for d in changed.raw if d.day >= changed.since]
            either = [d for d in changed.raw if d.day < changed.since]
            first = change or _after_good(trade, changed)
            if restarted:
                first = bought_on
                # A raised stop could come from a day that was never read.
                stop_known = False
                if trade.after_buy is not None:
                    high, low = (_scaled(value, trade.factor) for value in trade.after_buy)
                    certain.append(Price(bought_on, low, high, low, low))
                    either = [d for d in either if d.day != bought_on]
                    raise_at = _scaled(trade.buy_price, trade.factor) * (
                        100 + min(pct for _, pct in _steps(plan, trade))) / 100
                    stop_known = high < raise_at and not any(
                        moment.calendar.is_trading_day(bought_on + timedelta(days=i))
                        for i in range(1, (changed.since - bought_on).days))
        else:
            certain = [] if change is None else [
                _as_price(c) for c in candles[Timeframe.D1] if c.start.date() >= change]
            if todays is not None and all(d.day != today for d in certain):
                certain.append(_as_price(todays))
            first = change or today
            hole = _first_hole(
                {c.start.date() for c in candles[Timeframe.D1]} | moment.unsure, bought_on,
                moment.calendar)
            if hole is not None and hole < first:
                first = hole  # a day before the jump was never read
                certain = [d for d in certain if d.day >= (change or today)]
            if quoted is not None and all(d.day != today for d in certain):
                # A quote that stands in is of after the close.
                ends = [found.at for found in (seen, doubt) if found is not None]
                whole = moment.now.time() >= DAILY_FINAL and not ends or any(
                    at >= session_close(today) - PRICE_FRESH for at in ends)
                certain.append(_as_price(quoted, True, whole))
        stale = bool(self._quote_problem) or trade.symbol in self._unanswered
        known = stop_known and not mixed and _all_known(certain + either, first, moment, stale)
        complete = not mixed and (not either or ratio is not None) and _whole_days(
            certain + either, first, moment)
        return _advice(
            plan, trade, position, stood, certain, either, ratio, known, complete, restarted,
            stop_known, first, moment)

    def _setup_row(self, strategy: ModuleType, plan: ExitPlan, look: _Look) -> dict:
        trade = look.trade
        buy = _scaled(trade.buy_price, trade.factor)
        window, tone = strategy.window_label(trade.breakout_day)
        targets = [_money(buy * (100 + gain) / 100) for gain, _ in plan.targets]
        counted = bool(trade.shares) and not look.check
        return {
            "symbol": trade.symbol, "name": trade.name, "status": look.status, "tone": look.tone,
            "qib": report.qib_text(self._qibs.get(trade.symbol)),
            "origin": trade.origin, "day": str(trade.breakout_day), "window": window,
            "window_tone": tone, "chart": report.CHART_NAMES[trade.first_chart],
            "bought": when(trade.buy_at), "buy": _money(buy),
            "shares": f"{_shares_now(trade.shares, trade.factor):,}",
            "amount": _money(look.money.amount),
            "stop": _money(_scaled(trade.first_stop, trade.factor)),
            "target_25": targets[0], "target_50": targets[1] if len(targets) > 1 else None,
            "exit": look.exit,
            "booked": _signed(look.money.booked) if counted else None,
            "open": _signed(look.money.open) if counted else None,
            "costs": _money(look.money.costs), "sales": look.sales,
            "pnl": _signed(look.money.pnl) if counted else (
                None if look.check else _signed(Decimal(0))),
            "pnl_pct": _signed_pct(look.money.pct) if counted else None,
            "can_add": False, "notes": look.notes, "check": look.advice,
        }

    def _waiting_rows(self, strategy: ModuleType, plan: ExitPlan, book: Book, moment: _Now) -> list[dict]:
        """From the last good scan. Nothing of this is saved or counted."""
        if self._scan is None:
            return []
        now = moment.now
        rows = []
        for match in self._scan.matches:
            symbol = match.company.symbol
            if match.strategy != strategy.NAME or symbol in book.trades:
                continue
            price = shares = None
            can_add = False
            if match.state is State.BREAKOUT_CLOSED:
                status, tone = "WAITING FOR THE NEXT OPEN", "wait"
                bought = f"expected {when(match.entry_expected_at)}"
            elif match.state is State.ENTRY_UNKNOWN:
                status, tone = "ENTRY PRICE UNKNOWN", "warn"
                bought = f"expected {when(match.entry_expected_at)}"
            elif match.state is State.SIGNAL and match.breakout_day > strategy.MAIN_WINDOW_LAST_DAY:
                price = match.entry_price
                shares = int(AMOUNT // price)
                bought = when(match.entry_at)
                bought_on = match.entry_at.date()
                if now <= session_close(bought_on):
                    status, tone = "LATE, NOT ADDED", "wait"
                    can_add = self._worked and now.date() == bought_on
                else:
                    status, tone = "NOT TAKEN", "out"
            else:
                continue
            window, window_tone = strategy.window_label(match.breakout_day)
            targets = [None if price is None else _money(price * (100 + gain) / 100)
                       for gain, _ in plan.targets]
            rows.append({
                "symbol": symbol, "name": match.company.name, "status": status, "tone": tone,
                "qib": report.qib_text(match.company.qib),
                "origin": None, "day": str(match.breakout_day), "window": window,
                "window_tone": window_tone,
                "chart": report.CHART_NAMES[match.breakouts[0].timeframe], "bought": bought,
                "buy": None if price is None else _money(price),
                "shares": None if shares is None else f"{shares:,}",
                "amount": None if shares is None else _money(shares * price),
                "stop": _money(match.stop_loss),
                "target_25": targets[0], "target_50": targets[1] if len(targets) > 1 else None,
                "exit": None, "pnl": None, "pnl_pct": None, "can_add": can_add,
                "notes": list(match.notes),
            })
        return rows

    def _totals(self, name: str, looks: list[_Look]) -> dict:
        looks = [look for look in looks if look.trade.shares]
        closed = [look for look in looks if look.closed]
        counted = [look for look in looks if not (look.check or look.lacking or look.redo)]
        judged = [look for look in closed if not look.redo]
        wins = sum(1 for look in judged if look.money.pnl > 0)
        pnl = _signed(sum((look.money.pnl for look in counted), Decimal(0)))
        for why, left_out in (
            ("CHECK PRICES", sum(look.check for look in looks)),
            ("CANDLE MISSING", sum(look.lacking for look in looks)),
            ("BEING WORKED OUT AGAIN", sum(look.redo for look in looks)),
        ):
            if left_out:
                pnl += f" ({left_out} left out, {why})"
        return {
            "name": name, "trades": str(len(looks)), "open": str(len(looks) - len(closed)),
            "closed": str(len(closed)),
            "win_rate": f"{Decimal(wins * 100) / len(judged):.1f}%" if judged else None,
            "pnl": pnl,
        }

    def _portfolio(self, looks: list[_Look]) -> dict:
        looks = sorted(
            (look for look in looks if not look.closed),
            key=lambda look: (look.rank, look.near, look.trade.symbol))
        rows = []
        for look in looks:
            trade, counted = look.trade, look.money
            shown = bool(trade.shares) and not look.check

            def signed(value: Decimal, shown: bool = shown, none: bool = look.check) -> str | None:
                if shown:
                    return _signed(value)
                return None if none else _signed(Decimal(0))

            rows.append({
                "symbol": trade.symbol, "bought": _day_text(trade.buy_at.date()),
                "qib": report.qib_text(self._qibs.get(trade.symbol)),
                "buy": _money(_scaled(trade.buy_price, trade.factor)), **look.row,
                "pnl": signed(counted.pnl),
                "pnl_pct": _signed_pct(counted.pct) if shown else None,
                "booked": signed(counted.booked), "open": signed(counted.open),
                "costs": _money(counted.costs), "status": look.status, "tone": look.tone,
                "sales": look.sales, "notes": look.notes, "check": look.advice,
            })

        held = [look for look in looks if look.trade.shares]
        counted = [look for look in held if not look.check and not look.lacking]

        def total(value: Callable[[_Look], Decimal]) -> Decimal:
            return sum((value(look) for look in counted), Decimal(0))

        money_in = total(lambda x: _paise(x.money.left * x.trade.buy_price))
        opened = total(lambda x: x.money.open)
        totals = [
            ["OPEN TRADES", str(len(held))],
            ["MONEY STILL IN", _money(money_in)],
            ["VALUE NOW", _money(money_in + opened)],
            ["BOOKED P&L", _signed(total(lambda x: x.money.booked))],
            ["OPEN P&L", _signed(opened)],
            ["COSTS", _money(total(lambda x: x.money.costs))],
            ["TOTAL P&L", _signed(total(lambda x: x.money.pnl))],
        ]
        for why, left_out in (
            ("CHECK PRICES", sum(look.check for look in held)),
            ("CANDLE MISSING", sum(look.lacking for look in held)),
        ):
            if left_out:
                totals.append([f"LEFT OUT ({why})", str(left_out)])
        return {"totals": totals, "rows": rows}

    def _hold_view(
        self, strategy: ModuleType, slug: str, plan: ExitPlan, moment: _Now
    ) -> dict:
        book = self._books[slug]
        looks = [self._look(plan, slug, trade, moment) for trade in book.trades.values()]
        looks.sort(key=lambda look: look.trade.symbol)
        looks.sort(key=lambda look: look.trade.buy_at, reverse=True)
        groups = [
            {"name": "WAITING", "rows": self._waiting_rows(strategy, plan, book, moment)},
            {"name": "OPEN",
             "rows": [self._setup_row(strategy, plan, x) for x in looks if not x.closed]},
            {"name": "CLOSED",
             "rows": [self._setup_row(strategy, plan, x) for x in looks if x.closed]},
        ]
        return {
            "name": plan.name,
            "second_target": len(plan.targets) > 1,
            "days_limit": plan.max_days is not None,
            "setups": {
                "totals": [
                    self._totals("ALL TRADES", looks),
                    self._totals("LIVE ONLY", [x for x in looks if x.trade.origin == "LIVE"]),
                ],
                "groups": groups,
            },
            "portfolio": self._portfolio(looks),
        }

    def state(self) -> list[dict]:
        """One entry for each strategy, from memory only."""
        entries = []
        with self._lock:
            moment = self._moment(self._clock())
            for number, strategy in enumerate(report.STRATEGIES, 1):
                entry = {"number": number, "status": "", "error": None, "message": "",
                         "labels": [], "holds": []}
                entries.append(entry)
                slug = _slug(strategy)
                if not getattr(strategy, "EXIT_PLANS", None):
                    entry["status"] = NO_PLANS
                elif self._folder is None:
                    entry["status"] = NEEDS_LIVE
                elif slug in self._damaged:
                    entry["error"] = self._damaged[slug]
                else:
                    book = self._books[slug]
                    entry["error"] = self._unsaved.get(slug)
                    redo = sum(
                        any(_stale(trade, plan) for plan in strategy.EXIT_PLANS)
                        for trade in book.trades.values())
                    again = "" if not redo else (
                        f"{redo} rebuilt trade{' is' if redo == 1 else 's are'} being worked out "
                        "again with the new rule.")
                    entry["message"] = self._filling or " ".join(dict.fromkeys(filter(None, (
                        self._lost.get(slug), self._fill_problem, self._problem,
                        self._quote_problem, again, self._closed_note(moment)))))
                    entry["labels"] = list(LABELS)
                    if book.unfilled:
                        entry["labels"].append(
                            "Could not be filled in, so past trades may be missing: "
                            f"{', '.join(book.unfilled)}.")
                    entry["holds"] = [
                        self._hold_view(strategy, slug, plan, moment)
                        for plan in strategy.EXIT_PLANS
                    ]
        return entries
