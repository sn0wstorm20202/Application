"""Candles of completed days from INDmoney, each fetched once and kept in the data folder."""

from __future__ import annotations

import hashlib
import json
from datetime import date, datetime, time, timedelta
from pathlib import Path

from scanner.indmoney import WINDOWS, Fetch, IndmoneyFeed, http_get
from scanner.market import IST, Candle, Company, Timeframe

INTRADAY_FROM = date(2024, 8, 1)  # INDmoney has only daily candles for earlier listings


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def save(path: Path, data: dict) -> None:
    text = json.dumps(data, separators=(",", ":"))
    path.parent.mkdir(parents=True, exist_ok=True)
    part = path.with_suffix(".part")
    part.write_text(f"{_digest(text)}\n{text}", encoding="utf-8", newline="")
    part.replace(path)


def load(path: Path) -> dict | None:
    """None if the file is missing or damaged. Other OSErrors go up."""
    try:
        digest, _, text = path.read_bytes().decode("utf-8").partition("\n")
        if digest != _digest(text):
            return None
        return json.loads(text)
    except (FileNotFoundError, ValueError):
        return None


def _day(row: dict) -> date:
    try:
        return datetime.fromtimestamp(int(row["ts"]), IST).date()
    except (KeyError, TypeError, ValueError, OverflowError, OSError):
        raise ValueError("INDmoney sent a candle without a usable time") from None


def _prices(rows: list[dict], first: date, last: date) -> list[tuple]:
    """What must not have changed about the kept days."""
    found = [
        tuple(row.get(name) for name in ("ts", "o", "h", "l", "c"))
        for row in rows if first <= _day(row) <= last
    ]
    return sorted(found, key=str)


class HistoryFeed(IndmoneyFeed):
    """Candles of completed days only. Each is fetched once and kept in `folder`."""

    background = True

    def __init__(
        self,
        folder: Path,
        now: datetime,
        fetch: Fetch = http_get,
        token: str | None = None,
    ) -> None:
        def counted(url: str, token: str) -> tuple[int, bytes]:
            self.requests += 1
            return fetch(url, token)

        super().__init__(folder, now, wall=now, fetch=counted, token=token)
        self.folder = Path(folder)
        self.requests = 0
        self.rescaled = 0  # companies whose kept files were thrown away

    def _path(self, symbol: str, tf: Timeframe) -> Path:
        return self.folder / "candles" / f"{symbol}_{tf.value}.json"

    def chart(self, company: Company, tf: Timeframe, through: date) -> list[Candle]:
        """From the listing date to `through`, or to yesterday if that is earlier."""
        listing = company.listing_date
        through = min(through, self._now.date() - timedelta(days=1))
        if through < listing or (tf is not Timeframe.D1 and listing < INTRADAY_FROM):
            return []
        kept = load(self._path(company.symbol, tf))
        if kept is not None and (
            kept["from"] != listing.isoformat()
            or kept.get("hole", True)  # an empty answer may have been a fault, so ask again
            or date.fromisoformat(kept["until"]) > self._now.date()  # the clock was ahead then
        ):
            kept = None
        if kept is None or date.fromisoformat(kept["until"]) <= through:
            kept = self._fetch_rows(company, tf, kept, through)
        candles = self._candles(company.symbol, tf, kept["rows"])
        return [c for c in candles if c.start.date() <= through]

    def forget(self, symbol: str) -> None:
        """Have the next run ask for every candle of this company again."""
        for tf in Timeframe:
            self._path(symbol, tf).unlink(missing_ok=True)

    def _fetch_rows(
        self, company: Company, tf: Timeframe, kept: dict | None, through: date
    ) -> dict:
        """Ask for the days that are not kept yet, saving after every answer."""
        listing = company.listing_date
        code = self._scrip_code(company.symbol)
        rows: list[dict] = kept["rows"] if kept else []
        until = date.fromisoformat(kept["until"]) if kept else listing
        last = max(map(_day, rows), default=None)  # asked for again, to see that it still holds
        first = last or until
        if last and tf is Timeframe.D1:
            # As many kept days as fit into the same request: a split can be worked in late.
            first = min(last, max(listing, through + timedelta(days=1) - WINDOWS[tf]))
        hole = False
        while first <= through:
            end = min(first + WINDOWS[tf], through + timedelta(days=1))
            answer = self._window(
                code, tf, datetime.combine(first, time(0), IST), datetime.combine(end, time(0), IST)
            )
            found = [row for row in answer if first <= _day(row) < end]
            hole = hole or not found
            if last is not None:
                if _prices(found, first, last) != _prices(rows, first, last):
                    # A split or bonus rescales old prices, so nothing kept can be trusted.
                    self.forget(company.symbol)
                    self.rescaled += 1
                    return self._fetch_rows(company, tf, None, through)
                found = [row for row in found if _day(row) > last]
                last = None
            rows = rows + found
            until = max(until, end)
            kept = {"from": listing.isoformat(), "until": until.isoformat(), "hole": hole,
                    "rows": rows}
            save(self._path(company.symbol, tf), kept)
            first = end
        return kept
