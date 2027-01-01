"""The backtest of a strategy on INDmoney history, and the background run that makes it.

Entries are the strategy's own find_match, exits follow its EXIT_PLANS. All texts for the page
are made here.
"""

from __future__ import annotations

import csv
import io
import re
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from types import ModuleType

from scanner import history, ipos, report
from scanner.activity import (
    Bought,
    Details,
    Held,
    dump_event,
    in_parts,
    load_event,
    with_times,
)
from scanner.feed import HISTORY_FILE, FeedDown, load_companies
from scanner.history import HistoryFeed
from scanner.ipos import IpoBook
from scanner.market import (
    CandleSet,
    Company,
    Event,
    ExitPlan,
    Match,
    State,
    Steps,
    Timeframe,
    TradingCalendar,
    build_candle_set,
    session_close,
    session_open,
)
from scanner.report import Inputs, money, when

FOLDER = "backtest"  # in the data folder
COSTS_PCT = Decimal("0.5")
QIB_LINE = Decimal("50")  # splits the result for the reader, it rules nobody out
SOLD_OUT = Decimal("0.0001")  # a share this small is what rounding left of a third
JUMP_DOWN, JUMP_UP = Decimal("0.75"), Decimal("1.35")  # open over the close before it
FAILURES_IN_A_ROW = 5
FAILED_SHARE = 10  # per cent of the companies; more failures say nothing about the strategy
LAKH_PER_TRADE = 100  # percentages added up, divided by this, are lakhs gained on 1 lakh each


@dataclass(frozen=True)
class Sale:
    day: date
    price: Decimal  # not rounded
    share: Decimal  # of the position
    reason: str


@dataclass(frozen=True)
class Position:
    """A trade after the last daily candle that was read."""

    sales: tuple[Sale, ...]
    highest: Decimal
    highest_on: date | None  # the first day that made it
    stop: Decimal  # in force from the next candle on
    raised: bool
    pending: str | None  # the reason to sell at the next open
    targets: tuple[tuple[Decimal, Decimal], ...]  # not reached yet, as in the plan
    held: int  # index of the last candle, buy day = 0; -1 without a candle
    last_day: date | None
    last_close: Decimal


@dataclass(frozen=True)
class Exit:
    reason: str  # "stop", "raised stop", "targets", "15% trail" (the plan's), "time limit", "open"
    day: date | None  # None while open
    days: int  # calendar days from the buy day to the exit, or to the last daily candle
    return_pct: Decimal  # after costs, not rounded
    state: Position | None = None
    events: tuple[Event, ...] = ()  # what happened, oldest first; they decide nothing


@dataclass(frozen=True)
class Trade:
    match: Match
    exits: list[Exit]  # one for each plan
    note: str = ""


