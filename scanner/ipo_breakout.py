"""IPO Breakout: buy a new listing when it breaks above its listing-day high.

The rules follow the backtest. Change them only together with tests/test_replay.py.

Every rule uses completed candles only, except the entry price, which is the
open of the candle after the breakout.
"""

from __future__ import annotations

from datetime import date, datetime, time, timedelta
from decimal import ROUND_HALF_UP, Decimal

from scanner.market import (
    Breakout,
    Candle,
    CandleSet,
    Company,
    Event,
    ExitPlan,
    Match,
    State,
    Timeframe,
    TradingCalendar,
    candle_end,
    session_close,
    session_open,
    session_starts,
)

NAME = "IPO Breakout"

# The QIB figure is shown but is no rule. Change this text when the rule below changes: saved
# backtests are then asked for again, and past paper trades are filled in for all companies.
UNIVERSE = "every mainboard IPO"
EXCLUDED_BOARD = "sme"
SETUP_FALL_PCT = Decimal("3")
SETUP_MIN_INTRADAY = timedelta(minutes=120)
SETUP_MIN_DAILY_CANDLES = 1
FIRST_BREAKOUT_DAY = 2
MAIN_WINDOW_LAST_DAY = 10  # the backtest counts no later breakout
LATE_LAST_DAY = 20  # for the label only
LAST_BREAKOUT_DAY = 60
SHOWN_DAYS = 9  # trading days after the breakout's day, for which a result is shown
MAX_ENTRY_ABOVE_PCT = Decimal("12")
STOP_BELOW_PCT = Decimal("10")
RAISED_STOP_PCT = Decimal("1")
FIRST_TARGET_PCT = Decimal("25")
SECOND_TARGET_PCT = Decimal("50")

# Exit plans: printed with a signal, followed in the backtest and by the paper trades.
SHORT_TRAIL_PCT = Decimal("15")
SHORT_MAX_TRADING_DAYS = 120
SHORT_RAISE_PCT = Decimal("12")
LONG_TRAIL_PCT = Decimal("25")
LONG_RAISE_PCT = Decimal("20")
EXIT_PLANS = (
    ExitPlan(
        "Shorter hold",
        ((FIRST_TARGET_PCT, Decimal("0.5")), (SECOND_TARGET_PCT, Decimal("0.5"))),
        SHORT_RAISE_PCT, RAISED_STOP_PCT, SHORT_TRAIL_PCT, SHORT_MAX_TRADING_DAYS,
    ),
    ExitPlan(
        "Longer hold",
        ((FIRST_TARGET_PCT, Decimal(1) / 3),),
        LONG_RAISE_PCT, RAISED_STOP_PCT, LONG_TRAIL_PCT, None,
    ),
)

LISTING_TRADE_START = time(10, 0)  # normal trading on a listing day, after the auction
ENTRY_WAIT = timedelta(minutes=15)  # after this, a missing entry candle is reported
MAX_HIGH_GAP_PCT = Decimal("2")  # daily high above the intraday one, before it is questioned
MAX_RANGE_GAP_PCT = Decimal("0.5")  # shorter candles beyond a longer one, likewise
LATE_FEED = timedelta(minutes=15)  # how late a finished candle may arrive

BELOW_RANGE_NOTE = "Opened below the buy range. The PDF still buys at this open."
ONE_PRICE_NOTE = "One price only, may be locked at the circuit. Check that you can buy."
HIGH_NOTES = {  # no official daily candle of the listing day
    Timeframe.M15: "Listing-day high taken from 15-minute candles.",
    Timeframe.H1: "Listing-day high taken from 1-hour candles.",
}
GAP_NOTE = "Candles missing, check the chart."


def _round(value: Decimal) -> Decimal:
    return value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def _above(value: Decimal, pct: Decimal) -> Decimal:
    """value raised by pct per cent (lowered if pct is negative), unrounded."""
    return value * (100 + pct) / 100


def window_label(day: int) -> tuple[str, str]:
    """(text, tone) for a breakout on this trading day."""
    if day <= MAIN_WINDOW_LAST_DAY:
        return "MAIN WINDOW", "signal"
    if day <= LATE_LAST_DAY:
        return "LATE: weak for the shorter hold", "wait"
    return "VERY LATE: few past trades", "warn"


