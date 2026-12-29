"""The local page: a background scan loop, its result as JSON, and a server on 127.0.0.1."""

from __future__ import annotations

import json
import re
import time
import urllib.parse
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from datetime import time as time_of_day
from decimal import Decimal
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from scanner import ipos, report
from scanner.backtest import Backtester
from scanner.feed import SYMBOL_PATTERN, FeedDown
from scanner.indmoney import LIMITER, IndmoneyFeed
from scanner.ipos import Ipo
from scanner.paper import Paper
from scanner.market import State
from scanner.report import Inputs, Scan, money

PAGE_DIR = Path(__file__).resolve().parent / "page"
PAGES = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/terminal.css": ("terminal.css", "text/css; charset=utf-8"),
    "/terminal.js": ("terminal.js", "text/javascript; charset=utf-8"),
}
HEADERS = {
    "Content-Security-Policy": "default-src 'none'; script-src 'self'; style-src 'self'; "
    "connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Cross-Origin-Resource-Policy": "same-origin",
    "Cache-Control": "no-store",
}
OVERDUE_INTERVALS = 3
OVERDUE_EXTRA = timedelta(seconds=180)
FIRST_LIVE_SCAN = timedelta(minutes=10)  # it may fetch up to 60 days for every company
CLOCK_SLACK = timedelta(seconds=5)
BUSY_FROM, BUSY_UNTIL = time_of_day(9, 0), time_of_day(16, 0)
DISK_PAUSE = 300  # while the kept candles of several companies cannot be used
DISK_COMPANIES = 5  # fewer cost too few requests to scan less often for
QUIET_PAUSE = 900  # seconds between scans outside these hours
IPO_DATA_OLD = timedelta(minutes=45)
RUPEES_PER_CRORE = Decimal(10_000_000)
ANCHOR_URL = "https://nsearchives.nseindia.com/content/ipo/ANCHOR_{}.zip"


@dataclass(frozen=True)
class _Round:
    """One finished round, published whole so a request never sees half of one."""

    status: str = "starting"
    message: str = ""
    inputs: Inputs | None = None  # the last good ones
    scan: Scan | None = None  # None unless this round's scan worked
    caps: dict[str, Decimal] = field(default_factory=dict)
    cap_problem: str = ""
    finished: datetime | None = None
    last_ok: datetime | None = None


def _clock_text(moment: datetime | None) -> str | None:
    return f"{moment:%d %b %Y %H:%M:%S}" if moment else None


def _date_text(day: date | None) -> str | None:
    return f"{day:%d %b %Y}" if day else None


def _price(value: Decimal) -> str:
    return f"{int(value):,}" if value == int(value) else money(value)


def _listed_mainboard(inputs: Inputs, today: date) -> list[str]:
    """NSE symbols of the listed mainboard IPOs, newest first."""
    listed = [
        ipo for ipo in inputs.book.ipos
        if ipo.board == "mainboard" and not ipos.is_trust(ipo)
        and ipo.nse_symbol and ipo.nse_listing_date and ipo.nse_listing_date <= today
    ]
    listed.sort(key=lambda ipo: ipo.nse_listing_date, reverse=True)
    return [ipo.nse_symbol for ipo in listed]


def _signal(match, sample: bool) -> dict:
    bought = match.state is State.SIGNAL  # a skipped trade has an entry price too

    def text(value: Decimal | None) -> str | None:
        return None if value is None else money(value)

    number, strategy = next(
        (number, strategy) for number, strategy in enumerate(report.STRATEGIES, 1)
        if strategy.NAME == match.strategy
    )
    window = tone = None
    if match.breakout_day:
        window, tone = strategy.window_label(match.breakout_day)

    return {
        "strategy": number,
        "state": match.state.value,
        "tone": report.TONES[match.state],
        "symbol": match.company.symbol,
        "name": match.company.name,
        "day": match.trading_day,
        "window": window,
        "window_tone": tone,
        "high": text(match.listing_day_high),
        "below": None if match.below_high_pct is None else f"{match.below_high_pct}%",
        "buy": None if match.buy_low is None
        else f"{money(match.buy_low)} to {money(match.buy_high)}",
        "stop": text(match.stop_loss),
        "entry": text(match.entry_price) if bought else None,
        "target_25": text(match.target_25) if bought else None,
        "target_50": text(match.target_50) if bought else None,
        "lines": report.match_lines(match, sample),
    }


