"""Candles of completed days from INDmoney, each fetched once and kept in the data folder.

HistoryFeed serves the backtest, LiveFeed the live scan, PaperFeed the paper trades, DayFeed the
times in the activity of a stock.
"""

from __future__ import annotations

import hashlib
import json
import threading
from dataclasses import replace
from datetime import date, datetime, time, timedelta
from pathlib import Path

from scanner import nse_daily
from scanner.indmoney import (
    CHART_NAMES,
    EARLIER_DAYS,
    FOLLOWED_FOR,
    INTERVALS,
    WINDOWS,
    Fetch,
    IndmoneyFeed,
    _epoch_ms,
    _reason,
    http_get,
)
from scanner.market import IST, Candle, Company, Timeframe

INTRADAY_FROM = date(2024, 8, 1)  # INDmoney has only daily candles for earlier listings
LIVE_FOLDER = "live"  # in the data folder; not the backtest's, as two threads must not share files
PAPER_FOLDER = "paper"  # in the data folder, likewise
CODES_PER_CALL = 5
CHECK_AT = time(9, 0)  # a split is worked in on its morning
ASK_AGAIN = timedelta(hours=1)  # for all days of a company whose kept ones look wrong
COMPARED_DAYS = timedelta(days=7)  # kept daily candles compared with every answer


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def save(path: Path, data: dict) -> None:
    text = json.dumps(data, separators=(",", ":"))
    path.parent.mkdir(parents=True, exist_ok=True)
    part = path.with_name(f"{path.stem}.{threading.get_ident()}.part")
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


def _is_of(row: object, day: date) -> bool:
    """True if this row is of that day, or has no usable time, which is then reported."""
    try:
        return _day(row) == day
    except ValueError:
        return True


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
    nse_files = 60

    def __init__(
        self,
        folder: Path,
        now: datetime,
        fetch: Fetch = http_get,
        token: str | None = None,
        nse_fetch: nse_daily.Fetch = http_get,
    ) -> None:
        def counted(url: str, token: str) -> tuple[int, bytes]:
            self.requests += 1
            return fetch(url, token)

        super().__init__(folder, now, wall=now, fetch=counted, token=token, nse_fetch=nse_fetch)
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
        hole = bool(kept and kept.get("hole"))
        while first <= through:
            end = min(first + WINDOWS[tf], through + timedelta(days=1))
            answer = self._window(
                code, tf, datetime.combine(first, time(0), IST), datetime.combine(end, time(0), IST)
            )
            if tf is Timeframe.D1 and end > through:
                answer = self._with_last_day(code, answer, first, end)
            found = [row for row in answer if first <= _day(row) < end]
            hole = hole or (not found and self._is_hole(first, end))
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
                    "rows": rows, **self._times(kept)}
            save(self._path(company.symbol, tf), kept)
            first = end
        return kept

    def _with_last_day(self, code: str, rows: list[dict], first: date, end: date) -> list[dict]:
        """The daily rows with the last day before `end`, if INDmoney has it after all.

        For hours after midnight it can answer the same request with an old copy that lacks the
        newest day, and a request for another moment with the whole chart.
        """
        last = end - timedelta(days=1)
        while last.weekday() >= 5:
            last -= timedelta(days=1)
        if last < first or any(_day(row) == last for row in rows):
            return rows
        start = max(first, last - timedelta(days=7))
        # The next day's candle starts hours later, so these seconds only make it another request.
        aside = timedelta(seconds=1 + self._now.minute * 60 + self._now.second)
        try:
            more = self._window(
                code, Timeframe.D1, datetime.combine(start, time(0), IST),
                datetime.combine(end, time(0), IST) + aside)
        except ValueError:
            return rows
        newest = max(map(_day, rows), default=first - timedelta(days=1))
        if _prices(more, start, newest) != _prices(rows, start, newest):
            return rows  # not on the same scale, so nothing is mixed
        return rows + [row for row in more if newest < _day(row) < end]

    def _latest(self, tf: Timeframe, codes: list[str], first: date) -> dict:
        """The rows of each code since `first`, or its ValueError. Raises ValueError for them all."""
        start = datetime.combine(first, time(0), IST)
        today = self._now.date()
        body = self._get(
            f"/market/historical/{INTERVALS[tf]}",
            **{"scrip-codes": ",".join(codes), "start_time": _epoch_ms(start),
               "end_time": _epoch_ms(self._now + timedelta(seconds=1))},
        )
        try:
            answer = json.loads(body, parse_float=str)
            if answer.get("success") is not True:
                raise ValueError(f"INDmoney reported a failure: {_reason(body, self._token)}")
            data = answer["data"]
            found: dict = {}
            for code in codes:
                if code not in data:
                    found[code] = ValueError(f"INDmoney has no {CHART_NAMES[tf]} data for {code}")
                    continue
                try:
                    rows = data[code]["candles"] or []
                    found[code] = [
                        row for row in rows
                        if _is_of(row, today) or first <= _day(row) < today
                    ]
                except (KeyError, TypeError):
                    found[code] = ValueError("INDmoney's answer was not in the documented format")
            return found
        except (KeyError, TypeError, AttributeError, json.JSONDecodeError):
            raise ValueError("INDmoney's answer was not in the documented format") from None

    def _is_hole(self, first: date, end: date) -> bool:
        """Whether a window from `first` to before `end` without a candle may be a fault."""
        return True

    def _times(self, kept: dict | None) -> dict:
        """What else is saved with the candles; `kept` is the file so far."""
        return {}


