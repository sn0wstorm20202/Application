"""IPO data: INDmoney's public pages and NSE's share list, saved in the data folder.

No token is sent. A page whose layout has changed is an error, never an empty list or a zero.
"""

from __future__ import annotations

import csv
import http.client
import io
import json
import re
import time as clock
import urllib.parse
from collections.abc import Callable
from dataclasses import asdict, dataclass, field, fields, replace
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from pathlib import Path

from scanner.feed import SYMBOL_PATTERN
from scanner.indmoney import FOLLOWED_FOR, SERIES, http_get
from scanner.market import IST

SITE = "https://www.indmoney.com"
NSE_URL = "https://nsearchives.nseindia.com/content/equities/EQUITY_L.csv"
IPOS_FILE = "ipos.json"
BAD_FILE = "ipos.bad.json"
NSE_FILE = "nse_equity_list.csv"

ROUND_EVERY = timedelta(minutes=15)
UNFINISHED_RETRY = timedelta(minutes=2)  # longer than a round takes
NSE_MAX_AGE = timedelta(hours=4)
NSE_MAX_AGE_WAITING = timedelta(minutes=30)  # while a new listing is not in it yet
SECONDS_BETWEEN_CALLS = 1.0
DETAILS_PER_ROUND = 40  # enough for the first run to reach every mainboard IPO
ROUND_SECONDS = 60  # no detail page is started after this
CLOSED_RETRY = timedelta(hours=1)
LISTS_WITHIN = timedelta(days=7)  # after closing, if no listing date was given
# The QIB figure is retried until the window of a share that lists a week after closing is over.
CLOSED_FOLLOWED = FOLLOWED_FOR + LISTS_WITHIN
UPCOMING_RETRY = timedelta(hours=24)
LISTING_AWAITED = FOLLOWED_FOR  # past the due listing date, while a breakout can still come
FINAL_FROM = time(17, 0)  # bidding ends at 17:00 on the closing day

SLUG_PATTERN = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
ISIN_PATTERN = re.compile(r"IN[A-Z0-9]{10}")
STATUSES = ("upcoming", "ongoing", "closed")
BOARDS = {"RETAIL": "mainboard", "SME": "sme"}
HOME_BOARDS = {"Mainboard": "mainboard", "SME": "sme"}
HOME_LISTS = (("openIpos", "ongoing"), ("upcomingIpos", "upcoming"), ("closedIpos", "closed"))
FIGURES = {"total": "total_subscribed", "retail": "rii_subscribed",
           "qib": "qib_subscribed", "nii": "nii_subscribed"}
FINANCIALS = ("Total Revenue", "Total Assets", "Total Profit")

DATE_FIELDS = ("open_date", "close_date", "planned_listing", "nse_listing_date")
TIME_FIELDS = ("figures_at", "details_at")
DECIMAL_FIELDS = ("price_min", "price_max", "size_crore", *FIGURES)

UNFINISHED = "IPO list: the last update did not finish, so new listings may be missing."
UNREADABLE = f"{IPOS_FILE} is damaged, so no saved IPO list is shown."
DAMAGED = f"{IPOS_FILE} could not be read, so it was kept as {BAD_FILE} and a new list was started."

Fetch = Callable[[str], tuple[int, bytes]]


@dataclass(frozen=True)
class Ipo:
    slug: str
    name: str
    board: str | None = None
    status: str = "upcoming"
    page_symbol: str | None = None
    isin: str | None = None
    open_date: date | None = None
    close_date: date | None = None
    planned_listing: date | None = None
    price_min: Decimal | None = None
    price_max: Decimal | None = None
    size_crore: Decimal | None = None
    total: Decimal | None = None
    retail: Decimal | None = None
    qib: Decimal | None = None
    nii: Decimal | None = None
    figures_at: datetime | None = None  # INDmoney's last_updated_at
    final: bool = False  # the subscription figures will not change
    financials: dict[str, dict[str, Decimal]] = field(default_factory=dict)
    prospectus: str | None = None
    details_at: datetime | None = None  # last attempt to read the detail page, good or bad
    nse_symbol: str | None = None
    nse_listing_date: date | None = None


@dataclass(frozen=True)
class IpoBook:
    ipos: list[Ipo]
    fetched_at: datetime | None
    failed: bool
    problems: list[str]


