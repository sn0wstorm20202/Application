"""CSV loading: bad input gives a problem line, never a crash (case 14)."""

from decimal import Decimal as D
from pathlib import Path

import pytest

from helpers import at, company
from scanner.feed import CsvFeed, load_companies, load_holidays
from scanner.market import Timeframe

HEADER = "start,open,high,low,close\n"
GOOD = "2025-08-04 09:15,100,110,90,105\n"


def read(tmp_path, text, tf=Timeframe.M15, encoding="utf-8"):
    (tmp_path / "candles").mkdir(exist_ok=True)
    (tmp_path / "candles" / f"TEST_{tf.value}.csv").write_text(text, encoding)
    feed = CsvFeed(tmp_path)
    return feed.get_candles(company(), tf), feed.problems


@pytest.mark.parametrize(
    "row",
    [
        "04-08-2025 09:30,100,110,90,105",   # date reformatted by Excel
        "2025-08-04 09:30,abc,110,90,105",
        "2025-08-04 09:30,-5,110,90,105",
        "2025-08-04 09:30,0,110,0,105",
        "2025-08-04 09:30,NaN,110,90,105",
        "2025-08-04 09:30,Infinity,110,90,105",
        "2025-08-04 09:30,100,90,110,105",   # high below low
        "2025-08-04 09:30,120,110,90,105",   # open outside
        "2025-08-04 09:30,100,110,90,80",    # close outside
        "2025-08-04 09:20,100,110,90,105",   # off the grid
        "2025-08-04 09:00,100,110,90,105",   # before the session
        "2025-08-04 15:30,100,110,90,105",   # after the session
        "2025-08-04 09:30,100",              # short row
    ],
)
def test_bad_row_is_skipped_with_file_and_row(tmp_path, row):
    candles, problems = read(tmp_path, HEADER + GOOD + row + "\n")
    assert [c.start for c in candles] == [at(1, "09:15")]
    [line] = problems
    assert "TEST_15m.csv" in line and "3" in line


def test_hour_candle_must_start_on_the_hour_grid(tmp_path):
    text = HEADER + "2025-08-04 09:30,100,110,90,105\n2025-08-04 15:15,100,110,90,105\n"
    candles, problems = read(tmp_path, text, Timeframe.H1)
    assert [(c.start, c.end) for c in candles] == [(at(1, "15:15"), at(1, "15:30"))]
    assert len(problems) == 1


def test_daily_candle_spans_the_session(tmp_path):
    candles, _ = read(tmp_path, HEADER + "2025-08-04,100,110,90,105\n", Timeframe.D1)
    assert [(c.start, c.end) for c in candles] == [(at(1, "09:15"), at(1, "15:30"))]


def test_bom_extra_columns_and_half_up_rounding(tmp_path):
    text = "start,open,high,low,close,volume\n2025-08-04 09:15,100.005,110,90,105,7\n"
    [c], problems = read(tmp_path, text, encoding="utf-8-sig")
    assert c.open == D("100.01")
    assert problems == []


def test_duplicate_start_keeps_the_last_row(tmp_path):
    candles, problems = read(tmp_path, HEADER + GOOD + "2025-08-04 09:15,101,111,91,106\n")
    assert [c.open for c in candles] == [D("101")]
    assert len(problems) == 1


def test_missing_candle_file_is_empty_and_not_a_problem(tmp_path):
    feed = CsvFeed(tmp_path)
    assert feed.get_candles(company(), Timeframe.M15) == []
    assert feed.problems == []


def test_missing_column_skips_the_file(tmp_path):
    candles, problems = read(tmp_path, "start,open,high,low\n2025-08-04 09:15,1,2,1\n")
    assert candles == []
    assert "TEST_15m.csv" in problems[0]


def test_non_utf8_file_is_a_problem(tmp_path):
    candles, problems = read(tmp_path, HEADER + GOOD, encoding="utf-16")
    assert candles == []
    assert "TEST_15m.csv" in problems[0]


def test_file_locked_by_excel_is_a_problem(tmp_path, monkeypatch):
    def locked(*args, **kwargs):
        raise PermissionError

    monkeypatch.setattr(Path, "read_text", locked)
    feed = CsvFeed(tmp_path)
    assert feed.get_candles(company(), Timeframe.M15) == []
    assert "TEST_15m.csv" in feed.problems[0]


def test_companies_rows_are_validated(tmp_path):
    path = tmp_path / "companies.csv"
    path.write_text(
        "symbol,name,listing_date,board,qib_subscription\n"
        "good,First,2025-08-04,MainBoard,112.4\n"
        "GOOD,Second,2025-08-04,mainboard,99\n"
        "../evil,Bad,2025-08-04,mainboard,99\n"
        "ABCDEFGHIJKLMNOPQRSTU,TooLong,2025-08-04,mainboard,99\n"
        "EXCEL,Excel,04-08-2025,mainboard,99\n"
        "NOQIB,NoQib,2025-08-04,sme,\n",
        "utf-8",
    )
    companies, problems = load_companies(path)
    by_symbol = {c.symbol: c for c in companies}
    assert list(by_symbol) == ["GOOD", "EXCEL", "NOQIB"]
    assert (by_symbol["GOOD"].name, by_symbol["GOOD"].board) == ("First", "mainboard")
    assert by_symbol["EXCEL"].listing_date is None
    assert by_symbol["NOQIB"].qib is None
    assert len(problems) == 4  # duplicate, two bad symbols, bad date


def test_missing_companies_file_states_the_expected_path(tmp_path):
    companies, [problem] = load_companies(tmp_path / "companies.csv")
    assert companies == []
    assert str((tmp_path / "companies.csv").resolve()) in problem


def test_bad_holiday_row_is_skipped(tmp_path):
    path = tmp_path / "h.csv"
    path.write_text("date\n2025-08-06\n06-08-2025\n", "utf-8")
    holidays, problems = load_holidays(path)
    assert len(holidays) == 1 and len(problems) == 1


def test_a_row_that_conflicts_with_an_excluded_one_is_reported(tmp_path):
    path = tmp_path / "companies.csv"
    path.write_text(
        "symbol,name,listing_date,board,qib_subscription\n"
        "TWICE,A,2025-08-04,sme,90\n"
        "TWICE,A,2025-08-04,mainboard,90\n"
        "OTHER,B,2025-08-04,mainboard,90\n"
        "OTHER,B,2025-08-04,sme,90\n",
        "utf-8",
    )
    companies, problems = load_companies(path, lambda c: c.board == "sme")
    assert [c.symbol for c in companies] == ["OTHER"]
    assert "row 3: duplicate symbol TWICE" in problems[0]
    assert "row 5: duplicate symbol OTHER" in problems[1]