def is_excluded(company: Company) -> bool:
    """The board rules this company out, so nothing about it is reported."""
    return company.board == EXCLUDED_BOARD


def _listing_day_high(candles: CandleSet, listing: date) -> tuple[Decimal | None, list[str]]:
    """(high, notes) from the daily candle, else a full day of 15-minute, else 1-hour ones."""
    charts = {
        tf: [c for c in chart if c.complete and not c.built and c.start.date() == listing]
        for tf, chart in candles.items()
    }
    if charts[Timeframe.D1]:
        return charts[Timeframe.D1][0].high, []
    for tf in (Timeframe.M15, Timeframe.H1):
        # Listing-day trading may start late, after the auction. A later hole could
        # hide the real high, and a wrong high gives false signals.
        needed = {
            s for s in session_starts(listing, tf) if candle_end(s, tf).time() > LISTING_TRADE_START
        }
        if needed <= {c.start for c in charts[tf]}:
            return max(c.high for c in charts[tf]), [HIGH_NOTES[tf]]
    return None, []


def _without_auction_noise(candles: CandleSet, listing: date) -> CandleSet:
    """Drop listing-day candles that lie wholly below the official daily low."""
    daily = [c for c in candles[Timeframe.D1] if c.complete and c.start.date() == listing]
    if not daily:
        return candles
    return {
        tf: [c for c in chart if c.start.date() != listing or c.high >= daily[0].low]
        for tf, chart in candles.items()
    }


def _peak_start(candles: list[Candle], listing: date) -> datetime | None:
    """Start of the first listing-day candle that has this chart's highest high."""
    listing_day = [c for c in candles if c.complete and c.start.date() == listing]
    return max(listing_day, key=lambda c: c.high).start if listing_day else None


def _search_range(
    candles: list[Candle], tf: Timeframe, listing: date
) -> list[Candle]:
    """Completed candles that may count towards the setup on this chart."""
    done = [c for c in candles if c.complete and c.start.date() >= listing]
    if tf is Timeframe.D1:
        return [c for c in done if c.start.date() > listing]
    peak = _peak_start(candles, listing)
    # Without a listing-day candle the start is not known: do not guess that chart.
    return [] if peak is None else [c for c in done if c.start > peak]


def _not_started(symbol: str, listing: date, candles: CandleSet) -> list[str]:
    """A line for the intraday charts that have candles, but none of the listing day."""
    charts = [
        tf.value for tf in (Timeframe.M15, Timeframe.H1)
        if candles[tf] and _peak_start(candles[tf], listing) is None
    ]
    if not charts:
        return []
    return [
        f"{symbol}: no listing-day candles in the {' and '.join(charts)} data, so no signal is "
        "given from it."
    ]


