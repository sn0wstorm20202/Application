"""The INDmoney feed against a stand-in for its API that follows the documented behaviour."""

import json
import threading
import urllib.parse
import zipfile
from datetime import datetime, timedelta
from decimal import Decimal
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from helpers import at, company, d1, day, h1, m15, write_data
from scanner import __main__ as cli
from scanner import indmoney
from scanner.feed import CsvFeed, FeedDown, load_companies, load_holidays
from scanner.indmoney import IndmoneyFeed, http_get, read_token
from scanner.ipo_breakout import find_match
from scanner.market import IST, Timeframe, TradingCalendar, build_candle_set, session_close
from test_replay import PACK, window_of_the_pack  # noqa: F401  (a fixture)

M15, H1, D1 = Timeframe
TFS = {"15minute": M15, "60minute": H1, "1day": D1}
LIMITS = {M15: timedelta(days=7), H1: timedelta(days=15), D1: timedelta(days=365)}
HEADER = "EXCH,SEGMENT,SECURITY_ID,TRADING_SYMBOL,SERIES"
TOKEN = "secret-token"


class FakeApi:
    """charts: {(symbol, timeframe): [Candle]}. Security IDs count up from 1."""

    def __init__(self, charts, rows=None):
        self.charts = charts
        self.symbols = list(dict.fromkeys(symbol for symbol, _ in charts))
        self.rows = rows or [f"NSE,E,{i},{s},EQ" for i, s in enumerate(self.symbols, 1)]
        self.urls = []
        self.answers = []  # served first, as (status, body)
        self.edit = lambda candles: candles
        self.quotes = {}  # by scrip code
        self.nse_files = {}  # text of NSE's daily file, by date; 404 for any other day
        self.nse_asked = []
        self.unserved = set()  # symbols whose candles cannot be served

    def nse(self, url):
        self.nse_asked.append(url)
        day = datetime.strptime(url.removesuffix(".csv")[-8:], "%d%m%Y").date()
        if day in self.nse_files:
            return 200, self.nse_files[day].encode()
        return 404, b""

    def __call__(self, url, token):
        assert token == TOKEN
        self.urls.append(url)
        if self.answers:
            answer = self.answers.pop(0)
            if isinstance(answer, Exception):
                raise answer
            return answer
        parts = urllib.parse.urlsplit(url)
        query = dict(urllib.parse.parse_qsl(parts.query))
        if parts.path == "/market/instruments":
            assert query == {"source": "equity"}
            return 200, "\n".join([HEADER, *self.rows]).encode()
        if parts.path == "/market/quotes/full":
            data = {c: self.quotes[c] for c in query["scrip-codes"].split(",") if c in self.quotes}
            return 200, json.dumps({"status": "success", "data": data}).encode()
        tf = TFS[parts.path.removeprefix("/market/historical/")]
        end = datetime.fromtimestamp(int(query["end_time"]) / 1000, IST)
        start = datetime.fromtimestamp(int(query["start_time"]) / 1000, IST)
        start = max(start, end - LIMITS[tf])  # a window that is too wide loses its oldest part
        data, errors = {}, []
        for code in query["scrip-codes"].split(","):
            symbol = self.symbols[int(code.removeprefix("NSE_")) - 1]
            if symbol in self.unserved:  # missing in data and named in errors
                errors.append(code)
                continue
            candles = [
                {"ts": int(c.start.timestamp()), "o": float(c.open), "h": float(c.high),
                 "l": float(c.low), "c": float(c.close), "v": 100}
                for c in self.charts.get((symbol, tf), []) if start <= c.start < end
            ]
            data[code] = {"candles": self.edit(candles) or None}
        return 200, json.dumps({"success": True, "data": data, "errors": errors}).encode()


@pytest.fixture(autouse=True)
def no_waiting(monkeypatch):
    monkeypatch.setattr(indmoney.clock, "sleep", lambda seconds: None)
    monkeypatch.delenv(indmoney.TOKEN_NAME, raising=False)


