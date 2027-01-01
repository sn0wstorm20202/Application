"""Small cup and handle markets from lists of candles, and NSE's files as a fake would send them.

A candle is (open, high, low, close) in rupees. The setup below makes, in one stock:
a rim (line 100) at row RIM, a cup down to 78, complete at row DONE, and the first green close
above the line at row SIGNAL, which passes every limit of the FINAL rules.
"""

from __future__ import annotations

import io
import json
import os
import urllib.parse
import zipfile
from datetime import date, datetime, timedelta
from pathlib import Path

import numpy as np
import pytest

from scanner import history
from scanner.cup import cup_handle_rules as R
from scanner.cup import files, jobs, store
from scanner.market import IST

# Taken at import time, before conftest hides the real pack from the tests.
PACK = Path(os.environ.get("CUP_PACK") or store.PACK_PATH)
needs_pack = pytest.mark.skipif(
    not PACK.is_dir(), reason=f"the cup and handle pack is not at {PACK} (CUP_PACK)")

RIM, DONE, SIGNAL = 260, 300, 303


def flat(price: float) -> tuple:
    return (price, price + .5, price - .5, price)


def history_candles() -> list[tuple]:
    """A long rise from 30 to 99, with one high wick at 120 for the raw plan."""
    out, last = [], 30.0
    for i in range(RIM):
        close = round(30 * (99 / 30) ** ((i + 1) / RIM), 2)
        high = 120.0 if i == 100 else close + .3
        out.append((round(last, 2), high, round(last - .3, 2), close))
        last = close
    return out


def cup() -> list[tuple]:
    """From the rim to the day the cup is complete: 41 candles."""
    out = [(98.0, 101.0, 97.5, 100.0)]
    for i in range(1, 16):
        close = round(100 - 22 * i / 15, 2)
        previous = out[-1][3]
        out.append((previous, previous + .3, close - .3, close))
    for i in range(1, 25):
        close = round(78 + 17 * i / 24, 2)
        previous = out[-1][3]
        out.append((previous, close + .3, previous - .3, close))
    out.append((95.0, 98.5, 94.8, 96.5))
    return out


HANDLE = [(96.0, 96.8, 93.0, 94.0), (94.0, 95.0, 93.5, 94.5), (95.0, 102.0, 94.8, 101.0)]


def setup(*after: tuple) -> list[tuple]:
    """History, cup, handle and the signal candle, then `after`."""
    return history_candles() + cup() + HANDLE + list(after)


def quiet(count: int, price: float = 103.0) -> list[tuple]:
    """Days that neither sell nor do anything."""
    return [(price, price + .6 + (i % 2) * .1, price - .6, price + (i % 3) * .05)
            for i in range(count)]


def weekdays(count: int, end: date) -> list[date]:
    out, day = [], end
    while len(out) < count:
        if day.weekday() < 5:
            out.append(day)
        day -= timedelta(days=1)
    return out[::-1]


def number(day: date) -> int:
    return int(f"{day:%Y%m%d}")


def index_value(position: int) -> float:
    return 10_000.0 + 10 * position


def paise(candles: list[tuple]) -> np.ndarray:
    return np.rint(np.array(candles, float).T * 100).astype(np.int64)


def market(stocks: dict[str, list[tuple]], days: list[date], nifty=None) -> R.Market:
    """Each stock's candles end at the last day. All are among the most traded."""
    nifty = [index_value(i) for i in range(len(days))] if nifty is None else nifty
    built = {}
    for rank, (name, candles) in enumerate(stocks.items()):
        n = len(candles)
        built[name] = R.Stock(name, name, np.arange(len(days) - n, len(days)), paise(candles),
                              np.full(n, 1000.0 - rank), np.ones(n, bool))
        built[name].adjust()
    m = R.Market(np.array([number(d) for d in days]), np.array(nifty, float),
                 np.array(nifty, float), built)
    R.prepare(m)
    return m


def make_store(folder: Path, m: R.Market, quarter: dict | None = None,
               hour: dict | None = None, five: dict | None = None) -> None:
    """The store of `m`, as the job keeps it. Without `five` it is the layout of the version
    before 5 MIN: the state has no "five" key at all."""
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    R.save(m, folder / "prices-00001.npz")
    state = {"run": 1, "prices": "prices-00001.npz", "days_through": int(m.days[-1]),
             "quarter": None, "hour": None, "candles_through": int(m.days[-1]),
             "candles_scaled_through": int(m.days[-1]), "quick": None, "splits": [],
             "closed": [], "names": {}, "check": []}
    for name, candles in (("quarter", quarter), ("hour", hour)):
        if candles:
            state[name] = f"{name}-00001"
            R.save_candles(candles, folder / state[name])
    if five:
        state.update(five="five-00001", five_run=None, five_ready=False)
        R.save_candles(five, folder / state["five"])
    history.save(files.store(folder), state)


