"""Where the cup and handle files are, how they are locked and how they are saved. No numpy."""

from __future__ import annotations

import json
import os
import time
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path

FOLDER = "cup"  # in the data folder
VERSIONS = ("FINAL", "RAW")
CHARTS = ("DAILY", "HOUR", "QUARTER", "FIVE")  # this order: the older books are worked out first
NAMES = {"DAILY": "DAILY", "HOUR": "1 HOUR", "QUARTER": "15 MIN", "FIVE": "5 MIN"}
KEYS = {"five": "FIVE", "quarter": "QUARTER", "hour": "HOUR"}  # candle store -> chart
MINUTES = {"FIVE": 5, "QUARTER": 15, "HOUR": 60}  # of one candle
DAY_MINUTES = 5  # of the candles in new/<day>.json
FIVE_FOLDER = "candles-5-minute-to-31-dec-2026"  # in the pack
PARTIAL = "CUP_PARTIAL"  # set for an evening job while 5-minute histories are still to ask
TRIES = 10  # to put a file in place while a reader holds the old one
SETTLE = timedelta(seconds=20)  # a candle is final this long after its end, as in the IPO scan
PACK_PATH = r"D:\Backktests\Cup and Handle Strategy\7 App prompt\cup-and-handle-app-pack"


def pack_path() -> Path:
    """Read at call time, so CUP_PACK of now counts."""
    return Path(os.environ.get("CUP_PACK") or PACK_PATH)


class Busy(Exception):
    """Another process holds the lock."""


def key_of(chart: str) -> str:
    """The candle store of a short chart: "FIVE" -> "five"."""
    return next(key for key, of in KEYS.items() if of == chart)


def slug(version: str, chart: str) -> str:
    return f"{version}-{chart}".lower()


def store(folder: Path) -> Path:
    return Path(folder) / "store.json"


def book(folder: Path, version: str, chart: str) -> Path:
    return Path(folder) / "books" / f"{slug(version, chart)}.json"


def view(folder: Path, version: str, chart: str, what: str) -> Path:
    """`what` is the end of the name, for example "live.json" or "details.jsonl"."""
    return Path(folder) / "views" / f"{slug(version, chart)}-{what}"


def summary(folder: Path) -> Path:
    return Path(folder) / "views" / "summary.json"


def activity(folder: Path) -> Path:
    return Path(folder) / "activity.jsonl"


def status(folder: Path) -> Path:
    return Path(folder) / "status.json"


def nse_day(folder: Path, day: int) -> Path:
    return Path(folder) / "nse" / str(day)


def wanted(folder: Path) -> Path:
    return Path(folder) / "wanted.json"


def ex_today(folder: Path) -> Path:
    return Path(folder) / "ex-today.json"


def new_day(folder: Path, day: int) -> Path:
    return Path(folder) / "new" / f"{day}.json"


def again(folder: Path, day: int) -> Path:
    return Path(folder) / "new" / f"{day}-again.json"


def history_file(folder: Path, symbol: str) -> Path:
    return Path(folder) / "new" / "history" / f"{symbol}.json"


def read_json(path: Path) -> dict:
    """{} for a file that is missing or cannot be read."""
    try:
        found = json.loads(Path(path).read_text(encoding="utf-8"))
        return found if isinstance(found, dict) else {}
    except (OSError, ValueError):
        return {}


def read_day(path: Path) -> dict:
    """A day file or second answer of 5-minute candles. {} also for one of another length."""
    doc = read_json(path)
    return doc if doc.get("minutes") == DAY_MINUTES else {}


def dump(data: dict) -> bytes:
    return json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def slots(day: int, minutes: int = 5) -> list[int]:
    """The starts of the candles of a day, as yyyymmddhhmm: 75 of 5 minutes, 25 of 15."""
    return [day * 10000 + at // 60 * 100 + at % 60 for at in range(555, 930, minutes)]


def last_candle(now: datetime) -> int | None:
    """The start of today's last finished 5-minute candle, None before 09:20:20."""
    opening = now.replace(hour=9, minute=15, second=0, microsecond=0)
    done = (now - SETTLE - opening) // timedelta(minutes=5)
    if done < 1:
        return None
    return slots(int(f"{now:%Y%m%d}"))[min(done, 75) - 1]


def replace(part: Path, path: Path) -> None:
    """Put a finished file in place. On Windows a reader can hold the old one for a moment."""
    for tried in range(1, TRIES + 1):
        try:
            os.replace(part, path)
            return
        except PermissionError:
            if tried == TRIES:
                raise
            time.sleep(0.1)


def flush(path: Path) -> None:
    """Put a file that is written and closed on the disk, so that a power cut cannot lose it."""
    with open(path, "r+b") as file:
        os.fsync(file.fileno())


def write(path: Path, data: bytes) -> None:
    """Under another name first, then put in place of the old file."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    part = path.with_name(f"{path.name}.part")
    with open(part, "wb") as file:
        file.write(data)
        file.flush()
        os.fsync(file.fileno())
    replace(part, path)


@contextmanager
def lock(path: Path) -> Iterator[None]:
    """One try, no waiting. The system frees the lock when a process ends, however it ends."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a+b") as file:
        if os.name == "nt":
            import msvcrt

            def take() -> None:
                file.seek(0)
                msvcrt.locking(file.fileno(), msvcrt.LK_NBLCK, 1)

            def free() -> None:
                file.seek(0)
                msvcrt.locking(file.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            def take() -> None:
                fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)

            def free() -> None:
                fcntl.flock(file, fcntl.LOCK_UN)

        try:
            take()
        except OSError:
            raise Busy(path.name) from None
        try:
            yield
        finally:
            free()
