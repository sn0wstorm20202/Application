"""LiveFeed and `ended` under faults: written by the tester, from faults that other tests let through."""

import json
import shutil
import subprocess
import threading
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from helpers import D1, H1, M15, at, below, breakout15, company, d1, day, h1, m15, opening, peak15
from helpers import run, setup15
from scanner import history, ipo_breakout, report, web
from scanner.indmoney import IndmoneyFeed
from scanner.ipo_breakout import GAP_NOTE
from scanner.history import LiveFeed
from scanner.market import State, Timeframe, TradingCalendar, build_candle_set, candle_end
from scanner.market import session_starts
from test_indmoney import FakeApi
from test_live import Live, assert_same, charts, no_waiting, query, starts_at, summed  # noqa: F401
from test_live import without
from test_window import judged, whole


def changed(api, change):
    """The API with `change(url, answer)` applied to each historical answer."""
    def fetch(url, token):
        status, body = api(url, token)
        if status == 200 and "historical" in url:
            answer = json.loads(body)
            change(url, answer)
            body = json.dumps(answer).encode()
        return status, body

    fetch.nse, fetch.urls = api.nse, api.urls
    return fetch


# --- The two defects -------------------------------------------------------------


def test_one_short_answer_does_not_hide_the_entry_for_good(tmp_path):
    """A short, not empty, first window loses the entry candle. No problem line, so live never
    asks again, while a direct scan shows the signal."""
    api = FakeApi(charts(breakout=3))
    cut = []

    def short(url, answer):
        if "15minute" in url and not cut:
            cut.append(url)
            for found in answer["data"].values():
                last = at(3, "09:15").timestamp()
                found["candles"] = [row for row in found["candles"] if row["ts"] <= last]

    live, direct = Live(tmp_path / "live", changed(api, short)), Live(tmp_path / "direct", api)
    live.scan(at(9, "10:00"))
    assert cut
    assert_same(live, direct, at(9, "11:30"))  # more than an hour after the fault


def test_a_contradiction_that_lasts_is_not_fetched_again_at_every_scan(tmp_path):
    """Spec 3: the files of a company with contradictory days are asked for at most once an hour."""
    api = FakeApi(charts(breakout=None, last=40))

    def other(url, answer):
        if "1day" in url and at(40, "11:00") - starts_at(url) <= timedelta(days=8):
            for found in answer["data"].values():
                found["candles"][0]["h"] += 1

    live = Live(tmp_path, changed(api, other))
    live.scan(at(40, "11:00"))
    assert len(live.asked(at(40, "11:01"))) == 3
    assert any("different prices" in line for line in live.scan(at(40, "11:02"))[1])


# --- When the kept candles are asked for again ------------------------------------


def test_an_empty_later_window_is_asked_for_again(tmp_path):
    api = FakeApi(charts(breakout=3))
    emptied = []

    def empty(url, answer):
        if "15minute" in url and starts_at(url).date() == day(5) + timedelta(days=2) and not emptied:
            emptied.append(url)
            for found in answer["data"].values():
                found["candles"] = None

    live, direct = Live(tmp_path / "live", changed(api, empty)), Live(tmp_path / "direct", api)
    live.scan(at(11, "10:00"))
    assert emptied
    live.scan(at(11, "11:01"))
    assert live.feed(at(11, "11:02")).get_candles(company(), M15) == direct.feed(
        at(11, "11:02"), IndmoneyFeed).get_candles(company(), M15)


def test_an_empty_window_of_a_weekend_is_no_hole(tmp_path):
    live = Live(tmp_path, FakeApi(charts(breakout=None)))
    live.scan(at(11, "10:00"))  # the last 15-minute window is 16 and 17 Aug
    assert len(live.asked(at(11, "11:30"))) == 3


def test_later_fetches_keep_the_time_and_the_doubt(tmp_path):
    whole_ = charts(breakout=None)
    api = FakeApi(without(whole_, M15, at(2, "11:00")))
    live = Live(tmp_path, api)
    live.scan(at(4, "23:30"))
    api.charts = whole_
    live.scan(at(day(5), "00:05"))  # adds the day, within the hour
    assert any("missing in the 15m" in line for line in live.scan(at(day(5), "00:20"))[1])
    live.scan(at(day(5), "00:40"))
    assert not any("missing in the 15m" in line for line in live.scan(at(day(5), "00:41"))[1])