def make_pack(pack: Path, source: Path) -> Path:
    """A small pack from the store in `source`: its prices and its candle stores. A store that
    `source` does not have, as the 5-minute one of the layout before, is left out."""
    R.save(R.load(source / "prices-00001.npz"), _made(pack / store.PRICES_FOLDER) / "all.npz")
    for name, folder in store.CANDLE_FOLDERS.items():
        if (source / f"{name}-00001").is_dir():
            R.save_candles(R.load_candles(source / f"{name}-00001"), pack / folder)
    _made(pack / store.NSE_FOLDER)
    return pack


def _made(folder: Path) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def price_zip(day: date, prices: dict[str, tuple], previous: dict[str, float]) -> bytes:
    """`prices` is symbol -> candle."""
    head = ("TradDt,ISIN,TckrSymb,SctySrs,FinInstrmNm,OpnPric,HghPric,LwPric,ClsPric,"
            "PrvsClsgPric,TtlTrfVal")
    rows = [head]
    for rank, (symbol, (o, h, low, c)) in enumerate(prices.items()):
        rows.append(f"{day:%Y-%m-%d},INE{symbol}01,{symbol},EQ,{symbol} Limited,{o},{h},{low},{c},"
                    f"{previous.get(symbol, '')},{1_000_000 - rank}")
    packed = io.BytesIO()
    with zipfile.ZipFile(packed, "w") as z:
        z.writestr("bhav.csv", "\n".join(rows) + "\n")
    return packed.getvalue()


def index_csv(day: date, value: float) -> bytes:
    text = "Index Name,Index Date,Closing Index Value\n"
    for name in ("Nifty 50", "Nifty 500"):
        text += f"{name},{day:%d-%m-%Y},{value}\n"
    return text.encode()


def symbol_csv(renamed: list[tuple] = ()) -> bytes:
    """(old, new, date) changes, among enough old ones."""
    rows = ["NAME OF THE COMPANY,OLD SYMBOL,NEW SYMBOL,EFFECTIVE DATE"]
    rows += [f"Company {i},OLD{i},NEW{i},30-OCT-2019" for i in range(120)]
    rows += [f"Renamed,{old},{new},{day:%d-%b-%Y}" for old, new, day in renamed]
    return ("\n".join(rows) + "\n").encode()


def bonus(symbol: str, day: date, subject: str = "Bonus 1:1") -> dict:
    return {"symbol": symbol, "series": "EQ", "subject": subject, "exDate": f"{day:%d-%b-%Y}"}


class FakeNse:
    """Answers the four addresses. A day that is not in `days` answers 404."""

    def __init__(self) -> None:
        self.days: dict[date, dict] = {}
        self.missing: set[tuple[date, str]] = set()  # (day, "price"|"index"|"actions"|"symbols")
        self.answers: dict[tuple[date, str], tuple[int, bytes]] = {}
        self.renamed: list[tuple] = []
        self.asked: list[str] = []

    def add(self, day: date, prices: dict, previous: dict, index: float, actions: list = ()):
        self.days[day] = {"prices": prices, "previous": previous, "index": index,
                          "actions": list(actions)}

    def get(self, url: str) -> tuple[int, bytes]:
        self.asked.append(url)
        if "BhavCopy" in url:
            kind = "price"
            day = datetime.strptime(url.split("_")[-3], "%Y%m%d").date()
        elif "ind_close_all" in url:
            kind = "index"
            day = datetime.strptime(url[-12:-4], "%d%m%Y").date()
        elif "corporateActions" in url:
            kind = "actions"
            day = datetime.strptime(url[-10:], "%d-%m-%Y").date()
        else:
            kind, day = "symbols", max(self.days, default=date(2000, 1, 1))
        if (day, kind) in self.answers:
            return self.answers[(day, kind)]
        if (day, kind) in self.missing or (day not in self.days and kind != "symbols"):
            return 404, b"<html>not found</html>"
        if kind == "symbols":
            return 200, symbol_csv(self.renamed)
        found = self.days[day]
        if kind == "price":
            return 200, price_zip(day, found["prices"], found["previous"])
        if kind == "index":
            return 200, index_csv(day, found["index"])
        return 200, json.dumps(found["actions"]).encode()


