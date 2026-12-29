"""The CSV data source, plus loading of the company and holiday files.

Bad input never raises: the row or file is skipped and a problem line is added.
"""

from __future__ import annotations

import csv
import io
import re
from collections.abc import Callable
from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from pathlib import Path

from scanner.market import (
    IST,
    Candle,
    Company,
    Timeframe,
    candle_end,
    session_open,
    session_starts,
)

SAMPLE_DIR = Path(__file__).resolve().parent.parent / "sample_data"
# The listings of the backtest; the live scan takes those from it that it still follows.
HISTORY_FILE = Path(__file__).resolve().parent.parent / "ipo_history.csv"

SYMBOL_PATTERN = re.compile(r"[A-Z0-9&_-]{1,20}")
BOARDS = ("mainboard", "sme")
CANDLE_COLUMNS = ("start", "open", "high", "low", "close")
COMPANY_COLUMNS = ("symbol", "name", "listing_date", "board", "qib_subscription")


def _read_rows(
    path: Path, columns: tuple[str, ...], problems: list[str]
) -> list[tuple[int, dict[str, str]]]:
    """(row number, values) pairs. Raises FileNotFoundError; other faults are reported."""
    try:
        text = path.read_text(encoding="utf-8-sig")
        reader = csv.reader(io.StringIO(text, newline=""))
        header = [cell.strip().lower() for cell in next(reader, [])]
        missing = [c for c in columns if c not in header]
        if missing:
            problems.append(f"{path.name}: missing column(s) {', '.join(missing)}, file skipped.")
            return []
        rows = []
        for cells in reader:
            if not any(cell.strip() for cell in cells):
                continue
            values = dict.fromkeys(columns, "")
            values.update({name: cell.strip() for name, cell in zip(header, cells)})
            rows.append((reader.line_num, values))
        return rows
    except FileNotFoundError:
        raise
    except PermissionError:
        problems.append(f"{path.name}: cannot be opened (is it open in Excel?), file skipped.")
    except UnicodeDecodeError:
        problems.append(f"{path.name}: not a UTF-8 text file, file skipped.")
    except (OSError, csv.Error) as error:
        problems.append(f"{path.name}: cannot be read ({type(error).__name__}), file skipped.")
    return []


def _parse_date(text: str) -> date:
    return datetime.strptime(text, "%Y-%m-%d").date()


def _parse_start(text: str, tf: Timeframe) -> datetime:
    if tf is Timeframe.D1:
        return session_open(_parse_date(text))
    start = datetime.strptime(text, "%Y-%m-%d %H:%M").replace(tzinfo=IST)
    if start not in session_starts(start.date(), tf):
        raise ValueError("off the session grid")
    return start


def _parse_price(text: str) -> Decimal:
    price = Decimal(text).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    if not price.is_finite() or price <= 0:
        raise ValueError("not a positive price")
    return price


def _parse_candle(row: dict[str, str], tf: Timeframe) -> Candle:
    """Raises ValueError with a plain reason."""
    try:
        start = _parse_start(row["start"], tf)
    except ValueError:
        expected = "YYYY-MM-DD" if tf is Timeframe.D1 else "a session time as YYYY-MM-DD HH:MM"
        raise ValueError(f"bad start '{row['start']}', expected {expected}") from None
    return make_candle(start, tf, *(row[name] for name in ("open", "high", "low", "close")))


def make_candle(start: datetime, tf: Timeframe, *prices: str) -> Candle:
    """Open, high, low and close as text. Raises ValueError with a plain reason."""
    try:
        o, h, low, c = (_parse_price(price) for price in prices)
    except (ValueError, InvalidOperation):
        raise ValueError("prices must be positive numbers") from None
    if h < low:
        raise ValueError("high is below low")
    if not (low <= o <= h and low <= c <= h):
        raise ValueError("open or close is outside high-low")
    return Candle(start, candle_end(start, tf), o, h, low, c, complete=True)


class FeedDown(Exception):
    """The data source cannot be used at all, so nothing was scanned."""


