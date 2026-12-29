"""A daily candle that INDmoney lacks: from NSE's official file, today's from the quote."""

from datetime import date
from decimal import Decimal

import pytest

from helpers import at, company, m15
from scanner import nse_daily, report
from scanner.indmoney import IndmoneyFeed
from scanner.market import Timeframe
from test_indmoney import TOKEN, FakeApi, make, no_waiting  # noqa: F401  (a fixture)

M15, H1, D1 = Timeframe
FIRST, SECOND = date(2026, 12, 28), date(2026, 12, 29)
WHO = company(listing=FIRST, symbol="ANJALILAB")
HEADER = (
    "SYMBOL, SERIES, DATE1, PREV_CLOSE, OPEN_PRICE, HIGH_PRICE, LOW_PRICE, LAST_PRICE, "
    "CLOSE_PRICE, AVG_PRICE, TTL_TRD_QNTY, TURNOVER_LACS, NO_OF_TRADES, DELIV_QTY, DELIV_PER")
ROW = (
    "ANJALILAB, EQ, 28-Dec-2026, 539.00, 807.40, 853.00, 807.40, 830.50, 837.35, 825.67, "
    "23789887, 196425.47, 587150, 10986984, 46.18")
QUOTE = {"day_open": 840, "day_high": 870.5, "day_low": 815, "live_price": 826.05}


def api(days=(FIRST, SECOND), file=f"{HEADER}\n{ROW}\n", daily=()):
    charts = {("ANJALILAB", tf): [m15(d, "10:00", 810, 850, 808, 830) for d in days]
              for tf in (M15, H1)}
    made = FakeApi(charts | {("ANJALILAB", D1): list(daily)})
    made.nse_files = {FIRST: file}
    made.quotes = {"NSE_1": QUOTE}
    return made


def daily(tmp_path, source, now=None, wall=None):
    feed = make(tmp_path, source, now or at(SECOND, "16:00"), wall=wall)
    return feed, feed.get_candles(WHO, D1)


def prices(candle):
    return [str(p) for p in (candle.open, candle.high, candle.low, candle.close)]


def quotes_asked(source):
    return sum("quotes" in url for url in source.urls)


def test_both_missing_days_are_replaced(tmp_path):
    source = api()
    feed, found = daily(tmp_path, source)
    assert [c.start.date() for c in found] == [FIRST, SECOND]
    assert prices(found[0]) == ["807.40", "853.00", "807.40", "837.35"]  # not LAST_PRICE
    assert prices(found[1]) == ["840.00", "870.50", "815.00", "826.05"]
    assert feed.problems == []
    assert feed.daily_notes["ANJALILAB"] == (
        "Daily candles of 1 day(s), first 28 Dec 2026, come from NSE's official daily file, "
        "because INDmoney has none. Today's daily candle comes from INDmoney's quote, because its "
        "chart has none.")
    assert source.nse_asked == [nse_daily.URL.format(FIRST)]
    assert (tmp_path / "nse_daily" / "2026-12-28.csv").exists()
    daily(tmp_path, source)
    assert len(source.nse_asked) == 1  # kept


@pytest.mark.parametrize("wall, asked", [("11:00", 0), ("15:35", 0), ("15:44", 0), ("15:45", 1)])
def test_the_quote_is_used_from_1545(tmp_path, wall, asked):
    source = api()
    feed, found = daily(tmp_path, source, now=at(SECOND, wall))
    assert quotes_asked(source) == asked and len(found) == 1 + asked
    assert feed.problems == []


def test_no_quote_without_a_candle_today_and_a_replay_uses_the_file(tmp_path):
    source = api(days=(FIRST,))
    assert len(daily(tmp_path, source)[1]) == 1 and quotes_asked(source) == 0
    source = api()
    source.nse_files[SECOND] = source.nse_files[FIRST].replace("28-Dec", "29-Dec")
    feed, found = daily(tmp_path / "replay", source, wall=at(date(2027, 1, 4), "12:00"))
    assert len(found) == 2 and quotes_asked(source) == 0


def test_a_day_that_indmoney_has_is_never_replaced(tmp_path):
    source = api(daily=[m15(FIRST, "09:15", 800, 860, 800, 850)])
    found = daily(tmp_path, source)[1]
    assert found[0].close == Decimal("850.00") and source.nse_asked == []


@pytest.mark.parametrize("quote", [{**QUOTE, "day_open": None}, {}, {**QUOTE, "live_price": 900}])
def test_a_quote_that_cannot_be_used_is_one_line(tmp_path, quote):
    source = api()
    source.quotes = {"NSE_1": quote}
    feed, found = daily(tmp_path, source)
    assert len(found) == 1 and len(feed.problems) == 1
    assert "first 29 Dec 2026 (INDmoney's quote: " in feed.problems[0]