class World:
    """A store with the first `stored` days of the candles, and NSE serving the rest."""

    def __init__(self, data: Path, stocks: dict[str, list[tuple]], stored: int,
                 end: date = date(2026, 6, 30), nifty=None, **candles) -> None:
        self.data, self.folder = Path(data), Path(data) / "cup"
        length = max(len(c) for c in stocks.values())
        self.days = weekdays(length, end)
        self.stocks, self.stored = stocks, stored
        first = {name: c[: len(c) - (length - stored)] for name, c in stocks.items()}
        self.nifty = [index_value(i) for i in range(length)] if nifty is None else list(nifty)
        make_store(self.folder, market(first, self.days[:stored], self.nifty[:stored]), **candles)
        self.nse = FakeNse()
        for i in range(stored, length):
            self.serve(i)

    def candle(self, name: str, i: int) -> tuple:
        candles = self.stocks[name]
        return candles[i - (len(self.days) - len(candles))]

    def serve(self, i: int, actions: list = (), **rename) -> None:
        prices = {rename.get(n, n): self.candle(n, i) for n in self.stocks}
        previous = {rename.get(n, n): self.candle(n, i - 1)[3] for n in self.stocks}
        self.nse.add(self.days[i], prices, previous, self.nifty[i], actions)

    def clock(self, i: int | date, hhmm: str = "20:10") -> datetime:
        day = self.days[i] if isinstance(i, int) else i
        hour, minute = map(int, hhmm.split(":"))
        return datetime(day.year, day.month, day.day, hour, minute, tzinfo=IST)

    def run(self, i: int | date, hhmm: str = "20:10", holidays=frozenset()) -> int:
        """The evening job at that time of day `i`."""
        now = self.clock(i, hhmm)
        return jobs.evening(self.folder, lambda: now, get=self.nse.get,
                            pack=self.data / "no-pack", holidays=set(holidays))

    def json(self, name: str) -> dict:
        return json.loads((self.folder / name).read_text(encoding="utf-8"))

    def state(self) -> dict:
        return history.load(files.store(self.folder))

    def book(self, version: str = "FINAL", chart: str = "DAILY") -> dict:
        return history.load(files.book(self.folder, version, chart))

    def trade(self, version: str = "FINAL", chart: str = "DAILY") -> dict:
        trades = self.book(version, chart)["trades"]
        assert len(trades) == 1, list(trades)
        return next(iter(trades.values()))

    def events(self) -> list[dict]:
        text = files.activity(self.folder).read_text(encoding="utf-8")
        return [json.loads(line) for line in text.splitlines()]

    def view(self, name: str) -> dict:
        return self.json(f"views/{name}.json")


def rows_of(view: dict, title: str) -> list[dict]:
    """The rows of the table whose title starts so, each cell by its column name."""
    table = next(t for t in view["tables"] if t["title"].startswith(title))
    return [dict(zip((c[0] for c in table["columns"]), row["cells"])) for row in table["rows"]]


def steady(count: int, base: float = 50.0) -> list[tuple]:
    """A share that goes nowhere: it makes no lines, and its close changes every day."""
    out = []
    for i in range(count):
        close = round(base + (i % 7) * .3, 2)
        out.append((close, close + .2, close - .2, close))
    return out


def stocks(candles: list[tuple]) -> dict[str, list[tuple]]:
    """The setup beside two steady shares, so that "previous close" has something to say."""
    return {"CUPCO": candles, "AAA": steady(len(candles)), "BBB": steady(len(candles), 70.0)}