class LiveFeed(HistoryFeed):
    """Candles for one live scan: completed days kept on disk, only today's are asked for.

    The same candles as IndmoneyFeed gives for the same moment.
    """

    background = False
    nse_files = 8

    def __init__(
        self,
        data_dir: Path | str,
        now: datetime,
        wall: datetime | None = None,
        fetch: Fetch = http_get,
        token: str | None = None,
        nse_fetch: nse_daily.Fetch = http_get,
    ) -> None:
        def counted(url: str, token: str) -> tuple[int, bytes]:
            self.requests += 1
            return fetch(url, token)

        IndmoneyFeed.__init__(
            self, data_dir, now, wall=wall, fetch=counted, token=token, nse_fetch=nse_fetch
        )
        self.folder = Path(data_dir) / LIVE_FOLDER
        self.requests = 0
        self.direct = 0  # companies asked for in full because of the disk
        self.rescaled = 0
        # By symbol and chart: the rows of one scan, or why they could not be had.
        self._ready: dict[tuple[str, Timeframe], list[dict] | Exception] = {}
        self._prepared: set[str] = set()
        self._nse_kept = nse_daily.NseDaily(Path(data_dir) / nse_daily.FOLDER, nse_fetch, 0)

    def _wanted(self, company: Company) -> bool:
        """As IndmoneyFeed: else there is nothing to ask for."""
        listing = company.listing_date
        if listing is None or company.board is None:
            return False
        return timedelta(0) <= self._now.date() - listing <= FOLLOWED_FOR

    def prepare(self, companies: list[Company]) -> None:
        """All requests for candles of these companies, today's in batches of five."""
        today = self._now.date()
        codes: dict[str, str] = {}  # by symbol
        for company in companies:
            symbol = company.symbol
            if symbol in self._prepared or not self._wanted(company):
                continue
            self._prepared.add(symbol)
            try:
                code = self._scrip_code(symbol)
                completed = self._completed(company)
            except (ValueError, OSError) as error:  # this company only
                for tf in Timeframe:
                    self._ready[symbol, tf] = error
                continue
            codes[symbol] = code
            for tf in Timeframe:
                self._ready[symbol, tf] = completed[tf]

        by_symbol = {company.symbol: company for company in companies}
        symbols = list(codes)
        # The daily chart first, because it may show that the kept days are out of date.
        for tf in (Timeframe.D1, Timeframe.M15, Timeframe.H1):
            # The same request also brings the last kept days of the daily chart.
            first = today - COMPARED_DAYS if tf is Timeframe.D1 else today
            for i in range(0, len(symbols), CODES_PER_CALL):
                batch = symbols[i:i + CODES_PER_CALL]
                try:
                    found = self._latest(tf, [codes[symbol] for symbol in batch], first)
                except ValueError as error:
                    found = dict.fromkeys((codes[symbol] for symbol in batch), error)
                for symbol in batch:
                    more = found[codes[symbol]]
                    if tf is Timeframe.D1 and not isinstance(more, Exception):
                        self._compare(by_symbol[symbol], more, first)
                        more = [row for row in more if _is_of(row, today)]
                    rows = self._ready[symbol, tf]
                    if isinstance(rows, Exception):
                        continue
                    self._ready[symbol, tf] = more if isinstance(more, Exception) else rows + more

    def _compare(self, company: Company, latest: list[dict], first: date) -> None:
        """Fetch the kept days again if INDmoney now gives other prices for the last of them.

        A split can be worked in during the day. Kept days on the old scale beside today's
        candles on the new one would give a false signal.
        """
        yesterday = self._now.date() - timedelta(days=1)
        latest = [row for row in latest if not _is_of(row, self._now.date())]

        def differ() -> bool:
            kept = self._ready[company.symbol, Timeframe.D1]
            return not isinstance(kept, Exception) and (
                _prices(kept, first, yesterday) != _prices(latest, first, yesterday)
            )

        if not latest or not differ():  # nothing came to compare with, or all is well
            return
        contradiction = ValueError("INDmoney gives different prices for the same finished day")
        completed: dict = dict.fromkeys(Timeframe, contradiction)
        path = self._path(company.symbol, Timeframe.D1)
        try:
            kept = load(path)
        except OSError:
            kept = None
        # Everything again, but at most once an hour. Until then rather no result than a wrong one.
        if not (kept and self._lately(kept.get("differed"), self._now - ASK_AGAIN)):
            self.rescaled += 1
            try:
                self.forget(company.symbol)
                completed = self._completed(company)
                kept = load(path)
                if kept:
                    save(path, {**kept, "differed": self._now.isoformat()})
            except OSError as error:
                try:
                    completed = self._direct(company, error)
                except ValueError as failure:
                    completed = dict.fromkeys(Timeframe, failure)
            except ValueError as error:  # this company only
                completed = dict.fromkeys(Timeframe, error)
        for tf in Timeframe:
            self._ready[company.symbol, tf] = completed[tf]
        if differ():
            for tf in Timeframe:
                self._ready[company.symbol, tf] = contradiction

    def _completed(self, company: Company) -> dict[Timeframe, list[dict]]:
        """The rows of the days before today, from disk as far as they can be trusted."""
        yesterday = self._now.date() - timedelta(days=1)
        if yesterday < company.listing_date:
            return {tf: [] for tf in Timeframe}
        try:
            for _ in range(2):
                rescaled = self.rescaled
                # The daily chart first, so that after a rescaling the others are fetched anew too.
                rows = {
                    tf: self._kept_rows(company, tf, yesterday)
                    for tf in (Timeframe.D1, Timeframe.M15, Timeframe.H1)
                }
                if self.rescaled == rescaled:
                    break
            return rows
        except OSError as error:
            return self._direct(company, error)

    def _direct(self, company: Company, error: OSError) -> dict[Timeframe, list[dict]]:
        """The rows of the days before today without the kept files, which cannot be used."""
        self.direct += 1
        self.problems.append(
            f"{company.symbol}: the kept candles cannot be read or written "
            f"({type(error).__name__}), so they were asked for directly."
        )
        code = self._scrip_code(company.symbol)
        midnight = datetime.combine(self._now.date(), time(0), IST)
        return {
            tf: [
                row for row in self._span(code, tf, self._first_day(company, tf), midnight)
                if not _is_of(row, self._now.date())
            ]
            for tf in Timeframe
        }

    def _first_day(self, company: Company, tf: Timeframe) -> date:
        listing = company.listing_date
        return listing - EARLIER_DAYS if tf is Timeframe.D1 else listing

    def _read(self, company: Company, tf: Timeframe) -> dict | None:
        """The kept file if it is of use, else None. Other OSErrors than a missing file go up."""
        kept = load(self._path(company.symbol, tf))
        try:
            if (
                kept["from"] != self._first_day(company, tf).isoformat()
                or date.fromisoformat(kept["until"]) > self._now.date()  # the clock was ahead
                or not isinstance(kept["rows"], list)
            ):
                return None
        except (KeyError, TypeError, ValueError):
            return None
        return kept

    def _kept_rows(self, company: Company, tf: Timeframe, yesterday: date) -> list[dict]:
        path = self._path(company.symbol, tf)
        kept = self._read(company, tf)
        if kept is None and path.exists() and load(path) is None:
            self.problems.append(
                f"{company.symbol}: the kept {CHART_NAMES[tf]} candles were damaged, "
                "so they were fetched again."
            )
        if kept and (kept.get("hole") or kept.get("doubt")) and not self._lately(
            kept.get("tried"), self._now - ASK_AGAIN
        ):
            kept = None  # all of it again
        morning = datetime.combine(self._now.date(), CHECK_AT, IST)
        if (
            kept is None
            or date.fromisoformat(kept["until"]) <= yesterday
            or (
                tf is Timeframe.D1
                and self._now >= morning
                and not self._lately(kept.get("checked"), morning)
            )
        ):
            first = self._first_day(company, tf)
            kept = self._fetch_rows(replace(company, listing_date=first), tf, kept, yesterday)
        return [row for row in kept["rows"] if _day(row) <= yesterday]

    def _lately(self, saved: str | None, since: datetime) -> bool:
        """True if the saved time is `since` or later, and not ahead of the scan."""
        try:
            return since <= datetime.fromisoformat(saved) <= self._now
        except (TypeError, ValueError):
            return False

    def _is_hole(self, first: date, end: date) -> bool:
        return any((first + timedelta(days=i)).weekday() < 5 for i in range((end - first).days))

    def _times(self, kept: dict | None) -> dict:
        now = self._now.isoformat()
        if kept is None:  # everything is asked for
            return {"tried": now, "checked": now, "doubt": False}
        return {"tried": kept.get("tried"), "checked": now, "doubt": kept.get("doubt", False)}

    def doubt(self, symbol: str) -> None:
        """Its completed days were reported as missing or contradictory, so ask for them again."""
        try:
            for tf in Timeframe:
                path = self._path(symbol, tf)
                kept = load(path)
                if isinstance(kept, dict) and not kept.get("doubt"):
                    save(path, {**kept, "doubt": True})
        except OSError:
            pass  # the next scan reports a file that cannot be read or written

    def _rows(self, company: Company, tf: Timeframe) -> list[dict]:
        if company.symbol not in self._prepared:
            self.prepare([company])
        rows = self._ready[company.symbol, tf]
        if isinstance(rows, Exception):
            raise rows
        return rows

    def kept(self, company: Company) -> dict[Timeframe, list[Candle]]:
        """The candles on disk, without any request, to see whether a company is finished."""
        empty: dict[Timeframe, list[Candle]] = {tf: [] for tf in Timeframe}
        if not self._wanted(company):
            return empty
        said = len(self.problems)
        try:
            found = {}
            for tf in Timeframe:
                kept = self._read(company, tf)
                rows = [] if kept is None else kept["rows"]
                found[tf] = self._candles(
                    company.symbol, tf,
                    [row for row in rows if not _is_of(row, self._now.date())],
                )
        except OSError:
            return empty
        finally:
            del self.problems[said:]  # the scan itself reports what is wrong
        # Days that INDmoney lacks, from the NSE files that are already saved.
        have = {c.start.date() for c in found[Timeframe.D1]}
        traded = {c.start.date() for tf in (Timeframe.M15, Timeframe.H1) for c in found[tf]}
        for day in sorted(traded - have):
            try:
                found[Timeframe.D1].append(self._nse_kept.candle(company.symbol, day))
            except ValueError:
                pass
        found[Timeframe.D1].sort(key=lambda c: c.start)
        return found