def simulate(plan: ExitPlan, match: Match, raw: CandleSet, steps: Steps = ()) -> Exit:
    """Sell what `match` bought by the rules of `plan`, on the daily candles from the buy day.

    With `steps` the stop moves up at the per cent that was in force on the candle's day.
    """
    buy, stop = match.entry_price, match.stop_loss
    bought_on = match.entry_at.date()
    left, got, highest = Decimal(1), Decimal(0), Decimal(0)
    targets = list(plan.targets)
    raised = False
    pending = None  # the reason to sell at the next open
    reason, sold_on, last_close, days = "open", None, buy, 0
    sales: list[Sale] = []  # only a record of what the loop does
    highest_on, held, last_day = None, -1, None
    events: list[Event] = []  # only a record, like `sales`

    def above(pct: Decimal) -> Decimal:
        return buy * (100 + pct) / 100

    candles = [c for c in raw[Timeframe.D1] if c.start.date() >= bought_on]
    for number, candle in enumerate(candles):
        day = candle.start.date()
        opened, high, low = candle.open, candle.high, candle.low
        if day == bought_on:
            opened = buy
            if match.entry_at != session_open(day):
                # What the price did before the buy does not count.
                for tf in (Timeframe.M15, Timeframe.H1):
                    after = [
                        c for c in raw[tf] if c.start.date() == day and c.start >= match.entry_at
                    ]
                    if after:
                        high, low = max(c.high for c in after), min(c.low for c in after)
                        break
        last_close, days = candle.close, (day - bought_on).days
        held, last_day = number, day

        if candle.high != candle.low:  # else locked at the circuit: nothing can be sold
            sold_as = None
            if pending:
                got, sold_as = got + left * opened, pending
                sales.append(Sale(day, opened, left, sold_as))
                events.append(Event(
                    "sale", day, price=opened, high=high, low=low, at_open=True, text=sold_as))
            elif low <= stop:
                got, sold_as = got + left * min(stop, opened), "raised stop" if raised else "stop"
                sales.append(Sale(day, min(stop, opened), left, sold_as))
                events.append(Event(
                    "sale", day, price=min(stop, opened), level=stop, high=high, low=low,
                    at_open=opened <= stop, both=any(high >= above(g) for g, _ in targets),
                    text=sold_as))
            else:
                for gain, share in list(targets):
                    goal = above(gain)
                    if high >= goal:
                        part = min(share, left)
                        got, left = got + part * max(opened, goal), left - part
                        targets.remove((gain, share))
                        sales.append(Sale(day, max(opened, goal), part, f"+{gain}%"))
                        events.append(Event(
                            "sale", day, price=max(opened, goal), level=goal, high=high, low=low,
                            at_open=opened >= goal, text=f"+{gain}%"))
                if left <= SOLD_OUT:
                    sold_as = "targets"
            if sold_as:
                left, reason, sold_on = Decimal(0), sold_as, day
                break
        else:
            events.append(Event("locked", day, price=candle.close, text=pending or ""))

        was_due = pending
        if high > highest:
            highest_on = day
            events.append(Event(
                "high", day, price=high, level=high * (100 - plan.trail_pct) / 100))
        highest = max(highest, high)
        raise_at = plan.raise_at_pct
        for since, pct in steps:
            if since is None or since <= day:
                raise_at = pct
        if not raised and highest >= above(raise_at):
            raised = True
            before = stop
            stop = max(stop, above(plan.raised_stop_pct).quantize(Decimal("0.01"), "ROUND_HALF_UP"))
            events.append(Event(
                "raise", day, price=above(raise_at), level=stop, before=before, high=high,
                low=low))
            if candle.close <= stop:
                pending = "raised stop"
        if not pending and candle.close < highest * (100 - plan.trail_pct) / 100:
            pending = f"{plan.trail_pct}% trail"
        if not pending and plan.max_days is not None and number >= plan.max_days:
            pending = "time limit"
        if pending and not was_due:
            level = {"raised stop": stop, "time limit": None}.get(
                pending, highest * (100 - plan.trail_pct) / 100)
            events.append(Event("due", day, price=candle.close, level=level, text=pending))

    return_pct = (got + left * last_close) / buy * 100 - 100 - COSTS_PCT
    state = Position(
        tuple(sales), highest, highest_on, stop, raised, pending, tuple(targets), held, last_day,
        last_close,
    )
    return Exit(reason, sold_on, days, return_pct, state, tuple(events))


def _outside(close: Decimal, opened: Decimal) -> bool:
    return not close * JUMP_DOWN <= opened <= close * JUMP_UP


def _jump(
    match: Match, exits: list[Exit], daily: list,
    jumped: Callable[[Decimal, Decimal], bool] = _outside,
) -> str:
    """A note on the first overnight jump while the trade was held: a split would distort it."""
    bought_on = match.entry_at.date()
    until = max(e.day or date.max for e in exits)
    for before, candle in zip(daily, daily[1:]):
        day = candle.start.date()
        if bought_on < day <= until and jumped(before.close, candle.open):
            change = (candle.open / before.close - 1) * 100
            return f"Price jumped {change:+.0f}% overnight on {day:%d %b %Y}. A split? Check it."
    return ""


def _gaps(match: Match, exits: list[Exit], daily: list, calendar: TradingCalendar,
          yesterday: date) -> str:
    """A note on trading days without a daily candle while the trade was held."""
    until = max(e.day or yesterday for e in exits)
    dates = {candle.start.date() for candle in daily}
    day = match.entry_at.date()
    missing = []
    while day <= until:
        if calendar.is_trading_day(day) and day not in dates:
            missing.append(day)
        day += timedelta(days=1)
    if not missing:
        return ""
    return (
        f"{len(missing)} daily candle(s) missing while held, first {missing[0]:%d %b %Y}. "
        "The exit may be wrong."
    )