def _financials(ipo: Ipo) -> dict | None:
    years = sorted({year for values in ipo.financials.values() for year in values})
    if not years:
        return None
    return {
        "years": years,
        "rows": [
            {"label": label,
             "values": [money(values[y]) if y in values else None for y in years]}
            for label, values in ipo.financials.items()
        ],
    }


def _ipo(ipo: Ipo, last: _Round, now: datetime, sample: bool) -> dict:
    inputs = last.inputs
    today = now.date()
    group = ipos.stage(ipo, today)
    symbol = report.symbol_of(ipo)

    def figure(value: Decimal | None) -> str | None:
        if group == "upcoming":
            return "not open"
        if value is None or (group == "closed" and not value):
            return None
        return f"{money(value)}x"

    if group == "closed":
        figures = "final" if ipo.final else "not confirmed"
    else:
        figures = "provisional" if group == "open" else ""

    listing = _date_text(ipo.nse_listing_date)
    if listing is None and ipo.planned_listing:
        kind = "planned" if ipo.planned_listing >= today else "INDmoney"
        listing = f"{_date_text(ipo.planned_listing)} ({kind})"

    prices = [_price(p) for p in (ipo.price_min, ipo.price_max) if p is not None]
    cap = last.caps.get(ipo.nse_symbol) if ipo.board == "mainboard" else None
    anchor = (
        ipo.board == "mainboard" and not ipos.is_trust(ipo) and group != "upcoming"
        and symbol and not sample
    )
    start = f"{symbol}: companies.csv and the IPO list disagree"
    views = [
        report.strategy_view(strategy, ipo, inputs, last.scan, now)
        for strategy in report.STRATEGIES
    ]
    return {
        "slug": ipo.slug,
        "group": group,
        "symbol": symbol or None,
        "symbol_confirmed": ipo.nse_symbol is not None,
        "name": ipo.name,
        "views": [{"text": text, "tone": tone} for text, tone in views],
        "qib": figure(ipo.qib),
        "retail": figure(ipo.retail),
        "nii": figure(ipo.nii),
        "total": figure(ipo.total),
        "figures": figures,
        "figures_at": f"{ipo.figures_at:%d %b %Y %H:%M}"
        if ipo.figures_at and group != "upcoming" else None,
        "size": None if ipo.size_crore is None else money(ipo.size_crore),
        "price": " to ".join(dict.fromkeys(prices)) or None,
        "open": _date_text(ipo.open_date),
        "close": _date_text(ipo.close_date),
        "listing": listing,
        "market_cap": None if cap is None else f"{cap / RUPEES_PER_CRORE:,.0f}",
        "financials": _financials(ipo),
        "prospectus": ipo.prospectus,
        "anchor": ANCHOR_URL.format(urllib.parse.quote(symbol, safe="")) if anchor else None,
        "note": next((line for line in inputs.problems if symbol and line.startswith(start)), ""),
        "daily": getattr(getattr(last.scan, "feed", None), "daily_notes", {}).get(symbol, ""),
    }


def _ordered(book_ipos: list[Ipo], today: date) -> list[Ipo]:
    """Open by closing date, upcoming by date then name, closed newest listing first."""
    groups: dict[str, list[Ipo]] = {"open": [], "upcoming": [], "closed": []}
    for ipo in book_ipos:
        groups[ipos.stage(ipo, today)].append(ipo)
    groups["open"].sort(key=lambda i: (i.close_date or date.max, i.name))
    groups["upcoming"].sort(key=lambda i: (i.open_date or date.max, i.name))
    groups["closed"].sort(
        key=lambda i: i.nse_listing_date or i.planned_listing or i.close_date or date.min,
        reverse=True,
    )
    return [ipo for group in groups.values() for ipo in group]


