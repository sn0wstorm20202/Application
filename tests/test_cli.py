"""End to end through main(argv) and `python -m scanner`."""

import subprocess
import sys
from pathlib import Path

import pytest

from helpers import (
    at, breakout15, d1, listing_daily, opening, setup15, write_data,
)
from scanner import __main__ as cli

ROOT = Path(__file__).resolve().parent.parent

SHOWN = ["Sample Low QIB Ltd", "Sample Signal Ltd", "Sample Breakout Closed Ltd", "Sample Setup Formed Ltd",
         "Sample Skipped Ltd"]
HIDDEN = ["NOSETUP", "No Setup"]


def scan_dir(capsys, path, as_of):
    assert cli.main(["--data-dir", str(path), "--as-of", as_of]) == 0
    return capsys.readouterr().out


def check_sample_output(out):
    company_lines = [line for line in out.splitlines() if " Ltd (" in line]
    assert len(company_lines) == 5
    for name, line in zip(SHOWN, company_lines):  # printed in State order
        assert line.startswith(f"[SAMPLE] {name} (")
    for text in HIDDEN:
        assert text not in out
    assert "SAMPLE DATA - NOT LIVE SIGNALS" in out
    assert "REPLAY" not in out
    assert "07 Aug 2025 11:00" in out
    assert out.isascii()


def test_case15_sample(capsys):
    assert cli.main(["--sample"]) == 0
    out = capsys.readouterr().out
    check_sample_output(out)
    assert "Market open" in out
    assert "Entry: 1,135.15 at 07 Aug 2025 09:15 IST" in out
    assert "Stop loss: 993.60" in out
    assert "move the stop to 1,146.50" in out
    assert "1,418.94" in out and "1,702.73" in out
    assert "Buy range: 1,104.00 to 1,236.48" in out


def test_case15_sample_as_a_subprocess():
    done = subprocess.run(
        [sys.executable, "-m", "scanner", "--sample"],
        cwd=ROOT, capture_output=True, text=True, timeout=60,
    )
    assert done.returncode == 0, done.stderr
    check_sample_output(done.stdout)


def test_sample_folder_by_another_route_is_labelled(capsys):
    out = scan_dir(capsys, ROOT / "sample_data", "2025-08-07 11:00")
    assert "SAMPLE DATA - NOT LIVE SIGNALS" in out
    assert "REPLAY" in out
    assert "[SAMPLE] Sample Signal Ltd" in out


def good_bars():
    return [*setup15(), breakout15(), opening(2, "09:30", 1006)]


def test_case14_problems_listed_while_other_companies_still_scan(tmp_path, capsys):
    lines = [
        "GOOD,Good Co,2025-08-04,mainboard,80",
        "BLANK,Blank Qib Co,2025-08-04,mainboard,",
        "LOW,Lowqib Co,2025-08-04,mainboard,22",
        "NOBOARD,No Board Co,2025-08-04,,22",
        "SMALL,Smallboard Co,2025-08-04,sme,300",
        "BROKEN,Broken Co,2025-08-04,mainboard,90",
    ]
    bars = {(s, "15m"): good_bars() for s in ("GOOD", "BLANK", "LOW", "SMALL")}
    bars.update({(s, "1d"): [listing_daily()] for s in ("GOOD", "BLANK", "LOW", "SMALL")})
    bars[("BROKEN", "15m")] = "start,open,high,low,close\nnonsense,1,2,1,2\n"
    out = scan_dir(capsys, write_data(tmp_path, lines, bars), "2025-08-05 10:00")

    assert "Good Co (GOOD) - Confirmed signal" in out
    assert "[SAMPLE]" not in out and "FILE DATA" in out
    problems = out.split("Data problems")[1]
    assert "Blank Qib Co (BLANK) - Confirmed signal" in out
    assert "Lowqib Co (LOW) - Confirmed signal" in out
    assert "NOBOARD: not checked, missing or invalid board." in problems
    assert "BLANK: not checked" not in problems and "LOW: not checked" not in problems
    assert "BROKEN_15m.csv row 2" in problems
    for text in ("SMALL", "Smallboard"):
        assert text not in out


def test_missing_companies_csv(tmp_path, capsys):
    out = scan_dir(capsys, tmp_path, "2025-08-05 10:00")
    assert "No matching companies." in out
    assert str((tmp_path / "companies.csv").resolve()) in out