def make(tmp_path, api, now, wall=None):
    return IndmoneyFeed(tmp_path, now, wall=wall or now, fetch=api, token=TOKEN, nse_fetch=api.nse)


def simple_api(**kwargs):
    return FakeApi({
        ("TEST", M15): [m15(1, "10:00", 990, 1000, 985, 988), m15(2, "09:15", 975, 980, 960, 975)],
        ("TEST", H1): [h1(1, "09:15", 990, 1000, 985, 988)],
        ("TEST", D1): [d1(1, 990, 1000, 950, 970), d1(2, 975, 980, 960, 975)],
    }, **kwargs)


def test_candles_arrive_exact_and_only_once(tmp_path):
    api = simple_api()
    api.charts[("TEST", M15)][0] = m15(1, "10:00", 990.05, 1000.1, 985.35, 988.7)
    feed = make(tmp_path, api, at(2, "16:00"))
    for tf in Timeframe:
        assert feed.get_candles(company(), tf) == api.charts[("TEST", tf)]
    assert feed.get_candles(company(), M15)[0].high == Decimal("1000.10")
    calls = len(api.urls)
    feed.get_candles(company(), M15)
    assert len(api.urls) == calls
    assert feed.problems == []


def test_long_ranges_are_fetched_in_windows_under_the_limit(tmp_path):
    days = range(1, 12)
    api = FakeApi({("TEST", tf): [make_one(n) for n in days] for tf, make_one in (
        (M15, lambda n: m15(n, "09:15", 10, 11, 9, 10)),
        (H1, lambda n: h1(n, "09:15", 10, 11, 9, 10)),
        (D1, lambda n: d1(n, 10, 11, 9, 10)),
    )})
    feed = make(tmp_path, api, at(day(11) + timedelta(days=4), "16:00"))
    for tf in Timeframe:
        assert [c.start.date() for c in feed.get_candles(company(), tf)] == [day(n) for n in days]


def test_candles_outside_the_session_or_without_trades_are_left_out(tmp_path):
    api = simple_api()

    def edit(candles):
        first = candles[0]
        return [
            {**first, "ts": int(at(1, "09:00").timestamp())},
            {**first, "ts": int(at(1, "15:45").timestamp())},
            {**first, "ts": int(at(1, "11:00").timestamp()), "v": 0},
            first,
        ]

    api.edit = edit
    feed = make(tmp_path, api, at(1, "16:00"))
    assert [c.start for c in feed.get_candles(company(), M15)] == [at(1, "10:00")]
    assert feed.problems == []


def test_the_first_candle_is_moved_to_its_normal_start(tmp_path):
    """INDmoney stamps a day's first candle with its first trade, seen live as 09:38."""
    api = simple_api()

    def edit(candles):
        first = {**candles[0], "ts": int(at(1, "09:38").timestamp())}
        return [first, {**first, "ts": int(at(1, "10:15").timestamp())}]

    api.edit = edit
    feed = make(tmp_path, api, at(1, "16:00"))
    assert [c.start for c in feed.get_candles(company(), M15)] == [at(1, "09:30"), at(1, "10:15")]
    hours = feed.get_candles(company(), H1)
    assert [(c.start, c.end) for c in hours] == [
        (at(1, "09:15"), at(1, "10:15")), (at(1, "10:15"), at(1, "11:15"))]
    assert feed.problems == []


def test_only_the_open_of_a_forming_candle_is_read(tmp_path):
    api = simple_api()
    api.edit = lambda candles: [*candles[:-1], {**candles[-1], "h": 1, "l": 2, "c": 3}]
    forming = make(tmp_path, api, at(2, "09:20"))
    assert forming.get_candles(company(), M15)[-1].open == 975 and forming.problems == []
    finished = make(tmp_path, api, at(2, "09:30"))
    assert len(finished.get_candles(company(), M15)) == 1 and len(finished.problems) == 1