def public_get(url: str) -> tuple[int, bytes]:
    return http_get(url)


def stage(ipo: Ipo, today: date) -> str:
    if ipo.status == "closed" or (ipo.close_date and today > ipo.close_date):
        return "closed"
    if ipo.status == "ongoing" or (ipo.open_date and ipo.open_date <= today):
        return "open"
    return "upcoming"


def is_trust(ipo: Ipo) -> bool:
    return re.search(r"\b(invit|reit)\b", ipo.name, re.IGNORECASE) is not None


def listing_due(ipo: Ipo) -> date | None:
    """The planned listing date, else a guess from the closing date."""
    return ipo.planned_listing or (ipo.close_date and ipo.close_date + LISTS_WITHIN)


def awaits_listing(ipo: Ipo, today: date) -> bool:
    """A mainboard share that should be in NSE's list by now, but is not."""
    due = listing_due(ipo)
    return bool(
        ipo.board == "mainboard"
        and not is_trust(ipo)
        and stage(ipo, today) == "closed"
        and ipo.nse_listing_date is None
        and due
        and timedelta(0) <= today - due <= LISTING_AWAITED
    )


def final_qib(ipo: Ipo) -> Decimal | None:
    return ipo.qib if ipo.final and ipo.qib and ipo.qib > 0 else None


def _ascii(line: str) -> str:
    return " ".join(line.split()).encode("ascii", "replace").decode("ascii")


def _stamp(moment: datetime) -> str:
    return f"{moment.astimezone(IST):%d %b %Y %H:%M} IST"


# Saved file


def _saved_time(value: str) -> datetime:
    moment = datetime.fromisoformat(value)
    if moment.tzinfo is None:
        raise ValueError("a time without its zone")
    return moment


def _saved_number(value: str) -> Decimal:
    number = Decimal(value) if isinstance(value, str) else Decimal("NaN")
    if not number.is_finite():
        raise ValueError("not a number")
    return number


def _record(saved: dict) -> Ipo:
    """Raises if any value is not of the kind that is saved, so a damaged file is noticed here."""
    values = {f.name: saved[f.name] for f in fields(Ipo) if f.name in saved}
    for name, value in values.items():
        if name == "final":
            if not isinstance(value, bool):
                raise ValueError("final is not true or false")
        elif name == "financials":
            values[name] = {
                label: {year: _saved_number(v) for year, v in years.items()}
                for label, years in value.items()
            }
        elif value is None and name not in ("slug", "name", "status"):
            continue
        elif name in DATE_FIELDS:
            values[name] = date.fromisoformat(value)
        elif name in TIME_FIELDS:
            values[name] = _saved_time(value)
        elif name in DECIMAL_FIELDS:
            values[name] = _saved_number(value)
        elif not isinstance(value, str) or (name == "status" and value not in STATUSES):
            raise ValueError(f"bad {name}")
    return Ipo(**values)


def _read(path: Path) -> tuple[datetime | None, IpoBook]:
    """(last attempt, book). Raises OSError, or ValueError if the file is damaged."""
    text = path.read_text(encoding="utf-8")
    try:
        saved = json.loads(text)
        attempted, fetched = (
            _saved_time(saved[key]) if saved.get(key) else None
            for key in ("attempted_at", "fetched_at")
        )
        book = IpoBook(
            [_record(record) for record in saved.get("ipos", [])],
            fetched,
            bool(saved.get("failed", False)),
            [str(line) for line in saved.get("problems", [])],
        )
    except (KeyError, TypeError, AttributeError, ArithmeticError, RecursionError) as error:
        raise ValueError(type(error).__name__) from None
    return attempted, book


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    part = path.with_suffix(".part")
    part.write_text(text, encoding="utf-8", newline="")
    part.replace(path)


def _save(path: Path, attempted: datetime, book: IpoBook) -> None:
    saved = {
        "attempted_at": attempted,
        "fetched_at": book.fetched_at,
        "failed": book.failed,
        "problems": book.problems,
        "ipos": [asdict(ipo) for ipo in book.ipos],
    }
    _write(path, json.dumps(saved, indent=1, default=str))