def universe(
    history_file: Path, strategy: ModuleType, book: IpoBook, today: date
) -> tuple[list[Company], list[str]]:
    """(companies to test by listing date, problem lines of the history file)."""
    listed, problems = load_companies(history_file)
    if not listed:
        raise FeedDown(f"{history_file.name} gives no company. {' '.join(problems)}".strip())
    found = {company.symbol: company for company in listed}
    for ipo in book.ipos:
        if (
            ipo.board == "mainboard" and not ipos.is_trust(ipo) and ipo.nse_symbol
            and ipo.nse_listing_date
        ):
            known = found.get(ipo.nse_symbol)
            qib = ipos.final_qib(ipo)
            if known is None:
                found[ipo.nse_symbol] = Company(
                    ipo.nse_symbol, ipo.name, ipo.nse_listing_date, ipo.board, qib)
            elif known.qib is None:
                found[ipo.nse_symbol] = replace(known, qib=qib)
    wanted = [
        company for company in found.values()
        if not strategy.is_excluded(company)
        and (company.listing_date is None or company.listing_date < today)
    ]
    wanted.sort(key=lambda c: (c.listing_date or date.max, c.symbol))
    return wanted, problems


def _last_day(strategy: ModuleType) -> int:
    """The trading day whose close is looked at: a last counted breakout is bought on it."""
    return strategy.MAIN_WINDOW_LAST_DAY + 1


def _charts(
    feed: HistoryFeed, company: Company, calendar: TradingCalendar, shown: int, yesterday: date
) -> CandleSet:
    window = calendar.nth_day(company.listing_date, shown)
    for _ in range(2):
        rescaled = feed.rescaled
        raw = {
            tf: feed.chart(company, tf, yesterday if tf is Timeframe.D1 else window)
            # The daily chart first, so that after a rescaling the others are fetched anew too.
            for tf in (Timeframe.D1, Timeframe.M15, Timeframe.H1)
        }
        if feed.rescaled == rescaled:
            break  # else read all three again, so that they are on the same scale
    traded = {c.start.date() for tf in (Timeframe.M15, Timeframe.H1) for c in raw[tf]}
    days = set(traded)
    if not raw[Timeframe.D1] and traded:
        # No daily chart at all, and the exits need the days after the window too. Where
        # INDmoney has a chart, its later gaps stay: NSE's prices may be on another scale.
        day = calendar.next_trading_day(window)
        while day <= yesterday:
            days.add(day)
            day = calendar.next_trading_day(day)
    raw[Timeframe.D1] = feed.add_missing_days(company.symbol, raw[Timeframe.D1], days)
    return raw


def _judge(
    strategy: ModuleType,
    company: Company,
    seen: CandleSet,
    raw: CandleSet,
    calendar: TradingCalendar,
    yesterday: date,
    notes: list[str],
    untraded: set[tuple[Timeframe, datetime]],
) -> tuple[Trade | None, str]:
    """(trade, why it could not be tested). `seen` gives the entry, `raw` the exits.

    What the strategy finds wrong with the candles is added to `notes`.
    """
    listing = company.listing_date
    if not raw[Timeframe.D1]:
        return None, "no daily candle"
    first = min(c.start.date() for chart in raw.values() for c in chart)
    if first != listing:
        return None, (
            f"its first candle is from {first:%d %b %Y}, not from its listing date "
            f"{listing:%d %b %Y}"
        )
    try:
        last_day = min(calendar.nth_day(listing, _last_day(strategy)), yesterday)
        now = session_close(last_day)
        candles = build_candle_set(seen, now, untraded)
        match, problems = strategy.find_match(company, candles, calendar, now, untraded)
        if report.unchecked(company.symbol, problems):
            line = next(line for line in problems if report.unchecked(company.symbol, [line]))
            return None, line.removeprefix(f"{company.symbol}: ")
        notes += problems
        if (
            match is None
            or match.state not in (State.SIGNAL, State.ENTRY_UNKNOWN)
            or match.breakout_day > strategy.MAIN_WINDOW_LAST_DAY  # not mixed in
        ):
            return None, ""
        if match.state is State.ENTRY_UNKNOWN:
            return None, f"entry price unknown, no candle for {when(match.entry_expected_at)}"
        bought_on = match.entry_at.date()
        if all(c.start.date() != bought_on for c in raw[Timeframe.D1]):
            return None, f"no daily candle on the buy day, {bought_on:%d %b %Y}"
        exits = [simulate(plan, match, raw) for plan in strategy.EXIT_PLANS]
        daily = raw[Timeframe.D1]
        remarks = (
            _jump(match, exits, daily), _gaps(match, exits, daily, calendar, yesterday),
            "The buy may be wrong, see DATA NOTES." if problems else "",
        )
        return Trade(match, exits, " ".join(filter(None, remarks))), ""
    except Exception as error:
        return None, f"{type(error).__name__}: {error}"


