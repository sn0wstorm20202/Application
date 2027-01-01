"""The live feed with kept candles: the same result as a direct one, for far fewer requests."""

import urllib.parse
import zipfile
from dataclasses import replace
from datetime import datetime, timedelta

import pytest

from helpers import D1, H1, M15, at, company, d1, day, h1, m15
from scanner import __main__ as cli
from scanner import history, report
from scanner.feed import CsvFeed, load_companies, load_holidays
from scanner.history import LiveFeed
from scanner.indmoney import SETTLE, IndmoneyFeed
from scanner.ipos import IpoBook
from scanner.market import State, Timeframe, TradingCalendar, candle_end, session_starts
from test_indmoney import TOKEN, FakeApi
from test_replay import PACK


@pytest.fixture(autouse=True)
def no_waiting(monkeypatch):
    monkeypatch.setattr("scanner.indmoney.clock.sleep", lambda seconds: None)


def summed(n, hhmm, parts, tf):
    make = h1 if tf is H1 else lambda n_, _, *prices: d1(n_, *prices)
    return make(n, hhmm, parts[0].open, max(c.high for c in parts), min(c.low for c in parts),
                parts[-1].close)


def charts(symbol="TEST", last=14, breakout=3, price=1006):
    """Whole, consistent charts for days 1 to `last`. A breakout at 09:15 on day `breakout`,
    bought at 09:30 at `price`; None for no breakout."""
    quarters, hours, daily = [], [], []
    for n in range(1, last + 1):
        bars = []
        for i, start in enumerate(session_starts(day(n), M15)):
            prices = (975, 980, 960, 975)
            if n == 1 and i == 0:
                prices = (990, 1000, 985, 988)
            elif breakout and (n, i) == (breakout, 0):
                prices = (995, 1008, 994, 1005)
            elif breakout and n >= breakout:
                prices = (price, price + 2, price - 6, price)
            bars.append(m15(n, f"{start:%H:%M}", *prices))
        quarters += bars
        for start in session_starts(day(n), H1):
            parts = [c for c in bars if start <= c.start < candle_end(start, H1)]
            hours.append(summed(n, f"{start:%H:%M}", parts, H1))
        daily.append(summed(n, "09:15", bars, D1))
    return {(symbol, M15): quarters, (symbol, H1): hours, (symbol, D1): daily}


class Live:
    """A live feed for each moment, over one data folder that stays."""

    def __init__(self, folder, api, holidays=()):
        self.folder, self.api, self.holidays = folder, api, set(holidays)

    def feed(self, now, kind=LiveFeed):
        return kind(self.folder, now, wall=now + SETTLE, fetch=self.api, token=TOKEN,
                    nse_fetch=self.api.nse)

    def scan(self, now, who=None, kind=LiveFeed):
        """(matches, problems, ended, feed)"""
        feed, ended = self.feed(now, kind), {}
        matches, problems = report.scan(
            feed, who or [company()], self.holidays, now, ended)
        return matches, problems, ended, feed

    def asked(self, now, who=None):
        """The history requests of one scan."""
        before = len(self.api.urls)
        self.scan(now, who)
        return [url for url in self.api.urls[before:] if "historical" in url]


def query(url):
    return dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(url).query))


def starts_at(url):
    return datetime.fromtimestamp(int(query(url)["start_time"]) / 1000, at(1, "09:15").tzinfo)


def assert_same(live, direct, now, who=None):
    """The same matches, problems and finished companies as a direct scan."""
    got = live.scan(now, who)
    want = direct.scan(now, who, IndmoneyFeed)
    assert got[:3] == want[:3], now
    return got


@pytest.mark.parametrize("entry", [1006, 1130])
def test_the_same_signals_as_a_direct_feed_at_every_moment(tmp_path, entry):
    api = FakeApi(charts(price=entry))
    live, direct = Live(tmp_path / "live", api), Live(tmp_path / "direct", api)
    states = []
    for n in (1, 2, 3, 4, 11, 12, 13, 14):
        for hhmm in ("00:05", "09:16", "09:31", "15:40"):
            matches, _, ended, _ = assert_same(live, direct, at(n, hhmm))
            states += [m.state for m in matches]
    last = State.SIGNAL if entry == 1006 else State.SKIPPED
    assert State.SETUP_FORMED in states and states[-1] is last
    how = "Breakout on" if entry == 1006 else "Skipped after"
    assert ended == {("IPO Breakout", "TEST"): f"{how} day 3 (06 Aug 2025), no longer shown"}


