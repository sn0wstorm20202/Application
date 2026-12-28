"""The app must pick exactly the trades that were backtested.

The real candles are not in the repository. The test reads replay-pack.zip from the
folder that holds this project, or from the path in REPLAY_PACK, and is skipped if
there is none.
"""

import csv
import os
import zipfile
from decimal import Decimal
from pathlib import Path

import pytest

from scanner.feed import CsvFeed, load_companies, load_holidays
from scanner.ipo_breakout import LAST_SHOWN_DAY, find_match
from scanner.market import State, Timeframe, TradingCalendar, build_candle_set, session_close

PACK = Path(
    os.environ.get("REPLAY_PACK", Path(__file__).resolve().parents[2] / "replay-pack.zip")
)
PAISA = Decimal("0.01")


def outcome(match):
    if match is None:
        return ("NONE",)
    if match.state is not State.SIGNAL:
        return (match.state.name,)
    first = match.breakouts[0]
    start = f"{first.start:%Y-%m-%d}" if first.timeframe is Timeframe.D1 else (
        f"{first.start:%Y-%m-%d %H:%M}")
    return ("SIGNAL", first.timeframe.value, start, f"{match.entry_at:%Y-%m-%d %H:%M}")


@pytest.mark.skipif(not PACK.is_file(), reason="replay-pack.zip not found")
def test_replay_matches_the_backtest(tmp_path):
    with zipfile.ZipFile(PACK) as pack:
        pack.extractall(tmp_path)
    feed = CsvFeed(tmp_path)
    companies, problems = load_companies(tmp_path / "companies.csv")
    holidays, holiday_problems = load_holidays(tmp_path / "nse_holidays.csv")
    raw = {c.symbol: {tf: feed.get_candles(c, tf) for tf in Timeframe} for c in companies}
    assert problems + holiday_problems + feed.problems == []
    calendar = TradingCalendar(
        holidays, {c.start.date() for charts in raw.values() for ch in charts.values() for c in ch}
    )
    with open(tmp_path / "expected.csv", encoding="utf-8", newline="") as file:
        expected = {row["symbol"]: row for row in csv.DictReader(file)}
    assert len(expected) == len(companies) == 213

    wrong = []
    for company in companies:
        now = session_close(calendar.nth_day(company.listing_date, LAST_SHOWN_DAY))
        match, _ = find_match(company, build_candle_set(raw[company.symbol], now), calendar, now)
        row = expected[company.symbol]
        want = (row["result"],)
        if row["result"] == "SIGNAL":
            want += (row["first_chart"], row["breakout_candle_start"], row["entry_at"])
        got = outcome(match)
        if got != want:
            wrong.append((company.symbol, want, got))
        elif match and match.state is State.SIGNAL:
            for name in ("entry_price", "stop_loss", "listing_day_high"):
                if abs(getattr(match, name) - Decimal(row[name])) > PAISA:
                    wrong.append((company.symbol, name, row[name], getattr(match, name)))
    assert wrong == []