def load(data_dir: Path | str) -> IpoBook:
    """The saved list. Reads only; a missing file is an empty book."""
    try:
        return _read(Path(data_dir) / IPOS_FILE)[1]
    except FileNotFoundError:
        return IpoBook([], None, False, [])
    except ValueError:
        return IpoBook([], None, False, [UNREADABLE])
    except OSError as error:
        return IpoBook([], None, True, [f"{IPOS_FILE} cannot be read ({type(error).__name__})."])


# Parsing. A ValueError says what is wrong with the layout.


def _page(body: bytes) -> dict:
    found = re.search(
        r'<script\b[^>]*\bid="__NEXT_DATA__"[^>]*>(.*?)</script>',
        body.decode("utf-8", "replace"),
        re.DOTALL,
    )
    if not found:
        raise ValueError("no __NEXT_DATA__")
    try:
        props = json.loads(found[1], parse_float=Decimal)["props"]["pageProps"]
    except json.JSONDecodeError:
        raise ValueError("bad JSON") from None
    except (KeyError, TypeError, RecursionError):
        raise ValueError("no pageProps") from None
    if not isinstance(props, dict):
        raise ValueError("no pageProps")
    return props


def _list(props: dict, name: str) -> list:
    if not isinstance(props.get(name), list):
        raise ValueError(f"no {name} list")
    return props[name]


def _text(record: dict, name: str) -> str:
    value = record.get(name)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"no {name}")
    return value.strip()


def _slug(record: dict, name: str) -> str:
    slug = _text(record, name)
    if not SLUG_PATTERN.fullmatch(slug):
        raise ValueError(f"unusable {name}")
    return slug


def _part(record: dict, name: str) -> dict:
    value = record.get(name)
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ValueError(f"unreadable {name}")
    return value


def _number(value: object, name: str, negative: bool = False) -> Decimal:
    if isinstance(value, bool) or not isinstance(value, (int, Decimal)):
        raise ValueError(f"{name} is not a number")
    number = Decimal(value)
    if not number.is_finite() or (number < 0 and not negative):
        raise ValueError(f"{name} is not a number")
    return number


def _date(record: dict, name: str) -> date | None:
    value = record.get(name)
    if value is None:
        return None
    try:
        return datetime.strptime(value, "%Y-%m-%d").date()
    except (TypeError, ValueError):
        raise ValueError(f"unreadable {name}") from None


def _link(value: object) -> str | None:
    if not isinstance(value, str) or any(c.isspace() or not c.isprintable() for c in value):
        return None
    try:
        parts = urllib.parse.urlsplit(value)
        return value if parts.scheme == "https" and parts.hostname else None
    except ValueError:
        return None


def _row(row: object) -> dict:
    """The fields of one list entry, as keyword arguments for Ipo."""
    if not isinstance(row, dict):
        raise ValueError("not a record")
    values = {"slug": _slug(row, "slug"), "name": _text(row, "name")}
    values["status"] = _text(row, "status")
    if values["status"] not in STATUSES:
        raise ValueError("unknown status")
    values["board"] = BOARDS.get(_text(row, "ipo_type"))
    if values["board"] is None:
        raise ValueError("unknown ipo_type")
    subscription = _part(row, "subscription_details")
    for name, key in FIGURES.items():
        if key not in subscription:
            raise ValueError(f"no {key}")
        values[name] = _number(subscription[key], key)
    for name, key in (("price_min", "min_price"), ("price_max", "max_price"),
                      ("size_crore", "issue_size")):
        number = None if row.get(key) is None else _number(row[key], key)
        values[name] = number or None  # no IPO has a price or size of 0
    values["open_date"] = _date(row, "opening_date")
    values["close_date"] = _date(row, "closing_date")
    if values["status"] != "upcoming" and not (values["open_date"] and values["close_date"]):
        raise ValueError("no opening_date or closing_date")
    values["planned_listing"] = _date(_part(row, "ipo_application_timeline"), "listing_date")
    symbol = row.get("symbol")
    values["page_symbol"] = symbol.strip() or None if isinstance(symbol, str) else None
    general = _part(row, "general_info")
    isin = general.get("isin")
    values["isin"] = isin if isinstance(isin, str) and ISIN_PATTERN.fullmatch(isin) else None
    values["prospectus"] = _link(general.get("ipo_doc"))
    return values