def _read_chart(
    candles: list[Candle],
    tf: Timeframe,
    high: Decimal,
    listing: date,
    calendar: TradingCalendar,
    told: list[Event] | None = None,
) -> tuple[datetime | None, Breakout | None, bool]:
    """(setup completed at, breakout, finished) for one chart, in the order it was backtested.

    The first close above the high decides the chart. If the setup was not
    ready by then, the chart is finished and returns (None, None, True).
    What happened on the way is added to `told`; it decides nothing.
    """
    fall_line = _above(high, -SETUP_FALL_PCT)
    # A 1-hour candle counts 60 minutes, including the short 15:15 one.
    minutes_each = 15 if tf is Timeframe.M15 else 60
    minutes = 0
    seen = 0
    lowest: Decimal | None = None
    done_at: datetime | None = None
    told = [] if told is None else told
    fell: datetime | None = None  # the first candle with a low at or below the line
    lowest_at: datetime | None = None

    def answer(setup: datetime | None, breakout: Breakout | None, finished: bool) -> tuple:
        if lowest is not None:
            told.append(Event(
                "low" if fell is None else "fell", (fell or lowest_at).date(), tf, fell,
                price=lowest, level=fall_line, at=lowest_at))
        if setup is not None:
            told.append(Event("ready", setup.date(), tf, at=setup))
        return setup, breakout, finished

    days: dict[date, int] = {}  # counted once for each date: a chart can have 1,500 candles
    for c in _search_range(candles, tf, listing):
        on = c.start.date()
        day = days.get(on) or days.setdefault(on, calendar.day_number(listing, on))
        if day > LAST_BREAKOUT_DAY:
            break
        minutes += minutes_each
        if tf is Timeframe.D1:
            long_enough = seen >= SETUP_MIN_DAILY_CANDLES
        else:
            # The breakout candle's own time counts towards the 2 hours.
            long_enough = timedelta(minutes=minutes) >= SETUP_MIN_INTRADAY
        if c.close_known and c.close > high and day >= FIRST_BREAKOUT_DAY:
            # The breakout candle's own low does not count towards the 3% fall.
            if not long_enough or lowest is None or lowest > fall_line:
                if lowest is None or lowest > fall_line:
                    why = f"before price had fallen {SETUP_FALL_PCT}%"
                elif tf is Timeframe.D1:
                    why = "before a full day had passed"
                else:
                    why = f"before {SETUP_MIN_INTRADAY // timedelta(hours=1)} hours had passed"
                told.append(Event("finished", on, tf, c.start, price=c.close, text=why))
                return answer(None, None, True)
            if c.close > c.open and c.open_known:  # green, and its real open is known
                told.append(Event(
                    "breakout", on, tf, c.start, price=c.close, at=c.end, text=str(day),
                    exact=timedelta(minutes=minutes) == SETUP_MIN_INTRADAY))
                return answer(
                    done_at or c.start, Breakout(tf, c.start, c.end, c.open, c.close), False)
            if c.close <= c.open:
                told.append(Event(
                    "red", on, tf, c.start, price=c.close,
                    text="flat" if c.close == c.open else ""))
        seen += 1
        if lowest is None or c.low < lowest:
            lowest, lowest_at = c.low, c.start
        if fell is None and c.low <= fall_line:
            fell = c.start
        if tf is Timeframe.D1:
            ready = seen >= SETUP_MIN_DAILY_CANDLES
        else:
            ready = timedelta(minutes=minutes + minutes_each) >= SETUP_MIN_INTRADAY
        if done_at is None and ready and lowest <= fall_line:
            done_at = c.end
    return answer(done_at, None, False)


def _listed(candles: CandleSet, listing: date, high: Decimal) -> Event:
    """The listing day, with the first intraday candle that reached its high."""
    for tf in (Timeframe.M15, Timeframe.H1):
        for c in candles[tf]:
            if c.complete and not c.built and c.start.date() == listing and c.high >= high:
                return Event("listed", listing, tf, c.start, price=high)
    return Event("listed", listing, price=high)


def _story(
    candles: CandleSet, listing: date, high: Decimal, per_chart: dict[Timeframe, list[Event]],
    chosen: Timeframe | None, breakouts: list[Breakout],
) -> list[Event]:
    """How it came to the entry. The fall and the setup are told for one chart only."""
    searched = {tf: _search_range(candles[tf], tf, listing) for tf in Timeframe}
    with_candles = [tf for tf in Timeframe if searched[tf]]
    chosen = breakouts[0].timeframe if breakouts else chosen
    if chosen is None and with_candles:
        # A finished chart is read no further, so it would tell an old story.
        counting = [
            tf for tf in with_candles if all(e.kind != "finished" for e in per_chart[tf])]
        chosen = (counting or with_candles)[0]
    told = [_listed(candles, listing, high)]
    if not breakouts and with_candles:  # for "Lowest so far": of every candle at hand
        lowest = min((c for tf in with_candles for c in searched[tf]), key=lambda c: c.low)
        told.append(Event("lowest", lowest.start.date(), price=lowest.low, at=lowest.start))
    for tf, events in per_chart.items():
        for event in events:
            if event.kind in ("fell", "ready", "low"):
                if tf is chosen:
                    told.append(event)
            elif not breakouts:
                told.append(event)
            elif candle_end(event.start, tf) <= breakouts[0].end and (
                event.kind != "breakout" or tf is chosen
            ):
                told.append(event)
    return told


