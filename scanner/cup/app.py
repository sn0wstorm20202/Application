"""The cup and handle strategy inside the app: starts the jobs, asks INDmoney for the candles of
1 HOUR and 15 MIN and for live prices, and hands out the files that the jobs write.

No numpy here: everything that needs it runs in a job, which is a process of its own and ends.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import threading
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from pathlib import Path

from scanner import history, indmoney
from scanner.cup import files
from scanner.cup.feed import CupFeed, moment
from scanner.feed import FeedDown
from scanner.market import IST, Timeframe, TradingCalendar

ROOT = Path(__file__).resolve().parents[2]
COMMAND = [sys.executable, "-m", "scanner.cup"]
TOO_LONG = timedelta(minutes=20)  # a job is ended after this
AGAIN = timedelta(minutes=15)  # after a try that changed nothing
BUSY_PAUSE = timedelta(seconds=10)  # another process has work.lock
BUSY = 3  # the exit code of a job that found the lock taken
MORNING_FROM = time(8, 0)
EVENING_FROM, EVENING_UNTIL = time(18, 0), time(23, 30)
OTHER_DAY_FROM = 20  # the hour from which a weekend or holiday is asked
ROUNDS_COMPLETE = time(15, 30, 20)  # a day asked after this has all its candles
FEED_PAUSE = timedelta(seconds=60)  # after FeedDown
QUOTES_FROM, QUOTES_UNTIL = time(9, 16), time(15, 30)
QUOTES_EVERY = 30  # seconds
PAGE_SEEN = timedelta(minutes=2)  # live prices only while the page asks for cup data
REST = 5  # seconds between two looks at the clock
PER_REQUEST = 5  # symbols in one candle request
DAYS_PER_REQUEST = indmoney.WINDOWS[Timeframe.M15].days
CHART_OF = {"quarter": Timeframe.M15, "hour": Timeframe.H1}
TOKEN_TEXT = "1 HOUR and 15 MIN wait for a new INDmoney token: {}"
# How the FeedDown texts of a missing and of a refused or expired token begin (indmoney.py)
TOKEN_FAULTS = ("no access token", "INDmoney refused the access token")
NO_CANDLES_TEXT = "1 HOUR and 15 MIN get no new candles: {}"
READ_ONLY = ("Another copy of the scanner works on the cup and handle data, so this one only "
             "shows it.")
NOT_SET_UP = ("NOT SET UP: the price history is read once from {}, but that folder is not there. "
              "Put it back, or name it in CUP_PACK, and restart the scanner.")
SETTING_UP = ("The price history is being read and the trades since 1 January 2026 are worked "
              "out. This takes a few minutes.")
NAMES = {"morning": "morning check", "evening": "evening update", "update": "chart update",
         "backtest": "backtest"}
VIEWS = ("live", "setups", "portfolio", "backtest")
KEY = re.compile(r"[A-Z0-9&_-]{1,30}~[0-9]{8}([0-9]{4})?")


def _number(day: date) -> int:
    return int(f"{day:%Y%m%d}")


def _date(day: int) -> date:
    return datetime.strptime(str(day), "%Y%m%d").date()


def _at(day: int, at: time) -> datetime:
    return datetime.combine(_date(day), at, IST)


def _when(at: int) -> str:
    """A day, or the start of a candle, as the page shows it."""
    if at <= 99_999_999:
        return f"{_date(at):%d %b %Y}"
    return f"{moment(at):%d %b %Y %H:%M}"


# ---------------------------------------------------------------- which job is next


def _due(tried: datetime | None, now: datetime) -> bool:
    return tried is None or not timedelta(0) <= now - tried < AGAIN


def _day_wanted(now: datetime, status: dict, calendar: TradingCalendar) -> bool:
    """A day after the stored ones that can be asked for now."""
    through = status.get("days_through")
    if not through:
        return False
    closed = set(status.get("closed", []))
    today = now.date()
    d = _date(through) + timedelta(days=1)
    while d <= today:
        if _number(d) not in closed:
            if calendar.is_regular_day(d):
                if d < today or EVENING_FROM <= now.time() <= EVENING_UNTIL:
                    return True
            elif d < today or now.hour >= OTHER_DAY_FROM:
                return True
        d += timedelta(days=1)
    return False


def _candles_wait(wanted: dict, flags: dict) -> bool:
    """A complete candle day, all second answers or all histories are there."""
    days = wanted.get("days", [])
    if days and days[0] in flags.get("complete", ()):
        return True
    again = [int(day) for day in wanted.get("again", {})]
    if again and all(day in flags.get("again", ()) for day in again):
        return True
    return bool(flags.get("history"))


def next_job(now: datetime, status: dict, wanted: dict, flags: dict,
             holidays: set[date]) -> list[str] | None:
    """The job to start now, as arguments of `python -m scanner.cup`, or None.

    `flags`: store and pack (are they there), morning_day (of ex-today.json), morning_tried and
    evening_tried (a try that changed nothing), started (the evening job has run), complete,
    again and history (files that wait), upto and updated (rounds), backtest (asked for).
    """
    calendar = TradingCalendar(holidays, set())
    store = flags.get("store")
    today = now.date()
    if (store and calendar.is_regular_day(today) and now.time() >= MORNING_FROM
            and flags.get("morning_day") != _number(today)
            and _due(flags.get("morning_tried"), now)):
        return ["morning"]
    if _due(flags.get("evening_tried"), now):
        if not store:
            if flags.get("pack"):
                return ["evening"]
        elif (not flags.get("started") or _day_wanted(now, status, calendar)
                or _candles_wait(wanted, flags)):
            return ["evening"]
    if store and flags.get("upto") and flags.get("upto") != flags.get("updated"):
        return ["update", "--upto", str(flags["upto"])]
    if store and flags.get("backtest"):
        return ["backtest"]
    return None


def spawn(args: list[str], log: Path, env: dict[str, str]) -> subprocess.Popen:
    """A job as a process without a window, below normal priority, its output in `log`."""
    flags = (getattr(subprocess, "CREATE_NO_WINDOW", 0)
             | getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0))
    with open(log, "wb") as out:
        return subprocess.Popen(
            [*COMMAND, *args], cwd=ROOT, env=env, stdin=subprocess.DEVNULL, stdout=out,
            stderr=subprocess.STDOUT, creationflags=flags)


@dataclass
class Job:
    args: list[str]
    process: subprocess.Popen
    started: datetime
    before: tuple  # what is stored, to see whether the job changed it


@dataclass
class Answer:
    """The newest answer of INDmoney about one symbol today."""

    asked: datetime
    candles: list
    untraded: list
    failed: str = ""


class Cup:
    def __init__(
        self,
        data_dir: Path,
        clock: Callable[[], datetime],
        holidays: set[date],
        spawn: Callable = spawn,
        make_feed: Callable[..., CupFeed] = CupFeed,
        pack: Path | None = None,
    ) -> None:
        self.data = Path(data_dir).resolve()
        self.folder = self.data / files.FOLDER
        self._clock = clock
        self._holidays = holidays
        self._calendar = TradingCalendar(holidays, set())
        self._spawn = spawn
        self._make_feed = make_feed
        self.pack = files.pack_path() if pack is None else Path(pack)
        self._stop = threading.Event()
        self._guard = threading.RLock()  # the job, and what the threads hand to each other
        # Jobs
        self._job: Job | None = None
        self._tried: dict[str, datetime | None] = {}
        self._started = False  # the evening job has run
        self._wait_until: datetime | None = None
        self._upto: int | None = None  # of the newest finished round
        self._updated: int | None = None
        self._backtest = False
        self._failed: dict[str, str] = {}
        # Candles
        self._today = 0  # the day of what follows
        self._answers: dict[str, Answer] = {}
        self._confirmed: dict[str, set[int]] = {}  # single slots that a second round lacked too
        self._singles: dict[str, set[int]] = {}
        self._round: tuple[int, list[str], CupFeed] | None = None
        self._done: int | None = None  # upto of the last whole round
        self._day_tried: dict[int, datetime] = {}
        self._history_asked: set[str] = set()
        self._history_left = 0
        self._unknown: dict = {}
        self._token_problem = ""
        self._down_at: datetime | None = None
        self._faults: dict[str, str] = {}
        self._complete_cache: dict[int, tuple[float, bool]] = {}
        # Live prices
        self._seen: datetime | None = None
        self._prices: dict = {}
        self._priced_at: datetime | None = None
        self._price_problem = ""

        self.folder.mkdir(parents=True, exist_ok=True)
        self._lock = files.lock(self.folder / "app.lock")
        try:
            self._lock.__enter__()
        except files.Busy:
            self._lock = None
        self.read_only = self._lock is None

    def close(self) -> None:
        """End a running job (every save is atomic) and free the folder."""
        self._stop.set()
        with self._guard:
            if self._job is not None:
                self._end_process(self._job.process)
                self._job = None
            if self._lock is not None:
                self._lock.__exit__(None, None, None)
                self._lock = None

    @staticmethod
    def _end_process(process) -> None:
        try:
            process.kill()
            process.wait(10)
        except (OSError, subprocess.SubprocessError):
            pass

    def _loop(self, name: str, step: Callable[[], object], seconds: float) -> None:
        """Never raises. Looks at the clock every few seconds, so sleep does not upset it."""
        while not self._stop.is_set():
            busy = False
            try:
                busy = step()
                self._faults.pop(name, None)
            except Exception as error:
                self._faults[name] = (
                    f"The cup and handle {name} stopped for a moment ({type(error).__name__}).")
            if not busy:
                self._stop.wait(seconds)

    def work_forever(self) -> None:
        self._loop("jobs", self.work, 1)

    def fetch_forever(self) -> None:
        self._loop("candle fetch", self.fetch, REST)

    def quotes_forever(self) -> None:
        self._loop("live prices", self.quotes, QUOTES_EVERY)

    # ------------------------------------------------------------ jobs

    def _status(self) -> dict:
        return files.read_json(files.status(self.folder))

    def _wanted(self) -> dict:
        return files.read_json(files.wanted(self.folder))

    def _stored(self) -> tuple:
        status = self._status()
        new = self.folder / "new"
        return (status.get("days_through"), status.get("candles_through"),
                tuple(status.get("closed", [])),
                tuple(sorted(str(p.relative_to(new)) for p in new.rglob("*.json"))))

    def _complete(self, day: int) -> bool:
        path = files.new_day(self.folder, day)
        try:
            changed = path.stat().st_mtime_ns
        except OSError:
            return False
        kept = self._complete_cache.get(day)
        if kept is None or kept[0] != changed:
            kept = changed, bool(files.read_json(path).get("complete"))
            self._complete_cache[day] = kept
        return kept[1]

    def _flags(self, wanted: dict) -> dict:
        days = wanted.get("days", [])
        new = self.folder / "new"
        again = {int(day) for day in wanted.get("again", {})}
        return {
            "store": files.store(self.folder).exists(),
            "pack": self.pack.is_dir(),
            "morning_day": files.read_json(files.ex_today(self.folder)).get("day"),
            "morning_tried": self._tried.get("morning"),
            "evening_tried": self._tried.get("evening"),
            "started": self._started,
            "complete": {day for day in days[:1] if self._complete(day)},
            "again": {day for day in again if files.again(self.folder, day).exists()},
            "history": any(new.glob("history/*.json")) and not self._history_left,
            "upto": self._upto,
            "updated": self._updated,
            "backtest": self._backtest,
        }

    def work(self) -> None:
        """One look at the running job, or the start of the next one. One job at a time."""
        if self.read_only:
            return
        with self._guard:
            if self._stop.is_set():
                return
            now = self._clock()
            if self._job is not None:
                code = self._job.process.poll()
                if code is None:
                    if now - self._job.started > TOO_LONG:
                        self._end_process(self._job.process)
                        self._ended(1, now, "it took more than 20 minutes")
                    return
                self._ended(code, now)
            if self._wait_until is not None and timedelta(0) < self._wait_until - now <= BUSY_PAUSE:
                return
            wanted = self._wanted()
            args = next_job(now, self._status(), wanted, self._flags(wanted), self._holidays)
            if args:
                self._start(args, now)

    def _start(self, args: list[str], now: datetime) -> None:
        env = {k: v for k, v in os.environ.items() if k.upper() != indmoney.TOKEN_NAME}
        env["OPENBLAS_NUM_THREADS"] = "1"
        env["CUP_PACK"] = str(self.pack)
        before = self._stored()
        try:
            process = self._spawn(
                [*args, "--data-dir", str(self.data)], self.folder / "job.log", env)
        except OSError as error:
            self._failed[args[0]] = f"it could not be started ({type(error).__name__})"
            self._tried[args[0]] = now
            if args[0] == "update":
                self._updated = int(args[2])
            self._backtest = self._backtest and args[0] != "backtest"
            return
        self._job = Job(args, process, now, before)

    def _last_line(self) -> str:
        try:
            lines = (self.folder / "job.log").read_text(encoding="utf-8", errors="replace")
        except OSError:
            return ""
        found = [line.strip() for line in lines.splitlines() if line.strip()]
        return found[-1][:300] if found else ""

    def _ended(self, code: int, now: datetime, why: str = "") -> None:
        job, self._job = self._job, None
        name = job.args[0]
        if code == BUSY:  # a job that outlived an earlier app still works
            self._wait_until = now + BUSY_PAUSE
            return
        if code:
            self._failed[name] = why or self._last_line() or f"exit code {code}"
        else:
            self._failed.pop(name, None)
        changed = not code and self._stored() != job.before
        if name == "evening":
            self._started = True
            self._tried[name] = None if changed else now
        elif name == "morning":
            self._tried[name] = now
        elif name == "update":
            self._updated = int(job.args[2])
        else:
            self._backtest = False

    # ------------------------------------------------------------ candles

    def _new_day(self, now: datetime) -> None:
        """Forget yesterday, and read what was already fetched today."""
        today = _number(now.date())
        if today == self._today:
            return
        self._today = today
        self._answers, self._confirmed, self._singles = {}, {}, {}
        self._round, self._done = None, None
        self._day_tried, self._history_asked = {}, set()
        doc = files.read_json(files.new_day(self.folder, today))
        try:
            asked = datetime.fromisoformat(doc["asked"])
            for symbol, candles in doc["candles"].items():
                self._answers[symbol] = Answer(asked, candles, doc["untraded"].get(symbol, []))
            for symbol, reason in doc["failed"].items():
                known = self._answers.setdefault(symbol, Answer(asked, [], []))
                known.failed = reason
        except (KeyError, TypeError, ValueError, AttributeError):
            self._answers = {}

    def fetch(self) -> bool:
        """One step of the candle work. True if there may be more at once."""
        if self.read_only or self._stop.is_set():
            return False
        now = self._clock()
        if self._down_at is not None and timedelta(0) <= now - self._down_at < FEED_PAUSE:
            return False
        try:
            worked = self._fetch_step(now)
        except FeedDown as error:
            text = TOKEN_TEXT if str(error).startswith(TOKEN_FAULTS) else NO_CANDLES_TEXT
            self._token_problem = text.format(error)
            self._down_at, self._round = now, None
            return False
        except Exception as error:
            self._down_at, self._round = now, None
            self._faults["candles"] = (
                f"The 15-minute candles could not be fetched ({type(error).__name__}).")
            return False
        if worked:
            self._token_problem, self._down_at = "", None
            self._faults.pop("candles", None)
        return worked

    def _feed(self, now: datetime) -> CupFeed:
        return self._make_feed(self.folder, now, unknown=self._unknown)  # anew, for a new token

    def _fetch_step(self, now: datetime) -> bool:
        self._new_day(now)
        wanted = self._wanted()
        symbols = wanted.get("symbols", [])
        pending = [s for s in wanted.get("history", {})
                   if s not in self._history_asked
                   and not files.history_file(self.folder, s).exists()]
        self._history_left = len(pending)
        days = [d for d in wanted.get("days", [])
                if not self._complete(d) and _due(self._day_tried.get(d), now)]
        if days and symbols:
            self._fetch_days(days, symbols, now)
            return True
        again = {int(d): s for d, s in wanted.get("again", {}).items()
                 if not files.again(self.folder, int(d)).exists()}
        if again:
            day = min(again)
            self._fetch_again(day, again[day], now)
            return True
        latest = self._round_due(now)
        if latest is not None and symbols:
            self._round_step(now, latest, symbols)
            return True
        if pending:
            self._fetch_history(pending, wanted["history"], now)
            self._history_left = len(pending) - min(len(pending), PER_REQUEST)
            return True
        return False

    def _round_due(self, now: datetime) -> int | None:
        """The start of the newest finished candle if a round for it is still to do."""
        if not self._calendar.is_regular_day(now.date()):
            return None
        if _number(now.date()) <= (self._status().get("candles_through") or 0):
            return None  # the evening job has stored the day
        latest = files.last_candle(now)
        return None if latest == self._done else latest

    def _round_step(self, now: datetime, latest: int, symbols: list[str]) -> None:
        """One request of the round that asks every symbol for today's candles."""
        if self._round is None or self._round[0] != latest:
            if self._round is not None:  # the next candle ended first: show what is there
                self._write_today(now, self._round[0])
            never = datetime.min.replace(tzinfo=IST)
            queue = sorted(symbols, key=lambda s: self._answers[s].asked
                           if s in self._answers else never)
            self._round = latest, queue, self._feed(now)
        latest, queue, feed = self._round
        batch = queue[:PER_REQUEST]
        start = _at(self._today, time(0))
        found = feed.batch(Timeframe.M15, batch, start, now)
        for symbol in batch:
            self._note(symbol, found[symbol], feed.untraded_of(symbol, Timeframe.M15), now, latest)
        del queue[:PER_REQUEST]
        if not queue:
            self._round, self._done = None, latest
            self._write_today(now, latest)

    def _note(self, symbol: str, found: list | str, untraded: set[int], now: datetime,
              latest: int) -> None:
        """Keep the newest answer. A single slot without a candle that a second round lacks too
        had no trades."""
        known = self._answers.get(symbol)
        if isinstance(found, str):
            if known is None:
                self._answers[symbol] = Answer(now, [], [], found)
            else:
                known.asked, known.failed = now, found
            return
        candles = [r for r in found if r[0] <= latest]
        due = [s for s in files.slots(self._today) if s <= latest]
        have = {r[0] for r in candles} | (untraded & set(due))
        singles = {
            due[i] for i in range(len(due) - 1)
            if due[i] not in have and (i == 0 or due[i - 1] in have) and due[i + 1] in have}
        seen_before, asked_for = self._singles.get(symbol, (set(), None))
        if asked_for is not None and asked_for != latest:
            self._confirmed.setdefault(symbol, set()).update(singles & seen_before)
        self._singles[symbol] = singles, latest
        none = (untraded | self._confirmed.get(symbol, set())) & set(due)
        none -= {r[0] for r in candles}
        self._answers[symbol] = Answer(now, candles, sorted(none))

    def _is_complete(self, day: int, asked: datetime, answers: dict[str, Answer]) -> bool:
        """Asked after the close. On a regular day most symbols must have candles."""
        if not answers or asked < _at(day, ROUNDS_COMPLETE):
            return False
        if not self._calendar.is_regular_day(_date(day)):
            return True
        return 2 * sum(bool(a.candles) for a in answers.values()) >= len(answers)

    def _write(self, path: Path, day: int, asked: datetime, upto: int,
               answers: dict[str, Answer], complete: bool) -> None:
        files.write(path, files.dump({
            "day": day, "asked": asked.isoformat(), "upto": upto, "complete": complete,
            "candles": {s: a.candles for s, a in answers.items() if a.candles or not a.failed},
            "untraded": {s: a.untraded for s, a in answers.items() if a.untraded},
            "failed": {s: a.failed for s, a in answers.items() if a.failed},
        }))

    def _write_today(self, now: datetime, upto: int) -> None:
        if not self._answers:
            return
        asked = min(a.asked for a in self._answers.values())
        self._write(files.new_day(self.folder, self._today), self._today, asked, upto,
                    self._answers, self._is_complete(self._today, asked, self._answers))
        with self._guard:
            self._upto = upto

    def _ask(self, now: datetime, symbols: list[str], first: int, last: int) -> dict:
        """symbol -> (the Answer for the days from `first` to `last`)."""
        answers: dict[str, Answer] = {}
        feed = self._feed(now)
        start = _at(first, time(0))
        end = min(_at(last, time(23, 59)), now)
        for i in range(0, len(symbols), PER_REQUEST):
            if self._stop.is_set():
                return {}
            batch = symbols[i:i + PER_REQUEST]
            found = feed.batch(Timeframe.M15, batch, start, end)
            for symbol in batch:
                rows = found[symbol]
                if isinstance(rows, str):
                    answers[symbol] = Answer(now, [], [], rows)
                else:
                    untraded = sorted(feed.untraded_of(symbol, Timeframe.M15))
                    answers[symbol] = Answer(now, rows, untraded)
        return answers

    @staticmethod
    def _of_day(answers: dict[str, Answer], day: int) -> dict[str, Answer]:
        return {s: Answer(a.asked,
                          [r for r in a.candles if r[0] // 10000 == day],
                          [t for t in a.untraded if t // 10000 == day], a.failed)
                for s, a in answers.items()}

    def _fetch_days(self, days: list[int], symbols: list[str], now: datetime) -> None:
        """The missing days that one request can cover, oldest first."""
        first = _date(days[0])
        group = [d for d in days if (_date(d) - first).days < DAYS_PER_REQUEST]
        answers = self._ask(now, symbols, group[0], group[-1])
        if not answers:
            return
        for day in group:
            of = self._of_day(answers, day)
            complete = self._is_complete(day, now, of)
            self._write(files.new_day(self.folder, day), day, now,
                        files.slots(day)[-1], of, complete)
            self._day_tried[day] = now

    def _fetch_again(self, day: int, symbols: list[str], now: datetime) -> None:
        answers = self._ask(now, symbols, day, day)
        if answers:
            self._write(files.again(self.folder, day), day, now, files.slots(day)[-1],
                        self._of_day(answers, day), True)

    def _fetch_history(self, pending: list[str], history: dict, now: datetime) -> None:
        """The older candles of up to five symbols that need the same days."""
        same = history[pending[0]]
        batch = [s for s in pending if history[s] == same][:PER_REQUEST]
        found: dict[str, dict[str, list]] = {s: {k: [] for k in CHART_OF} for s in batch}
        feed = self._feed(now)
        for key, first in same.items():
            tf = CHART_OF[key]
            start = _at(first, time(0))
            while start < now:
                if self._stop.is_set():
                    return
                end = min(start + indmoney.WINDOWS[tf], now)
                for symbol, rows in feed.batch(tf, batch, start, end).items():
                    if isinstance(rows, list):
                        found[symbol][key] += rows
                start = end
        for symbol in batch:
            files.write(files.history_file(self.folder, symbol),
                        files.dump({"symbol": symbol, **found[symbol]}))
            self._history_asked.add(symbol)  # once a day, whatever came of it

    # ------------------------------------------------------------ live prices

    def _levels(self) -> dict[str, dict]:
        """`V-C` -> the rows of its levels file."""
        return {f"{v}-{c}": files.read_json(files.view(self.folder, v, c, "levels.json"))
                .get("rows", {}) for v in files.VERSIONS for c in files.CHARTS}

    def quotes(self) -> None:
        """One request for the prices of everything that is listed. They change no file."""
        now = self._clock()
        if (self.read_only or not self._calendar.is_regular_day(now.date())
                or not QUOTES_FROM <= now.time() <= QUOTES_UNTIL):
            return
        if self._seen is None or not timedelta(0) <= now - self._seen <= PAGE_SEEN:
            return
        symbols = sorted({r["symbol"] for rows in self._levels().values() for r in rows.values()})
        if not symbols:
            return
        try:
            feed = self._feed(now)
            codes = {}
            for symbol in symbols:
                try:
                    codes[symbol] = feed.code(symbol)
                except ValueError:
                    continue
            found = feed.live_quotes(codes)
        except FeedDown as error:
            self._price_problem, self._prices = str(error), {}
            return
        except Exception as error:
            self._price_problem = f"The prices could not be had ({type(error).__name__})."
            self._prices = {}
            return
        self._price_problem, self._prices, self._priced_at = "", found, now

    def now(self, version: str, chart: str) -> dict:
        """C3: the live price and what it means for each row, for display only."""
        now = self._clock()
        self._seen = now
        open_now = (self._calendar.is_regular_day(now.date())
                    and QUOTES_FROM <= now.time() <= QUOTES_UNTIL)
        priced = self._priced_at
        on = bool(open_now and priced is not None and priced.date() == now.date()
                  and self._prices)
        rows = {}
        if on and version in files.VERSIONS and chart in files.CHARTS:
            found = files.read_json(files.view(self.folder, version, chart, "levels.json"))
            for key, level in found.get("rows", {}).items():
                quote = self._prices.get(level["symbol"])
                if quote is not None:
                    mark = price_mark(level, quote, now.date())
                    if mark is not None:
                        rows[key] = mark
        return {"on": on, "time": f"{priced:%H:%M:%S}" if on else "",
                "message": self._price_problem, "rows": rows}

    # ------------------------------------------------------------ for the page

    def state(self) -> dict:
        """C2."""
        now = self._clock()
        self._seen = now
        status = self._status()
        stored = files.store(self.folder).exists()
        message: list[str] = []
        if not stored and self.pack.is_dir():
            kind, message = "setting up", [SETTING_UP]
        elif not stored:
            kind, message = "not set up", [NOT_SET_UP.format(self.pack)]
        else:
            kind = "ready"
        job = self._job
        if stored and job is not None and job.args[0] == "evening" and self._book_missing():
            kind, message = "setting up", [SETTING_UP]  # the views that are there are shown
        if self.read_only:
            kind = "read only"
            message.insert(0, READ_ONLY)
        message += [status.get(k, "") for k in ("waiting", "charts_waiting")]
        message.append(self._token_problem)
        working = ""
        if job is not None:
            working = f"{NAMES[job.args[0]].capitalize()} since {job.started:%H:%M:%S}."
        else:
            for name, why in list(self._failed.items()):
                tried = self._tried.get(name)
                again = (f" It is tried again at {tried + AGAIN:%H:%M}."
                         if tried is not None else "")
                working = f"The {NAMES[name]} stopped: {why.rstrip('.')}.{again}"
        problems = list(status.get("problems", [])) + list(status.get("update_problems", []))
        behind = sorted(self._wanted().get("history", {}))
        if behind:
            more = f" and {len(behind) - 20} more" if len(behind) > 20 else ""
            problems.append(f"{len(behind)} stock(s) have no candles up to date: "
                            f"{', '.join(behind[:20])}{more}.")
        problems += [p for p in (self._token_problem, *self._faults.values()) if p]
        summary = files.read_json(files.summary(self.folder))
        charts = {}
        for v in files.VERSIONS:
            for c in files.CHARTS:
                entry = summary.get(f"{v}-{c}", {})
                charts[f"{v}-{c}"] = {
                    "count": entry.get("count"), "upto": entry.get("upto", ""),
                    **{view: self._stamp(v, c, view) for view in VIEWS}}
        running = job is not None and job.args[0] == "backtest"
        text = ""
        if running:
            text = f"The backtest runs since {job.started:%H:%M:%S}."
        elif self._backtest:
            text = "The backtest starts after the job that runs now."
        elif "backtest" in self._failed:
            text = f"The backtest stopped: {self._failed['backtest'].rstrip('.')}."
        return {
            "status": kind, "message": " ".join(m for m in message if m), "working": working,
            "problems": list(dict.fromkeys(problems)), "charts": charts,
            "backtest": {"can_run": stored and not self.read_only and not self._backtest,
                         "text": text},
            "prices": {"on": bool(self._prices), "message": self._price_problem},
        }

    def _book_missing(self) -> bool:
        """A book of the setup, or its views, are not there yet."""
        try:
            stored = history.load(files.store(self.folder)) or {}
        except OSError:
            return False
        charts = ["DAILY", *(c for key, c in (("hour", "HOUR"), ("quarter", "QUARTER"))
                             if stored.get(key))]
        return not all(files.book(self.folder, v, c).exists()
                       and files.view(self.folder, v, c, "details.jsonl").exists()
                       for v in files.VERSIONS for c in charts)

    def _stamp(self, version: str, chart: str, view: str) -> str:
        try:
            found = files.view(self.folder, version, chart, f"{view}.json").stat()
        except OSError:
            return ""
        return f"{found.st_mtime_ns}-{found.st_size}"

    def view(self, version: str, chart: str, what: str) -> bytes | None:
        """The bytes of a view file, None if there is none."""
        self._seen = self._clock()
        if version not in files.VERSIONS or chart not in files.CHARTS or what not in VIEWS:
            return None
        try:
            return files.view(self.folder, version, chart, f"{what}.json").read_bytes()
        except OSError:
            return None

    def details(self, version: str, chart: str, kind: str, key: str) -> dict | None:
        """ENTRY, EXIT and ACTIVITY of one row. `kind`: "paper" or "backtest"."""
        if (version not in files.VERSIONS or chart not in files.CHARTS
                or kind not in ("paper", "backtest") or not KEY.fullmatch(key)):
            return None
        name = "details.jsonl" if kind == "paper" else "backtest-details.jsonl"
        found = None
        start = f'{{"key":"{key}",'
        try:
            with open(files.view(self.folder, version, chart, name), encoding="utf-8") as file:
                for line in file:  # only its own line is parsed
                    if line.startswith(start):
                        found = json.loads(line)
                        break
        except (OSError, ValueError):
            return None
        if found is None:
            return None
        events = found.get("story", []) if kind == "backtest" else self._activity(
            version, chart, key)
        activity = [{"when": e["at"] if kind == "backtest" else _when(e["at"]),
                     "what": e["kind"].replace("_", " "),
                     "price": e["price"] if kind == "backtest" or e["price"] is None
                     else f"{e['price']:,.2f}",
                     "text": e["text"], "mark": e.get("mark", "")} for e in events]
        activity.reverse()
        return {**{k: found.get(k) for k in ("symbol", "name", "entry", "exit", "notes")},
                "activity": activity}

    def _activity(self, version: str, chart: str, key: str) -> list[dict]:
        """The events of one line, oldest first."""
        start = f'{{"of":"{version}|{chart}|{key}",'
        found = []
        try:
            with open(files.activity(self.folder), encoding="utf-8", errors="replace") as file:
                for line in file:
                    if line.startswith(start):
                        try:
                            found.append(json.loads(line))
                        except ValueError:
                            continue  # cut off by a crash
        except OSError:
            return []
        return sorted(found, key=lambda e: e["at"])

    def csv(self, version: str, chart: str) -> tuple[str, bytes] | None:
        """(file name, the BACKTEST trades), None if there is none."""
        if version not in files.VERSIONS or chart not in files.CHARTS:
            return None
        try:
            body = files.view(self.folder, version, chart, "backtest.csv").read_bytes()
        except OSError:
            return None
        return f"cup-{files.slug(version, chart)}-backtest.csv", body

    def start_backtest(self) -> str:
        """"" if it will run, else the reason."""
        with self._guard:
            if self.read_only:
                return READ_ONLY
            if not files.store(self.folder).exists():
                return "The price history is not set up yet."
            if self._backtest:
                return "The backtest is already asked for."
            self._backtest = True
            self._failed.pop("backtest", None)
            return ""


def price_mark(level: dict, quote: indmoney.Quote, today: date) -> dict | None:
    """What the live price of one share means for one row of a levels file, or None."""
    day = level.get("day")  # open, high, low, close of the last daily candle
    figures = [None if x is None else float(x) for x in (quote.open, quote.high, quote.low)]
    if day and None not in figures and all(abs(a - b) < 0.005 for a, b in zip(figures, day)):
        return None  # it has not traded today
    price = float(quote.price)
    line = level["line"]
    away = line / price - 1
    out = {"price": f"{price:,.2f}", "text": "", "tone": "",
           "away": f"{away * 100:.2f}% below" if away >= 0 else f"{-away * 100:.2f}% above"}
    # "more than 5%": exactly 5% must not count, whatever the rounding of the division says
    if (day and quote.prev_close is not None
            and abs(float(quote.prev_close) - day[3]) > 0.05 * day[3] + 1e-9):
        return out | {"text": "Prices changed, wait for the evening update", "tone": "warn"}
    text, tone = "", ""
    since = level.get("since")
    since_day = None if since is None else since // 10000 if since > 99_999_999 else since
    opened, high, low = figures
    kind = level["kind"]
    if kind in ("first", "near"):
        if price > line:
            text, tone = "ABOVE THE LINE NOW", "signal"
    elif kind == "signal" and level.get("buy") is not None:
        if high is not None and level.get("target") and high >= level["target"]:
            text, tone = "TARGET TOUCHED TODAY", "watch"
        elif price <= level["buy"]:
            text, tone = "IN THE BUY ZONE NOW", "signal"
    elif kind == "signal" and level.get("high") is not None:
        if since_day is not None and since_day < _number(today) and opened is not None:
            text = f"OPENED AT {opened:,.2f}, "
            if opened > level["high"]:
                text, tone = text + "ABOVE THE ALLOWED RANGE", "out"
            elif level.get("low") is not None and opened <= level["low"]:
                text, tone = text + "BELOW THE ALLOWED RANGE", "out"
            else:
                text, tone = text + "IN THE ALLOWED RANGE", "signal"
    elif kind == "open":
        if since_day == _number(today):  # the day's low and high may be from before the buy
            low = high = price
        if low is not None and level.get("stop") and low <= level["stop"]:
            text, tone = "STOP TOUCHED TODAY", "warn"
        elif high is not None and level.get("target") and high >= level["target"]:
            text, tone = "TARGET TOUCHED TODAY", "signal"
    if text:
        text += ", provisional"
    return out | {"text": text, "tone": tone}