def _home_row(row: object, status: str) -> dict:
    if not isinstance(row, dict):
        raise ValueError("not a record")
    board = HOME_BOARDS.get(_text(row, "type"))
    if board is None:
        raise ValueError("unknown type")
    return {"slug": _slug(row, "key"), "name": _text(row, "name"), "board": board, "status": status}


def _rows(entries: list[tuple], parse: Callable) -> tuple[list[dict], list[str]]:
    """(good rows, "slug: reason" of each bad one). If every row is bad, the page is.

    A bad SME row is not named, because SME IPOs are not shown.
    """
    good: list[dict] = []
    bad: list[str] = []
    failure = ""
    for entry in entries:
        try:
            good.append(parse(*entry))
        except ValueError as error:
            failure = failure or str(error)
            row = entry[0] if isinstance(entry[0], dict) else {}
            if "SME" not in (row.get("ipo_type"), row.get("type")):
                bad.append(f"{row.get('slug') or row.get('key') or '?'}: {error}")
    if failure and not good:
        raise ValueError(failure)
    return good, bad


def _api_page(props: dict) -> tuple[list[dict], list[str]]:
    rows = _list(props, "initialApiRows")
    if not rows:
        raise ValueError("initialApiRows is empty")
    return _rows([(row,) for row in rows], _row)


def _home_page(props: dict) -> tuple[list[dict], list[str]]:
    entries = [(row, status) for name, status in HOME_LISTS for row in _list(props, name)]
    stats = props.get("dashboardStats")
    live = stats.get("live_ipo_count") if isinstance(stats, dict) else None
    if not props["openIpos"] and live != 0:
        raise ValueError("openIpos is empty")
    return _rows(entries, _home_row)


def _financials(found: object) -> dict[str, dict[str, Decimal]]:
    result: dict[str, dict[str, Decimal]] = {}
    try:
        if not isinstance(found, list):
            raise TypeError
        for entry in found:
            values = {}
            for chart in entry["list"]:
                for series in chart["data"]:
                    for point in series["list"]:
                        year = _text(point, "x_axis")
                        values[year] = _number(point["value"], "a financial value", negative=True)
            if _text(entry, "label") in FINANCIALS:
                result[entry["label"].strip()] = values
        if found and not any(result.values()):
            raise ValueError
    except (KeyError, TypeError, AttributeError, ValueError):
        raise ValueError("unreadable financial_details") from None
    return result


def _detail(props: dict, slug: str) -> dict:
    data = props.get("ipoData")
    if not isinstance(data, dict):
        raise ValueError("no ipoData")
    values = _row(data)
    if values["slug"] != slug:
        raise ValueError("the page is for another IPO")
    updated = data["subscription_details"].get("last_updated_at")
    values["figures_at"] = None
    if updated is not None:
        try:
            values["figures_at"] = datetime.strptime(updated, "%d %b %Y, %I:%M%p").replace(tzinfo=IST)
        except (TypeError, ValueError):
            raise ValueError("unreadable last_updated_at") from None
    found = data.get("financial_details")
    if found is not None and (financials := _financials(found)):
        values["financials"] = financials  # an empty list does not erase saved figures
    return values


def _share_rows(text: str) -> dict[str, tuple[str, date]]:
    """(symbol, listing date) by ISIN, mainboard shares only."""
    try:
        rows = csv.DictReader(io.StringIO(text, newline=""))
        rows.fieldnames = [name.strip() for name in rows.fieldnames or ()]
        needed = {"SYMBOL", "SERIES", "DATE OF LISTING", "ISIN NUMBER"}
        if not needed <= set(rows.fieldnames):
            raise ValueError("a needed column is missing")
        shares = {}
        for row in rows:
            symbol = (row["SYMBOL"] or "").strip()
            if (row["SERIES"] or "").strip() not in SERIES or not SYMBOL_PATTERN.fullmatch(symbol):
                continue
            try:
                listed = datetime.strptime((row["DATE OF LISTING"] or "").strip(), "%d-%b-%Y")
            except ValueError:
                continue
            shares[(row["ISIN NUMBER"] or "").strip()] = (symbol, listed.date())
    except csv.Error:
        raise ValueError("not a CSV file") from None
    if not shares:
        raise ValueError("it has no usable rows")
    return shares


# Fetching


class _Unavailable(ValueError):
    """No page came back, so nothing is known about its layout."""