def test_a_breakout_at_the_close_is_the_same_as_direct_overnight(tmp_path):
    found = charts(breakout=None)
    last = at(3, "15:15")
    found[("TEST", M15)] = [
        replace(c, open=995, high=1008, low=994, close=1005) if c.start == last else c
        for c in found[("TEST", M15)]]
    del found[("TEST", H1)], found[("TEST", D1)][2:]
    found[("TEST", H1)] = []
    api = FakeApi(found)
    live, direct = Live(tmp_path / "live", api), Live(tmp_path / "direct", api)
    states = []
    for n, hhmm in ((3, "15:29"), (3, "15:45"), (4, "00:10"), (4, "09:10"), (4, "09:16")):
        states += [m.state for m in assert_same(live, direct, at(n, hhmm))[0]]
    assert states[1:] == [State.BREAKOUT_CLOSED] * 3 + [State.SIGNAL]


def test_the_same_candles_as_a_direct_feed(tmp_path):
    api = FakeApi(charts())
    live, direct = Live(tmp_path / "live", api), Live(tmp_path / "direct", api)
    for now in (at(1, "12:00"), at(2, "09:20"), at(3, "09:40"), at(3, "15:35"), at(7, "08:00")):
        for tf in Timeframe:
            assert live.feed(now).get_candles(company(), tf) == direct.feed(
                now, IndmoneyFeed).get_candles(company(), tf), (now, tf)


def test_a_second_scan_asks_only_for_today(tmp_path):
    live = Live(tmp_path, FakeApi(charts(breakout=None)))
    first = live.asked(at(5, "11:00"))
    assert len(first) == 6  # 3 charts: the days before, and today
    second = live.asked(at(5, "11:01"))
    assert len(second) == 3
    today = at(5, "00:00")  # the daily request also brings the last week, to compare it
    assert sorted(starts_at(url) for url in second) == [today - timedelta(days=7), today, today]


def many(count=25, **options):
    symbols = [f"S{i:02d}" for i in range(count)]
    found = {}
    for symbol in symbols:
        found |= charts(symbol, **options)
    return FakeApi(found), [company(symbol=symbol) for symbol in symbols]


def test_25_companies_take_15_requests(tmp_path):
    api, who = many(last=6, breakout=None)
    live = Live(tmp_path, api)
    assert len(live.asked(at(5, "11:00"), who)) == 75 + 15
    urls = live.asked(at(5, "11:01"), who)
    assert len(urls) == 15
    assert [len(query(url)["scrip-codes"].split(",")) for url in urls] == [5] * 15
    assert len(live.asked(at(6, "09:01"), who)) == 75 + 15  # the first scan of the next day


def test_one_bad_code_one_empty_and_a_failing_batch(tmp_path):
    api, who = many(10, last=6, breakout=None)
    live = Live(tmp_path, api)
    live.scan(at(5, "11:00"), who)
    api.unserved = {"S01"}
    api.charts[("S02", M15)] = [c for c in api.charts[("S02", M15)] if c.start.date() < day(5)]
    matches, problems, _, _ = live.scan(at(5, "11:01"), who)
    assert [line for line in problems if "could not be checked" in line] == [
        "S01: could not be checked (ValueError: INDmoney has no 15-minute data for NSE_2)"]
    assert len(matches) == 9
    assert "S02" in [m.company.symbol for m in matches]  # no candles today is no error

    real = api.__call__

    def fail_second(url, token):
        if "historical" in url and "NSE_6" in url:
            return 400, b'{"message": "no"}'
        return real(url, token)

    api.unserved = set()
    fail_second.nse = api.nse
    live.api = fail_second
    matches, problems, _, _ = live.scan(at(5, "11:02"), who)
    failed = [line.split(":")[0] for line in problems if "could not be checked" in line]
    assert failed == [f"S{i:02d}" for i in range(5, 10)] and len(matches) == 5


