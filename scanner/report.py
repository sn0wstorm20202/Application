"""What one scan found and how it is worded, shared by the terminal and the page."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from decimal import Decimal
from types import ModuleType

from scanner import ipo_breakout, ipos
from scanner.feed import CsvFeed, FeedDown
from scanner.indmoney import DAILY_FINAL, IndmoneyFeed
from scanner.ipos import Ipo, IpoBook
from scanner.market import (
    CandleSet,
    Company,
    Match,
    State,
    Timeframe,
    TradingCalendar,
    build_candle_set,
    session_close,
    session_open,
)

# Each strategy is a module with NAME, QIB_MUST_EXCEED, LAST_BREAKOUT_DAY, SHOWN_DAYS,
# is_excluded(company) and find_match(...). Optional: ended(...), why a company is of no more
# interest; window_label(day), needed if its matches have a breakout_day; and EXIT_PLANS
# (market.ExitPlan) with MAIN_WINDOW_LAST_DAY, without which there is no backtest and there are no
# paper trades.
STRATEGIES = [ipo_breakout]

CHART_NAMES = {Timeframe.M15: "15-minute", Timeframe.H1: "1-hour", Timeframe.D1: "daily"}
MISSED_CLOSURES = 3  # trading days of slack for a closure missing from nse_holidays.csv
SAME_QIB = Decimal("0.01")
MISSING_DAILY_NOTE = "A daily candle is missing, so this result can still change."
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
    # Why a company is finished, by strategy name and symbol.
    ended: dict[tuple[str, str], str] = field(default_factory=dict)
    # By symbol: the raw candles that were read, for the details of a stock.
    read: dict[str, CandleSet] = field(default_factory=dict)


def excluded(company: Company) -> bool:
    return all(strategy.is_excluded(company) for strategy in STRATEGIES)


def _not_finished(
    feed: Feed, companies: list[Company], holidays: set[date], now: datetime,
    ended: dict[tuple[str, str], str], read: dict[str, CandleSet],
) -> list[Company]:
    """Those that must be asked for. The others are judged on the kept candles alone."""
    kept = {company.symbol: feed.kept(company) for company in companies}
    calendar = TradingCalendar(
        holidays, {c.start.date() for raw in kept.values() for chart in raw.values() for c in chart}
    )
    wanted = []
    for company in companies:
        try:
            hidden = feed.untraded.get(company.symbol, frozenset())
            candles = build_candle_set(kept[company.symbol], now, hidden)
            texts = {
                (strategy.NAME, company.symbol):
                    strategy.ended(company, candles, calendar, now, hidden, sure=True)
                for strategy in STRATEGIES
                if not strategy.is_excluded(company)
            }
        except Exception:
            texts = {}  # the scan itself will say what is wrong
        if texts and all(texts.values()):
            ended.update(texts)
            read[company.symbol] = kept[company.symbol]
        else:
            wanted.append(company)
    return wanted


def _lacks_a_daily_candle(
    company: Company, daily: list, calendar: TradingCalendar, now: datetime
) -> bool:
    """True if a finished trading day since the listing has no daily candle."""
    dates = {candle.start.date() for candle in daily}
    day = company.listing_date
    last = now.date() if now.time() >= DAILY_FINAL else now.date() - timedelta(days=1)
    while day <= last:
        if day not in dates and calendar.is_trading_day(day):
            return True
        day += timedelta(days=1)
    return False


def scan(
    feed: Feed, companies: list[Company], holidays: set[date], now: datetime,
    ended: dict[tuple[str, str], str] | None = None,
    read: dict[str, CandleSet] | None = None,
) -> tuple[list[Match], list[str]]:
    """(matches, problem lines). Why a company is finished is put into `ended`, the candles that
    were read into `read`."""
    ended = {} if ended is None else ended
    read = {} if read is None else read
    # A feed that keeps candles is told first which companies need requests at all.
    if hasattr(feed, "prepare"):
        companies = _not_finished(feed, companies, holidays, now, ended, read)
        feed.prepare(companies)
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
    read.update((company.symbol, raw) for company, raw in loaded)
    calendar = TradingCalendar(
        holidays, {c.start.date() for _, raw in loaded for chart in raw.values() for c in chart}
    )
    # A data source may leave both out.
    untraded = getattr(feed, "untraded", {})
    daily_notes = getattr(feed, "daily_notes", {})

    for company, raw in loaded:
        try:
            hidden = untraded.get(company.symbol, frozenset())
            candles = build_candle_set(raw, now, hidden)
            doubted = False
            for strategy in STRATEGIES:
                match, found = strategy.find_match(company, candles, calendar, now, hidden)
                problems.extend(found)
                doubted = doubted or bool(found)
                if match is not None:
                    if company.symbol in daily_notes:
                        match.notes.append(daily_notes[company.symbol])
                    # Only a live feed has two sources of daily candles to lack one.
                    if hasattr(feed, "add_missing_days") and _lacks_a_daily_candle(
                        company, candles[Timeframe.D1], calendar, now
                    ):
                        match.notes.append(MISSING_DAILY_NOTE)
                        doubted = True
                    if hasattr(feed, "add_missing_days") and hasattr(
                        strategy, "missing_since_breakout"
                    ):
                        later = strategy.missing_since_breakout(
                            match, candles, calendar, now, hidden
                        )
                        problems.extend(later)
                        doubted = doubted or bool(later)
                    matches.append(match)
                elif hasattr(strategy, "ended"):
                    text = strategy.ended(company, candles, calendar, now, hidden)
                    if text and hasattr(feed, "add_missing_days") and not strategy.ended(
                        company, candles, calendar, now, hidden, sure=True
                    ):
                        # One lost candle can make up a breakout that hides the real one.
                        problems.append(
                            f"{company.symbol}: {text}, but candles before it are missing or do "
                            "not fit together, so a later breakout may be hidden."
                        )
                        doubted = True
                    elif text:
                        ended[strategy.NAME, company.symbol] = text
            if hasattr(feed, "doubt"):
                about = f"{company.symbol}: "
                if doubted or any(
                    line.startswith(about) and "were damaged" not in line for line in feed.problems
                ):
                    feed.doubt(company.symbol)
        except Exception as error:
            failed(company, error)

    order = list(State)
    matches.sort(key=lambda m: (
        order.index(m.state),
        # Those waiting for a breakout: the nearest to the high first.
        m.below_high_pct if m.state is State.SETUP_FORMED else 0,
        m.company.symbol,
    ))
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


def in_session(now: datetime, holidays: set[date], scan: Scan | None) -> bool:
    """Whether NSE trades at `now`; `scan` knows of a special session."""
    today = now.date()
    if not session_open(today) <= now < session_close(today):
        return False
    if TradingCalendar(holidays, set()).is_trading_day(today):
        return True
    return bool(scan and scan.now.date() == today and scan.market_open)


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
            f"  Last price {money(match.last_price)} at {when(match.last_price_at)} IST, "
            f"{abs(match.below_high_pct)}% {'above' if match.below_high_pct < 0 else 'below'} "
            "the listing-day high",
            f"  Setup completed {when(match.setup_done_at)} IST on the "
            f"{CHART_NAMES[match.setup_timeframe]} chart",
            f"  Deepest fall {match.deepest_fall_pct}% below the listing-day high",
            f"  Can break out until the close on {match.last_breakout_day:%d %b %Y} "
            f"(trading day {ipo_breakout.LAST_BREAKOUT_DAY})",
        ]
        return lines + notes

    lines.append(
        f"  Breakout on trading day {match.breakout_day}: "
        f"{ipo_breakout.window_label(match.breakout_day)[0]}"
    )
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
        f"  {plan.name}, raised stop: once price reaches {money(trigger)} "
        f"(+{plan.raise_at_pct}%), move the stop to {money(match.raised_stop)} "
        "from the next trading day."
        for plan, trigger in zip(ipo_breakout.EXIT_PLANS, match.raise_triggers)
    ]
    lines += [
        f"  Shorter hold: sell half at +{ipo_breakout.FIRST_TARGET_PCT}% ({first}), "
        f"the rest at +{ipo_breakout.SECOND_TARGET_PCT}% ({second}). "
        f"Sell what is left at the next open after a daily close "
        f"{ipo_breakout.SHORT_TRAIL_PCT}% below the highest daily high, "
        f"or after {ipo_breakout.SHORT_MAX_TRADING_DAYS} trading days.",
        f"  Longer hold: sell one third at +{ipo_breakout.FIRST_TARGET_PCT}% ({first}). "
        f"Sell the rest at the next open after a daily close "
        f"{ipo_breakout.LONG_TRAIL_PCT}% below the highest daily high.",
        "  A main-window signal is followed as a paper trade on the page (--live --web, PORTFOLIO). "
        f"It is shown here until {match.shown_until:%d %b %Y} "
        f"({ipo_breakout.SHOWN_DAYS} trading days after the breakout).",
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


def is_sme(ipo: Ipo, typed: dict[str, Company]) -> bool:
    """True for an SME share, by its companies.csv row if that names a board."""
    row = typed.get(symbol_of(ipo)) if symbol_of(ipo) else None
    return ((row and row.board) or ipo.board) == "sme"


def _days_followed() -> int:
    """Trading days from the listing day for which a strategy may still show a company."""
    longest = max(s.LAST_BREAKOUT_DAY + s.SHOWN_DAYS for s in STRATEGIES)
    return longest + MISSED_CLOSURES


def still_followed(companies: list[Company], holidays: set[date], now: datetime) -> list[Company]:
    """Those of a list of past listings that a strategy may still show."""
    today = now.date()
    calendar = TradingCalendar(holidays, set())
    return [
        company for company in companies
        if company.listing_date
        and company.listing_date <= today
        and calendar.day_number(company.listing_date, today) <= _days_followed()
    ]


def listed_companies(book: IpoBook, holidays: set[date], now: datetime) -> list[Company]:
    """New mainboard listings from the IPO list that a strategy may still show."""
    today = now.date()
    calendar = TradingCalendar(holidays, set())
    days = _days_followed()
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


def not_listed(book: IpoBook, known: set[str], now: datetime) -> list[str]:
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
        and symbol_of(ipo) not in known  # scanned all the same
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
    symbol = symbol_of(ipo)
    company = (  # the row that is scanned, else what the IPO list says
        inputs.typed.get(symbol)
        or next((c for c in inputs.companies if symbol and c.symbol == symbol), None)
        or _company(ipo)
    )
    today = now.date()
    stage = ipos.stage(ipo, today)
    calendar = TradingCalendar(inputs.holidays, set())
    listing = company.listing_date
    listed = listing is not None and listing <= today

    if ipos.is_trust(ipo):
        return "Not a share (InvIT or REIT)", "out"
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
    if scan:
        for match in scan.matches:
            if match.company.symbol == company.symbol and match.strategy == strategy.NAME:
                text = match.state.value
                if match.breakout_day:
                    text += f", {strategy.window_label(match.breakout_day)[0].split(':')[0]}"
                return text, TONES[match.state]
        if (strategy.NAME, company.symbol) in scan.ended:
            return scan.ended[strategy.NAME, company.symbol], "out"
    last_day = strategy.LAST_BREAKOUT_DAY + strategy.SHOWN_DAYS
    if now > session_close(calendar.nth_day(listing, last_day)):
        return f"Past day {last_day}, no longer shown", "out"
    if scan is None or all(c.symbol != company.symbol for c in inputs.companies):
        return "Not scanned", "warn"
    if unchecked(company.symbol, scan.problems):
        return "Not checked, see data problems", "warn"
    day = calendar.day_number(listing, today)
    # Candle files are named SYMBOL_15m.csv and so on.
    about = (f"{company.symbol}: ", *(f"{company.symbol}_{tf.value}.csv " for tf in Timeframe))
    if any(line.startswith(about) for line in scan.problems):
        return f"Watching, day {day}. See data problems", "warn"
    return f"Watching, day {day}", "watch"
