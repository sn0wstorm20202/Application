"""IPO.md must stay true: its reference code is run, and compared with the app.

The replay test reads replay-pack.zip like tests/test_replay.py and is skipped without it.
"""

import ast
import csv
import random
import re
import zipfile
from datetime import time, timedelta
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from types import SimpleNamespace

import pytest

from helpers import at, breakout15, company, d1, m15, run, setup15
from helpers import day as day_of
from scanner import ipo_breakout
from scanner.backtest import COSTS_PCT, simulate
from scanner.feed import CsvFeed, load_companies, load_holidays
from scanner.market import (
    State,
    Timeframe,
    TradingCalendar,
    candle_end,
    session_close,
    session_open,
)
from test_indmoney import make, simple_api
from test_replay import PACK

ROOT = Path(__file__).resolve().parents[1]
TEXT = (ROOT / "IPO.md").read_text(encoding="utf-8")
M15, H1, D1 = Timeframe.M15, Timeframe.H1, Timeframe.D1
NAMES = {"shorter": "Shorter hold", "longer": "Longer hold"}
D = Decimal


def paisa(value):
    return value.quantize(D("0.01"), ROUND_HALF_UP)


@pytest.fixture(scope="module")
def code():
    blocks = re.findall(r"^```python\n(.*?)^```", TEXT, re.DOTALL | re.MULTILINE)
    assert len(blocks) == 1
    names: dict = {}
    exec(compile(blocks[0], "IPO.md", "exec"), names)
    return names


# The replay pack: the data rules of section 9, written again here, then the block alone.