def test_the_daily_chart_is_compared_again_each_morning(tmp_path):
    live = Live(tmp_path, FakeApi(charts(breakout=None)))
    live.scan(at(4, "16:00"))

    def compared(now):  # the kept file with all its days, not the last week of every scan
        return [url for url in live.asked(now) if "1day" in url
                and starts_at(url) < now - timedelta(days=8)]

    assert len(live.asked(at(5, "00:10"))) == 6  # the new day is added
    assert len(compared(at(5, "08:59"))) == 0
    assert len(compared(at(5, "09:00"))) == 1
    assert len(compared(at(5, "09:01"))) == 0
    assert len(compared(at(6, "09:30"))) == 1  # added and compared in one request
    assert len(compared(at(6, "09:31"))) == 0


def halved(found, until):
    return {key: [replace(c, open=c.open / 2, high=c.high / 2, low=c.low / 2, close=c.close / 2)
                  if c.start < until else c for c in chart] for key, chart in found.items()}


def test_a_split_is_noticed_on_its_morning(tmp_path):
    whole = charts(breakout=None)
    api = FakeApi(whole)
    live, direct = Live(tmp_path / "live", api), Live(tmp_path / "direct", api)
    live.scan(at(5, "00:10"))
    api.charts = halved(whole, at(30, "00:00"))
    [match], _, _, feed = assert_same(live, direct, at(5, "09:30"))
    assert feed.rescaled == 1 and match.listing_day_high == 500


def test_a_split_during_the_day_is_noticed_at_the_next_scan(tmp_path):
    """Kept days on the old scale beside candles of today on the new one could look like a breakout."""
    whole = charts(breakout=None)
    api = FakeApi(whole)
    live, direct = Live(tmp_path / "live", api), Live(tmp_path / "direct", api)
    live.scan(at(5, "10:00"))
    assert len(live.asked(at(5, "10:15"))) == 3
    api.charts = {key: [replace(c, open=c.open * 2, high=c.high * 2, low=c.low * 2, close=c.close * 2)
                        for c in chart] for key, chart in whole.items()}
    [match], _, _, feed = assert_same(live, direct, at(5, "10:30"))
    assert feed.rescaled == 1 and match.listing_day_high == 2000 and match.breakout_day is None
    assert len(live.asked(at(5, "10:45"))) == 3


def test_a_daily_candle_that_comes_late_is_taken(tmp_path):
    whole = charts(breakout=None)
    late = [c for c in whole[("TEST", D1)] if c.start.date() != day(4)]
    api = FakeApi(whole | {("TEST", D1): late})
    live, direct = Live(tmp_path / "live", api), Live(tmp_path / "direct", api)
    live.scan(at(5, "09:30"))
    api.charts = whole
    assert_same(live, direct, at(5, "09:45"))


def old_copy(api, last, change=None):
    """INDmoney answers a daily request that ends at midnight without the day `last`."""
    def fetch(url, token):
        query = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(url).query))
        old = "/1day" in url and int(query["end_time"]) % 60_000 == 0
        cut = lambda rows: [r for r in rows if r["ts"] < last.timestamp()]  # noqa: E731
        api.edit = cut if old else change or (lambda rows: rows)
        try:
            return api(url, token)
        finally:
            api.edit = lambda rows: rows

    fetch.urls, fetch.nse = api.urls, api.nse
    return fetch


def test_an_old_copy_without_the_last_day_is_completed(tmp_path):
    api = FakeApi(charts(breakout=None))
    whole = Live(tmp_path / "whole", api).scan(at(5, "10:00"))
    found = Live(tmp_path / "old", old_copy(api, at(4, "00:00"))).scan(at(5, "10:00"))
    assert found[0] == whole[0] and found[1] == whole[1]
    assert not any("different prices" in line for line in found[1])


def test_a_last_day_on_another_scale_is_not_mixed_in(tmp_path):
    api = FakeApi(charts(breakout=None))

    def twice(rows):
        return [{**r, **{k: r[k] * 2 for k in "ohlc"}} for r in rows]

    live = Live(tmp_path, old_copy(api, at(4, "00:00"), twice))
    matches, problems = live.scan(at(5, "10:00"))[:2]
    assert matches == [] and any("different prices" in line for line in problems)