@pytest.mark.parametrize("file, kept", [
    ("", False),
    ("<html><body>Not found</body></html>", False),
    (f"{HEADER.replace('CLOSE_PRICE', 'X')}\n{ROW}\n", False),
    (f"{HEADER}\n{ROW.replace('28-Dec', '27-Dec')}\n", False),
    (f"{HEADER}\n{ROW.replace(' EQ,', ' SM,')}\n", False),
    (f"{HEADER}\n{ROW.replace('807.40', '-')}\n", True),  # only this share's price is bad
    (f"{HEADER}\n{ROW.replace('837.35', '900')}\n", True),
])
def test_never_a_wrong_price(tmp_path, file, kept):
    feed, found = daily(tmp_path, api(days=(FIRST,), file=file))
    assert found == [] and "(NSE's daily file: " in feed.problems[0]
    assert (tmp_path / "nse_daily" / "2026-12-28.csv").exists() is kept


def test_a_missing_file_is_asked_for_again_after_an_hour(tmp_path, monkeypatch):
    seconds = [1000.0]
    monkeypatch.setattr(nse_daily.clock, "monotonic", lambda: seconds[0])
    source = api(days=(FIRST,))
    source.nse_files = {}
    assert "HTTP 404" in daily(tmp_path, source)[0].problems[0]
    assert "HTTP 404" in daily(tmp_path, source)[0].problems[0]
    assert len(source.nse_asked) == 1
    seconds[0] += 3601
    daily(tmp_path, source)
    assert len(source.nse_asked) == 2


@pytest.mark.parametrize("answer", [OSError("down"), (403, b"")])
def test_a_refusal_stops_every_nse_request(tmp_path, answer):
    asked = []

    def nse(url):
        asked.append(url)
        if isinstance(answer, Exception):
            raise answer
        return answer

    days = (date(2026, 12, 23), date(2026, 12, 24), FIRST)
    source = api(days=days)
    source.nse = nse
    for _ in range(2):
        feed = make(tmp_path, source, at(SECOND, "16:00"))
        feed.add_missing_days("ANJALILAB", [], set(days))
        assert "3 daily candle(s)" in feed.problems[0]
    assert len(asked) == 1


def test_at_most_eight_files_for_each_feed(tmp_path):
    days = {date(2026, 12, d) for d in range(1, 11)}
    source = api()
    source.nse_files = {
        d: source.nse_files[FIRST].replace("28-Dec", f"{d:%d-%b}") for d in days}
    feed = make(tmp_path, source, at(SECOND, "16:00"))
    assert len(feed.add_missing_days("ANJALILAB", [], days)) == 8
    assert "2 daily candle(s)" in feed.problems[0] and "not fetched yet" in feed.problems[0]
    again = make(tmp_path, source, at(SECOND, "16:00"))
    assert len(again.add_missing_days("ANJALILAB", [], days)) == 10


def csv_of(*rows):
    return "\n".join([HEADER, *rows]) + "\n"


@pytest.mark.parametrize("series, found", [("BE", True), ("BZ", True), ("SM", False), ("ST", False)])
def test_only_mainboard_series_count(series, found):
    text = csv_of(ROW, ROW.replace("ANJALILAB, EQ", f"OTHER, {series}"))
    assert ("OTHER" in nse_daily._rows(text, FIRST)) is found


@pytest.mark.parametrize("order", [1, -1])
def test_the_best_series_wins(order):
    rows = [ROW, ROW.replace(" EQ,", " BE,").replace("837.35", "820.00")][::order]
    assert nse_daily._rows(csv_of(*rows), FIRST)["ANJALILAB"][3] == "837.35"


def test_a_share_that_nse_does_not_list_is_reported_and_the_file_kept(tmp_path):
    source = api(days=(FIRST,), file=csv_of(ROW.replace("ANJALILAB", "OLDNAME")))
    feed, found = daily(tmp_path, source)
    assert found == [] and "it does not list this share" in feed.problems[0]
    daily(tmp_path, source)
    assert len(source.nse_asked) == 1


@pytest.mark.parametrize("damage", [b"", b"garbage", b"\0" * 200, b"\xff\xfe\x00"])
def test_a_damaged_kept_file_is_fetched_again(tmp_path, damage):
    source = api(days=(FIRST,))
    daily(tmp_path, source)
    kept = tmp_path / "nse_daily" / "2026-12-28.csv"
    good = kept.read_bytes()
    kept.write_bytes(damage)
    (kept.parent / "2026-12-28.part").write_bytes(good[:40])  # left by a run closed mid-write
    feed, found = daily(tmp_path, source)
    assert prices(found[0])[3] == "837.35" and feed.problems == []
    assert len(source.nse_asked) == 2 and kept.read_bytes() == good


