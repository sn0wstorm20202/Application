"""python -m scanner.cup [evening|morning|update|backtest]"""

from __future__ import annotations

import argparse
import os
import sys
from datetime import datetime
from pathlib import Path

from scanner.cup import files, jobs
from scanner.feed import load_holidays
from scanner.market import IST

HOLIDAYS_FILE = Path(__file__).resolve().parents[2] / "nse_holidays.csv"


def _upto(text: str) -> int:
    try:
        datetime.strptime(text, "%Y%m%d%H%M")
    except ValueError:
        raise argparse.ArgumentTypeError("expected yyyymmddhhmm") from None
    return int(text)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m scanner.cup",
                                     description="The cup and handle jobs. Paper only.")
    parser.add_argument("job", nargs="?", default="evening",
                        choices=("evening", "morning", "update", "backtest"))
    parser.add_argument("--data-dir", default="data", help="folder with the data")
    parser.add_argument("--upto", type=_upto, metavar="yyyymmddhhmm",
                        help="start of the last finished 5-minute candle (update)")
    args = parser.parse_args(argv)
    folder = Path(args.data_dir) / files.FOLDER

    def clock() -> datetime:
        return datetime.now(IST)

    if args.job == "backtest":
        return jobs.backtest(folder, clock)
    if args.job == "morning":
        return jobs.morning(folder, clock)
    holidays, problems = load_holidays(HOLIDAYS_FILE)
    for problem in problems:
        print(problem.encode("ascii", "replace").decode())
    if args.job == "evening":
        return jobs.evening(folder, clock, holidays=holidays,
                            partial=os.environ.get(files.PARTIAL) == "1")
    upto = args.upto or files.last_candle(clock())
    if upto is None:
        print("No 5-minute candle of today is finished yet.")
        return jobs.DONE
    return jobs.update(folder, clock, upto, holidays)


if __name__ == "__main__":
    sys.exit(main())