def test_two_prices_for_one_finished_day_are_reported(tmp_path):
    api = FakeApi(charts(breakout=None))
    live = Live(tmp_path, api)
    real = LiveFeed._latest

    def other(self, tf, codes, first):
        found = real(self, tf, codes, first)
        return {c: [{**r, "h": "1"} for r in rows] for c, rows in found.items()} if tf is D1 else found

    LiveFeed._latest = other
    try:
        problems = live.scan(at(5, "10:00"))[1]
    finally:
        LiveFeed._latest = real
    assert any("different prices for the same finished day" in line for line in problems)


def without(found, tf, moment):
    return found | {("TEST", tf): [c for c in found[("TEST", tf)] if c.start != moment]}


def test_a_hole_is_asked_for_again_after_an_hour(tmp_path):
    whole = charts(breakout=None)
    api = FakeApi(without(whole, M15, at(2, "11:00")))
    live = Live(tmp_path, api)
    live.scan(at(5, "10:00"))
    api.charts = whole

    def holed(now):
        return any("missing in the 15m" in line for line in live.scan(now)[1])

    assert holed(at(5, "10:59"))
    assert not holed(at(5, "11:01"))
    assert not holed(at(5, "11:02"))
    assert len(live.asked(at(5, "12:30"))) == 3


def test_an_empty_window_is_asked_for_again_after_an_hour(tmp_path):
    whole = charts(breakout=None)
    api = FakeApi(whole | {("TEST", H1): []})
    live = Live(tmp_path, api)
    assert len(live.asked(at(5, "10:00"))) == 6
    assert len(live.asked(at(5, "10:30"))) == 3
    assert len(live.asked(at(5, "11:01"))) == 6


def test_a_wrong_listing_date_is_still_noticed(tmp_path):
    api = FakeApi(charts(breakout=None))
    live = Live(tmp_path, api)
    for now in (at(5, "10:00"), at(6, "10:00")):
        matches, problems, ended, _ = live.scan(now, [company(listing=3)])
        assert matches == [] and ended == {}
        assert any("before its listing date" in line for line in problems)


def test_a_finished_company_asks_nothing_also_after_a_restart(tmp_path):
    live = Live(tmp_path, FakeApi(charts(last=20)))
    live.scan(at(11, "10:00"))
    live.scan(at(13, "10:00"))  # the candles up to day 12, its last shown day, are kept now
    for now in (at(13, "10:01"), at(14, "09:30"), at(16, "12:00"), at(70, "10:00")):
        before = len(live.api.urls)
        matches, problems, ended, feed = Live(tmp_path, live.api).scan(now)
        assert matches == [] and problems == [] and len(live.api.urls) == before, now
        assert list(ended.values()) == ["Breakout on day 3 (06 Aug 2025), no longer shown"]


def test_a_finished_company_is_not_asked_on_a_weekend_either(tmp_path):
    api = FakeApi(charts(last=20))
    live = Live(tmp_path, api)
    live.scan(at(11, "10:00"))
    live.scan(at(13, "10:00"))
    before = len(api.urls)
    saturday = at(day(15) + timedelta(days=1), "11:00")
    inputs = report.Inputs([company()], {}, set(), IpoBook([], None, False, []), [])
    taken = cli.take_scan(live.feed(saturday), inputs, saturday)
    assert not taken.market_open and taken.ended and len(api.urls) == before


def test_day_69_asks_nothing_even_without_kept_files(tmp_path):
    live = Live(tmp_path, FakeApi(charts(last=2)))
    matches, problems, ended, _ = live.scan(at(70, "10:00"))
    assert (matches, problems, live.api.urls) == ([], [], [])
    assert list(ended.values()) == ["Past day 69, no longer shown"]


@pytest.mark.parametrize("breakout", [None, 60])
def test_closed_for_two_weeks_around_day_60(tmp_path, breakout):
    api = FakeApi(charts(last=72, breakout=breakout))
    live, direct = Live(tmp_path / "live", api), Live(tmp_path / "direct", api)
    live.scan(at(52, "12:00"))
    for now in (at(62, "12:00"), at(70, "09:30")):
        got = live.scan(now)
        want = direct.scan(now, None, IndmoneyFeed)
        assert got[:3] == want[:3], now


