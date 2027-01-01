"""NSE's four files of a trading day: prices, indexes, splits and bonuses, new symbols.

A file counts as in only if it is usable. A usable file is kept in nse/<day>/ and not asked for
again. No token is sent.
"""

from __future__ import annotations

import csv
import io
import json
import time as clock
import urllib.error
import urllib.request
import zipfile
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from scanner import indmoney
from scanner.cup import cup_handle_rules as R
from scanner.cup import files

MOST_BYTES = 30_000_000  # of one answer
MOST_UNPACKED = 100_000_000  # of the price file
SECONDS_BETWEEN_CALLS = 1.0
SERIES = ("EQ", "BE", "BZ")
PRICES_NAME = "BhavCopy_NSE_CM_0_0_0_{}_F_0000.csv.zip"
INDEX_NAME = "ind_close_all_{}.csv"
ACTIONS_NAME = "corporate-actions.json"
RENAMED_NAME = "symbolchange.csv"

Get = Callable[[str], tuple[int, bytes]]

_asked: float | None = None  # one request a second in the whole process


class Waiting(Exception):
    """A file is not in yet. The text names it."""

    def __init__(self, text: str, missing: bool = False) -> None:
        super().__init__(text)
        self.missing = missing  # NSE answered 404 for the price file of a regular day


class Closed(Exception):
    """No trading that day."""


@dataclass
class Files:
    prices: dict  # as R.read_prices
    previous: dict[str, float]  # NSE's own "previous close" of each share
    index: tuple  # Nifty 50, Nifty 500
    actions: dict  # as R.read_actions
    rows: list  # NSE's list of splits and bonuses as it came
    renamed: dict  # as R.read_renamed
    names: dict  # symbol -> company


def get(url: str) -> tuple[int, bytes]:
    """(status, body). Raises OSError, HTTPException or ValueError if there is no usable answer."""
    global _asked
    if _asked is not None:
        clock.sleep(max(0.0, _asked + SECONDS_BETWEEN_CALLS - clock.monotonic()))
    _asked = clock.monotonic()
    request = urllib.request.Request(url, headers={"User-Agent": "candle-scanner/1.0"})
    try:
        with indmoney._opener.open(request, timeout=indmoney.TIMEOUT_SECONDS) as response:
            status, body = response.status, response.read(MOST_BYTES + 1)
    except urllib.error.HTTPError as error:
        with error:
            status, body = error.code, error.read(MOST_BYTES + 1)
    if len(body) > MOST_BYTES:
        raise ValueError("the answer is too large")
    return status, body


def _date(day: int) -> datetime:
    return datetime.strptime(str(day), "%Y%m%d")


def prices_url(day: int) -> str:
    return R.PRICES_URL.replace("{yyyymmdd}", str(day))


def index_url(day: int) -> str:
    return R.INDEX_URL.replace("{ddmmyyyy}", f"{_date(day):%d%m%Y}")


def actions_url(day: int) -> str:
    return R.ACTIONS_URL.replace("{dd-mm-yyyy}", f"{_date(day):%d-%m-%Y}")


def _price_rows(raw: bytes, day: int) -> tuple[dict, dict, dict]:
    """(prices, previous closes, names). Raises if the file is not that day's price file."""
    with zipfile.ZipFile(io.BytesIO(raw)) as packed:
        members = packed.infolist()
        if len(members) != 1 or members[0].file_size > MOST_UNPACKED:
            raise ValueError("not one file of a usable size")
        text = packed.read(members[0]).decode("utf-8-sig")
    rows = list(csv.DictReader(io.StringIO(text)))
    wanted = f"{_date(day):%Y-%m-%d}"
    if not rows or any((row.get("TradDt") or "").strip() != wanted for row in rows):
        raise ValueError("not of that day")
    prices = R.read_prices(raw)
    if not prices:
        raise ValueError("no shares")
    previous, names = {}, {}
    for row in rows:
        symbol = row["TckrSymb"].strip()
        if row["SctySrs"].strip() not in SERIES or symbol not in prices:
            continue
        if row["ISIN"] != prices[symbol][5]:
            continue
        try:
            previous[symbol] = float(row["PrvsClsgPric"])
        except (KeyError, TypeError, ValueError):
            pass
        name = (row.get("FinInstrmNm") or "").strip()
        if name:
            names[symbol] = name
    return prices, previous, names