def _candles_missing(
    candles: list[Candle],
    trigger: Breakout,
    listing: date,
    calendar: TradingCalendar,
    untraded: set[tuple[Timeframe, datetime]],
) -> bool:
    """True if the trigger chart has a hole between the start of the search and the breakout."""
    tf = trigger.timeframe
    after = session_close(listing) if tf is Timeframe.D1 else _peak_start(candles, listing)
    if after is None:
        return True  # no listing-day candles on this chart
    by_start = {c.start: c for c in candles}
    day = listing
    while day <= trigger.start.date():
        if calendar.is_regular_day(day):  # nobody knows how long a special session lasted
            for start in session_starts(day, tf):
                if after < start <= trigger.start and (tf, start) not in untraded:
                    candle = by_start.get(start)
                    if candle is None or candle.parts_missing:
                        return True
        day += timedelta(days=1)
    return False


def _wrong_listing_date(symbol: str, listing: date, candles: CandleSet) -> list[str]:
    """A line if the first candle is not from the listing date, which was then typed wrongly."""
    first = min((c.start.date() for chart in candles.values() for c in chart), default=listing)
    if first == listing:
        return []
    return [
        f"{symbol}: its first candle is from {first:%d %b %Y}, "
        f"{'before' if first < listing else 'after'} its listing date "
        f"{listing:%d %b %Y}. Check listing_date in companies.csv."
    ]


def _holes(
    symbol: str,
    listing: date,
    candles: CandleSet,
    calendar: TradingCalendar,
    until: datetime,
    untraded: set[tuple[Timeframe, datetime]],
    breakout_end: datetime | None = None,
) -> list[str]:
    """A line for each supplied chart with candles missing up to `until`.

    With `breakout_end` only those after the breakout: they cannot change it, but they can hide
    the entry or a stop that was hit.

    A hole on any chart can hide an earlier breakout, not only one on the trigger chart.
    Days without a single candle on any chart are reported by _data_problems. Special sessions
    are left out, because nobody knows how long they lasted.
    """
    dates = sorted({c.start.date() for chart in candles.values() for c in chart})
    problems = []
    for tf in Timeframe:
        if all(c.built for c in candles[tf]):
            continue
        whole = {c.start for c in candles[tf] if not c.parts_missing}
        missing = [
            start
            for day in dates
            if day >= listing and calendar.is_regular_day(day)
            for start in session_starts(day, tf)
            if start not in whole and (tf, start) not in untraded and candle_end(start, tf) <= until
            and (day > listing or candle_end(start, tf).time() > LISTING_TRADE_START)
            and (breakout_end is None or start >= breakout_end)
        ]
        if missing:
            where, risk = (
                ("", "An earlier breakout may be hidden.") if breakout_end is None
                else (" after the breakout", "A stop that was hit may not be shown.")
            )
            problems.append(
                f"{symbol}: {len(missing)} candle(s) missing in the {tf.value} data{where}, first "
                f"{missing[0]:%d %b %Y %H:%M}. {risk}"
            )
    return problems


def missing_since_breakout(
    match: Match, candles: CandleSet, calendar: TradingCalendar, now: datetime,
    untraded: set[tuple[Timeframe, datetime]] = frozenset(),
) -> list[str]:
    """For the live scan: a line for each chart with candles missing after the breakout."""
    if not match.breakouts:
        return []
    return _holes(
        match.company.symbol, match.company.listing_date, candles, calendar, now - LATE_FEED,
        untraded, match.breakouts[0].end,
    )


def _empty_days(
    symbol: str, listing: date, candles: CandleSet, calendar: TradingCalendar, last: date
) -> list[str]:
    """A line for each trading day up to `last` without a candle on any chart."""
    dates = {c.start.date() for chart in candles.values() for c in chart}
    days = (listing + timedelta(days=i) for i in range((last - listing).days + 1))
    return [
        f"{symbol}: no candles for {day:%d %b %Y}, counted as a trading day. "
        "If NSE was closed, add it to nse_holidays.csv."
        for day in days
        if calendar.is_trading_day(day) and day not in dates
    ]


