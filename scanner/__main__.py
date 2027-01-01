"""Command line: run the scan once or repeatedly and print the matches."""

from __future__ import annotations

import argparse
import sys
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path

from scanner import ipo_breakout, ipos, web
from scanner.activity import Times
from scanner.backtest import Backtester
from scanner.cup.app import Cup
from scanner.feed import (
    HISTORY_FILE,
    SAMPLE_DIR,
    CsvFeed,
    FeedDown,
    load_companies,
    load_holidays,
)
from scanner.history import LiveFeed
from scanner.indmoney import SETTLE, IndmoneyFeed
from scanner.market import IST, Company
from scanner.paper import Paper
from scanner.report import (
    STRATEGIES,
    Feed,
    Inputs,
    Scan,
    disagreements,
    excluded,
    holiday_warning,
    listed_companies,
    market_open,
    match_lines,
    not_listed,
    scan,
    still_followed,
    when,
)

HOLIDAYS_FILE = Path(__file__).resolve().parent.parent / "nse_holidays.csv"
SAMPLE_NOW = datetime(2025, 8, 7, 11, 0, tzinfo=IST)
WEB_PORT = 8765
WEB_SECONDS = 60  # between scans for the page


def make_feed(args: argparse.Namespace, now: datetime) -> Feed:
    """The only place a data source is chosen."""
    if args.live:
        # A replay keeps no candles: a file reaching beyond the replayed day counts as wrong.
        return (IndmoneyFeed if args.as_of else LiveFeed)(args.data_dir, now)
    return CsvFeed(SAMPLE_DIR if args.sample else args.data_dir)


def _print(line: str = "") -> None:
    """Plain ASCII, one line, whatever the input files contained."""
    text = " ".join(line.splitlines())
    print(text.encode("ascii", "replace").decode("ascii"))


def scan_time(args: argparse.Namespace) -> datetime:
    """The market time to scan."""
    if args.sample:
        return SAMPLE_NOW
    return args.as_of or datetime.now(IST) - (SETTLE if args.live else timedelta(0))


def read_inputs(args: argparse.Namespace, now: datetime) -> Inputs:
    """Holidays, the IPO list and the companies to scan. Only --live fetches anything."""
    holidays, problems = load_holidays(HOLIDAYS_FILE)
    data_dir = SAMPLE_DIR if args.sample else Path(args.data_dir)
    if args.live and not args.as_of:
        book = ipos.refresh(data_dir, datetime.now(IST))
    elif args.live or args.web:
        book = ipos.load(data_dir)
    else:
        book = ipos.IpoBook([], None, False, [])

    ruled_out: dict[str, Company] = {}

    def left_out(company: Company) -> bool:
        if excluded(company):
            ruled_out.setdefault(company.symbol, company)
            return True
        return False

    companies: list[Company] = []
    path = data_dir / "companies.csv"
    if not args.live or path.exists():  # --live has the IPO list, so the file is optional
        companies, company_problems = load_companies(path, left_out)
        problems += company_problems
    if args.live and args.as_of and not book.ipos and not book.problems:
        problems.append(
            "No IPO list is saved yet, so only companies.csv is scanned. Run --live without "
            "--as-of to collect it."
        )
    typed = ruled_out | {company.symbol: company for company in companies}

    listed = listed_companies(book, holidays, now)
    problems += book.problems + disagreements(typed, listed)
    if args.live:
        # The IPO list starts some weeks before the first run, the history file fills the gap.
        past, past_problems = load_companies(HISTORY_FILE, excluded)
        past = still_followed(past, holidays, now)
        found: dict[str, Company] = {c.symbol: c for c in listed if c.qib is not None}
        for company in [*past, *listed]:
            found.setdefault(company.symbol, company)
        problems += past_problems + not_listed(book, set(typed) | set(found), now)
        companies += [c for c in found.values() if c.symbol not in typed and not excluded(c)]
    return Inputs(companies, typed, holidays, book, problems)


def take_scan(feed: Feed, inputs: Inputs, now: datetime) -> Scan:
    ended: dict[tuple[str, str], str] = {}
    read: dict = {}
    matches, problems = scan(feed, inputs.companies, inputs.holidays, now, ended, read)
    asked = inputs.companies
    if hasattr(feed, "prepare"):  # a finished company must not be asked for here either
        asked = [c for c in asked if not all((s.NAME, c.symbol) in ended for s in STRATEGIES)]
    return Scan(
        now,
        feed,
        matches,
        inputs.problems + problems,
        market_open(feed, asked, inputs.holidays, now),
        holiday_warning(inputs.holidays, now),
        ended,
        read,
    )


def run_once(args: argparse.Namespace) -> None:
    now = scan_time(args)
    feed = make_feed(args, now)  # first, so nothing is fetched without a usable feed
    result = take_scan(feed, read_inputs(args, now), now)

    sample = feed.label == "SAMPLE DATA"
    market = "open" if result.market_open else "closed"
    _print(f"{ipo_breakout.NAME} scan at {when(now)} IST | Market {market} | {feed.label}")
    if sample:
        _print("SAMPLE DATA - NOT LIVE SIGNALS")
    if args.as_of:
        _print("REPLAY")
    if result.warning:
        _print(result.warning)

    if not result.matches:
        _print()
        _print("No matching companies.")
    state = None
    for match in result.matches:
        if match.state is not state:
            state = match.state
            _print()
            _print(f"== {state.value} ==")
        _print()
        for line in match_lines(match, sample):
            _print(line)

    if result.problems:
        _print()
        _print("Data problems")
        for problem in result.problems:
            _print(f"  - {problem}")