def bars(days: list[date], candles: list[tuple], minutes: int) -> tuple:
    """A candle store entry: the candles fill the last slots of `days`, from a 09:15 on."""
    per = {5: 75, 15: 25}.get(minutes, 7)
    needed = -(-len(candles) // per)
    starts = []
    for day in days[-needed:]:
        for slot in range(per):
            at = datetime(day.year, day.month, day.day, 9, 15) + timedelta(minutes=minutes * slot)
            starts.append(int(f"{at:%Y%m%d%H%M}"))
    return np.array(starts[: len(candles)], np.int64), paise(candles)


def snapshot(folder: Path) -> dict[str, object]:
    """Everything the jobs keep, apart from status.json, the locks and NSE's files."""
    found = {}
    for path in sorted(Path(folder).rglob("*")):
        name = path.relative_to(folder).as_posix()
        if path.is_dir() or name in ("status.json", "work.lock") or name.startswith("nse/"):
            continue
        if path.suffix == ".npz":
            with np.load(path) as z:
                found[name] = {k: z[k].tobytes() for k in z.files}
        else:
            found[name] = path.read_bytes()
    return found


# ---------------------------------------------------------------- the short charts


def narrow(candles: list[tuple]) -> list[tuple]:
    """The same shape, less deep, so that it is a cup of the 15-minute chart."""
    return [tuple(round(100 - (100 - x) * .45, 2) for x in c) for c in candles]


def aggregate(quarters: list[tuple]) -> tuple:
    return (quarters[0][0], max(q[1] for q in quarters), min(q[2] for q in quarters),
            quarters[-1][3])


def split_day(candle: tuple) -> list[tuple]:
    """25 candles of 15 minutes whose day is this candle."""
    o, h, low, c = candle
    return [(o, h, low, o), *[(o, o, o, o)] * 23, (o, max(o, c), min(o, c), c)]


def fives(candles: list[tuple]) -> list[tuple]:
    """Each candle of 15 minutes as three of 5 minutes: itself, then twice its close."""
    return [x for o, h, low, c in candles for x in ((o, h, low, c), (c, c, c, c), (c, c, c, c))]


def _rows(slots: list[int], candles: list[tuple]) -> list[list[int]]:
    return [[slot, *(round(x * 100) for x in candle)] for slot, candle in zip(slots, candles)]


def five_rows(day: date, candles: list[tuple], first: int = 0) -> list[list[int]]:
    """Candles of 5 minutes in the slots from `first` on."""
    return _rows(files.slots(number(day))[first:], candles)


def quarter_rows(day: date, candles: list[tuple], first: int = 0) -> list[list[int]]:
    """Candles of 15 minutes, as a history of 15 MIN holds them."""
    return _rows(files.slots(number(day), 15)[first:], candles)


def rows(day: date, candles: list[tuple], first: int = 0) -> list[list[int]]:
    """Candles of 15 minutes as new/<day>.json holds them now: three of 5 minutes each, from the
    quarter `first` on."""
    return five_rows(day, fives(candles), 3 * first)


def day_file(folder: Path, day: date, candles: dict, untraded: dict | None = None,
             complete: bool = False, upto: int | None = None, failed: dict | None = None,
             name: str = "", minutes: int | None = 5) -> Path:
    """new/<day>.json. `candles`: symbol -> rows(). With minutes=None the layout of before."""
    path = files.new_day(folder, number(day))
    if name:
        path = path.with_name(name)
    latest = max((r[0] for found in candles.values() for r in found), default=0)
    files.write(path, files.dump({
        "day": number(day), **({} if minutes is None else {"minutes": minutes}),
        "asked": f"{day:%Y-%m-%d}T15:31:00+05:30",
        "upto": upto or latest, "complete": complete, "candles": candles,
        "untraded": untraded or {}, "failed": failed or {}}))
    return path


def signal_today(at: int = 2) -> list[tuple]:
    """25 candles of 15 minutes: the handle, whose third candle (slot `at`) is the signal."""
    handle = narrow(HANDLE)
    after = narrow(quiet(25))
    return ([handle[0]] * (at - 2) + handle + after)[:25]


class Short(World):
    """A world with 15-minute and 1-hour candles. Day `stored` is "today": the candles of CUPCO
    are a lead and a cup up to yesterday (without its last `held_back`), and `todays` are its
    candles of the days after."""

    def __init__(self, data: Path, todays: list[list[tuple]], held_back: int = 0) -> None:
        daily = history_candles() + [aggregate(t) for t in todays]
        found = stocks(daily)
        end = date(2026, 6, 30)
        days = weekdays(len(daily), end)
        self.todays = todays
        tail = narrow(cup())[:len(cup()) - held_back]
        lead = setup()[RIM - (100 - len(tail)):RIM] + tail  # 4 whole days, up to yesterday 15:15
        quarters = {"CUPCO": bars(days[:RIM], lead, 15)}
        for name in ("AAA", "BBB"):
            quarters[name] = bars(days[:RIM], found[name][RIM - len(lead):RIM], 15)
        super().__init__(data, found, RIM, end, quarter=quarters, hour=R.hours(quarters))
        self.today = self.days[RIM]

    def quarters(self, name: str, i: int) -> list[tuple]:
        """The candles of day `i` of one stock."""
        return self.todays[i - RIM] if name == "CUPCO" else split_day(self.candle(name, i))

    def file(self, i: int, count: int = 25, complete: bool = False, gaps: dict | None = None,
             **more) -> Path:
        """new/<day>.json with the first `count` quarters of day `i`. `gaps`: symbol -> quarters
        without candles."""
        day = self.days[i]
        found = {}
        for name in self.stocks:
            missing = set((gaps or {}).get(name, ()))
            found[name] = [r for n, r in enumerate(rows(day, self.quarters(name, i)[:count]))
                           if n // 3 not in missing]
        return day_file(self.folder, day, found, complete=complete, **more)

    def update(self, i: int, slot: int, hhmm: str = "", holidays=frozenset(), **more) -> int:
        """The chart update after the quarter `slot` of day `i`."""
        now = self.clock(i, hhmm or "09:30")
        if not hhmm:
            start = datetime.strptime(str(files.slots(number(self.days[i]), 15)[slot]),
                                      "%Y%m%d%H%M").replace(tzinfo=IST)
            now = start + timedelta(minutes=15, seconds=25)
        upto = files.slots(number(self.days[i]))[3 * slot + 2]
        return jobs.update(self.folder, lambda: now, upto, set(holidays), **more)

    def update_at(self, i: int, upto: int, holidays=frozenset()) -> int:
        """The chart update after the 5-minute candle that starts at `upto`."""
        start = datetime.strptime(str(upto), "%Y%m%d%H%M").replace(tzinfo=IST)
        now = start + timedelta(minutes=5, seconds=25)
        return jobs.update(self.folder, lambda: now, upto, set(holidays))


class FakeCandles:
    """INDmoney for the cup feed: instruments, candles of 5 and 15 minutes and 1 hour, quotes.

    `charts`: (symbol, "5minute"|"15minute"|"60minute") -> rows of all days.
    """

    def __init__(self, symbols: list[str], charts: dict | None = None) -> None:
        self.symbols = list(symbols)
        self.charts = charts or {}
        self.urls: list[str] = []
        self.unserved: set[str] = set()  # named in errors
        self.empty: set[str] = set()  # candles are null
        self.quotes: dict[str, dict] = {}  # by symbol
        self.refuse = False

    def __call__(self, url: str, token: str) -> tuple[int, bytes]:
        self.urls.append(url)
        if self.refuse:
            return 401, b'{"message": "access_token expired"}'
        parts = urllib.parse.urlsplit(url)
        query = dict(urllib.parse.parse_qsl(parts.query))
        if parts.path == "/market/instruments":
            listed = [f"NSE,E,{i},{s},EQ" for i, s in enumerate(self.symbols, 1)]
            header = "EXCH,SEGMENT,SECURITY_ID,TRADING_SYMBOL,SERIES"
            return 200, "\n".join([header, *listed]).encode()
        codes = query["scrip-codes"].split(",")
        names = {code: self.symbols[int(code.removeprefix("NSE_")) - 1] for code in codes}
        if parts.path == "/market/quotes/full":
            data = {c: self.quotes[s] for c, s in names.items() if s in self.quotes}
            return 200, json.dumps({"status": "success", "data": data}).encode()
        interval = parts.path.rsplit("/", 1)[1]
        start, end = (datetime.fromtimestamp(int(query[k]) / 1000, IST)
                      for k in ("start_time", "end_time"))
        first, last = (int(f"{x:%Y%m%d%H%M}") for x in (start, end))
        data, errors = {}, []
        for code, symbol in names.items():
            if symbol in self.unserved:
                errors.append(code)
                continue
            found = [
                {"ts": int(datetime.strptime(str(r[0]), "%Y%m%d%H%M").replace(
                    tzinfo=IST).timestamp()),
                 "o": r[1] / 100, "h": r[2] / 100, "l": r[3] / 100, "c": r[4] / 100,
                 "v": r[5] if len(r) > 5 else 100}
                for r in self.charts.get((symbol, interval), []) if first <= r[0] < last]
            data[code] = {"candles": None if symbol in self.empty else found}
        return 200, json.dumps({"success": True, "data": data, "errors": errors}).encode()

    def asked(self, path: str) -> list[dict]:
        """The queries of the requests to `path`."""
        return [dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(u).query))
                for u in self.urls if path in u]