def _load_all(
    strategy: ModuleType, companies: list[Company], feed: HistoryFeed, weekdays: TradingCalendar,
    yesterday: date, progress: Callable[[str], None],
) -> tuple[list[tuple[Company, CandleSet]], list[str]]:
    """(the charts of each company, lines for those that could not be had). Raises FeedDown if
    too many could not."""
    loaded: list[tuple[Company, CandleSet]] = []
    untested: list[str] = []
    failures = failed = 0
    for done, company in enumerate(companies):
        progress(f"{done} of {len(companies)} companies, {feed.requests} requests sent.")
        if company.listing_date is None:
            untested.append(f"{company.symbol}: no listing date")
            continue
        try:
            raw = _charts(feed, company, weekdays, _last_day(strategy), yesterday)
        except ValueError as error:
            reason = str(error).split(". ")[0]  # the rest speaks of companies.csv
            untested.append(f"{company.symbol}: {reason}")
            failures += 1
            failed += 1
            if failures == FAILURES_IN_A_ROW:
                raise FeedDown(
                    f"{failures} companies in a row could not be fetched, last "
                    f"{company.symbol}: {reason}"
                ) from None
            continue
        failures = 0
        loaded.append((company, raw))

    if failed > max(FAILURES_IN_A_ROW, len(companies) * FAILED_SHARE / 100):
        raise FeedDown(
            f"{failed} of {len(companies)} companies could not be fetched, last {untested[-1]}"
        )
    return loaded, untested


# Figures and wording


def _percent(value: Decimal | None) -> str | None:
    return None if value is None else f"{value:+.2f}%"


def _mean(values: list) -> Decimal | None:
    return Decimal(sum(values)) / len(values) if values else None


def _win_rate(returns: list[Decimal]) -> str | None:
    wins = sum(1 for r in returns if r > 0)
    return f"{Decimal(wins * 100) / len(returns):.1f}%" if returns else None


def figures(exits: list[Exit]) -> list[tuple[str, str | None]]:
    """(label, value) rows for the trades of one plan."""
    returns = [e.return_pct for e in exits]
    wins = [r for r in returns if r > 0]
    losses = [r for r in returns if r <= 0]
    lost = -sum(losses)
    days = _mean([e.days for e in exits])
    return [
        ("Trades", str(len(exits))),
        ("Of these still open", str(sum(1 for e in exits if e.reason == "open"))),
        ("Win rate (return above 0)", _win_rate(returns)),
        ("Average return", _percent(_mean(returns))),
        ("Average win", _percent(_mean(wins))),
        ("Average loss (return 0 or below)", _percent(_mean(losses))),
        ("Best", _percent(max(returns, default=None))),
        ("Worst", _percent(min(returns, default=None))),
        ("Average without the best 3", _percent(_mean(sorted(returns)[:-3]))),
        ("Gained per 1 lost", f"{sum(wins) / lost:.2f}" if lost else None),
        ("Average days held", None if days is None else f"{days:.0f}"),
        ("Total with Rs 1 lakh in each trade",
         f"{sum(returns) / LAKH_PER_TRADE:+.2f} lakh on {len(exits)} lakh" if exits else None),
    ]


def _table(title: str, headings: list[str], numeric: list[int], rows: list[list]) -> dict:
    return {"title": title, "headings": headings, "numeric": numeric, "rows": rows}


def _split(
    title: str, first: str, plans: tuple[ExitPlan, ...], groups: list[tuple[str, list[Trade]]]
) -> dict:
    """Trades, then average return and win rate of each plan, for each group of trades."""
    headings = [first, "TRADES"]
    headings += [f"{plan.name} {what}" for plan in plans for what in ("average", "win rate")]
    rows = []
    for name, trades in groups:
        row = [name, str(len(trades))]
        for i in range(len(plans)):
            returns = [trade.exits[i].return_pct for trade in trades]
            row += [_percent(_mean(returns)), _win_rate(returns)]
        rows.append(row)
    return _table(title, headings, list(range(1, len(headings))), rows)