def _index(raw: bytes, day: int) -> tuple[float, float]:
    text = raw.decode("utf-8-sig")
    wanted = f"{_date(day):%d-%m-%Y}"
    rows = list(csv.DictReader(io.StringIO(text)))
    if not rows or any((row.get("Index Date") or "").strip() != wanted for row in rows):
        raise ValueError("not of that day")
    return R.read_index(text)


def _actions(raw: bytes) -> tuple[list, dict]:
    rows = json.loads(raw.decode("utf-8-sig"))
    keys = ("symbol", "series", "subject", "exDate")
    if not isinstance(rows, list) or not all(
        isinstance(row, dict) and all(isinstance(row.get(k), str) for k in keys) for row in rows
    ):
        raise ValueError("not a list of records")
    return rows, R.read_actions(rows)


def _renamed(raw: bytes) -> bytes:
    rows = csv.reader(io.StringIO(raw.decode("latin1")), skipinitialspace=True)
    if sum(len(row) == 4 for row in rows) < 100:
        raise ValueError("not the list of new symbols")
    return raw


def _one(path: Path, url: str, read: Callable, get: Get) -> tuple[object, int]:
    """(what is in the file, 200) or (None, status). The kept file is used if it is usable."""
    try:
        return read(path.read_bytes()), 200
    except Exception:  # not kept yet, or damaged
        pass
    try:
        status, body = get(url)
        if status != 200:
            return None, status
        found = read(body)
    except Exception:  # no connection, too large, not what was asked for
        return None, 0
    files.write(path, body)
    return found, 200


def fetch_day(folder: Path, day: int, after: int, regular: bool, get: Get = get,
              memo: dict | None = None) -> Files:
    """The four files of `day`. `after` is the last day in the store. Raises Waiting or Closed.

    `memo` is shared by the days of one run, so the list of new symbols is asked for once.
    """
    kept = files.nse_day(folder, day)
    memo = {} if memo is None else memo
    text = f"{_date(day):%d %b %Y}"
    found, status = _one(kept / PRICES_NAME.format(day), prices_url(day),
                         lambda raw: _price_rows(raw, day), get)
    if found is None:
        if status == 404 and not regular:
            raise Closed(text)
        raise Waiting(f"NSE's price file of {text}", missing=status == 404)
    prices, previous, names = found
    index, _ = _one(kept / INDEX_NAME.format(f"{_date(day):%d%m%Y}"), index_url(day),
                    lambda raw: _index(raw, day), get)
    if index is None:
        raise Waiting(f"NSE's index file of {text}")
    actions, _ = _one(kept / ACTIONS_NAME, actions_url(day), _actions, get)
    if actions is None:
        raise Waiting(f"NSE's list of splits and bonuses of {text}")
    path = kept / RENAMED_NAME
    if not path.exists() and "renamed" in memo:
        files.write(path, memo["renamed"])
    renamed, _ = _one(path, R.RENAMED_URL, _renamed, get)
    if renamed is None:
        raise Waiting("NSE's list of new symbols")
    memo["renamed"] = renamed
    rows, by = actions
    return Files(prices, previous, index, by, rows, R.read_renamed(renamed, after, day), names)


def holiday(day: int, later: list[int], get: Get) -> bool:
    """A regular day without a price file is a holiday that nse_holidays.csv lacks if it has no
    index file either and the price file of a later regular day is there."""
    try:
        if get(index_url(day))[0] != 404:
            return False
        for other in later[:5]:
            status, body = get(prices_url(other))
            if status == 200:
                _price_rows(body, other)
                return True
    except Exception:
        return False
    return False