class _Web:
    """One round's requests: one attempt each, a second apart, none after a lost connection."""

    def __init__(self, fetch: Fetch) -> None:
        self.fetch = fetch
        self.started = clock.monotonic()
        self.last: float | None = None
        self.down = False

    def get(self, url: str) -> bytes:
        if self.last is not None:
            clock.sleep(max(0.0, self.last + SECONDS_BETWEEN_CALLS - clock.monotonic()))
        self.last = clock.monotonic()
        try:
            status, body = self.fetch(url)
        except (OSError, http.client.HTTPException) as error:
            self.down = True
            raise _Unavailable(type(getattr(error, "reason", None) or error).__name__) from None
        if status != 200:
            raise _Unavailable(f"HTTP {status}")
        return body


def _reason(error: ValueError) -> str:
    return str(error) if isinstance(error, _Unavailable) else f"its layout has changed: {error}"


def _merge(records: dict[str, Ipo], values: dict) -> None:
    old = records.get(values["slug"])
    if old is None:
        records[values["slug"]] = Ipo(**values)
        return
    # A list row may lack what the detail page gave.
    values = {k: v for k, v in values.items() if v is not None or k not in ("isin", "page_symbol")}
    if old.final:
        values = {k: v for k, v in values.items() if k not in (*FIGURES, "figures_at")}
    records[old.slug] = replace(old, **values)


def _read_lists(web: _Web, records: dict[str, Ipo], saved: str) -> tuple[bool, list[str]]:
    """(all three list pages worked, problem lines)."""
    worked = 0
    problems = []
    for path, parse in (("/ipo/upcoming", _api_page), ("/ipo/closed", _api_page),
                        ("/ipo", _home_page)):
        if web.down:
            break
        page = f"indmoney.com{path}"
        try:
            rows, bad = parse(_page(web.get(SITE + path)))
        except ValueError as error:
            problems.append(f"IPO list: {page} could not be read ({_reason(error)}). {saved}")
            continue
        worked += 1
        if bad:
            problems.append(f"IPO list: {len(bad)} row(s) of {page} could not be read, first {bad[0]}.")
        for values in rows:
            old = records.get(values["slug"])
            if parse is _home_page and old:
                values = {"slug": old.slug, "status": values["status"]}
            _merge(records, values)
    return worked == 3, problems


def _priority(ipo: Ipo, now: datetime) -> tuple[int, bool, int] | None:
    """Where the detail page stands in the queue, or None if it is not due."""
    if ipo.board == "sme" or (ipo.final and ipo.details_at):  # SME IPOs are not shown
        return None
    today = now.date()
    age = now - ipo.details_at if ipo.details_at else None
    unknown = ipo.board != "mainboard"  # after the mainboard ones
    closing = -ipo.close_date.toordinal() if ipo.close_date else 0
    where = stage(ipo, today)
    if where == "open":
        return 0, unknown, closing
    if where == "closed":
        recent = ipo.close_date and today - ipo.close_date <= CLOSED_FOLLOWED
        if age is None or (age > CLOSED_RETRY and recent):
            return 1, unknown, closing
        return None
    return (2, unknown, closing) if age is None or age > UPCOMING_RETRY else None


def _is_final(ipo: Ipo, today: date) -> bool:
    return bool(
        stage(ipo, today) == "closed"
        and ipo.total
        and ipo.qib
        and ipo.close_date
        and ipo.figures_at
        and ipo.figures_at >= datetime.combine(ipo.close_date, FINAL_FROM, IST)
        and today > ipo.close_date
    )


def _read_details(web: _Web, records: dict[str, Ipo], now: datetime) -> list[str]:
    due = [(key, ipo.slug) for ipo in records.values() if (key := _priority(ipo, now))]
    bad = []
    for _, slug in sorted(due)[:DETAILS_PER_ROUND]:
        if web.down or clock.monotonic() - web.started > ROUND_SECONDS:
            break
        records[slug] = replace(records[slug], details_at=now)
        if not SLUG_PATTERN.fullmatch(slug):
            continue
        try:
            values = _detail(_page(web.get(f"{SITE}/ipo/{slug}")), slug)
        except ValueError as error:
            bad.append(f"{records[slug].name}: {_reason(error)}")
            continue
        was_final = records[slug].final
        _merge(records, values)
        if not was_final:
            records[slug] = replace(records[slug], final=_is_final(records[slug], now.date()))
    if not bad:
        return []
    return [f"IPO list: details of {len(bad)} IPO(s) could not be read, first {bad[0]}."]