def _tables(plans: tuple[ExitPlan, ...], trades: list[Trade], without: list[Trade]) -> list[dict]:
    headings, columns = [""], []
    for label, group in (
        ("all charts (as the live scanner)", trades),
        ("without the 15-minute chart", without),
    ):
        for i, plan in enumerate(plans):
            headings.append(f"{label}\n{plan.name}")
            columns.append(figures([trade.exits[i] for trade in group]))
    rows = [[row[0][0], *(value for _, value in row)] for row in zip(*columns)]
    result = _table("RESULT", headings, list(range(1, len(headings))), rows)

    years = sorted({t.match.entry_at.year for t in trades})
    by_year = [(str(y), [t for t in trades if t.match.entry_at.year == y]) for y in years]
    by_chart = [
        (name, [t for t in trades if t.match.breakouts[0].timeframe is tf])
        for tf, name in report.CHART_NAMES.items()
    ]

    by_qib = [
        ("Above 50x", [t for t in trades if (q := t.match.company.qib) is not None and q > QIB_LINE]),
        ("50x or less",
         [t for t in trades if (q := t.match.company.qib) is not None and q <= QIB_LINE]),
        ("Not known", [t for t in trades if t.match.company.qib is None]),
    ]

    headings = ["SYMBOL", "QIB", "BOUGHT", "PRICE", "FIRST CHART", "STOP"]
    numeric = [1, 3, 5]
    for plan in plans:
        numeric.append(len(headings))
        headings += [f"{plan.name} RETURN", f"{plan.name} EXIT"]
    rows = []
    for trade in trades:
        match = trade.match
        row = [
            match.company.symbol, report.qib_text(match.company.qib), when(match.entry_at),
            money(match.entry_price),
            report.CHART_NAMES[match.breakouts[0].timeframe], money(match.stop_loss),
        ]
        for e in trade.exits:
            row += [_percent(e.return_pct),
                    "still open" if e.day is None else f"{e.reason}, {e.day:%d %b %Y}"]
        rows.append([*row, trade.note])
    return [
        result,
        _split("BY BUYING YEAR", "YEAR", plans, by_year),
        _split("BY FIRST CHART", "FIRST CHART", plans, by_chart),
        _split("BY QIB SUBSCRIPTION (SHOWN ONLY, NOT A RULE)", "QIB", plans,
               [group for group in by_qib if group[1]]),
        {**_table(f"TRADES ({len(trades)})", [*headings, "NOTE"], numeric, rows), "opens": True},
    ]


def _labels(trades: list[Trade], main_window: int) -> list[str]:
    lines = [
        f"Only breakouts in the main window, trading days 2 to {main_window}, are counted. "
        "Later ones are shown live, but not mixed in here.",
        f"Returns are after {COSTS_PCT}% costs and before tax.",
        "Open trades are valued at the last close, not sold.",
        "Past results do not promise future ones.",
        f"Small sample: {len(trades)} trades.",
        "Before about August 2024 only the daily chart exists, so results before and after are "
        "not alike.",
        "The rules were chosen on this same data, so expect less from new trades.",
    ]
    noted = sum(1 for trade in trades if trade.note)
    if noted:
        lines.append(f"Trades whose prices should be checked, see their notes: {noted}.")
    return lines


def _csv_text(plans: tuple[ExitPlan, ...], trades: list[Trade], without: list[Trade]) -> str:
    """Plain numbers, one row for each trade."""
    other = {t.match.company.symbol: t.match for t in without}
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\n")
    heading = ["symbol", "listing_date", "qib", "first_chart", "breakout_candle_start",
               "buy_time", "buy_price", "first_stop", "listing_day_high"]
    for plan in plans:
        prefix = plan.name.lower().replace(" ", "_")
        heading += [
            f"{prefix}_{name}"
            for name in ("return_pct", "exit", "exit_date", "days", "stop_moves_up_at")
        ]
    writer.writerow([*heading, "also_without_15m_chart", "note"])
    for trade in trades:
        match = trade.match
        company = match.company
        row = [
            company.symbol, company.listing_date,
            "" if company.qib is None else f"{company.qib:f}",
            match.breakouts[0].timeframe.value, f"{match.breakouts[0].start:%Y-%m-%d %H:%M}",
            f"{match.entry_at:%Y-%m-%d %H:%M}", match.entry_price, match.stop_loss,
            match.listing_day_high,
        ]
        for plan, e in zip(plans, trade.exits):
            moves_up = (match.entry_price * (100 + plan.raise_at_pct) / 100).quantize(
                Decimal("0.01"), "ROUND_HALF_UP")
            row += [f"{e.return_pct:.2f}", e.reason, e.day or "", e.days, moves_up]
        same = other.get(company.symbol)
        if same is None:
            also = "no"
        elif same.entry_at == match.entry_at:
            also = "same buy"
        else:
            also = f"{same.entry_at:%Y-%m-%d %H:%M} at {same.entry_price}"
        writer.writerow([*row, also, trade.note])
    return out.getvalue()