def test_a_time_saved_ahead_of_the_clock_does_not_count(tmp_path):
    api = FakeApi(without(charts(breakout=None), M15, at(2, "11:00")))
    live = Live(tmp_path, api)
    live.scan(at(5, "12:00"))
    assert len(live.asked(at(5, "10:00"))) == 6


def test_a_damaged_file_does_not_mark_the_company_as_doubtful(tmp_path):
    live = Live(tmp_path, FakeApi(charts(breakout=None)))
    live.scan(at(5, "10:00"))
    (tmp_path / "live" / "candles" / "TEST_15m.json").write_bytes(b"garbage")
    live.scan(at(5, "10:01"))
    assert len(live.asked(at(5, "11:30"))) == 3


def test_a_corrected_listing_date(tmp_path):
    api = FakeApi(charts(breakout=None))
    live, direct = Live(tmp_path / "live", api), Live(tmp_path / "direct", api)
    live.scan(at(5, "10:00"), [company(listing=2)])
    assert_same(live, direct, at(5, "10:01"))


def test_older_rows_in_todays_answer_are_not_taken_twice(tmp_path):
    api = FakeApi(charts(breakout=None))

    def wider(url, token):
        if "minute" in url and starts_at(url) == at(5, "00:00"):
            early = int((at(3, "00:00")).timestamp() * 1000)
            url = url.replace(f"start_time={query(url)['start_time']}", f"start_time={early}")
        return api(url, token)

    wider.nse, wider.urls = api.nse, api.urls
    live, direct = Live(tmp_path / "live", wider), Live(tmp_path / "direct", api)
    live.scan(at(5, "10:00"))
    assert_same(live, direct, at(5, "10:01"))


def test_a_split_whose_new_candles_cannot_be_had_leaves_the_company_unchecked(tmp_path):
    whole_ = charts(breakout=None)
    api = FakeApi(whole_)
    live = Live(tmp_path, api)
    live.scan(at(5, "10:00"))
    api.charts = {key: [replace(c, open=c.open * 2, high=c.high * 2, low=c.low * 2,
                                close=c.close * 2) for c in chart] for key, chart in whole_.items()}

    def refuse(url, token):
        # Only the request for every daily candle of the company.
        if "1day" in url and starts_at(url).date() == day(1) - timedelta(days=10):
            return 400, b'{"message": "no"}'
        return api(url, token)

    refuse.nse, refuse.urls = api.nse, api.urls
    live.api = refuse
    matches, problems, _, _ = live.scan(at(5, "10:01"))
    assert matches == [] and any("could not be checked" in line for line in problems)