class Monitor:
    """Scans in the background and answers from memory what it last found."""

    def __init__(
        self,
        read_inputs: Callable[[], Inputs],
        take_scan: Callable[[Inputs], Scan],
        source: str,
        interval: int,
        holidays: set[date],
        market_clock: Callable[[], datetime],
        clock: Callable[[], datetime],
        backtester: Backtester | None = None,
        paper: Paper | None = None,
    ) -> None:
        self._backtester = backtester or Backtester(None, clock)
        self._paper = paper or Paper(None, clock)
        self._read_inputs = read_inputs
        self._take_scan = take_scan
        self._source = source
        self._interval = interval
        self._holidays = holidays
        self._market_clock = market_clock
        self._clock = clock
        self._started = clock()
        self._last = _Round()
        self._wait = interval
        self._running = False

    def run_round(self) -> None:
        """One refresh and one scan. Never raises."""
        self._running = True
        inputs, last_ok = self._last.inputs, self._last.last_ok
        try:
            inputs = self._read_inputs()  # first, so the IPO list updates without a token
            with LIMITER.live_scan():  # a backtest waits meanwhile
                scan = self._take_scan(inputs)
                caps, cap_problem = self._market_caps(inputs, scan)
            now = self._clock()
            self._last = _Round("ok", "", inputs, scan, caps, cap_problem, now, now)
        except FeedDown as error:
            self._last = _Round(
                "not scanned", str(error), inputs, finished=self._clock(), last_ok=last_ok
            )
        except Exception as error:
            message = f"{type(error).__name__}: {error}"
            self._last = _Round("failed", message, inputs, finished=self._clock(), last_ok=last_ok)
        finally:
            self._wait = self._pause()
            self._running = False
        self._paper.after_round(self._last.inputs, self._last.scan)

    def _pause(self) -> int:
        """Seconds until the next round: longer after a good scan while nothing trades."""
        now = self._market_clock()
        scan = self._last.scan
        interval = self._interval
        if scan and getattr(scan.feed, "direct", 0) >= DISK_COMPANIES:
            interval = max(interval, DISK_PAUSE)
        saves_requests = self._source == IndmoneyFeed.label and self._last.status == "ok"
        if not saves_requests or BUSY_FROM <= now.time() < BUSY_UNTIL:
            return interval
        pause = QUIET_PAUSE
        if now.time() < BUSY_FROM:
            opening = datetime.combine(now.date(), BUSY_FROM, now.tzinfo)
            pause = min(pause, int((opening - now).total_seconds()) + 1)
        return max(interval, pause)

    def _market_caps(self, inputs: Inputs, scan: Scan) -> tuple[dict[str, Decimal], str]:
        if not isinstance(scan.feed, IndmoneyFeed):
            return {}, ""
        try:
            symbols = _listed_mainboard(inputs, self._market_clock().date())
            return scan.feed.market_caps(symbols), ""
        except Exception as error:
            known = isinstance(error, (FeedDown, ValueError))
            reason = str(error).rstrip(".") if known else type(error).__name__
            return {}, f"Market cap: not available ({reason})."

    def run_forever(self) -> None:
        while True:
            self.run_round()
            self._rest()

    def _rest(self) -> None:
        """Wait in short steps, so that a computer that was asleep scans soon after waking."""
        start, wait = self._clock(), timedelta(seconds=self._wait)
        while timedelta(0) <= self._clock() - start < wait:
            time.sleep(min(5, self._wait))

    def start_backtest(self, number: int) -> str:
        """"" if started, else the reason."""
        return self._backtester.start(number, self._last.inputs)

    def backtest_csv(self, number: int) -> tuple[str, str] | None:
        return self._backtester.csv(number)

    def add_paper(self, number: int, symbol: str) -> str:
        """"" if added, else the reason."""
        return self._paper.add(number, symbol)

    def _papers(self) -> list[dict]:
        """A fault in the paper trades must never hide the scan."""
        try:
            return self._paper.state()
        except Exception as error:
            message = f"The paper trades cannot be shown ({type(error).__name__}: {error})."
            return [
                {"number": number, "status": "", "error": message, "message": "", "labels": [],
                 "holds": []}
                for number in range(1, len(report.STRATEGIES) + 1)
            ]

    def state(self) -> dict:
        """From memory only: no file, no request, no waiting for a scan."""
        last = self._last
        now = self._clock()
        market_now = self._market_clock()
        sample = self._source == "SAMPLE DATA"
        inputs, scan = last.inputs, last.scan
        age = now - (last.finished or self._started)
        # Only one long pause counts, or a scan from before 09:00 would pass as new for too long.
        spare = (OVERDUE_INTERVALS - 1) * self._interval
        limit = timedelta(seconds=self._wait + spare) + OVERDUE_EXTRA
        if last.finished is None and self._source == IndmoneyFeed.label:
            limit = max(limit, FIRST_LIVE_SCAN)

        problems: list[str] = []
        if scan:
            problems = scan.problems + ([last.cap_problem] if last.cap_problem else [])
        elif inputs:
            problems = inputs.problems

        return {
            "source": self._source,
            "sample": sample,
            "time": _clock_text(now),
            "interval": self._wait,
            "market": "open" if self._is_open(market_now, last) else "closed",
            "scan": {
                "status": last.status,
                "running": self._running,
                # Also when the clock was set back: the real age is then unknown.
                "overdue": not -CLOCK_SLACK <= age <= limit,
                "finished": _clock_text(last.finished),
                "seconds_ago": max(0, int(age.total_seconds())) if last.finished else None,
                "last_ok": _clock_text(last.last_ok),
                "data_time": report.when(scan.now) if scan else None,
                "message": last.message,
                "unchecked": sum(
                    report.unchecked(company.symbol, scan.problems) for company in inputs.companies
                ) if scan else 0,
                "warning": scan.warning if scan else "",
            },
            "strategies": [
                {"number": number, "name": strategy.NAME}
                for number, strategy in enumerate(report.STRATEGIES, 1)
            ],
            "signals": [_signal(match, sample) for match in scan.matches] if scan else [],
            "problems": problems,
            "ipo_data": self._ipo_data(inputs, market_now),
            "ipos": [
                _ipo(ipo, last, market_now, sample)
                for ipo in _ordered(inputs.book.ipos, market_now.date())
                if not report.is_sme(ipo, inputs.typed)
            ] if inputs else [],
            "backtests": self._backtester.state(inputs is not None),
            "papers": self._papers(),
        }

    def _is_open(self, now: datetime, last: _Round) -> bool:
        holidays = last.inputs.holidays if last.inputs else self._holidays
        return report.in_session(now, holidays, last.scan)

    def _ipo_data(self, inputs: Inputs | None, now: datetime) -> dict:
        if inputs is None:
            return {"as_of": None, "old": True, "message": ""}
        book = inputs.book
        fetched = book.fetched_at
        old = book.failed or fetched is None or now - fetched > IPO_DATA_OLD
        message = ""
        if old and fetched:
            message = f"IPO data is old, last updated {report.when(fetched)} IST."
        elif old and self._source != IndmoneyFeed.label and not book.ipos and not book.problems:
            message = "No IPO data is saved in this folder. --live collects it."
        elif old:
            message = "No IPO data yet, see data problems."
        return {"as_of": report.when(fetched) if fetched else None, "old": old, "message": message}


