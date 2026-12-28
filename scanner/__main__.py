"""Command line: run the scan once or repeatedly and print the matches."""

from __future__ import annotations

import argparse
import sys
import time
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

from scanner import ipo_breakout
from scanner.feed import SAMPLE_DIR, CsvFeed, load_companies, load_holidays
from scanner.market import (
    IST,
    Company,
    Match,
    State,
    Timeframe,
    TradingCalendar,
    build_candle_set,
    session_close,
    session_open,
)

# Each strategy is a module with is_excluded(company) and find_match(...).
STRATEGIES = [ipo_breakout]

HOLIDAYS_FILE = Path(__file__).resolve().parent.parent / "nse_holidays.csv"
SAMPLE_NOW = datetime(2025, 8, 7, 11, 0, tzinfo=IST)
CHART_NAMES = {Timeframe.M15: "15-minute", Timeframe.H1: "1-hour", Timeframe.D1: "daily"}


def make_feed(args: argparse.Namespace) -> CsvFeed:
    """The only place a data source is chosen."""
    return CsvFeed(SAMPLE_DIR if args.sample else args.data_dir)


def _excluded(company: Company) -> bool:
    return all(strategy.is_excluded(company) for strategy in STRATEGIES)


def scan(
    feed: CsvFeed, companies: list[Company], holidays: set[date], now: datetime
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


def _market_open(
    feed: CsvFeed, companies: list[Company], holidays: set[date], now: datetime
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


def _money(value: Decimal) -> str:
    return f"{value:,.2f}"


def _when(moment: datetime) -> str:
    return f"{moment:%d %b %Y %H:%M}"


def _match_lines(match: Match, sample: bool) -> list[str]:
    prefix = "[SAMPLE] " if sample else ""
    lines = [
        f"{prefix}{match.company.name} ({match.company.symbol}) - {match.state.value}",
        f"  Trading day {match.trading_day} | Listing-day high {_money(match.listing_day_high)}"
        f" | Data up to {_when(match.data_through)} IST",
    ]
    notes = [f"  Note: {note}" for note in match.notes]
    if match.state is State.SETUP_FORMED:
        lines += [
            f"  Setup completed {_when(match.setup_done_at)} IST on the "
            f"{CHART_NAMES[match.setup_timeframe]} chart",
            f"  Deepest fall {match.deepest_fall_pct}% below the listing-day high",
            f"  Can break out until the close on {match.last_breakout_day:%d %b %Y} "
            f"(trading day {ipo_breakout.LAST_BREAKOUT_DAY})",
        ]
        return lines + notes

    for b in match.breakouts:
        mark = "FIRST" if b.end == match.breakouts[0].end else ""
        lines.append(
            f"  {mark:<5}  {CHART_NAMES[b.timeframe]} candle, {_when(b.start)} to {b.end:%H:%M} IST, "
            f"open {_money(b.open)}, close {_money(b.close)}"
        )
    lines += [
        f"  Buy range: {_money(match.buy_low)} to {_money(match.buy_high)}",
        f"  Stop loss: {_money(match.stop_loss)}",
    ]
    if match.state is State.BREAKOUT_CLOSED:
        lines.append(
            f"  Entry: known at the next open, expected {_when(match.entry_expected_at)}"
        )
        return lines + notes
    if match.state is State.ENTRY_UNKNOWN:
        lines.append(
            f"  Entry: price unknown, no candle for {_when(match.entry_expected_at)} IST. "
            "Check the real open."
        )
        return lines + notes
    if match.state is State.SKIPPED:
        lines.append(f"  Skipped: {match.skip_reason} This is final for this company.")
        return lines + notes

    first = _money(match.target_25)
    second = _money(match.target_50)
    lines.append(f"  Entry: {_money(match.entry_price)} at {_when(match.entry_at)} IST")
    lines += notes
    if match.stop_hit_at is not None:
        lines.append(f"  Stop loss already hit at {_when(match.stop_hit_at)} IST")
    lines += [
        f"  Raised stop: once price reaches {_money(match.raise_trigger)} "
        f"(+{ipo_breakout.RAISE_TRIGGER_PCT}%), move the stop to {_money(match.raised_stop)} "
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


def _print(line: str = "") -> None:
    """Plain ASCII, one line, whatever the input files contained."""
    text = " ".join(line.splitlines())
    print(text.encode("ascii", "replace").decode("ascii"))


def run_once(args: argparse.Namespace) -> None:
    if args.sample:
        now = SAMPLE_NOW
    else:
        now = args.as_of or datetime.now(IST)
    feed = make_feed(args)
    data_dir = SAMPLE_DIR if args.sample else Path(args.data_dir)
    companies, company_problems = load_companies(data_dir / "companies.csv", _excluded)
    holidays, holiday_problems = load_holidays(HOLIDAYS_FILE)
    matches, scan_problems = scan(feed, companies, holidays, now)
    problems = holiday_problems + company_problems + scan_problems

    sample = feed.label == "SAMPLE DATA"
    market = "open" if _market_open(feed, companies, holidays, now) else "closed"
    _print(f"{ipo_breakout.NAME} scan at {_when(now)} IST | Market {market} | {feed.label}")
    if sample:
        _print("SAMPLE DATA - NOT LIVE SIGNALS")
    if args.as_of:
        _print("REPLAY")
    if now.year not in {d.year for d in holidays}:
        _print(
            f"WARNING: nse_holidays.csv has no dates for {now.year}. Trading days may be "
            "counted wrongly. Add NSE's official list."
        )

    if not matches:
        _print()
        _print("No matching companies.")
    state = None
    for match in matches:
        if match.state is not state:
            state = match.state
            _print()
            _print(f"== {state.value} ==")
        _print()
        for line in _match_lines(match, sample):
            _print(line)

    if problems:
        _print()
        _print("Data problems")
        for problem in problems:
            _print(f"  - {problem}")


def _as_of(text: str) -> datetime:
    try:
        return datetime.strptime(text, "%Y-%m-%d %H:%M").replace(tzinfo=IST)
    except ValueError:
        raise argparse.ArgumentTypeError('expected "YYYY-MM-DD HH:MM"') from None


def _seconds(text: str) -> int:
    if not text.isdigit() or int(text) < 1:
        raise argparse.ArgumentTypeError("expected a whole number of seconds, 1 or more")
    return int(text)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="python -m scanner", description="IPO Breakout scanner")
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--sample", action="store_true", help="run on the invented demo data")
    source.add_argument("--data-dir", default="data", help="folder with the CSV files")
    parser.add_argument("--watch", type=_seconds, metavar="SECONDS", help="scan repeatedly")
    parser.add_argument("--as-of", type=_as_of, metavar='"YYYY-MM-DD HH:MM"', help="replay (IST)")
    args = parser.parse_args(argv)
    if args.watch and (args.sample or args.as_of):
        parser.error("--watch cannot be combined with --sample or --as-of")
    if args.sample and args.as_of:
        parser.error("--sample has a fixed time and cannot be combined with --as-of")
    return args


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    if args.watch is None:
        run_once(args)
        return 0
    try:
        while True:
            try:
                run_once(args)
            except Exception as error:
                _print(f"Scan failed: {type(error).__name__}: {error}")
            _print()
            sys.stdout.flush()
            time.sleep(args.watch)
    except KeyboardInterrupt:
        _print("Stopped.")
        return 0


if __name__ == "__main__":
    sys.exit(main())