def test_a_rescale_whose_old_file_cannot_be_deleted_still_checks_the_company(tmp_path, monkeypatch):
    """Spec 3: a kept file that cannot be written is one line, and the company is asked directly."""
    whole_ = charts(breakout=None)
    api = FakeApi(whole_)
    live = Live(tmp_path, api)
    live.scan(at(5, "10:00"))
    api.charts = {key: [replace(c, open=c.open * 2, high=c.high * 2, low=c.low * 2,
                                close=c.close * 2) for c in chart] for key, chart in whole_.items()}
    real = Path.unlink

    def locked(self, *args, **kwargs):
        if self.name == "TEST_15m.json":
            raise PermissionError(13, "locked")
        return real(self, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", locked)
    matches, problems, _, feed = live.scan(at(5, "10:01"))
    assert [m.listing_day_high for m in matches] == [2000], problems
    assert feed.direct == 1


def test_a_company_past_its_time_is_not_prepared(tmp_path):
    live = Live(tmp_path, FakeApi(charts()))
    live.feed(at(5, "10:00")).prepare([company(listing=day(1) - timedelta(days=200))])
    assert not any("historical" in url for url in live.api.urls)


# --- Which companies are left out on the kept candles alone ------------------------


def test_kept_candles_that_stop_early_are_not_enough_to_leave_a_company_out(tmp_path):
    live = Live(tmp_path, FakeApi(charts(last=20)))
    live.scan(at(5, "10:00"))
    assert live.asked(at(15, "10:00"))


def test_a_company_stays_while_one_strategy_still_wants_it(tmp_path, monkeypatch):
    class Second:
        NAME, SHOWN_DAYS, LAST_BREAKOUT_DAY = "Second", 9, 60
        is_excluded = staticmethod(lambda who: False)
        find_match = staticmethod(lambda *args: (None, []))
        ended = staticmethod(lambda *args, **kwargs: "")

    monkeypatch.setattr(report, "STRATEGIES", [ipo_breakout, Second])
    live = Live(tmp_path, FakeApi(charts(last=20)))
    live.scan(at(11, "10:00"))
    live.scan(at(13, "10:00"))
    assert live.asked(at(14, "10:00"))


def test_a_company_that_cannot_be_judged_on_kept_candles_is_asked_for(tmp_path, monkeypatch):
    real = ipo_breakout.ended

    def broken(*args, **kwargs):
        if kwargs.get("sure"):
            raise KeyError("x")
        return real(*args, **kwargs)

    monkeypatch.setattr(ipo_breakout, "ended", broken)
    live = Live(tmp_path, FakeApi(charts()))
    assert [m.state for m in live.scan(at(4, "10:00"))[0]] == [State.SIGNAL]


def test_a_closure_that_the_holiday_file_lacks(tmp_path):
    found = {key: [c for c in chart if c.start.date() != day(8)]
             for key, chart in charts(last=16).items()}
    api = FakeApi(found)
    live, direct = Live(tmp_path / "live", api), Live(tmp_path / "direct", api)
    for n in (9, 11, 12, 13, 14, 15):
        for hhmm in ("10:00", "15:45"):
            got = live.scan(at(n, hhmm))
            want = direct.scan(at(n, hhmm), None, IndmoneyFeed)
            assert got[0] == want[0] and got[2] == want[2], (n, hhmm)


# --- Edges of `ended` and of the last price -----------------------------------------


def test_every_chart_closed_early_but_a_day_without_candles():
    day_1 = [replace(c, open=Decimal(983), close=Decimal(983))
             for c in below(1, "09:30", 24, low=981, high=985)]
    day_2 = [replace(c, open=Decimal(1005), high=Decimal(1006), low=Decimal(1004),
                     close=Decimal(1005)) for c in below(2, "09:30", 24)]
    quarters = [replace(peak15(), low=Decimal(985)), *day_1, breakout15(), *day_2]
    hours = [h1(1, "09:15", 990, 1000, 981, 983),
             *(h1(1, f"{h}:15", 985, 988, 981, 985) for h in range(10, 16)),
             h1(2, "09:15", 995, 1010, 994, 1005),
             *(h1(2, f"{h}:15", 1005, 1006, 1004, 1005) for h in range(10, 16))]
    daily = [d1(1, 990, 1000, 950, 970), d1(2, 995, 1012, 990, 1005)]
    assert judged(at(2, "15:30"), quarters, hours, daily) != ""
    # Nothing at all on day 3, a whole day 4.
    quarters += below(4, "09:15", 25)
    hours += [h1(4, f"{h:02}:15", 975, 980, 960, 975) for h in range(9, 16)]
    daily += [d1(4, 975, 980, 960, 975)]
    assert judged(at(4, "15:30"), quarters, hours, daily) == ""


def test_no_breakout_is_not_said_while_day_60_may_not_be_the_real_one():
    charts_ = [[c for c in chart if c.start.date() != day(30)] for chart in whole(60)]
    assert judged(at(60, "15:31"), *charts_) == ""
    assert judged(at(61, "15:31"), *charts_) == "No breakout in 60 days"


def test_the_reason_stays_after_day_69():
    assert judged(at(70, "10:00"), *whole(60)) == "No breakout in 60 days"


def test_after_day_69_a_fault_does_not_keep_a_company():
    bars = [peak15(), *below(1, "09:30", 24), *below(2, "09:15", 25), breakout15(3),
            opening(3, "09:30", 1006)]
    daily = [d1(1, 990, 1000, 950, 970), d1(2, 975, 980, 960, 975), d1(3, 1006, 1012, 960, 1005)]
    text = "Breakout on day 3 (06 Aug 2025), no longer shown"
    assert judged(at(70, "10:00"), bars, daily=daily, sure=True) == text


def test_without_a_listing_day_high_the_days_in_doubt_still_count():
    bars = [peak15(), m15(68, "09:15", 975, 980, 960, 975)]
    assert judged(at(70, "10:00"), bars, daily=[]) == ""


def test_a_special_session_before_the_breakout_is_no_gap():
    saturday = day(5) + timedelta(days=1)
    bars = [*setup15(), *[c for n in (2, 3, 4, 5) for c in below(n, "09:15", 25)],
            *below(saturday, "13:45", 4), breakout15(6), opening(6, "09:30", 1006)]
    bars += below(1, "11:30", 16)
    assert GAP_NOTE not in run(at(6, "10:00"), m15=sorted(bars, key=lambda c: c.start))[0].notes


def test_the_shorter_chart_gives_the_last_price_on_a_tie():
    bars = [*setup15(), *below(2, "09:15", 25)]
    match, _ = run(at(2, "15:45"), m15=bars, d1=[d1(1, 990, 1000, 950, 970),
                                                 d1(2, 975, 980, 960, 970)])
    assert (match.last_price, match.last_price_at) == (975, at(2, "15:30"))


def test_an_hour_without_its_last_candle_gives_no_last_price():
    bars = [*setup15(), *below(2, "09:15", 3), m15(2, "10:15", 975, 980, 960, 975)]
    now = at(2, "10:20")
    charts_ = build_candle_set({M15: bars, D1: [d1(1, 990, 1000, 950, 970)]}, now)
    calendar = TradingCalendar(set(), {c.start.date() for c in bars})
    match, _ = ipo_breakout.find_match(company(), charts_, calendar, now)
    assert match.last_price_at == at(2, "10:00")


def test_signals_stay_sorted_by_symbol(tmp_path):
    api = FakeApi(charts("AAA", price=1006) | charts("BBB", price=1050))
    who = [company(symbol="BBB"), company(symbol="AAA")]
    matches = Live(tmp_path, api).scan(at(4, "10:00"), who)[0]
    assert [m.company.symbol for m in matches] == ["AAA", "BBB"]


@pytest.mark.skipif(not shutil.which("node"), reason="Node.js is needed to run the page script")
def test_the_page_colours_the_window_by_its_tone():
    bars = [*setup15(), breakout15(21), opening(21, "09:30", 1006)]
    match, _ = run(at(21, "10:00"), m15=bars)
    made = web.Monitor(None, None, "FILE DATA", 60, set(), lambda: at(3, "11:00"),
                       lambda: at(3, "11:00"))
    state = made.state()
    state.pop("backtests")
    result = subprocess.run(
        [shutil.which("node"), str(Path(__file__).with_name("page_harness.js")),
         str(web.PAGE_DIR / "terminal.js")],
        input=json.dumps({**state, "signals": [web._signal(match, False)], "open": None}),
        capture_output=True, text=True, timeout=30, encoding="utf-8", check=True)
    assert "VERY LATE: few past trades=wrap warn" in json.loads(result.stdout)["good"]["classes"]


# --- Kept files -----------------------------------------------------------------------


def test_a_bad_row_of_a_kept_day_is_reported_once(tmp_path):
    api = FakeApi(charts(breakout=None))

    def bad(url, answer):
        for found in answer["data"].values():
            for row in found["candles"] or []:
                if "15minute" in url and row["ts"] == at(2, "11:00").timestamp():
                    row["h"] = "x"

    live = Live(tmp_path, changed(api, bad))
    for hhmm in ("10:00", "10:01"):
        lines = live.scan(at(5, hhmm))[1]
        assert len([line for line in lines if "could not be used" in line]) == 1


def test_a_finished_company_with_a_daily_candle_from_nse_asks_nothing(tmp_path):
    found = charts(last=20)
    missing = next(c for c in found[("TEST", D1)] if c.start.date() == day(2))
    found[("TEST", D1)].remove(missing)
    api = FakeApi(found)
    api.nse_files[day(2)] = (
        "SYMBOL,SERIES,DATE1,OPEN_PRICE,HIGH_PRICE,LOW_PRICE,CLOSE_PRICE\n"
        f"TEST,EQ,{day(2):%d-%b-%Y},{missing.open},{missing.high},{missing.low},{missing.close}\n")
    live = Live(tmp_path, api)
    live.scan(at(11, "10:00"))
    live.scan(at(13, "10:00"))
    assert live.asked(at(14, "10:00")) == []


def test_a_live_scan_asks_nse_for_at_most_8_files_and_goes_first(tmp_path):
    found = charts(last=20, breakout=None)
    found[("TEST", D1)] = found[("TEST", D1)][:1]
    api = FakeApi(found)
    Live(tmp_path, api).scan(at(15, "10:00"))
    assert len(api.nse_asked) == 8
    assert LiveFeed.background is False  # a running backtest gives way to it


def test_two_threads_never_write_the_same_part_file(tmp_path, monkeypatch):
    written = []
    real = Path.replace
    monkeypatch.setattr(
        Path, "replace", lambda self, target: written.append(self.name) or real(self, target))
    history.save(tmp_path / "a.json", {})
    other = threading.Thread(target=history.save, args=(tmp_path / "a.json", {}))
    other.start()
    other.join()
    assert len(set(written)) == 2


# --- After the tester's report ----------------------------------------------------


def test_candles_missing_after_the_breakout_are_reported_live_and_asked_for_again(tmp_path):
    """They cannot change the buy, but a stop that was hit would not be seen."""
    api = FakeApi(charts(breakout=3))
    gone = [at(5, "11:00"), at(5, "11:15")]
    faulty = dict(api.charts)
    api.charts = faulty | {("TEST", M15): [c for c in faulty[("TEST", M15)] if c.start not in gone]}
    live = Live(tmp_path, api)
    matches, problems, _, _ = live.scan(at(9, "10:00"))
    assert [m.state for m in matches] == [State.SIGNAL]
    line = next(line for line in problems if "after the breakout" in line)
    assert "2 candle(s) missing in the 15m data" in line and "A stop that was hit" in line
    api.charts = faulty
    assert any("after the breakout" in line for line in live.scan(at(9, "10:59"))[1])
    assert not any("after the breakout" in line for line in live.scan(at(9, "11:01"))[1])


def test_a_contradiction_gives_no_result_rather_than_a_wrong_one(tmp_path):
    api = FakeApi(charts(breakout=None, last=40))
    live = Live(tmp_path, api)
    live.scan(at(40, "10:00"))

    def other(url, answer):
        if "1day" in url and at(40, "11:00") - starts_at(url) <= timedelta(days=8):
            for found in answer["data"].values():
                found["candles"][0]["h"] += 1

    live.api = changed(api, other)
    for hhmm in ("10:15", "10:16"):
        matches, problems, _, _ = live.scan(at(40, hhmm))
        assert matches == []
        assert any("could not be checked" in line and "different prices" in line
                   for line in problems)
    live.api = api  # it is over
    assert [m.state for m in live.scan(at(40, "10:17"))[0]] == [State.SETUP_FORMED]


def test_an_empty_daily_answer_is_no_contradiction(tmp_path):
    api = FakeApi(charts(breakout=None, last=40))
    live = Live(tmp_path, api)
    live.scan(at(40, "10:00"))

    def empty(url, answer):
        if "1day" in url:
            for found in answer["data"].values():
                found["candles"] = None

    live.api = changed(api, empty)
    assert len(live.asked(at(40, "10:15"))) == 3
    assert not any("different prices" in line for line in live.scan(at(40, "10:16"))[1])


# --- After the review --------------------------------------------------------------


def hidden_signal():
    """The 15-minute chart is finished by an early close above the high on day 2, 09:15.

    Without that candle, day 4 looks like a breakout. The real one is on the 1-hour chart, day 35.
    """
    quarters, hours, daily = [], [], []
    for n in range(1, 41):
        bars = []
        for i, start in enumerate(history_starts(n)):
            prices = (975, 980, 960, 975)
            if n == 1:
                prices = (990, 1000, 985, 988) if i == 0 else (985, 990, 975, 985)
            elif n == 2:
                prices = (995, 1008, 994, 1005) if i == 0 else (990, 995, 980, 985)
            elif (n, i) == (4, 4):  # not the last quarter of an hour, so only this chart
                prices = (990, 1010, 985, 1004)
            elif n >= 35:
                prices = (995, 1008, 994, 1005) if (n, i) == (35, 0) else (1006, 1008, 1000, 1007)
            bars.append(m15(n, f"{start:%H:%M}", *prices))
        quarters += bars
        for start in session_starts(day(n), H1):
            parts = [c for c in bars if start <= c.start < candle_end(start, H1)]
            hours.append(summed(n, f"{start:%H:%M}", parts, H1))
        daily.append(summed(n, "09:15", bars, D1))
    return {("TEST", M15): quarters, ("TEST", H1): hours, ("TEST", D1): daily}


def history_starts(n):
    return session_starts(day(n), M15)


@pytest.mark.parametrize("lost", ["one candle", "the whole day"])
def test_a_lost_candle_cannot_hide_a_company_behind_a_made_up_breakout(tmp_path, lost):
    right = hidden_signal()
    faulty = {
        key: [c for c in chart if not (
            c.start.date() == day(2) and (
                lost == "the whole day" or (key[1] is M15 and c.start == at(2, "09:15"))))]
        for key, chart in right.items()
    }
    api = FakeApi(right)
    live, direct = Live(tmp_path / "live", api), Live(tmp_path / "direct", api)
    api.charts = faulty
    _, problems, ended, _ = live.scan(at(20, "10:00"))
    assert ended == {}
    assert any("no longer shown, but candles before it are missing" in p for p in problems)
    api.charts = right
    [match], problems, _, _ = assert_same(live, direct, at(20, "11:01"))
    assert match.state is State.SETUP_FORMED and problems == []
    [match], _, _, _ = assert_same(live, direct, at(35, "10:30"))
    assert match.state is State.SIGNAL and match.entry_price == 1006


def test_one_company_with_three_faults_does_not_stop_the_scan(tmp_path, monkeypatch):
    api = FakeApi(charts("AAA", breakout=None) | charts("BBB", breakout=None))
    who = [company(symbol="AAA"), company(symbol="BBB")]
    live = Live(tmp_path, api)
    live.scan(at(5, "10:00"), who)
    api.charts = {key: [replace(c, open=c.open * 2, high=c.high * 2, low=c.low * 2,
                                close=c.close * 2) if key[0] == "AAA" else c for c in chart]
                  for key, chart in api.charts.items()}

    def locked(self, *args, **kwargs):
        raise PermissionError(13, "locked")

    def refused(url, token):  # a request for AAA alone
        if "historical" in url and query(url)["scrip-codes"] == "NSE_1":
            return 400, b"{}"
        return api(url, token)

    refused.nse, refused.urls = api.nse, api.urls
    live.api = refused
    monkeypatch.setattr(Path, "unlink", locked)
    matches, problems, _, _ = live.scan(at(5, "10:15"), who)
    assert [m.company.symbol for m in matches] == ["BBB"]
    assert any(p.startswith("AAA: could not be checked") for p in problems)


def test_a_disk_that_cannot_be_used_slows_the_page_down(monkeypatch):
    from types import SimpleNamespace

    from test_web import inputs, monitor

    def take(found, direct):
        return report.Scan(at(3, "11:00"), SimpleNamespace(direct=direct), [], [], True, "")

    for direct, wait in ((0, 60), (4, 60), (5, web.DISK_PAUSE)):  # one locked file is no reason
        made = monitor(None, "INDMONEY DATA", [at(3, "11:00")], read=inputs,
                       take=lambda found, direct=direct: take(found, direct))
        made.run_round()
        assert made.state()["interval"] == wait