def test_case7_replay_moves_from_breakout_closed_to_signal(tmp_path, capsys):
    path = write_data(
        tmp_path, ["GOOD,Good Co,2025-08-04,mainboard,80"],
        {("GOOD", "15m"): good_bars(), ("GOOD", "1d"): [listing_daily()]},
    )
    waiting = scan_dir(capsys, path, "2025-08-05 09:29")
    assert "Setup formed, waiting for breakout" in waiting

    signal = scan_dir(capsys, path, "2025-08-05 09:30")
    assert "Confirmed signal" in signal
    assert "Entry: 1,006.00 at 05 Aug 2025 09:30 IST" in signal


def test_case9_daily_file_only(tmp_path, capsys):
    daily = [listing_daily(), d1(2, 975, 980, 960, 975), d1(3, 995, 1010, 994, 1005)]
    path = write_data(
        tmp_path, ["DAY,Day Co,2025-08-04,mainboard,80"], {("DAY", "1d"): daily}
    )
    out = scan_dir(capsys, path, "2025-08-06 15:30")
    assert "Breakout closed, waiting for the next open" in out
    assert "FIRST  daily candle, 06 Aug 2025 09:15 to 15:30 IST" in out
    assert "expected 07 Aug 2025 09:15" in out


def test_case8_all_charts_closing_together_are_marked_first(tmp_path, capsys):
    bars = [*setup15(), breakout15(hhmm="15:15")]
    path = write_data(
        tmp_path, ["GOOD,Good Co,2025-08-04,mainboard,80"],
        {("GOOD", "15m"): bars, ("GOOD", "1d"): [listing_daily()]},
    )
    out = scan_dir(capsys, path, "2025-08-05 15:30")
    assert out.count("Good Co (GOOD)") == 1
    candle_lines = [line for line in out.splitlines() if " candle, " in line]
    assert len(candle_lines) >= 2
    assert all(line.strip().startswith("FIRST") for line in candle_lines)


def test_one_company_error_does_not_stop_the_others():
    class Feed:
        label = "FILE DATA"
        problems: list = []

        def get_candles(self, who, tf):
            if who.symbol == "BOOM":
                raise RuntimeError("kaput")
            return {"15m": good_bars(), "1d": [listing_daily()]}.get(tf.value, [])

    from helpers import company

    matches, problems = cli.scan(
        Feed(), [company(symbol="BOOM"), company(symbol="GOOD")], set(), at(2, "10:00")
    )
    assert [m.company.symbol for m in matches] == ["GOOD"]
    assert any("BOOM" in p for p in problems)


@pytest.mark.parametrize(
    "argv",
    [["--watch", "5", "--sample"], ["--watch", "5", "--as-of", "2025-08-05 10:00"],
     ["--watch", "0"], ["--as-of", "05-08-2025 10:00"]],
)
def test_bad_arguments_are_rejected(argv, capsys):
    with pytest.raises(SystemExit) as stopped:
        cli.main(argv)
    assert stopped.value.code == 2


def test_watch_survives_a_failed_scan_and_exits_cleanly(monkeypatch, capsys):
    calls = []

    def fake_run(args):
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("disk gone")

    def fake_sleep(seconds):
        if len(calls) == 2:
            raise KeyboardInterrupt

    monkeypatch.setattr(cli, "run_once", fake_run)
    monkeypatch.setattr(cli.time, "sleep", fake_sleep)
    assert cli.main(["--watch", "5"]) == 0
    assert len(calls) == 2
    assert "disk gone" in capsys.readouterr().out


def test_output_stays_plain_ascii_for_a_non_ascii_name(tmp_path, capsys):
    path = write_data(
        tmp_path, ["GOOD,Caf\u00e9 \u20b9 Co,2025-08-04,mainboard,80"],
        {("GOOD", "15m"): good_bars(), ("GOOD", "1d"): [listing_daily()]},
    )
    out = scan_dir(capsys, path, "2025-08-05 10:00")
    assert "(GOOD) - Confirmed signal" in out
    assert out.isascii()


def test_excluded_company_with_broken_rows_gives_no_output_at_all(tmp_path, capsys):
    broken = "start,open,high,low,close\nnonsense,1,2,1,2\n"
    path = write_data(
        tmp_path,
        ["SMALL,Smallboard Co,04-08-2025,sme,abc",
         "SMALL,Smallboard Co,2025-08-04,sme,90", "SMALL CO,Smallboard Co,2025-08-04,sme,90"],
        {("SMALL", "15m"): broken},
    )
    out = scan_dir(capsys, path, "2025-08-05 10:00")
    assert "No matching companies." in out
    assert "Data problems" not in out
    for text in ("SMALL", "row"):
        assert text not in out