def cleaned(raw, listing, now):
    """(daily, {chart: candles}): only completed ones, no auction noise, missing hours built."""
    done = {tf: [c for c in chart if c.end <= now] for tf, chart in raw.items()}
    listed = [c for c in done[D1] if c.start.date() == listing]
    if listed:
        for tf in (M15, H1):
            done[tf] = [
                c for c in done[tf] if c.start.date() != listing or c.high >= listed[0].low]
    hours = {c.start: c for c in done[H1]}
    built: dict = {}
    for c in done[M15]:
        first = session_open(c.start.date())
        start = first + timedelta(hours=(c.start - first) // timedelta(hours=1))
        built.setdefault(start, []).append(c)
    for start, parts in built.items():
        end = candle_end(start, H1)
        later = done[M15][-1].start >= end - timedelta(minutes=15)
        if start not in hours and end <= now and later:
            hours[start] = SimpleNamespace(
                start=start, end=end, built=True,
                open=parts[0].open if parts[0].start == start else None,
                high=max(c.high for c in parts), low=min(c.low for c in parts),
                close=parts[-1].close if parts[-1].end == end else None)
    done[H1] = [hours[start] for start in sorted(hours)]
    return done


def listing_high(done, listing):
    daily = [c for c in done[D1] if c.start.date() == listing]
    if daily:
        return daily[0].high
    for tf in (M15, H1):
        day = [c for c in done[tf] if c.start.date() == listing and not getattr(c, "built", False)]
        needed, start = set(), session_open(listing)
        while start < session_close(listing):
            if candle_end(start, tf).time() > time(10):  # normal trading starts at 10:00
                needed.add(start)
            start = candle_end(start, tf)
        if needed <= {c.start for c in day}:
            return max(c.high for c in day)
    return None


def judged(code, company, raw, calendar):
    """("NONE",) or (result, chart, breakout candle, entry time, entry price, stop, H)."""
    listing = company.listing_date
    now = session_close(calendar.nth_day(listing, 11))  # a day-10 breakout is bought on day 11
    done = cleaned(raw, listing, now)
    high = listing_high(done, listing)
    if high is None:
        return ("NONE",)
    found = []
    for order, tf in enumerate((M15, H1, D1)):
        rows = [
            code["Candle"](
                c.start, calendar.day_number(listing, c.start.date()), c.open, c.high, c.low,
                c.close)
            for c in done[tf] if c.start.date() >= listing
        ]
        candle = code["breakout"](tf.value, rows, high, last_day=10)
        if candle is not None:
            found.append((candle_end(candle.start, tf), order, tf, candle))
    if not found:
        return ("NONE",)
    end, _, tf, candle = min(found, key=lambda f: f[:2])
    expected = end if end < session_close(end.date()) else session_open(
        calendar.next_trading_day(end.date()))
    charts = sorted((M15, H1, D1), key=lambda other: other is not tf)
    # The open of a candle that has only started counts, so the raw candles are looked at.
    opens = [
        c.open for other in charts for c in raw[other] if c.start == expected and c.start <= now]
    if not opens:
        return ("UNKNOWN",)
    verdict = code["entry"](opens[0], high)
    kind = "SIGNAL" if verdict == "BUY" else "SKIPPED"
    start = f"{candle.start:%Y-%m-%d}" if tf is D1 else f"{candle.start:%Y-%m-%d %H:%M}"
    return (kind, tf.value, start, f"{expected:%Y-%m-%d %H:%M}", opens[0],
            paisa(high * 90 / 100), high)


@pytest.mark.skipif(not PACK.is_file(), reason="replay-pack.zip not found")
def test_the_code_of_ipo_md_gives_the_answers_of_the_replay_pack(code, tmp_path):
    with zipfile.ZipFile(PACK) as pack:
        pack.extractall(tmp_path)
    feed = CsvFeed(tmp_path)
    companies, problems = load_companies(tmp_path / "companies.csv")
    holidays, holiday_problems = load_holidays(tmp_path / "nse_holidays.csv")
    raw = {c.symbol: {tf: feed.get_candles(c, tf) for tf in Timeframe} for c in companies}
    assert problems + holiday_problems + feed.problems == []
    calendar = TradingCalendar(
        holidays, {c.start.date() for charts in raw.values() for ch in charts.values() for c in ch})
    with open(tmp_path / "expected.csv", encoding="utf-8", newline="") as file:
        expected = {row["symbol"]: row for row in csv.DictReader(file)}
    assert len(expected) == len(companies) == 213

    wrong, counts, skipped = [], {}, []
    for company in companies:
        row = expected[company.symbol]
        got = judged(code, company, raw[company.symbol], calendar)
        counts[got[0]] = counts.get(got[0], 0) + 1
        if got[0] == "SKIPPED":
            skipped.append(company.symbol)
        if got[0] != row["result"]:
            wrong.append((company.symbol, row["result"], got))
        elif got[0] == "SIGNAL":
            want = (row["first_chart"], row["breakout_candle_start"], row["entry_at"])
            prices = [D(row[n]) for n in ("entry_price", "stop_loss", "listing_day_high")]
            if got[1:4] != want or any(abs(a - b) > D("0.01") for a, b in zip(got[4:], prices)):
                wrong.append((company.symbol, want, prices, got))
    assert wrong == []
    assert counts == {"SIGNAL": 58, "SKIPPED": 2, "NONE": 153}
    assert sorted(skipped) == ["ROUTE", "SGLTL"]


# The exits: the block against the app's simulate.


def candles_of(prices):
    """The app's daily candles from the buy day on, of rows (open, high, low, close)."""
    return [d1(day_of(1) + timedelta(days=n), *row) for n, row in enumerate(prices)]


def compare(code, hold, buy, high, rows, after=None):
    """Both give the same sales, stop, highest high, pending sale and return."""
    daily = candles_of(rows)
    bought_at = at(1, "09:15" if after is None else "11:00")
    match = SimpleNamespace(
        entry_at=bought_at, entry_price=buy, stop_loss=paisa(high * 90 / 100))
    raw = {M15: [], H1: [], D1: daily}
    if after is not None:
        after_high, after_low = after
        raw[M15] = [m15(1, "11:00", after_low, after_high, after_low, after_low)]
    plan = next(p for p in ipo_breakout.EXIT_PLANS if p.name == NAMES[hold])
    app = simulate(plan, match, raw)
    theirs = [
        code["Candle"](c.start, n, c.open, c.high, c.low, c.close) for n, c in enumerate(daily, 1)]
    sales, left, stop, highest, pending = code["follow"](buy, high, theirs, hold, after)

    where = hold, buy, high, rows, after
    state = app.state
    assert [(s.day, s.price, s.reason) for s in state.sales] == [
        (start.date(), price, reason) for start, price, _, reason in sales], where
    for mine, (_, _, share, _) in zip(state.sales, sales):
        assert abs(mine.share - D(share.numerator) / share.denominator) < D("1e-20"), where
    assert state.highest == highest, where
    assert app.day is not None or (state.stop, state.pending) == (stop, pending), where
    assert bool(app.day) == (left == 0), where
    mine = code["result"](buy, sales, left, daily[len(rows) - 1 if not app.day else 0].close)
    assert abs(mine - app.return_pct) < D("1e-15"), where
    return app.reason, sales


def walk(rnd, buy):
    """Random daily candles around the buy price, with the levels of the rules hit exactly."""
    levels = [
        paisa(buy * pct / 100)
        for pct in (85, 88, 90, 95, 99, 100, 101, 102, 110, 112, 115, 120, 125, 130, 150, 160)]
    price, rows = buy, []
    for _ in range(rnd.choice((3, 8, 20, 140))):
        step = D(rnd.randint(-700, 800)) / 100 if rnd.random() < 0.9 else D(0)
        opened = max(paisa(price * (100 + step) / 100), D(1))
        close = max(paisa(opened * (10_000 + rnd.randint(-600, 650)) / 10_000), D(1))
        if rnd.random() < 0.25:
            close = rnd.choice(levels)
        top = max(opened, close) + D(rnd.randint(0, 300)) / 100
        bottom = max(min(opened, close) - D(rnd.randint(0, 300)) / 100, D("0.5"))
        if rnd.random() < 0.2:
            level = rnd.choice(levels)
            top, bottom = max(top, level), min(bottom, level)
        if rnd.random() < 0.04:
            opened = top = bottom = close  # locked at the circuit
        rows.append((opened, top, bottom, close))
        price = close
    return rows


@pytest.mark.parametrize("hold", ["shorter", "longer"])
def test_the_exits_of_ipo_md_are_those_of_the_app(code, hold):
    rnd = random.Random(30)
    reasons = set()
    for number in range(1500):
        buy, high = D(100), D(100)
        if number % 3 == 1:  # prices whose levels need rounding
            high = D(rnd.randint(5_000, 200_000)) / 100
            buy = paisa(high * rnd.randint(9_100, 11_200) / 10_000)
        rows = walk(rnd, buy)
        if number % 50 == 0:  # calm for longer than the time limit
            rows = [
                (buy, paisa(buy * D("1.02")), paisa(buy * D("0.98")),
                 buy + D(rnd.randint(-90, 90)) / 100)
                for _ in range(130)
            ]
        rows[0] = (buy, max(rows[0][1], buy), min(rows[0][2], buy), rows[0][3])
        after = None
        if number % 5 == 0:
            after = buy + D(rnd.randint(0, 3000)) / 100, buy - D(rnd.randint(0, 400)) / 100
            _, top, bottom, close = rows[0]
            rows[0] = (buy, max(top, after[0]), min(bottom, after[1]), close)
        reasons.add(compare(code, hold, buy, high, rows, after)[0])
    wanted = {"stop", "raised stop", "open", "15% trail" if hold == "shorter" else "25% trail"}
    if hold == "shorter":
        wanted |= {"targets", "time limit"}
    assert wanted <= reasons


def day(high, close=None, low=None, opened=None):
    """One daily candle's prices around 100, from its high."""
    close = D(str(close if close is not None else 105))
    opened = D(str(opened if opened is not None else close))
    low = D(str(low)) if low is not None else min(opened, close) - D("0.5")
    high = max(D(str(high)), opened, close)
    return opened, high, low, close


BUY_DAY = (D(100), D(101), D("99.5"), D(100))


@pytest.mark.parametrize("hold,high,raised", [
    ("shorter", "111.99", False), ("shorter", "112.00", True),
    ("longer", "112.00", False), ("longer", "119.99", False), ("longer", "120.00", True),
])
def test_the_borders_of_the_raised_stop(code, hold, high, raised):
    # The day after, the price falls to 100.50: under the raised stop of 101 and above 90.
    rows = [BUY_DAY, day(high), day(106, close=102, low="100.50")]
    reason, _ = compare(code, hold, D(100), D(100), rows)
    assert reason == ("raised stop" if raised else "open")


@pytest.mark.parametrize("hold", ["shorter", "longer"])
def test_a_close_exactly_at_the_trail_level_does_not_sell(code, hold):
    trail = 15 if hold == "shorter" else 25
    level = D(140) * (100 - trail) / 100  # 119 or 105, above the raised stop
    for close, sold in ((level, False), (level - D("0.01"), True)):
        rows = [BUY_DAY, day(140, close=close), day(106)]
        reason, _ = compare(code, hold, D(100), D(100), rows)
        assert (reason == f"{trail}% trail") is sold


@pytest.mark.parametrize("hold", ["shorter", "longer"])
def test_targets_at_exactly_their_price(code, hold):
    for high, sales in (("124.99", 0), ("125.00", 1), ("150.00", 2 if hold == "shorter" else 1)):
        rows = [BUY_DAY, day(high, close=124, low=110, opened=110)]
        assert len(compare(code, hold, D(100), D(100), rows)[1]) == sales


def test_the_figures_of_ipo_md_are_those_of_the_app(code):
    for key, plan in zip(("shorter", "longer"), ipo_breakout.EXIT_PLANS):
        hold = code["HOLDS"][key]
        assert plan.name == NAMES[key]
        assert (hold["raise_at"], hold["trail"], hold["max_days"]) == (
            plan.raise_at_pct, plan.trail_pct, plan.max_days)
        parts = [(gain, D(share.numerator) / share.denominator) for gain, share in hold["parts"]]
        assert parts == list(plan.targets)
        assert plan.raised_stop_pct == 1
    assert ipo_breakout.SETUP_FALL_PCT == 3  # 97 per cent
    assert ipo_breakout.MAX_ENTRY_ABOVE_PCT == 12  # 112
    assert ipo_breakout.STOP_BELOW_PCT == 10  # 90
    assert ipo_breakout.SETUP_MIN_INTRADAY == timedelta(minutes=120)
    assert ipo_breakout.LAST_BREAKOUT_DAY == 60
    assert code["breakout"].__defaults__ == (ipo_breakout.LAST_BREAKOUT_DAY,)
    assert code["MINUTES"] == {"15m": 15, "1h": 60}
    assert COSTS_PCT == D("0.5")
    assert code["result"](D(100), [], 1, D(100)) == -COSTS_PCT


def test_the_borders_of_the_entry_in_ipo_md(code):
    entry, high = code["entry"], D(100)
    assert entry(D("112.00"), high) == "BUY"
    assert entry(D("112.01"), high).startswith("SKIP: more than 12%")
    assert entry(D("90.01"), high) == "BUY"
    assert entry(D("90.00"), high).startswith("SKIP: at or below")
    assert entry(D("900.05"), D("1000.05")).startswith("SKIP")  # the stop is 900.05, rounded up


@pytest.mark.parametrize("low,below,found", [
    ("97.00", 7, True), ("97.01", 7, False),  # the 3% fall
    ("97.00", 6, False),  # 105 minutes only
])
def test_the_borders_of_the_setup_in_ipo_md(code, low, below, found):
    candle, start = code["Candle"], at(1, "09:15")
    peak = candle(start, 1, D(99), D(100), D(98), D(99))
    waiting = [
        candle(start + timedelta(minutes=15 * n), 1, D(98), D(99), D(low), D(98))
        for n in range(1, below + 1)]
    green = candle(at(2, "09:15"), 2, D(99), D(102), D(96), D(101))
    assert (code["breakout"]("15m", [peak, *waiting, green], D(100)) == green) is found
    assert code["breakout"]("15m", [*waiting, green], D(100)) is None  # no listing-day peak


# Sentences that are easy to get wrong.


def test_one_chart_that_starts_late_is_no_wrong_listing_date():
    daily = [d1(1, 990, 1000, 950, 970), d1(2, 975, 980, 960, 975)]
    late = [m15(2, "09:15", 975, 980, 960, 975)]
    _, problems = run(at(2, "15:30"), m15=late, d1=daily)
    assert not any("listing date" in line for line in problems)
    _, problems = run(at(2, "15:30"), m15=late, d1=daily[1:])  # now the earliest one is late
    assert any("after its listing date" in line for line in problems)


def test_the_entry_examples_of_section_5():
    bars = [*setup15(), breakout15(2, "15:15")]
    daily = [d1(1, 990, 1000, 950, 970), d1(3, 1006, 1008, 1004, 1005)]
    match, _ = run(at(3, "09:20"), m15=bars, d1=daily)
    assert (match.entry_at, match.entry_price) == (at(3, "09:15"), 1006)
    later = [*bars, m15(3, "09:30", 1006, 1008, 1004, 1005)]
    match, _ = run(at(3, "10:00"), m15=later, d1=daily[:1])
    assert match.state is State.ENTRY_UNKNOWN and match.entry_price is None


def test_of_two_provider_candles_of_one_time_the_first_is_kept(tmp_path):
    api = simple_api()
    api.edit = lambda rows: [rows[0], {**rows[0], "c": rows[0]["o"]}]
    feed = make(tmp_path, api, at(1, "16:00"))
    [kept] = feed.get_candles(company(), M15)
    assert kept.close != kept.open
    assert "two candles for 04 Aug 2025" in feed.problems[0]


# The file itself.


def test_ipo_md_holds_nothing_private():
    assert not re.search(r"[A-Za-z]:\\|\bUsers\b|/home/", TEXT)
    assert not re.search(r"[\w.+-]+@[\w-]+\.\w+", TEXT)
    assert not re.search(r"INDSTOCKS_TOKEN|Bearer |\.env\b", TEXT)


def test_every_test_that_ipo_md_names_exists():
    table = TEXT.split("\n## 17. Edge cases\n")[1]
    rows = [line for line in table.splitlines() if re.match(r"\| \d+ \|", line)]
    assert [int(line.split("|")[1]) for line in rows] == list(range(1, len(rows) + 1))
    functions: dict = {}
    missing = []
    for line in rows:
        last = line.strip().strip("|").split("|")[-1].strip().strip("`")
        if last == "none":
            continue
        for named in last.split("`, `"):
            found = re.fullmatch(r"(tests/test_\w+\.py)::(test_\w+)", named)
            assert found, line
            path, name = found.groups()
            if path not in functions:
                tree = ast.parse((ROOT / path).read_text(encoding="utf-8"))
                functions[path] = {n.name for n in tree.body if isinstance(n, ast.FunctionDef)}
            if name not in functions[path]:
                missing.append(named)
    assert missing == []