def _details(plans: tuple[ExitPlan, ...], trade: Trade, quarters: list) -> dict:
    """What is saved of a trade to say later what happened to it."""
    match, bought_at = trade.match, trade.match.entry_at
    holds = []
    for e in trade.exits:
        parts, left, gains = in_parts(e.state.sales, match.entry_price, e.day is not None)
        holds.append({
            "events": [dump_event(x) for x in with_times(e.events, [quarters], bought_at)],
            "day": None if e.day is None else e.day.isoformat(),
            "return_pct": str(e.return_pct), "held": e.state.held,
            "last_day": None if e.state.last_day is None else e.state.last_day.isoformat(),
            "parts": parts, "left": left, "gains": gains,
        })
    return {
        "name": match.company.name, "at": bought_at.isoformat(), "price": str(match.entry_price),
        "stop": str(match.stop_loss), "breakout_day": match.breakout_day,
        "chart": match.breakouts[0].timeframe.value,
        "start": match.breakouts[0].start.isoformat(),
        "story": [dump_event(x) for x in match.story], "plans": [p.name for p in plans],
        "holds": holds,
    }


RUN_AGAIN = "Run the backtest again to see what happened to its trades."


def _slug(strategy: ModuleType) -> str:
    return re.sub(r"[^a-z0-9]+", "-", strategy.NAME.lower()).strip("-")


def _rules(strategy: ModuleType) -> str:
    """What the figures depend on, so that a result made with other rules is not shown."""
    return repr(
        (getattr(strategy, "UNIVERSE", ""), strategy.MAIN_WINDOW_LAST_DAY, strategy.EXIT_PLANS,
         COSTS_PCT))