def test_warning_when_the_holiday_file_has_no_dates_for_the_year(tmp_path, capsys):
    path = write_data(tmp_path, ["GOOD,Good Co,2025-08-04,mainboard,80"], {})
    warning = "WARNING: nse_holidays.csv has no dates for"
    assert warning not in scan_dir(capsys, path, "2025-08-05 10:00")
    assert f"{warning} 2031" in scan_dir(capsys, path, "2031-08-05 10:00")


def test_skipped_and_unknown_entries_are_printed_with_the_reason(tmp_path, capsys):
    late = [*good_bars()[:-1], opening(2, "09:45", 1050)]
    high = [*good_bars()[:-1], opening(2, "09:30", 1120.1)]
    path = write_data(
        tmp_path, ["LATE,Late Co,2025-08-04,mainboard,80", "HIGH,High Co,2025-08-04,mainboard,80"],
        {("LATE", "15m"): late, ("HIGH", "15m"): high,
         ("LATE", "1d"): [listing_daily()], ("HIGH", "1d"): [listing_daily()]},
    )
    out = scan_dir(capsys, path, "2025-08-05 10:00")
    assert "Late Co (LATE) - Entry price unknown, data missing" in out
    assert "no candle for 05 Aug 2025 09:30 IST" in out
    assert "1,050" not in out
    assert "High Co (HIGH) - Skipped, do not buy" in out
    assert "the next open, 1,120.10, was 12.01% above the listing-day high" in out


@pytest.mark.parametrize("argv, port, watch", [
    (["--web"], 8765, None), (["--web", "8800"], 8800, None),
    (["--web", "--watch", "30"], 8765, 30), (["--sample", "--web"], 8765, None),
])
def test_web_arguments(argv, port, watch):
    args = cli.parse_args(argv)
    assert (args.web, args.watch) == (port, watch)


@pytest.mark.parametrize("argv", [
    ["--web", "--as-of", "2025-08-05 10:00"], ["--web", "0"], ["--web", "65536"], ["--web", "x"],
])
def test_bad_web_arguments(argv, capsys):
    with pytest.raises(SystemExit) as stopped:
        cli.main(argv)
    assert stopped.value.code == 2


def test_web_port_in_use(monkeypatch, capsys):
    def taken(port, monitor):
        raise OSError

    # Free at the first look, taken by another program when the server starts. The real probe
    # would ask whatever runs on port 8765.
    looks = iter(["", "other"])
    monkeypatch.setattr(cli.web, "in_use", lambda port: next(looks))
    monkeypatch.setattr(cli.web, "make_server", taken)
    assert cli.main(["--sample", "--web"]) == 1
    assert capsys.readouterr().out == (
        "Cannot start the page: port 8765 is used by another program. Close that program, or name "
        "another port, for example --web 8766.\n")


def listed_today():
    from datetime import datetime
    from decimal import Decimal

    from scanner.ipos import Ipo, IpoBook
    from scanner.market import IST

    found = Ipo("new-ipo", "New Ltd", "mainboard", "closed", qib=Decimal("80"), final=True,
                nse_symbol="NEWCO", nse_listing_date=datetime.now(IST).date())
    return IpoBook([found], None, False, [])


def test_live_scans_a_company_known_only_from_the_ipo_list(tmp_path, monkeypatch, capsys):
    scanned = []

    class Feed:
        label = "INDMONEY DATA"
        problems: list = []

        def get_candles(self, who, tf):
            scanned.append(who.symbol)
            return []

    monkeypatch.setattr(cli, "make_feed", lambda args, now: Feed())
    monkeypatch.setattr(cli.ipos, "refresh", lambda data_dir, now: listed_today())
    assert cli.main(["--live", "--data-dir", str(tmp_path)]) == 0
    assert "NEWCO" in scanned
    assert "companies.csv not found" not in capsys.readouterr().out

    def no_fetch(data_dir, now):
        raise AssertionError("--as-of must not fetch")

    monkeypatch.setattr(cli.ipos, "refresh", no_fetch)
    assert cli.main(["--live", "--data-dir", str(tmp_path), "--as-of", "2025-08-05 10:00"]) == 0