def _taken(port: int, by: str) -> int:
    """Say who has the port. Never start on another one by itself."""
    if by == "scanner":
        _print(f"The scanner is already running at http://127.0.0.1:{port}/")
        return 0
    other = port + 1 if port < 65535 else port - 1
    _print(
        f"Cannot start the page: port {port} is used by another program. Close that program, or "
        f"name another port, for example --web {other}.")
    return 1


def _cup(args: argparse.Namespace, clock) -> Cup | None:
    """The cup and handle strategy. A fault in it must not stop the app."""
    try:
        return Cup(Path(args.data_dir), clock, load_holidays(HOLIDAYS_FILE)[0])
    except Exception as error:
        _print(f"The cup and handle strategy could not be started ({type(error).__name__}).")
        return None


def run_web(args: argparse.Namespace) -> int:
    """Serve the page on this computer only, scanning in the background."""
    # Before anything is read: a second start must not change or back up anything.
    by = web.in_use(args.web)
    if by:
        return _taken(args.web, by)

    def market_clock() -> datetime:
        return SAMPLE_NOW if args.sample else datetime.now(IST)

    def scan_now(inputs: Inputs) -> Scan:
        now = scan_time(args)
        return take_scan(make_feed(args, now), inputs, now)  # anew, to pick up a new token

    # Known before the first scan, and without a token.
    source = (
        IndmoneyFeed.label if args.live
        else CsvFeed(SAMPLE_DIR if args.sample else args.data_dir).label
    )

    def real_clock() -> datetime:
        return datetime.now(IST)

    # The port is taken first: a second start at the same moment must change nothing.
    later = web.Later()
    cup = None
    try:
        server = web.make_server(args.web, later)
    except OSError:  # two starts at the same moment
        return _taken(args.web, web.in_use(args.web) or "other")
    try:
        with web.answering(server):
            backtester = Backtester(Path(args.data_dir), real_clock) if args.live else None
            paper = None if not args.live else Paper(
                Path(args.data_dir), real_clock, backtester, HISTORY_FILE)
            times = Times(Path(args.data_dir), real_clock) if args.live else None
            if args.live:
                cup = _cup(args, real_clock)
            monitor = web.Monitor(
                lambda: read_inputs(args, scan_time(args)),
                scan_now,
                source,
                args.watch or WEB_SECONDS,
                load_holidays(HOLIDAYS_FILE)[0],
                market_clock,
                real_clock,
                backtester,
                paper,
                times,
                cup=cup,
            )
            later.monitor = monitor
        threading.Thread(target=monitor.run_forever, daemon=True).start()
        if paper:  # the scan never waits for either of them
            threading.Thread(target=paper.follow_forever, daemon=True).start()
            threading.Thread(target=paper.quotes_forever, daemon=True).start()
        if times:
            threading.Thread(target=times.run_forever, daemon=True).start()
        if cup:
            for work in (cup.work_forever, cup.fetch_forever, cup.quotes_forever):
                threading.Thread(target=work, daemon=True).start()
        _print(f"IPO scanner page: http://127.0.0.1:{args.web}/")
        _print("Press Ctrl+C to stop.")
        sys.stdout.flush()
        server.serve_forever()
    except KeyboardInterrupt:
        _print("Stopped.")
    finally:
        if cup:
            cup.close()
        server.server_close()
    return 0


def _as_of(text: str) -> datetime:
    try:
        return datetime.strptime(text, "%Y-%m-%d %H:%M").replace(tzinfo=IST)
    except ValueError:
        raise argparse.ArgumentTypeError('expected "YYYY-MM-DD HH:MM"') from None


def _seconds(text: str) -> int:
    if not text.isdigit() or int(text) < 1:
        raise argparse.ArgumentTypeError("expected a whole number of seconds, 1 or more")
    return int(text)


def _port(text: str) -> int:
    if not text.isdecimal() or not 1 <= int(text) <= 65535:
        raise argparse.ArgumentTypeError("expected a whole port number, 1 to 65535")
    return int(text)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="python -m scanner", description="IPO Breakout scanner")
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--sample", action="store_true", help="run on the invented demo data")
    source.add_argument("--data-dir", default="data", help="folder with the CSV files")
    parser.add_argument(
        "--live", action="store_true", help="get the candles from INDmoney, not from CSV files"
    )
    parser.add_argument("--watch", type=_seconds, metavar="SECONDS", help="scan repeatedly")
    parser.add_argument("--as-of", type=_as_of, metavar='"YYYY-MM-DD HH:MM"', help="replay (IST)")
    parser.add_argument(
        "--web", type=_port, nargs="?", const=WEB_PORT, metavar="PORT",
        help=f"show a page on this computer (default port {WEB_PORT})",
    )
    args = parser.parse_args(argv)
    if args.web and args.as_of:
        parser.error("--web cannot be combined with --as-of")
    if args.watch and (args.sample or args.as_of):
        parser.error("--watch cannot be combined with --sample or --as-of")
    if args.live and args.sample:
        parser.error("--live cannot be combined with --sample")
    if args.sample and args.as_of:
        parser.error("--sample has a fixed time and cannot be combined with --as-of")
    return args


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    if args.web:
        return run_web(args)
    if args.watch is None:
        try:
            run_once(args)
        except FeedDown as error:
            _print(f"NOT SCANNED: {error}")
            return 1
        return 0
    try:
        while True:
            try:
                run_once(args)
            except FeedDown as error:
                _print(f"NOT SCANNED at {when(datetime.now(IST))} IST: {error}")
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