class CsvFeed:
    """Candles from <data_dir>/candles/<SYMBOL>_<timeframe>.csv."""

    def __init__(self, data_dir: Path | str) -> None:
        self.data_dir = Path(data_dir)
        self.label = "SAMPLE DATA" if _is_sample_dir(self.data_dir) else "FILE DATA"
        self.problems: list[str] = []

    def get_candles(self, company: Company, tf: Timeframe) -> list[Candle]:
        path = self.data_dir / "candles" / f"{company.symbol}_{tf.value}.csv"
        try:
            rows = _read_rows(path, CANDLE_COLUMNS, self.problems)
        except FileNotFoundError:
            return []
        candles: dict[datetime, Candle] = {}
        for number, row in rows:
            try:
                candle = _parse_candle(row, tf)
            except ValueError as error:
                self.problems.append(f"{path.name} row {number}: {error}, row skipped.")
                continue
            if candle.start in candles:
                self.problems.append(
                    f"{path.name} row {number}: duplicate start '{row['start']}', "
                    "the later row is used."
                )
            candles[candle.start] = candle
        return [candles[start] for start in sorted(candles)]


def _is_sample_dir(path: Path) -> bool:
    try:
        if path.resolve().name.lower() == SAMPLE_DIR.name:
            return True
        return path.samefile(SAMPLE_DIR)
    except OSError:
        return False


def load_companies(
    path: Path | str, excluded: Callable[[Company], bool] = lambda company: False
) -> tuple[list[Company], list[str]]:
    """Companies for which `excluded` is true are left out, with their bad-value lines."""
    path = Path(path)
    problems: list[str] = []
    try:
        rows = _read_rows(path, COMPANY_COLUMNS, problems)
    except FileNotFoundError:
        return [], [f"{path.name} not found, expected at {path.resolve()}"]

    companies: dict[str, Company] = {}
    left_out: set[str] = set()
    for number, row in rows:
        where = f"{path.name} row {number}"
        symbol = row["symbol"].upper()
        listing_date = board = qib = None
        bad_values: list[str] = []
        if row["listing_date"]:
            try:
                listing_date = _parse_date(row["listing_date"])
            except ValueError:
                bad_values.append(
                    f"{where}: bad listing_date '{row['listing_date']}', expected YYYY-MM-DD."
                )
        if row["board"]:
            if row["board"].lower() in BOARDS:
                board = row["board"].lower()
            else:
                bad_values.append(f"{where}: board '{row['board']}' is not mainboard or sme.")
        if row["qib_subscription"]:
            try:
                qib = Decimal(row["qib_subscription"])
                if not qib.is_finite() or qib < 0:
                    raise InvalidOperation
            except InvalidOperation:
                qib = None
                bad_values.append(f"{where}: bad qib_subscription '{row['qib_subscription']}'.")

        company = Company(symbol, row["name"] or symbol, listing_date, board, qib)
        if excluded(company) and symbol not in companies:
            left_out.add(symbol)  # say nothing about it, not even that its row is bad
        elif not SYMBOL_PATTERN.fullmatch(symbol):
            problems.append(f"{where}: invalid symbol '{row['symbol']}', row skipped.")
        elif symbol in companies or symbol in left_out:
            problems.append(f"{where}: duplicate symbol {symbol}, the first row is used.")
        else:
            companies[symbol] = company
            problems.extend(bad_values)
    return list(companies.values()), problems


def load_holidays(path: Path | str) -> tuple[set[date], list[str]]:
    path = Path(path)
    problems: list[str] = []
    try:
        rows = _read_rows(path, ("date",), problems)
    except FileNotFoundError:
        return set(), [f"{path.name} not found, expected at {path.resolve()}"]

    holidays: set[date] = set()
    for number, row in rows:
        try:
            holidays.add(_parse_date(row["date"]))
        except ValueError:
            problems.append(f"{path.name} row {number}: bad date '{row['date']}', row skipped.")
    return holidays, problems