def kept_file(tmp_path, tf="15m"):
    return tmp_path / "live" / "candles" / f"TEST_{tf}.json"


def test_a_damaged_kept_file_is_one_line_and_fetched_again(tmp_path):
    api = FakeApi(charts(breakout=None))
    live = Live(tmp_path, api)
    live.scan(at(5, "10:00"))
    kept_file(tmp_path).write_bytes(b"garbage")
    matches, problems, _, _ = live.scan(at(5, "10:01"))
    assert problems == ["TEST: the kept 15-minute candles were damaged, so they were fetched again."]
    assert len(matches) == 1 and history.load(kept_file(tmp_path))["rows"]
    assert live.scan(at(5, "10:02"))[1] == []


@pytest.mark.parametrize("broken", ["load", "save"])
def test_a_kept_file_that_cannot_be_used_is_one_line(tmp_path, monkeypatch, broken):
    api = FakeApi(charts(breakout=None))
    live, direct = Live(tmp_path / "live", api), Live(tmp_path / "direct", api)
    if broken == "load":
        live.scan(at(4, "10:00"))

    def locked(*args):
        raise PermissionError(13, "locked")

    monkeypatch.setattr(history, broken, locked)
    matches, problems, _, _ = live.scan(at(5, "10:00"))
    assert matches == direct.scan(at(5, "10:00"), None, IndmoneyFeed)[0]
    assert problems == [
        "TEST: the kept candles cannot be read or written (PermissionError), so they were asked "
        "for directly."]


def test_a_clock_that_was_set_forward(tmp_path):
    api = FakeApi(charts(breakout=None))
    live, direct = Live(tmp_path / "live", api), Live(tmp_path / "direct", api)
    live.scan(at(9, "10:00"))  # the clock was days ahead
    assert_same(live, direct, at(5, "10:00"))
    assert history.load(kept_file(tmp_path / "live"))["until"] == f"{day(5):%Y-%m-%d}"


def test_midnight_with_the_program_running(tmp_path):
    api = FakeApi(charts(breakout=None))
    live, direct = Live(tmp_path / "live", api), Live(tmp_path / "direct", api)
    for now in (at(4, "23:59"), at(day(5), "00:00"), at(day(5), "00:01")):
        assert_same(live, direct, now)
    assert len(live.asked(at(day(5), "00:02"))) == 3


def test_two_feeds_at_once(tmp_path):
    api = FakeApi(charts(breakout=None))
    live = Live(tmp_path, api)
    one, two = live.feed(at(5, "10:00")), live.feed(at(5, "10:00"))
    for tf in Timeframe:
        assert one.get_candles(company(), tf) == two.get_candles(company(), tf)
    assert one.problems == two.problems == []
    assert list(tmp_path.rglob("*.part")) == []


def test_the_backtest_and_the_live_scan_keep_separate_files(tmp_path):
    feed = Live(tmp_path, FakeApi(charts())).feed(at(5, "10:00"))
    feed.get_candles(company(), M15)
    assert kept_file(tmp_path).exists() and (tmp_path / "indmoney_instruments.csv").exists()


@pytest.mark.skipif(not PACK.is_file(), reason="replay-pack.zip not found")
def test_the_pack_gives_the_same_result_through_the_live_feed(tmp_path):
    with zipfile.ZipFile(PACK) as pack:
        pack.extractall(tmp_path)
    files = CsvFeed(tmp_path)
    companies, _ = load_companies(tmp_path / "companies.csv")
    companies = companies[::50]
    holidays, _ = load_holidays(tmp_path / "nse_holidays.csv")
    api = FakeApi({(c.symbol, tf): files.get_candles(c, tf) for c in companies for tf in Timeframe})
    calendar = TradingCalendar(holidays, set())
    found = 0
    for who in companies:
        live = Live(tmp_path / "live" / who.symbol, api, holidays)
        direct = Live(tmp_path / "direct", api, holidays)
        for n, hhmm in ((2, "11:00"), (5, "09:20"), (12, "09:30")):
            now = at(calendar.nth_day(who.listing_date, n), hhmm)
            found += len(assert_same(live, direct, now, [who])[0])
    assert found > 3