def _days_in_doubt(
    symbol: str,
    listing: date,
    candles: CandleSet,
    calendar: TradingCalendar,
    now: datetime,
    last_shown: int,
) -> list[str]:
    """After trading day `last_shown`: the empty days, while that day may not really be over.

    A closure missing from nse_holidays.csv makes it end a day too early, which would
    hide a signal on its buying day.
    """
    dates = [c.start.date() for chart in candles.values() for c in chart]
    if not dates:
        return []
    lines = _empty_days(symbol, listing, candles, calendar, max(dates))
    real_last = calendar.nth_day(listing, last_shown + len(lines))
    return lines if now <= session_close(real_last) else []


def _intraday(candles: CandleSet, day: date) -> list[Candle]:
    """The completed 15-minute and 1-hour candles of one day."""
    return [
        c
        for tf in (Timeframe.M15, Timeframe.H1)
        for c in candles[tf]
        if c.complete and c.start.date() == day
    ]


def _doubtful_high(symbol: str, listing: date, candles: CandleSet, high: Decimal) -> list[str]:
    """A line if the listing-day high does not fit the intraday candles of that day."""
    top = max((c.high for c in _intraday(candles, listing)), default=high)
    if top <= high <= _above(top, MAX_HIGH_GAP_PCT):
        return []
    return [
        f"{symbol}: the listing-day high is {high:,}, but the highest intraday candle that day "
        f"is {top:,}. Check both, because every price here depends on it."
    ]


def _outside(candles: list[Candle], whole: Candle) -> bool:
    """True if these shorter candles go clearly beyond the range of the longer one."""
    return (
        max(c.high for c in candles) > _above(whole.high, MAX_RANGE_GAP_PCT)
        or min(c.low for c in candles) < _above(whole.low, -MAX_RANGE_GAP_PCT)
    )


def _unfinished_days(
    symbol: str, listing: date, candles: CandleSet, until: datetime
) -> list[str]:
    """A line for each daily candle that does not cover that day's intraday prices.

    A daily candle saved during the session looks like this, and its close is then wrong.
    """
    lines = []
    for daily in candles[Timeframe.D1]:
        day = daily.start.date()
        intraday = _intraday(candles, day)
        if day == listing:
            # Only the low, without the auction. _doubtful_high checks the high.
            lows = [c.low for c in intraday if c.start.time() >= LISTING_TRADE_START]
            doubtful = bool(lows) and min(lows) < _above(daily.low, -MAX_RANGE_GAP_PCT)
        else:
            doubtful = bool(intraday) and _outside(intraday, daily)
        if doubtful and daily.end <= until:
            lines.append(
                f"{symbol}: the daily candle of {day:%d %b %Y} does not cover that day's "
                "intraday prices. It may have been saved before the close, so replace it."
            )
    return lines


def _doubtful_hours(symbol: str, candles: CandleSet, until: datetime) -> list[str]:
    """A line if supplied 1-hour candles do not match their 15-minute ones."""
    doubtful = []
    for hour in candles[Timeframe.H1]:
        if hour.built or hour.end > until:
            continue
        parts = [c for c in candles[Timeframe.M15] if hour.start <= c.start < hour.end]
        if not parts:
            continue
        close = parts[-1].close if parts[-1].end == hour.end else hour.close
        if _outside(parts, hour) or abs(close - hour.close) * 100 > MAX_RANGE_GAP_PCT * hour.close:
            doubtful.append(hour.start)
    if not doubtful:
        return []
    return [
        f"{symbol}: {len(doubtful)} 1-hour candle(s) do not match the 15-minute ones, first "
        f"{doubtful[0]:%d %b %Y %H:%M}. One may have been saved before it finished, so replace both."
    ]


