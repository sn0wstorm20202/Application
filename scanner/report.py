"""What one scan found and how it is worded, shared by the terminal and the page."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from types import ModuleType

from scanner import ipo_breakout, ipos
from scanner.feed import CsvFeed, FeedDown
from scanner.indmoney import IndmoneyFeed
from scanner.ipos import Ipo, IpoBook
from scanner.market import (
    Company,
    Match,
    State,
    Timeframe,
    TradingCalendar,
    build_candle_set,
    session_close,
    session_open,
)

# Each strategy is a module with NAME, QIB_MUST_EXCEED, LAST_BREAKOUT_DAY, LAST_SHOWN_DAY,
# is_excluded(company) and find_match(...). EXIT_PLANS (market.ExitPlan) is optional: without it
# there is no backtest.
STRATEGIES = [ipo_breakout]

CHART_NAMES = {Timeframe.M15: "15-minute", Timeframe.H1: "1-hour", Timeframe.D1: "daily"}
MISSED_CLOSURES = 3  # trading days of slack for a closure missing from nse_holidays.csv
SAME_QIB = Decimal("0.01")
TONES = {
    State.SIGNAL: "signal",
    State.BREAKOUT_CLOSED: "wait",
    State.ENTRY_UNKNOWN: "warn",
    State.SETUP_FORMED: "watch",
    State.SKIPPED: "out",
}


Feed = CsvFeed | IndmoneyFeed


@dataclass(frozen=True)
class Inputs:
    """Everything known before a candle is read."""

    companies: list[Company]  # to scan
    typed: dict[str, Company]  # rows of companies.csv by symbol, including those ruled out
    holidays: set[date]
    book: IpoBook
    problems: list[str]  # holiday lines, company lines, IPO lines, in that order


@dataclass(frozen=True)
class Scan:
    now: datetime  # the market time that was scanned
    feed: Feed
    matches: list[Match]
    problems: list[str]  # Inputs.problems and the lines from scan()
    market_open: bool
    warning: str  # holiday_warning


def excluded(company: Company) -> bool:
    return all(strategy.is_excluded(company) for strategy in STRATEGIES)


def scan(
    feed: Feed, companies: list[Company], holidays: set[date], now: datetime
) -> tuple[list[Match], list[str]]:
    matches: list[Match] = []
    problems: list[str] = []

    def failed(company: Company, error: Exception) -> None:
        problems.append(f"{company.symbol}: could not be checked ({type(error).__name__}: {error})")

    # All data is read first, because any company's candles can mark a trading day.
    loaded = []
    for company in companies:
        try:
            loaded.append((company, {tf: feed.get_candles(company, tf) for tf in Timeframe}))
        except FeedDown:
            raise
        except Exception as error:
            failed(company, error)
    calendar = TradingCalendar(
        holidays, {c.start.date() for _, raw in loaded for chart in raw.values() for c in chart}
    )

    for company, raw in loaded:
        try:
            candles = build_candle_set(raw, now)
            for strategy in STRATEGIES:
                match, found = strategy.find_match(company, candles, calendar, now)
                problems.extend(found)
                if match is not None:
                    matches.append(match)
        except Exception as error:
            failed(company, error)

    order = list(State)
    matches.sort(key=lambda m: (order.index(m.state), m.company.symbol))
    return matches, feed.problems + problems


def market_open(
    feed: Feed, companies: list[Company], holidays: set[date], now: datetime
) -> bool:
    today = now.date()
    if not session_open(today) <= now < session_close(today):
        return False
    if TradingCalendar(holidays, set()).is_trading_day(today):
        return True
    # A weekend or listed holiday still counts if there are candles (special session).
    return any(
        c.start.date() == today and c.start <= now
        for company in companies
        for tf in Timeframe
        for c in feed.get_candles(company, tf)
    )


def money(value: Decimal) -> str:
    return f"{value:,.2f}"


def when(moment: datetime) -> str:
    return f"{moment:%d %b %Y %H:%M}"


def match_lines(match: Match, sample: bool) -> list[str]:
    prefix = "[SAMPLE] " if sample else ""
    lines = [
        f"{prefix}{match.company.name} ({match.company.symbol}) - {match.state.value}",
        f"  Trading day {match.trading_day} | Listing-day high {money(match.listing_day_high)}"
        f" | Data up to {when(match.data_through)} IST",
    ]
    notes = [f"  Note: {note}" for note in match.notes]
    if match.state is State.SETUP_FORMED:
        lines += [
            f"  Setup completed {when(match.setup_done_at)} IST on the "
            f"{CHART_NAMES[match.setup_timeframe]} chart",
            f"  Deepest fall {match.deepest_fall_pct}% below the listing-day high",
            f"  Can break out until the close on {match.last_breakout_day:%d %b %Y} "
            f"(trading day {ipo_breakout.LAST_BREAKOUT_DAY})",
        ]
        return lines + notes

    for b in match.breakouts:
        mark = "FIRST" if b.end == match.breakouts[0].end else ""
        lines.append(
            f"  {mark:<5}  {CHART_NAMES[b.timeframe]} candle, {when(b.start)} to {b.end:%H:%M} IST, "
            f"open {money(b.open)}, close {money(b.close)}"
        )
    lines += [
        f"  Buy range: {money(match.buy_low)} to {money(match.buy_high)}",
        f"  Stop loss: {money(match.stop_loss)}",
    ]
    if match.state is State.BREAKOUT_CLOSED:
        lines.append(
            f"  Entry: known at the next open, expected {when(match.entry_expected_at)}"
        )
        return lines + notes
    if match.state is State.ENTRY_UNKNOWN:
        lines.append(
            f"  Entry: price unknown, no candle for {when(match.entry_expected_at)} IST. "
            "Check the real open."
        )
        return lines + notes
    if match.state is State.SKIPPED:
        lines.append(f"  Skipped: {match.skip_reason} This is final for this company.")
        return lines + notes

    first = money(match.target_25)
    second = money(match.target_50)
    lines.append(f"  Entry: {money(match.entry_price)} at {when(match.entry_at)} IST")
    lines += notes
    if match.stop_hit_at is not None:
        lines.append(f"  Stop loss already hit at {when(match.stop_hit_at)} IST")
    lines += [
        f"  Raised stop: once price reaches {money(match.raise_trigger)} "
        f"(+{ipo_breakout.RAISE_TRIGGER_PCT}%), move the stop to {money(match.raised_stop)} "
        "from the next trading day.",
        f"  Shorter hold: sell half at +{ipo_breakout.FIRST_TARGET_PCT}% ({first}), "
        f"the rest at +{ipo_breakout.SECOND_TARGET_PCT}% ({second}). "
        f"Sell what is left at the next open after a daily close "
        f"{ipo_breakout.SHORT_TRAIL_PCT}% below the highest daily high, "
        f"or after {ipo_breakout.SHORT_MAX_TRADING_DAYS} trading days.",
        f"  Longer hold: sell one third at +{ipo_breakout.FIRST_TARGET_PCT}% ({first}). "
        f"Sell the rest at the next open after a daily close "
        f"{ipo_breakout.LONG_TRAIL_PCT}% below the highest daily high.",
        f"  This app does not follow the trade after day {ipo_breakout.LAST_SHOWN_DAY}.",
    ]
    return lines


def holiday_warning(holidays: set[date], now: datetime) -> str:
    if now.year in {d.year for d in holidays}:
        return ""
    return (
        f"WARNING: nse_holidays.csv has no dates for {now.year}. Trading days may be "
        "counted wrongly. Add NSE's official list."
    )


# The IPO list


def symbol_of(ipo: Ipo) -> str:
    """NSE's symbol, else INDmoney's, else ""."""
    return ipo.nse_symbol or ipo.page_symbol or ""


def _company(ipo: Ipo) -> Company:
    return Company(
        symbol_of(ipo), ipo.name, ipo.nse_listing_date, ipo.board, ipos.final_qib(ipo)
    )


def listed_companies(book: IpoBook, holidays: set[date], now: datetime) -> list[Company]:
    """New mainboard listings from the IPO list that a strategy may still show."""
    today = now.date()
    calendar = TradingCalendar(holidays, set())
    days = max(strategy.LAST_SHOWN_DAY for strategy in STRATEGIES) + MISSED_CLOSURES
    companies: dict[str, Company] = {}
    for ipo in book.ipos:
        if (
            ipo.board == "mainboard"
            and not ipos.is_trust(ipo)
            and ipo.nse_symbol
            and ipo.nse_listing_date
            and ipo.nse_listing_date <= today
            and calendar.day_number(ipo.nse_listing_date, today) <= days
        ):
            companies.setdefault(ipo.nse_symbol, _company(ipo))
    return list(companies.values())


def not_listed(book: IpoBook, typed: dict[str, Company], now: datetime) -> list[str]:
    """A line for each IPO that may pass and should trade by now, but is not in NSE's list."""
    today = now.date()
    return [
        f"{symbol_of(ipo) or ipo.name}: not scanned. "
        f"Its {'final QIB is not known' if ipos.final_qib(ipo) is None else 'QIB passes'} and it "
        "should be listed by now, but it is not in NSE's share list. Add it to companies.csv if "
        "it is listed."
        for ipo in book.ipos
        if ipos.awaits_listing(ipo, today)
        and ipos.listing_due(ipo) < today
        and not excluded(_company(ipo))
        and symbol_of(ipo) not in typed
    ]