class Backtester:
    """Runs one backtest at a time in the background and keeps each strategy's last finished result."""

    def __init__(
        self,
        data_dir: Path | None,
        clock: Callable[[], datetime],
        history_file: Path = HISTORY_FILE,
        make_feed: Callable[[Path, datetime], HistoryFeed] = HistoryFeed,
    ) -> None:
        self._folder = None if data_dir is None else Path(data_dir) / FOLDER
        self._clock = clock
        self._history_file = Path(history_file)
        self._make_feed = make_feed
        self._lock = threading.Lock()  # held while a backtest runs
        self._running: tuple[int, str] | None = None  # (strategy number, progress)
        self._results: dict[str, dict] = {}  # by slug, each replaced whole
        self._errors: dict[str, str] = {}
        self.worker: threading.Thread | None = None
        if self._folder is not None:
            for strategy in report.STRATEGIES:
                if getattr(strategy, "EXIT_PLANS", None):
                    self._load(strategy)

    def _load(self, strategy: ModuleType) -> None:
        slug = _slug(strategy)
        path = self._folder / f"{slug}.json"
        try:
            saved = history.load(path)
            if saved is None and not path.exists():
                return
            if not isinstance(saved, dict) or not {"result", "csv", "csv_name"} <= saved.keys():
                raise ValueError
        except (OSError, ValueError):
            self._errors[slug] = f"The saved result in {path.name} cannot be read. Run it again."
            return
        if saved.get("rules") != _rules(strategy):
            self._errors[slug] = (
                "OLDER RULES, RUN AGAIN. The saved result was made with other rules, so it is not "
                "shown.")
            return
        self._results[slug] = saved

    def _status(self, number: int, strategy: ModuleType, ready: bool) -> tuple[str, bool]:
        """(text, whether a run can be started)."""
        running = self._running
        if not getattr(strategy, "EXIT_PLANS", None):
            return "No backtest is defined for this strategy.", False
        if self._folder is None:
            return "A backtest needs live INDmoney data. Start the scanner with --live --web.", False
        if running and running[0] == 0:  # the folder is borrowed
            return running[1], False
        if running:
            return (running[1] if running[0] == number else "Another backtest is running."), False
        if not ready:
            return "Wait for the first scan to finish.", False
        if _slug(strategy) not in self._results:
            if _slug(strategy) in self._errors:  # it says why there is none, so no second line
                return "", True
            return (
                "No backtest has been run yet. The first run takes a few minutes, later ones "
                "fetch only the missing days.", True
            )
        return "", True

    @contextmanager
    def borrow(self, text: str) -> Iterator[bool]:
        """Keep the backtest's folder for other work: no run starts meanwhile, and `text` says why.

        Yields False, and keeps nothing, if a backtest runs.
        """
        if not self._lock.acquire(blocking=False):
            yield False
            return
        try:
            self._running = (0, text)
            yield True
        finally:
            self._running = None
            self._lock.release()

    def state(self, ready: bool) -> list[dict]:
        """One entry for each strategy, from memory only."""
        entries = []
        for number, strategy in enumerate(report.STRATEGIES, 1):
            status, can_run = self._status(number, strategy, ready)
            saved = self._results.get(_slug(strategy))
            entries.append({
                "number": number,
                "status": status,
                "can_run": can_run,
                "error": self._errors.get(_slug(strategy)),
                "result": saved["result"] if saved else None,
            })
        return entries

    def csv(self, number: int) -> tuple[str, str] | None:
        """(file name, text) of the last result."""
        if not 1 <= number <= len(report.STRATEGIES):
            return None
        saved = self._results.get(_slug(report.STRATEGIES[number - 1]))
        return (saved["csv_name"], saved["csv"]) if saved else None

    def details(self, number: int, symbol: str) -> Details | None:
        """What happened to a trade of the last result, from memory only."""
        if not 1 <= number <= len(report.STRATEGIES):
            return None
        strategy = report.STRATEGIES[number - 1]
        saved = self._results.get(_slug(strategy))
        if saved is None:
            return None
        kept = saved.get("details", {}).get(symbol)
        if kept is None:
            tables = saved["result"]["tables"]
            if "details" in saved or not any(
                row[0] == symbol for t in tables if t["title"].startswith("TRADES")
                for row in t["rows"]
            ):
                return None
            return Details(
                symbol, "", (), None, (RUN_AGAIN,), (), (), (), TradingCalendar(set(), set()))
        buy = Decimal(kept["price"])
        holds = []
        for plan, hold in zip(strategy.EXIT_PLANS, kept["holds"]):
            ended = None if hold["day"] is None else date.fromisoformat(hold["day"])
            holds.append(Held(
                plan, ((None, plan.raise_at_pct),), tuple(map(load_event, hold["events"])),
                ended, hold["held"],
                None if hold["last_day"] is None else date.fromisoformat(hold["last_day"]),
                tuple(hold["parts"]), tuple(hold["left"]), tuple(hold["gains"]),
                "" if ended is None
                else f"{Decimal(hold['return_pct']):+.2f}% after {COSTS_PCT}% costs"))
        bought = Bought(
            datetime.fromisoformat(kept["at"]), buy, Decimal(kept["stop"]), kept["breakout_day"],
            Timeframe(kept["chart"]), datetime.fromisoformat(kept["start"]), "", "")
        calendar = TradingCalendar(*(
            {date.fromisoformat(d) for d in saved.get(key, [])}
            for key in ("holidays", "sessions")))
        return Details(
            symbol, kept["name"], tuple(map(load_event, kept["story"])), bought, (),
            tuple(holds), (), (), calendar)

    def start(self, number: int, inputs: Inputs | None) -> str:
        """"" if started, else the reason."""
        strategy = report.STRATEGIES[number - 1]
        status, can_run = self._status(number, strategy, inputs is not None)
        if not can_run:
            return status
        if not self._lock.acquire(blocking=False):
            return "Another backtest is running."
        try:
            now = self._clock()
            self._errors.pop(_slug(strategy), None)
            self._running = (number, f"Running since {now:%H:%M:%S}: starting.")
            self.worker = threading.Thread(
                target=self._work, args=(number, strategy, inputs, now), daemon=True
            )
            self.worker.start()
        except BaseException:
            self._running = None
            self._lock.release()
            raise
        return ""

    def _work(self, number: int, strategy: ModuleType, inputs: Inputs, now: datetime) -> None:
        slug = _slug(strategy)

        def stopped(message: str) -> None:
            if not message.endswith((".", "!", "?")):
                message += "."
            text = (
                f"The run of {when(now)} stopped: {message} What was fetched is kept, so a new "
                "run goes on from there."
            )
            if slug in self._results:
                text += " The result below is from an earlier run."
            self._errors[slug] = text

        try:
            saved = self._backtest(number, strategy, inputs, now)
            self._results[slug] = saved
            try:
                history.save(self._folder / f"{slug}.json", saved)
            except OSError as error:
                self._errors[slug] = (
                    f"The result of {when(now)} could not be saved ({type(error).__name__}). "
                    "It is shown until the app is closed."
                )
        except FeedDown as error:
            stopped(str(error))
        except Exception as error:
            stopped(f"{type(error).__name__}: {error}")
        finally:
            self._running = None
            self._lock.release()

    def _backtest(
        self, number: int, strategy: ModuleType, inputs: Inputs, now: datetime
    ) -> dict:
        """The result as it is saved. Raises if there is none worth showing."""
        yesterday = now.date() - timedelta(days=1)
        companies, notes = universe(self._history_file, strategy, inputs.book, now.date())
        feed = self._make_feed(self._folder, now)
        since = f"Running since {now:%H:%M:%S}:"
        weekdays = TradingCalendar(inputs.holidays, set())

        def progress(text: str) -> None:
            self._running = (number, f"{since} {text}")

        loaded, untested = _load_all(strategy, companies, feed, weekdays, yesterday, progress)
        self._running = (number, f"{since} calculating.")
        dates = {c.start.date() for _, raw in loaded for chart in raw.values() for c in chart}
        if not dates:
            raise FeedDown("INDmoney returned no candles for any company.")
        calendar = TradingCalendar(inputs.holidays, dates)

        trades: list[Trade] = []
        without: list[Trade] = []
        details: dict[str, dict] = {}
        left_out: list[str] = []
        doubts: list[str] = []
        for company, raw in loaded:
            found: list[str] = []
            untraded = feed.untraded.get(company.symbol, frozenset())
            trade, why = _judge(strategy, company, raw, raw, calendar, yesterday, found, untraded)
            window_end = weekdays.nth_day(company.listing_date, _last_day(strategy))
            missing = [
                report.CHART_NAMES[tf] for tf in Timeframe
                if all(c.start.date() > window_end for c in raw[tf])
            ]
            if missing and company.listing_date >= history.INTRADAY_FROM:
                doubts.append(f"{company.symbol}: no {' and no '.join(missing)} candles.")
            doubts += found
            if found or why or (trade and trade.note):
                feed.forget(company.symbol)  # it may have been a fault, so the next run asks again
            if why:
                untested.append(f"{company.symbol}: {why}")
                continue
            if trade:
                trades.append(trade)
                details[company.symbol] = _details(
                    strategy.EXIT_PLANS, trade, raw[Timeframe.M15])
            # A hole in the 1-hour chart shows only here: above, 15-minute candles fill it.
            also: list[str] = []
            known = trade.note if trade else ""
            trade, why = _judge(
                strategy, company, {**raw, Timeframe.M15: []}, raw, calendar, yesterday, also,
                untraded,
            )
            also = [line for line in also if line not in found]
            if trade and trade.note and not known:
                also.append(f"{company.symbol}: {trade.note}")
            doubts += [f"{line} (Without the 15-minute chart.)" for line in also]
            if also or why:
                feed.forget(company.symbol)
            if why:
                left_out.append(f"{company.symbol}: left out without the 15-minute chart, {why}")
            if trade:
                without.append(trade)

        for group in (trades, without):  # newest buy first
            group.sort(key=lambda t: t.match.company.symbol)
            group.sort(key=lambda t: t.match.entry_at, reverse=True)

        listings = [c.listing_date for c in companies if c.listing_date]
        lists = [{"title": f"NOT TESTED ({len(untested)})", "lines": untested}]
        daily = [f"{symbol}: {note}" for symbol, note in feed.daily_notes.items()]
        data_notes = notes + list(dict.fromkeys(feed.problems)) + daily + doubts + left_out
        if data_notes:
            lists.append({"title": f"DATA NOTES ({len(data_notes)})", "lines": data_notes})
        page = {
            "heading": (
                f"Run on {when(now)} IST. {len(companies)} companies listed from "
                f"{min(listings):%d %b %Y} to {max(listings):%d %b %Y}, candles up to "
                f"{max(dates):%d %b %Y}."
            ),
            "labels": _labels(trades, strategy.MAIN_WINDOW_LAST_DAY),
            "tables": _tables(strategy.EXIT_PLANS, trades, without),
            "lists": lists,
        }
        if untested:
            page["labels"].insert(0, (
                f"{len(untested)} of {len(companies)} companies could not be tested, see NOT "
                "TESTED."
            ))
        # A history file that was cut short must not pass for the whole test.
        most = max(len(companies), self._results.get(_slug(strategy), {}).get("most", 0))
        if len(companies) < most:
            page["labels"].insert(0, (
                f"Only {len(companies)} companies this time, {most} in an earlier run. "
                f"Is {self._history_file.name} complete?"
            ))
        return {
            "most": most,
            "rules": _rules(strategy),
            "result": page,
            "details": details,
            "holidays": sorted(d.isoformat() for d in inputs.holidays),
            # Special sessions, which count towards a time limit.
            "sessions": sorted(d.isoformat() for d in dates if not weekdays.is_regular_day(d)),
            "csv": _csv_text(strategy.EXIT_PLANS, trades, without),
            "csv_name": f"{_slug(strategy)}-backtest-{now:%Y-%m-%d}.csv",
        }