@pytest.mark.parametrize("answer, reason", [
    ((200, b"<html>Access denied</html>"), "its layout has changed"),
    ((404, b""), "HTTP 404"),
])
def test_a_bad_answer_for_one_day_is_not_asked_again_by_the_next_scan(tmp_path, answer, reason):
    asked = []
    source = api(days=(FIRST,))
    source.nse = lambda url: asked.append(url) or answer
    for _ in range(2):
        assert reason in daily(tmp_path, source)[0].problems[0]
    assert len(asked) == 1


def test_a_folder_that_cannot_be_written_gives_no_candle_and_one_request(tmp_path):
    (tmp_path / "nse_daily").write_text("a file where the folder should be")
    source = api(days=(FIRST,))
    for _ in range(2):
        feed, found = daily(tmp_path, source)
        assert found == [] and "it could not be saved (" in feed.problems[0]
    assert len(source.nse_asked) == 1


def test_requests_to_nse_are_a_second_apart(tmp_path, monkeypatch):
    waits = []
    monkeypatch.setattr(nse_daily.clock, "monotonic", lambda: 500.0)
    source = api(days=(date(2026, 12, 23), date(2026, 12, 24), FIRST))
    monkeypatch.setattr(nse_daily.clock, "sleep", waits.append)
    source.nse_files = {}
    feed = make(tmp_path, source, at(SECOND, "16:00"))
    for day_ in (date(2026, 12, 23), date(2026, 12, 24), FIRST):
        with pytest.raises(ValueError):
            feed._nse.candle("ANJALILAB", day_)
        nse_daily._failed.clear()
    assert waits == [nse_daily.SECONDS_BETWEEN_CALLS] * 2


def test_a_day_without_intraday_candles_is_not_asked_for(tmp_path):
    source = api(days=(SECOND,))  # nothing traded on the listing day, as far as INDmoney knows
    feed, found = daily(tmp_path, source, now=at(SECOND, "11:00"))
    assert found == [] and source.nse_asked == []
    assert feed.problems == [
        "ANJALILAB: INDmoney returned no daily candles, so a breakout on that chart cannot be seen."]


def test_a_quote_that_fails_with_http_500_is_one_line(tmp_path):
    source = api()

    def fetch(url, token):
        return (500, b"{}") if "quotes" in url else source(url, token)

    feed = nse_daily_feed(tmp_path, source, fetch)
    assert [c.start.date() for c in feed.get_candles(WHO, D1)] == [FIRST]
    assert len(feed.problems) == 1
    assert "first 29 Dec 2026 (INDmoney's quote: INDmoney answered HTTP 500" in feed.problems[0]


def nse_daily_feed(tmp_path, source, fetch):
    return IndmoneyFeed(
        tmp_path, at(SECOND, "16:00"), wall=at(SECOND, "16:00"), fetch=fetch, token=TOKEN,
        nse_fetch=source.nse)


def test_a_refusal_by_nse_does_not_stop_the_scan(tmp_path):
    charts = {(s, tf): [m15(FIRST, "10:00", 810, 850, 808, 830)]
              for s in ("ANJALILAB", "OTHER") for tf in (M15, H1)}
    source = FakeApi(charts | {("ANJALILAB", D1): [], ("OTHER", D1): []})
    asked = []
    source.nse = lambda url: asked.append(url) or (403, b"")
    feed = make(tmp_path, source, at(SECOND, "11:00"))
    who = [WHO, company(listing=FIRST, symbol="OTHER")]
    _, problems = report.scan(feed, who, set(), at(SECOND, "11:00"))
    assert len(asked) == 1
    for symbol in ("ANJALILAB", "OTHER"):
        assert any(line.startswith(f"{symbol}: 1 daily candle(s)") and "HTTP 403" in line
                   for line in problems)
    assert not any("could not be checked" in line for line in problems)


def test_the_note_is_with_the_match_and_not_a_problem(tmp_path):
    feed = make(tmp_path, api(), at(SECOND, "16:00"))
    matches, problems = report.scan(feed, [WHO], set(), at(SECOND, "16:00"))
    note = feed.daily_notes["ANJALILAB"]
    assert note in matches[0].notes
    assert f"  Note: {note}" in report.match_lines(matches[0], False)
    assert not any("official daily file" in line for line in problems)


def test_a_replay_in_the_middle_of_a_day_takes_nothing_of_that_day(tmp_path):
    source = api()
    source.nse_files[SECOND] = source.nse_files[FIRST].replace("28-Dec", "29-Dec")
    found = daily(tmp_path, source, now=at(SECOND, "11:00"), wall=at(date(2027, 1, 4), "12:00"))[1]
    assert [c.start.date() for c in found] == [FIRST]
    assert source.nse_asked == [nse_daily.URL.format(FIRST)]