def _data_problems(
    symbol: str,
    listing: date,
    candles: CandleSet,
    data_through: datetime,
    calendar: TradingCalendar,
    now: datetime,
) -> list[str]:
    problems = []
    today = now.date()
    behind = data_through < session_close(calendar.previous_trading_day(today))
    intraday = [tf for tf in (Timeframe.M15, Timeframe.H1) if candles[tf]]
    if intraday and calendar.is_trading_day(today):
        # The last candle of the shortest chart that should have arrived by now.
        due = [
            candle_end(start, intraday[0])
            for start in session_starts(today, intraday[0])
            if candle_end(start, intraday[0]) + LATE_FEED < now
        ]
        behind = behind or bool(due and data_through < due[-1])
    if behind:
        problems.append(
            f"{symbol}: data is behind, last candle ends {data_through:%d %b %Y %H:%M}."
        )
    dates = {c.start.date() for chart in candles.values() for c in chart}
    return problems + _empty_days(symbol, listing, candles, calendar, max(dates))


def find_match(
    company: Company,
    candles: CandleSet,
    calendar: TradingCalendar,
    now: datetime,
    untraded: set[tuple[Timeframe, datetime]] = frozenset(),
) -> tuple[Match | None, list[str]]:
    match, problems, _, _ = _judge(company, candles, calendar, now, untraded)
    return match, problems


def story(
    company: Company,
    candles: CandleSet,
    calendar: TradingCalendar,
    now: datetime,
    untraded: set[tuple[Timeframe, datetime]] = frozenset(),
) -> tuple[Event, ...]:
    """The events of `Match.story`, also for a company without a match."""
    told: list[Event] = []
    _judge(company, candles, calendar, now, untraded, told)
    return tuple(told)


def ended(
    company: Company,
    candles: CandleSet,
    calendar: TradingCalendar,
    now: datetime,
    untraded: set[tuple[Timeframe, datetime]] = frozenset(),
    sure: bool = False,
) -> str:
    """Why this company is of no more interest, or "" while it still is.

    With `sure`, also "" if other candles could change that: the live scan then asks for them.
    """
    _, _, text, sound = _judge(company, candles, calendar, now, untraded)
    return text if sound or not sure else ""