def _share_list(
    path: Path, web: _Web, max_age: timedelta
) -> tuple[dict[str, tuple[str, date]], list[str]]:
    try:
        written = path.stat().st_mtime
    except OSError:
        written = None

    def saved() -> dict[str, tuple[str, date]] | None:
        try:
            return _share_rows(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None

    if written is not None and -1 < clock.time() - written < max_age.total_seconds():
        shares = saved()
        if shares:
            return shares, []
    reason = ""
    if not web.down:
        try:
            text = web.get(NSE_URL).decode("utf-8-sig", "replace")
            shares = _share_rows(text)
            _write(path, text)
            return shares, []
        except ValueError as error:
            reason = str(error)
        except OSError as error:
            return shares, [f"NSE share list could not be saved ({type(error).__name__})."]
    shares = saved()
    if not reason:
        return shares or {}, []
    used = (
        f"The one saved on {_stamp(datetime.fromtimestamp(written, IST))} is used."
        if shares else "None is saved yet, so new listings are not found."
    )
    return shares or {}, [f"NSE share list could not be read ({reason}). {used}"]


def _refresh(data_dir: Path, now: datetime, fetch: Fetch) -> IpoBook:
    path = data_dir / IPOS_FILE
    problems: list[str] = []
    attempted, book = None, IpoBook([], None, False, [])
    try:
        attempted, book = _read(path)
    except FileNotFoundError:
        pass
    except ValueError:
        path.replace(data_dir / BAD_FILE)
        problems = [DAMAGED]
        book = IpoBook([], None, False, problems)
    every = UNFINISHED_RETRY if UNFINISHED in book.problems else ROUND_EVERY
    if attempted and timedelta(0) <= now - attempted < every:
        return book
    try:
        # If the program is closed during this round, the next start finds the warning.
        warned = [*(line for line in book.problems if line != UNFINISHED), UNFINISHED]
        _save(path, now, replace(book, failed=True, problems=warned))
    except OSError as error:
        line = f"IPO list: {IPOS_FILE} could not be saved ({type(error).__name__}), so nothing was fetched."
        return IpoBook(book.ipos, book.fetched_at, True, [*problems, line])

    web = _Web(fetch)
    records = {ipo.slug: ipo for ipo in book.ipos}
    saved = (
        f"The list saved on {_stamp(book.fetched_at)} is used."
        if book.fetched_at else "Nothing is saved yet."
    )
    worked, found = _read_lists(web, records, saved)
    problems += found
    waiting = any(awaits_listing(ipo, now.date()) for ipo in records.values())
    max_age = NSE_MAX_AGE_WAITING if waiting else NSE_MAX_AGE
    shares, found = _share_list(data_dir / NSE_FILE, web, max_age)
    problems += found
    problems += _read_details(web, records, now)
    for slug, ipo in records.items():
        if ipo.isin in shares:
            symbol, listed = shares[ipo.isin]
            records[slug] = replace(ipo, nse_symbol=symbol, nse_listing_date=listed)

    book = IpoBook(
        list(records.values()),
        now if worked else book.fetched_at,
        not worked,
        [_ascii(line) for line in problems],
    )
    try:
        _save(path, now, book)
    except OSError as error:
        line = f"IPO list: {IPOS_FILE} could not be saved ({type(error).__name__})."
        book = replace(book, problems=[*book.problems, line])
    return book


def refresh(data_dir: Path | str, now: datetime, fetch: Fetch = public_get) -> IpoBook:
    """Bring the saved list up to date, at most every 15 minutes. Never raises."""
    try:
        return _refresh(Path(data_dir), now, fetch)
    except Exception as error:
        path = Path(data_dir) / IPOS_FILE
        try:
            book, readable = _read(path)[1], True
        except (OSError, ValueError):
            book, readable = load(data_dir), False
        line = f"IPO list: could not be updated ({type(error).__name__})."
        kept = [old for old in book.problems if old not in (UNFINISHED, line)]
        book = IpoBook(book.ipos, book.fetched_at, True, [*kept, line])
        if readable:  # never write over a file that could not be read
            try:
                _save(path, now, book)
            except OSError:
                pass
        return book