class _Handler(BaseHTTPRequestHandler):
    timeout = 10

    def version_string(self) -> str:
        return "scanner"

    def log_message(self, *args) -> None:
        pass

    def end_headers(self) -> None:
        for name, value in HEADERS.items():
            self.send_header(name, value)
        super().end_headers()

    def _host_ok(self) -> bool:
        """False for another name that leads here, as a web site could arrange."""
        port = self.server.server_address[1]
        allowed = (f"127.0.0.1:{port}", f"localhost:{port}")
        if port == 80:  # browsers leave it out
            allowed += ("127.0.0.1", "localhost")
        hosts = self.headers.get_all("Host") or []
        return len(hosts) == 1 and hosts[0].strip().lower() in allowed

    def do_GET(self) -> None:
        if not self._host_ok():
            self.send_error(403)
            return
        path = self.path.partition("?")[0]
        download = None
        try:
            found = re.fullmatch(r"/api/backtest/([0-9]{1,4})\.csv", path)
            if found:
                made = self.server.monitor.backtest_csv(int(found[1]))
                if made is None:
                    self.send_error(404)
                    return
                download, body = made[0], made[1].encode("utf-8")
                kind = "text/csv; charset=utf-8"
            elif path == "/api/state":
                body = json.dumps(self.server.monitor.state()).encode()
                kind = "application/json; charset=utf-8"
            elif path in PAGES:
                name, kind = PAGES[path]
                body = (PAGE_DIR / name).read_bytes()
            else:
                self.send_error(404)
                return
        except Exception:
            self.send_error(500)
            return
        self._send(200, kind, body, download)

    def _own_page(self, word: str) -> bool:
        """True for a POST of this program's own page without a body, else the error is sent.

        The host is checked before. A browser names the page that sends a POST, and another site
        cannot add X-Scanner.
        """
        own = "http://" + self.headers["Host"].strip()
        if self.headers.get_all("Origin") != [own] or self.headers.get("X-Scanner") != word:
            self.send_error(403)
            return False
        lengths = self.headers.get_all("Content-Length") or []
        if "Transfer-Encoding" in self.headers or any(value.strip() != "0" for value in lengths):
            self.send_error(400)
            return False
        return True

    def do_POST(self) -> None:
        """Only starts a backtest or adds a late paper trade, for this program's own page."""
        if not self._host_ok():
            self.send_error(403)
            return
        found = re.fullmatch(r"/api/backtest/([0-9]{1,4})", self.path)
        adding = re.fullmatch(r"/api/paper/([0-9]{1,4})/add/([^/?]+)", self.path)
        if not found and not adding:
            self.send_error(501)
            return
        number = int((found or adding)[1])
        symbol = urllib.parse.unquote(adding[2]) if adding else ""
        if not 1 <= number <= len(report.STRATEGIES) or (
            adding and not SYMBOL_PATTERN.fullmatch(symbol)
        ):
            self.send_error(404)
            return
        if not self._own_page("add" if adding else "run"):
            return
        try:
            if adding:
                reason, done = self.server.monitor.add_paper(number, symbol), 200
            else:
                reason, done = self.server.monitor.start_backtest(number), 202
        except Exception:
            self.send_error(500)
            return
        body = json.dumps({"message": reason}).encode()
        self._send(409 if reason else done, "application/json; charset=utf-8", body)

    def _send(self, status: int, kind: str, body: bytes, download: str | None = None) -> None:
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        if download:
            self.send_header("Content-Disposition", f'attachment; filename="{download}"')
        self.end_headers()
        self.wfile.write(body)


class _Server(ThreadingHTTPServer):
    allow_reuse_address = False  # on Windows the default lets a second copy share the port
    daemon_threads = True

    def __init__(self, port: int, monitor: Monitor) -> None:
        self.monitor = monitor
        super().__init__(("127.0.0.1", port), _Handler)

    def handle_error(self, request, client_address) -> None:
        pass  # a browser that goes away is not worth a traceback


def make_server(port: int, monitor: Monitor) -> ThreadingHTTPServer:
    """Bound to this computer only. Raises OSError if the port is taken."""
    return _Server(port, monitor)