def _judge(
    company: Company,
    candles: CandleSet,
    calendar: TradingCalendar,
    now: datetime,
    untraded: set[tuple[Timeframe, datetime]],
    told: list[Event] | None = None,
) -> tuple[Match | None, list[str], str, bool]:
    """(match, problems, why it is finished or "", whether that can be relied on).

    The events of the entry are added to `told`.
    """
    symbol = company.symbol
    listing = company.listing_date

    if is_excluded(company):
        return None, [], "", True

    missing = [
        label
        for label, value in (
            ("listing date", listing),
            ("board", company.board),
        )
        if value is None
    ]
    if missing:
        line = f"{symbol}: not checked, missing or invalid {', '.join(missing)}."
        return None, [line], "", True
    if not calendar.is_trading_day(listing):
        line = f"{symbol}: not checked, listing date {listing:%d %b %Y} is not a trading day."
        return None, [line], "", True

    wrong_date = _wrong_listing_date(symbol, listing, candles)
    if wrong_date:
        return None, wrong_date, "", True  # the high, so every price, would be from the wrong day
    if now < session_close(listing):
        return None, [], "", True
    # After the last day on which anything of this company can be shown.
    last_day = LAST_BREAKOUT_DAY + SHOWN_DAYS
    past_last = now > session_close(calendar.nth_day(listing, last_day))
    over_text = f"Past day {last_day}, no longer shown"

    high, notes = _listing_day_high(candles, listing)
    if high is None:
        if past_last:
            doubt = _days_in_doubt(symbol, listing, candles, calendar, now, last_day)
            return None, doubt, "" if doubt else over_text, True
        return None, [
            f"{symbol}: not checked, candles are missing on the listing day {listing:%d %b %Y}, "
            "so its high is not certain. Add the daily candle."
        ], "", True
    supplied = candles
    candles = _without_auction_noise(candles, listing)

    data_through = max(
        [c.end for chart in candles.values() for c in chart if c.complete]
        # A share that is locked at its circuit has no trades, but its data is not behind.
        + [end for tf, start in untraded if (end := candle_end(start, tf)) <= now]
    )
    problems = _data_problems(symbol, listing, candles, data_through, calendar, now)
    problems += _not_started(symbol, listing, candles)
    faults = _doubtful_high(symbol, listing, supplied, high)  # they can change what was found

    ranges: dict[Timeframe, list[Candle]] = {}
    setups: dict[Timeframe, datetime] = {}
    breakouts: list[Breakout] = []
    closed_early = 0
    per_chart: dict[Timeframe, list[Event]] = {}
    for tf in Timeframe:
        ranges[tf] = _search_range(candles[tf], tf, listing)
        done_at, breakout, finished = _read_chart(
            candles[tf], tf, high, listing, calendar, per_chart.setdefault(tf, []))
        closed_early += finished
        if done_at is None:
            continue
        setups[tf] = done_at
        if breakout is not None:
            breakouts.append(breakout)
    # Stable sorts: among equal times the shorter timeframe stays first.
    breakouts.sort(key=lambda b: b.end)

    last_breakout_day = calendar.nth_day(listing, LAST_BREAKOUT_DAY)
    searched_until = breakouts[0].end if breakouts else session_close(last_breakout_day)
    faults += _holes(
        symbol, listing, supplied, calendar, min(searched_until, now - LATE_FEED), untraded
    )
    faults += _unfinished_days(symbol, listing, supplied, min(searched_until, now))
    faults += _doubtful_hours(symbol, supplied, min(searched_until, now))
    problems += faults
    newest_day = max(c.start.date() for chart in candles.values() for c in chart)
    if breakouts:
        setup_tf = breakouts[0].timeframe
    elif setups and now < session_close(last_breakout_day):
        setup_tf = min(setups, key=lambda tf: setups[tf])
    else:
        if told is not None:
            told += _story(candles, listing, high, per_chart, None, [])
        text = ""
        if (
            closed_early == len(Timeframe)  # so none of them is empty either
            and not faults
            and not _empty_days(symbol, listing, candles, calendar, newest_day)
        ):
            text = "Finished, broke out before the setup was ready"
        elif (
            now > session_close(last_breakout_day) + LATE_FEED  # its daily candle comes later
            and newest_day >= last_breakout_day
            and not faults
            and not _days_in_doubt(symbol, listing, candles, calendar, now, LAST_BREAKOUT_DAY)
        ):
            text = f"No breakout in {LAST_BREAKOUT_DAY} days"
        if past_last:
            problems = _days_in_doubt(symbol, listing, candles, calendar, now, last_day)
            text = "" if problems else text or over_text
        return None, problems, text, True

    state = State.SETUP_FORMED
    buy_low = buy_high = stop_loss = None
    entry_expected_at = entry_at = entry_price = None
    raise_triggers = raised_stop = target_25 = target_50 = None
    stop_hit_at = skip_reason = None
    fall_candles = ranges[setup_tf]

    if breakouts:
        trigger = breakouts[0]
        fall_candles = [c for c in fall_candles if c.end <= trigger.end]
        state = State.BREAKOUT_CLOSED
        buy_low = _round(high)
        buy_high = _round(_above(high, MAX_ENTRY_ABOVE_PCT))
        stop_loss = _round(_above(high, -STOP_BELOW_PCT))
        if trigger.end < session_close(trigger.end.date()):
            entry_expected_at = trigger.end
        else:
            entry_expected_at = session_open(calendar.next_trading_day(trigger.end.date()))

        if _candles_missing(candles[trigger.timeframe], trigger, listing, calendar, untraded):
            notes.append(GAP_NOTE)

        # Only the exact next candle gives the entry. The trigger chart is preferred,
        # then the shorter timeframe. Built candles add nothing to the 15-minute ones.
        charts = sorted(Timeframe, key=lambda tf: tf is not trigger.timeframe)
        entry_candles = [
            c for tf in charts for c in candles[tf]
            if c.start == entry_expected_at and not c.built
        ]
        if not entry_candles:
            if now >= entry_expected_at + ENTRY_WAIT:
                state = State.ENTRY_UNKNOWN
        else:
            entry_at = entry_expected_at
            entry_price = _round(entry_candles[0].open)
            if entry_candles[0].open > _above(high, MAX_ENTRY_ABOVE_PCT):
                over = _round((entry_price - high) / high * 100)
                skip_reason = (
                    f"the next open, {entry_price:,}, was {over}% above the listing-day high. "
                    f"The limit is {MAX_ENTRY_ABOVE_PCT}%."
                )
            elif entry_price <= stop_loss:
                skip_reason = f"the next open, {entry_price:,}, was at or below the stop loss."
            state = State.SIGNAL if skip_reason is None else State.SKIPPED

        if state is State.SIGNAL:
            raise_triggers = tuple(
                _round(_above(entry_price, plan.raise_at_pct)) for plan in EXIT_PLANS)
            raised_stop = _round(_above(entry_price, RAISED_STOP_PCT))
            target_25 = _round(_above(entry_price, FIRST_TARGET_PCT))
            target_50 = _round(_above(entry_price, SECOND_TARGET_PCT))
            if entry_price < high:
                notes.append(BELOW_RANGE_NOTE)
            # A forming candle shows only its open, so it cannot be judged yet.
            if any(c.complete and c.high == c.low for c in entry_candles):
                notes.append(ONE_PRICE_NOTE)
            stop_hit_at = min(
                (
                    c.end
                    for chart in candles.values()
                    for c in chart
                    if c.complete and c.start >= entry_at and c.low <= stop_loss
                ),
                default=None,
            )

    events = _story(candles, listing, high, per_chart, setup_tf, breakouts)
    if state is State.SKIPPED:
        events.append(Event(
            "skipped", entry_at.date(), price=entry_price, at=entry_at, text=skip_reason))
    elif state is State.ENTRY_UNKNOWN:
        events.append(Event("unknown", entry_expected_at.date(), at=entry_expected_at))
    if told is not None:
        told += events

    breakout_day = shown_until = None
    if breakouts:
        broke_on = breakouts[0].start.date()
        breakout_day = calendar.day_number(listing, broke_on)
        shown_until = calendar.nth_day(listing, breakout_day + SHOWN_DAYS)
        if now > session_close(shown_until):
            doubt = _days_in_doubt(
                symbol, listing, candles, calendar, now, breakout_day + SHOWN_DAYS
            )
            how = "Skipped after" if state is State.SKIPPED else "Breakout on"
            text = f"{how} day {breakout_day} ({broke_on:%d %b %Y}), no longer shown"
            # Sure only with the candles up to the last shown day, and no fault before the breakout.
            holed = faults or _empty_days(symbol, listing, candles, calendar, broke_on)
            sound = past_last or (not holed and newest_day >= shown_until)
            return None, doubt, "" if doubt else text, sound

    # The shorter chart wins a tie. A built hour without its last candle has no true close.
    newest = max(
        (c for tf in Timeframe for c in candles[tf] if c.complete and c.close_known),
        key=lambda c: c.end,
    )
    lowest = min(c.low for c in fall_candles)
    match = Match(
        company=company,
        strategy=NAME,
        state=state,
        listing_day_high=high,
        trading_day=calendar.day_number(listing, now.date()),
        last_breakout_day=last_breakout_day,
        setup_timeframe=setup_tf,
        setup_done_at=setups[setup_tf],
        deepest_fall_pct=_round((high - lowest) / high * 100),
        data_through=data_through,
        breakouts=breakouts,
        buy_low=buy_low,
        buy_high=buy_high,
        stop_loss=stop_loss,
        entry_expected_at=entry_expected_at,
        entry_at=entry_at,
        entry_price=entry_price,
        raise_triggers=raise_triggers,
        raised_stop=raised_stop,
        target_25=target_25,
        target_50=target_50,
        stop_hit_at=stop_hit_at,
        skip_reason=skip_reason,
        notes=notes,
        breakout_day=breakout_day,
        shown_until=shown_until,
        last_price=newest.close,
        last_price_at=newest.end,
        below_high_pct=_round((high - newest.close) / high * 100),
        story=tuple(e for e in events if e.kind not in ("low", "lowest")),
    )
    return match, problems, "", True