@pytest.mark.parametrize("change", [
    {"o": None}, {"h": 1}, {"ts": "x"}, {"ts": int(at(1, "10:03").timestamp())},
])
def test_a_bad_candle_is_reported(tmp_path, change):
    api = simple_api()
    api.edit = lambda candles: [candles[0], {**candles[0], **change}]
    feed = make(tmp_path, api, at(1, "16:00"))
    assert len(feed.get_candles(company(), M15)) == 1
    assert "1 15-minute candle(s) from INDmoney could not be used" in feed.problems[0]


def test_an_empty_chart_is_reported_only_when_it_should_have_candles(tmp_path):
    api = simple_api()
    api.edit = lambda candles: []
    early = make(tmp_path, api, at(1, "12:00"))
    assert early.get_candles(company(), H1) == [] and early.problems == []
    late = make(tmp_path, api, at(1, "16:00"))
    assert late.get_candles(company(), H1) == []
    assert "returned no 1-hour candles" in late.problems[0]


@pytest.mark.parametrize("wall, kept", [("15:29", True), ("15:35", False), ("15:45", True)])
def test_todays_daily_candle_waits_for_the_official_close(tmp_path, wall, kept):
    feed = make(tmp_path, simple_api(), at(2, wall))
    dates = [c.start.date() for c in feed.get_candles(company(), D1)]
    assert dates == ([day(1), day(2)] if kept else [day(1)])


def test_a_replay_keeps_the_last_daily_candle(tmp_path):
    feed = make(tmp_path, simple_api(), at(2, "15:35"), wall=at(5, "15:35"))
    assert len(feed.get_candles(company(), D1)) == 2


def test_daily_candles_before_the_listing_date_are_fetched(tmp_path):
    feed = make(tmp_path, simple_api(), at(2, "16:00"))
    assert feed.get_candles(company(listing=2), D1)[0].start.date() == day(1)


@pytest.mark.parametrize("who", [
    company(listing=5), company(listing=day(1) - timedelta(days=120)), company(board=None),
])
def test_companies_outside_the_window_are_not_requested(tmp_path, who):
    api = simple_api()
    assert make(tmp_path, api, at(2, "16:00")).get_candles(who, M15) == []
    assert api.urls == []


def test_symbols_are_found_on_nse_in_a_mainboard_series(tmp_path):
    rows = ["NSE,E,8,TEST-N1,N1", "NSE,E,7,TEST-BE,BE", "NSE,E,1,TEST-EQ,EQ",
            "NSE,E,6,SMALL,SM", "NSE,E,5,M&M,EQ", "BSE,E,9,TEST,EQ"]
    feed = make(tmp_path, simple_api(rows=rows), at(2, "16:00"))
    assert feed._scrip_code("TEST") == "NSE_1"
    assert feed._scrip_code("M&M") == "NSE_5"
    with pytest.raises(ValueError, match="only in NSE series SM"):
        feed._scrip_code("SMALL")
    with pytest.raises(ValueError, match="not in INDmoney's NSE list"):
        feed._scrip_code("NOPE")


def test_the_instrument_list_is_saved_and_refreshed(tmp_path):
    api = simple_api()

    def downloads():
        return sum("instruments" in url for url in api.urls)

    make(tmp_path, api, at(2, "16:00"))._scrip_code("TEST")
    make(tmp_path, api, at(2, "16:00"))._scrip_code("TEST")
    assert downloads() == 1
    saved = tmp_path / indmoney.INSTRUMENTS_FILE
    for minutes, symbol, expected in ((11, "NOPE", 2), (121, "TEST", 3)):
        old = indmoney.clock.time() - minutes * 60
        indmoney.os.utime(saved, (old, old))
        try:
            make(tmp_path, api, at(2, "16:00"))._scrip_code(symbol)
        except ValueError:
            pass
        assert downloads() == expected


def test_server_trouble_is_retried(tmp_path):
    api = simple_api()
    api.answers = [(503, b""), (429, b'{"error": "Rate limit exceeded"}')]
    assert make(tmp_path, api, at(2, "16:00"))._scrip_code("TEST") == "NSE_1"