def unchecked(symbol: str, problems: list[str]) -> bool:
    """True if the scan could not judge this company at all."""
    starts = (f"{symbol}: could not be checked", f"{symbol}: not checked")
    return any(line.startswith(starts) for line in problems)


def disagreements(typed: dict[str, Company], listed: list[Company]) -> list[str]:
    lines = []
    for found in listed:
        row = typed.get(found.symbol)
        if row is None:
            continue
        differ = []
        if None not in (row.qib, found.qib) and abs(row.qib - found.qib) > SAME_QIB:
            differ.append(f"QIB {row.qib:f} / {found.qib:f}")
        if None not in (row.listing_date, found.listing_date) and (
            row.listing_date != found.listing_date
        ):
            differ.append(f"listing date {row.listing_date} / {found.listing_date}")
        if None not in (row.board, found.board) and row.board != found.board:
            differ.append(f"board {row.board} / {found.board}")
        if differ:
            lines.append(
                f"{found.symbol}: companies.csv and the IPO list disagree "
                f"({', '.join(differ)}). companies.csv is used."
            )
    return lines


def strategy_view(
    strategy: ModuleType, ipo: Ipo, inputs: Inputs, scan: Scan | None, now: datetime
) -> tuple[str, str]:
    """(text, tone): how this strategy sees this IPO. The first rule that fits wins."""
    company = inputs.typed.get(symbol_of(ipo)) or _company(ipo)
    today = now.date()
    stage = ipos.stage(ipo, today)
    calendar = TradingCalendar(inputs.holidays, set())
    listing = company.listing_date
    listed = listing is not None and listing <= today

    if ipos.is_trust(ipo):
        return "Not a share (InvIT or REIT)", "out"
    if company.board == "sme" and strategy.is_excluded(company):
        return "SME, not used by this strategy", "out"
    if company.board is None:
        return "Not checked, board unknown", "warn"
    if stage == "upcoming":
        return "Not open yet", "out"
    if stage == "open":
        return "Bidding open, QIB not final", "wait"
    if company.qib is None:
        return ("Not checked, no final QIB", "warn") if listed else ("QIB not final yet", "wait")
    if strategy.is_excluded(company):
        qib, limit = (f"{v.normalize():f}" for v in (company.qib, strategy.QIB_MUST_EXCEED))
        return f"QIB too low ({qib}x, must be above {limit}x)", "out"
    if listing is None:
        if ipo.nse_listing_date:  # listed, but the row in companies.csv has no date
            return "Not scanned", "warn"
        due = ipos.listing_due(ipo)
        if due is None or due >= today:
            return "QIB passes, not listed yet", "watch"
        return "QIB passes, not in NSE's list", "warn"
    if listing > today:
        return "QIB passes, not listed yet", "watch"
    if listing == today and now < session_close(today):
        return "Listing day, checked after the close", "watch"
    if now > session_close(calendar.nth_day(listing, strategy.LAST_SHOWN_DAY)):
        return "Window over", "out"
    if scan is None or all(c.symbol != company.symbol for c in inputs.companies):
        return "Not scanned", "warn"
    for match in scan.matches:
        if match.company.symbol == company.symbol and match.strategy == strategy.NAME:
            return match.state.value, TONES[match.state]
    if unchecked(company.symbol, scan.problems):
        return "Not checked, see data problems", "warn"
    day = calendar.day_number(listing, today)
    # Candle files are named SYMBOL_15m.csv and so on.
    about = (f"{company.symbol}: ", *(f"{company.symbol}_{tf.value}.csv " for tf in Timeframe))
    if any(line.startswith(about) for line in scan.problems):
        return f"Watching, day {day}. See data problems", "warn"
    if now >= session_close(calendar.nth_day(listing, strategy.LAST_BREAKOUT_DAY)):
        return "No breakout in time", "out"
    return f"Watching, day {day}", "watch"