class DayFeed(HistoryFeed):
    """The 15-minute candles of one day, for the time of day of an event. Nothing else."""

    def quarter_hours(self, symbol: str, day: date) -> list[Candle]:
        start = datetime.combine(day, time(0), IST)
        rows = self._window(
            self._scrip_code(symbol), Timeframe.M15, start, start + timedelta(days=1))
        return [c for c in self._candles(symbol, Timeframe.M15, rows) if c.start.date() == day]


class PaperFeed(HistoryFeed):
    """Candles of the open paper trades, each asked for as if listed on its buy day.

    `company.listing_date` is therefore the buy day, and the trade is followed however old the
    listing is.
    """

    nse_files = 8

    def __init__(
        self,
        folder: Path,
        now: datetime,
        fetch: Fetch = http_get,
        token: str | None = None,
        nse_fetch: nse_daily.Fetch = http_get,
    ) -> None:
        super().__init__(folder, now, fetch=fetch, token=token, nse_fetch=nse_fetch)
        self._nse_kept = nse_daily.NseDaily(self.folder / nse_daily.FOLDER, nse_fetch, 0)

    def _read(self, company: Company, tf: Timeframe) -> dict | None:
        """The kept file if it is of this buy day, else None."""
        kept = load(self._path(company.symbol, tf))
        try:
            if (
                kept["from"] != company.listing_date.isoformat()
                or date.fromisoformat(kept["until"]) > self._now.date()  # the clock was ahead
                or not isinstance(kept["rows"], list)
            ):
                return None
        except (KeyError, TypeError, ValueError):
            return None
        return kept

    def _times(self, kept: dict | None) -> dict:
        return {"checked": self._now.isoformat()}

    def _checked(self, kept: dict) -> datetime | None:
        try:
            checked = datetime.fromisoformat(kept["checked"])
        except (KeyError, TypeError, ValueError):
            return None
        return checked if checked.tzinfo else None

    def chart(self, company: Company, tf: Timeframe, through: date) -> list[Candle]:
        """As the base, but a day read before CHECK_AT of the next one is read once more.

        A candle can still be corrected, or old prices rescaled, until that morning.
        """
        listing = company.listing_date
        through = min(through, self._now.date() - timedelta(days=1))
        settled = datetime.combine(through + timedelta(days=1), CHECK_AT, IST)
        if (
            self._now >= settled
            and through >= listing
            and (tf is Timeframe.D1 or listing >= INTRADAY_FROM)
        ):
            kept = self._read(company, tf)
            if kept is not None and not kept.get("hole", True):
                checked = self._checked(kept)
                if date.fromisoformat(kept["until"]) > through and (
                    checked is None or checked < settled
                ):
                    self._fetch_rows(company, tf, kept, through)
        return super().chart(company, tf, through)

    def read_at(self, company: Company) -> datetime | None:
        """When the kept daily candles were last read from INDmoney."""
        try:
            kept = self._read(company, Timeframe.D1)
        except OSError:
            return None
        return None if kept is None else self._checked(kept)

    def kept(self, company: Company) -> dict[Timeframe, list[Candle]]:
        """The candles on disk, without any request."""
        bought, today = company.listing_date, self._now.date()
        found: dict[Timeframe, list[Candle]] = {}
        said = len(self.problems)
        try:
            for tf in Timeframe:
                kept = self._read(company, tf)
                rows = [] if kept is None else [
                    row for row in kept["rows"] if not _is_of(row, today)
                ]
                found[tf] = self._candles(company.symbol, tf, rows)
        finally:
            del self.problems[said:]  # a real load reports what is wrong
        daily = found[Timeframe.D1]
        have = {c.start.date() for c in daily}
        traded = {c.start.date() for tf in (Timeframe.M15, Timeframe.H1) for c in found[tf]}
        # Days that INDmoney lacks, from the NSE files that are already saved.
        days = set(traded)
        if not daily and traded:
            days |= {bought + timedelta(days=i) for i in range((today - bought).days)}
        for day in sorted(days - have):
            try:
                daily.append(self._nse_kept.candle(company.symbol, day))
            except (ValueError, OSError):
                pass
        daily.sort(key=lambda c: c.start)
        return found

    def recheck(self, company: Company) -> None:
        """Compare a year of kept days with INDmoney's, and fetch all again if they differ."""
        yesterday = self._now.date() - timedelta(days=1)
        if yesterday < company.listing_date:
            return
        kept = self._read(company, Timeframe.D1)
        self._fetch_rows(company, Timeframe.D1, kept, yesterday)

    def today(self, symbols: list[str]) -> tuple[dict[str, Candle], dict[str, Candle]]:
        """(official candles of today from the chart, candles made of the quote), by symbol.

        Only for a trading day from DAILY_FINAL on. The quote is asked only where the chart was
        answered and has nothing of today. A share in neither is to be asked again.
        """
        today = self._now.date()
        codes: dict[str, str] = {}
        for symbol in symbols:
            try:
                codes[symbol] = self._scrip_code(symbol)
            except ValueError:
                continue
        official: dict[str, Candle] = {}
        quoted: dict[str, Candle] = {}
        listed = list(codes)
        for i in range(0, len(listed), CODES_PER_CALL):
            batch = listed[i:i + CODES_PER_CALL]
            try:
                rows = self._latest(Timeframe.D1, [codes[symbol] for symbol in batch], today)
            except ValueError:
                rows = {}
            for symbol in batch:
                latest = rows.get(codes[symbol])
                if not isinstance(latest, list):
                    continue
                of_today = [row for row in latest if _is_of(row, today)]
                if of_today:  # a row that cannot be used is no reason to take the quote
                    for candle in self._candles(symbol, Timeframe.D1, of_today):
                        if candle.start.date() == today:
                            official[symbol] = candle
                    continue
                try:
                    daily = self.add_missing_days(symbol, [], {today})
                except ValueError:
                    continue
                if daily:
                    quoted[symbol] = daily[-1]
        return official, quoted