@pytest.mark.parametrize("answer, message", [
    ((403, b'{"message": "bad secret-token"}'), "refused the access token .HTTP 403: bad .token."),
    ((400, b'{"message": "The provided access_token is expired"}'), "refused the access token"),
    ((429, b'{"error": "Rate limit exceeded"}'), "request limit"),
    (TimeoutError("late"), "cannot be reached .TimeoutError."),
])
def test_when_nothing_can_be_fetched_the_scan_stops(tmp_path, answer, message):
    api = simple_api()
    api.answers = [answer] * 3
    with pytest.raises(FeedDown, match=message) as caught:
        make(tmp_path, api, at(2, "16:00")).get_candles(company(), M15)
    assert TOKEN not in str(caught.value)


@pytest.mark.parametrize("answer", [
    (500, b""), (400, b'{"debug_info": "Invalid scrip codes"}'), (200, b"<html>"), (200, b"[]"),
    (200, b'{"success": false}'), (200, b'{"success": true, "data": {}}'),
    (200, b'{"success": true, "data": {"NSE_1": {}}}'),
])
def test_one_failed_chart_is_an_error_for_that_company_only(tmp_path, answer):
    api = simple_api()
    feed = make(tmp_path, api, at(2, "16:00"))
    feed._scrip_code("TEST")
    api.answers = [answer] * (3 if answer[0] == 500 else 1)
    with pytest.raises(ValueError):
        feed.get_candles(company(), M15)


def test_token_file(tmp_path, monkeypatch):
    env = tmp_path / ".env"
    with pytest.raises(FeedDown, match="no access token"):
        read_token(env)
    monkeypatch.setenv(indmoney.TOKEN_NAME, "from-environment")
    assert read_token(env) == "from-environment"
    env.write_text(f'# note\n{indmoney.TOKEN_NAME} = "abc.def=="\n', "utf-8-sig")
    assert read_token(env) == "abc.def=="
    env.write_text(f"{indmoney.TOKEN_NAME}=abc def", "utf-8")
    with pytest.raises(FeedDown, match="space or an invalid character") as caught:
        read_token(env)
    assert "abc" not in str(caught.value)
    env.write_text(f"{indmoney.TOKEN_NAME}=abc", "utf-16")
    with pytest.raises(FeedDown, match="plain UTF-8"):
        read_token(env)


def test_real_http_sends_the_token_and_never_follows_a_redirect():
    seen = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            seen.append((self.path, self.headers["Authorization"]))
            self.send_response({"/ok": 200, "/no": 403}.get(self.path, 302))
            self.send_header("Location", "/stolen")
            self.end_headers()
            self.wfile.write(b"body")

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_port}"
    try:
        assert http_get(f"{base}/ok", TOKEN) == (200, b"body")
        assert http_get(f"{base}/no", TOKEN) == (403, b"body")
        assert http_get(f"{base}/moved", TOKEN)[0] == 302
    finally:
        server.shutdown()
        server.server_close()
    assert seen == [("/ok", TOKEN), ("/no", TOKEN), ("/moved", TOKEN)]


def test_live_command_line(tmp_path, monkeypatch, capsys):
    write_data(tmp_path, ["TEST,Test Ltd,2025-08-04,mainboard,99"], {})
    args = ["--live", "--data-dir", str(tmp_path), "--as-of", "2025-08-05 09:35"]
    monkeypatch.setattr(indmoney, "ENV_FILE", tmp_path / ".env")
    monkeypatch.setattr(indmoney.read_token, "__defaults__", (tmp_path / ".env",))
    assert cli.main(args) == 1
    out = capsys.readouterr().out
    assert "NOT SCANNED: no access token" in out and "No matching" not in out

    (tmp_path / ".env").write_text(f"{indmoney.TOKEN_NAME}={TOKEN}", "utf-8")
    api = simple_api()
    monkeypatch.setattr(IndmoneyFeed.__init__, "__defaults__", (None, api, None, api.nse))
    assert cli.main(args) == 0
    out = capsys.readouterr().out
    assert "INDMONEY DATA" in out and "REPLAY" in out
    assert TOKEN not in out


def test_a_live_scan_looks_a_moment_back(monkeypatch, capsys):
    scanned = []

    def make_feed(args, now):
        scanned.append(now)
        raise FeedDown("stop")

    monkeypatch.setattr(cli, "make_feed", make_feed)
    before = datetime.now(IST)
    assert cli.main(["--live"]) == 1
    assert before - indmoney.SETTLE <= scanned[0] <= datetime.now(IST) - indmoney.SETTLE

    def stop(seconds):
        raise KeyboardInterrupt

    monkeypatch.setattr(cli.time, "sleep", stop)
    assert cli.main(["--live", "--watch", "60"]) == 0
    assert "NOT SCANNED at" in capsys.readouterr().out


@pytest.mark.skipif(not PACK.is_file(), reason="replay-pack.zip not found")
def test_the_backtest_pack_gives_the_same_result_through_the_api(
    tmp_path, window_of_the_pack  # noqa: F811
):
    with zipfile.ZipFile(PACK) as pack:
        pack.extractall(tmp_path)
    files = CsvFeed(tmp_path)
    companies, _ = load_companies(tmp_path / "companies.csv")
    holidays, _ = load_holidays(tmp_path / "nse_holidays.csv")
    api = FakeApi({(c.symbol, tf): files.get_candles(c, tf) for c in companies for tf in Timeframe})
    calendar = TradingCalendar(
        holidays, {c.start.date() for chart in api.charts.values() for c in chart}
    )
    matches = 0
    for who in companies:
        now = session_close(calendar.nth_day(who.listing_date, 11))
        feed = make(tmp_path, api, now, wall=now + timedelta(days=1))
        got = {tf: feed.get_candles(who, tf) for tf in Timeframe}
        want = {tf: api.charts[(who.symbol, tf)] for tf in Timeframe}
        results = [
            find_match(who, build_candle_set(raw, now), calendar, now) for raw in (got, want)
        ]
        assert results[0] == results[1], who.symbol
        matches += results[0][0] is not None
    assert matches == 60  # 58 signals and 2 skipped trades


def test_market_caps(tmp_path):
    rows = [f"NSE,E,{i},{s},EQ" for i, s in enumerate(("BIG", "ZERO", "NULL", "GONE"), 1)]
    api = simple_api(rows=rows)
    api.quotes = {"NSE_1": {"market_cap": 284748800000}, "NSE_2": {"market_cap": 0},
                  "NSE_3": {"market_cap": None}}
    feed = make(tmp_path, api, at(2, "16:00"))
    assert feed.market_caps(["BIG", "ZERO", "NULL", "GONE", "UNKNOWN"]) == {
        "BIG": Decimal("284748800000")}
    calls = len(api.urls)
    assert feed.market_caps([]) == {} and feed.market_caps(["UNKNOWN"]) == {}
    assert len(api.urls) == calls


@pytest.mark.parametrize("body", [
    b"<html>", b"[]", b'{"success": true, "data": {}}', b'{"status": "success"}',
    b'{"status": "success", "data": {"NSE_1": {"market_cap": "1"}}}',
])
def test_a_bad_quote_answer(tmp_path, body):
    api = simple_api()
    feed = make(tmp_path, api, at(2, "16:00"))
    feed._scrip_code("TEST")
    api.answers = [(200, body)]
    with pytest.raises(ValueError):
        feed.market_caps(["TEST"])


def test_http_without_a_token(monkeypatch):
    sent = []

    def answer(request, timeout):
        sent.append(dict(request.header_items()))
        raise OSError("stop")

    monkeypatch.setattr(indmoney._opener, "open", answer)
    with pytest.raises(OSError):
        http_get("http://127.0.0.1/x")
    assert sent == [{"User-agent": "candle-scanner/1.0"}]
