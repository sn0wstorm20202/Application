"""The paper trades: one set of exit rules, the money, keeping, adding, catching up, splits,
quotes, statuses and the filling-in."""

import json
import random
import threading
from dataclasses import replace
from datetime import date, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace

import pytest

import old_simulate
import test_backtest
from helpers import DAYS, D1, H1, M15, at, d1, day, h1, m15
from scanner import history, indmoney, ipo_breakout, paper, report
from scanner.backtest import Backtester, Sale, simulate
from scanner.feed import FeedDown
from scanner.history import HistoryFeed, PaperFeed
from scanner.indmoney import IndmoneyFeed, Limiter
from scanner.ipos import IpoBook
from scanner.market import IST, Breakout, Company, Match, State
from scanner.paper import Paper, money_of
from test_backtest import NOW, charts, history_file, inputs
from test_indmoney import TOKEN, FakeApi

SHORT, LONG = ipo_breakout.EXIT_PLANS
NOBODY = "NONE,None Ltd,2030-01-07,mainboard,112.4"  # listed later, so nothing is filled in


@pytest.fixture(autouse=True)
def no_waiting(monkeypatch):
    monkeypatch.setattr(indmoney.clock, "sleep", lambda seconds: None)


# One set of exit rules


def both(plan, match, raw):
    new, old = simulate(plan, match, raw), old_simulate.simulate(plan, match, raw)
    assert (new.reason, new.day, new.days, new.return_pct) == (
        old.reason, old.day, old.days, old.return_pct)
    return new


def test_simulate_gives_what_it_gave_before():
    """2,000 random series, both plans, bought at 09:15 and during the day."""
    rng = random.Random(20261229)
    reasons = set()
    for number in range(2000):
        hhmm = "09:15" if number % 2 else "11:15"
        match = SimpleNamespace(
            entry_at=at(1, hhmm), entry_price=Decimal(100), stop_loss=Decimal(90))
        last, days = Decimal(100), []
        for n in range(rng.randint(1, 140 if number % 50 == 0 else 40)):
            drift = rng.choice((1, 3, 8, 20))
            prices = [last + Decimal(rng.randint(-drift * 90, drift * 100)) / 100 for _ in range(4)]
            prices = [max(p, Decimal(5)) for p in prices]
            o, c = prices[:2]
            if rng.random() < 0.05:
                o = c = prices[0]
                prices = [o]
            days.append(d1(DAYS[0] + timedelta(days=n), o, max(prices), min(prices), c)
                        if n < len(DAYS) else None)
            last = c
        days = [c for c in days if c]
        intraday = [m15(1, "09:15", 100, 140, 70, 100), m15(1, "11:15", 100, 103, 97, 101)]
        for plan in ipo_breakout.EXIT_PLANS:
            found = both(plan, match, {D1: days, M15: intraday, H1: []})
            reasons.add(found.reason)
            sold = sum((s.share for s in found.state.sales), Decimal(0))
            if found.day:
                assert abs(sold - 1) < Decimal("0.001")
                assert found.state.sales[-1].day == found.day
    assert reasons == {"open", "stop", "raised stop", "targets", "15% trail", "25% trail"}


def test_simulate_gives_what_it_gave_before_on_the_cases_of_the_backtest_tests():
    cases = next(m for m in test_backtest.test_exits.pytestmark if m.name == "parametrize").args[1]
    assert len(cases) > 10
    for plan, days, reason, _ in cases:
        match = SimpleNamespace(
            entry_at=at(1, "09:15"), entry_price=Decimal(100), stop_loss=Decimal(90))
        assert both(plan, match, {D1: days, M15: [], H1: []}).reason == reason


def daily(n, o, h=None, low=None, c=None):
    d = date(2025, 8, 4) + timedelta(days=n)
    return d1(d, o, o if h is None else h, o if low is None else low, o if c is None else c)


def exits(plan, days, m15_=()):
    match = SimpleNamespace(
        entry_at=at(1, "09:15"), entry_price=Decimal(100), stop_loss=Decimal(90))
    return both(plan, match, {D1: days, M15: list(m15_), H1: []})


def test_the_state_of_an_open_trade():
    days = [daily(0, 100, 101, 99, 100), daily(1, 101, 130, 100, 128), daily(2, 130, 130, 129, 130)]
    found = exits(SHORT, days).state
    assert found.sales == (Sale(days[1].start.date(), Decimal(125), Decimal("0.5"), "+25%"),)
    assert (found.highest, found.highest_on) == (Decimal(130), days[1].start.date())  # the first
    assert (found.stop, found.raised, found.pending, found.held) == (
        Decimal("101.00"), True, None, 2)
    assert found.targets == ((Decimal(50), Decimal("0.5")),)
    assert (found.last_day, found.last_close) == (days[2].start.date(), Decimal(130))
    nothing = exits(SHORT, []).state
    assert (nothing.held, nothing.last_day, nothing.last_close, nothing.highest_on) == (
        -1, None, Decimal(100), None)


def test_a_target_reached_by_a_gap_is_sold_at_the_open():
    found = exits(SHORT, [daily(0, 100, 101, 99, 100), daily(1, 140, 141, 139, 140)])
    assert [(s.price, s.reason) for s in found.state.sales] == [(Decimal(140), "+25%")]


def test_the_stop_counts_first():
    found = exits(SHORT, [daily(0, 100, 101, 99, 100), daily(1, 100, 160, 89, 100)])
    assert [(s.price, s.reason) for s in found.state.sales] == [(Decimal(90), "stop")]


def test_a_day_locked_at_one_price_sells_nothing():
    found = exits(SHORT, [daily(0, 100, 101, 99, 100), daily(1, 80)])
    assert found.reason == "open" and found.state.sales == ()


def test_the_raised_stop_starts_on_the_next_day():
    days = [daily(0, 100, 101, 99, 100), daily(1, 101, 120, 100, 110)]
    found = exits(SHORT, days)
    assert found.reason == "open" and found.state.raised  # 100 is below the new stop of 101
    assert exits(SHORT, [*days, daily(2, 105, 106, 100, 102)]).reason == "raised stop"


# Money


def sale(share, price, reason="+25%"):
    return Sale(date(2025, 8, 5), Decimal(price), share, reason)


@pytest.mark.parametrize("shares, sold, left", [(27, 9, 18), (129, 43, 86), (1, 0, 1)])
def test_one_third_in_whole_shares(shares, sold, left):
    found = money_of(shares, Decimal(100), (sale(Decimal(1) / 3, 125),), False, Decimal(125))
    assert (found.sold, found.left) == ((sold,), left)
    assert found.booked == sold * 25 and found.open == left * 25


def test_the_last_sale_takes_every_share_left():
    sales = (sale(Decimal("0.5"), 125), sale(Decimal("0.5"), 150))
    found = money_of(27, Decimal(100), sales, True, Decimal(1))
    assert (found.sold, found.left, found.open) == ((13, 14), 0, 0)
    assert found.pnl == 13 * 25 + 14 * 50 - Decimal("13.50")
    one = money_of(1, Decimal(100), sales, True, Decimal(1))  # the part sale is of 0 shares
    assert (one.sold, one.pnl) == ((0, 1), Decimal("49.50"))


# A world with one data folder


def match(symbol="TEST", n=2, hhmm="09:15", price="100", stop="90", breakout_day=2,
          state=State.SIGNAL, notes=()):
    """A match of the strategy, bought (or to be bought) on day `n` at `hhmm`."""
    price, stop = Decimal(price), Decimal(stop)
    return Match(
        company=Company(symbol, f"{symbol} Ltd", day(1), "mainboard", Decimal(80)),
        strategy=ipo_breakout.NAME, state=state, listing_day_high=price, trading_day=n,
        last_breakout_day=day(60), setup_timeframe=M15, setup_done_at=at(1, "11:30"),
        deepest_fall_pct=Decimal(4), data_through=at(n, "15:30"),
        breakouts=[Breakout(M15, at(n, "09:15"), at(n, "09:30"), price, price)],
        buy_low=price, buy_high=price, stop_loss=stop, entry_expected_at=at(n, hhmm),
        entry_at=at(n, hhmm), entry_price=price, raise_triggers=(price, price), raised_stop=price,
        target_25=price, target_50=price, stop_hit_at=None, skip_reason=None, notes=list(notes),
        breakout_day=breakout_day, shown_until=day(20), last_price=price,
        last_price_at=at(n, "15:30"), below_high_pct=Decimal(0))


def candles(*bars, symbol="TEST", first=2, m15_=()):
    """Daily candles (o, h, low, c), or one price, from day `first` on."""
    made = []
    for number, bar in enumerate(bars):
        o, h, low, c = bar if isinstance(bar, tuple) else (bar, bar + 1, bar - 1, bar)
        made.append(d1(first + number, o, h, low, c))
    return {(symbol, D1): made, (symbol, M15): list(m15_), (symbol, H1): []}


class World:
    def __init__(self, tmp_path, charts_, now, rows=(NOBODY,), backtester=None):
        tmp_path.mkdir(exist_ok=True)
        self.api = FakeApi(charts_)
        self.market_open = True
        self.now = now
        self.folder = tmp_path / "data"
        self.file = history_file(tmp_path, *rows)
        self.holidays = set()
        self.backtester = backtester
        self.paper = self.new()

    def new(self):
        def feed(folder, now, token=None):
            return PaperFeed(folder, now, fetch=self.api, token=TOKEN, nse_fetch=self.api.nse)

        return Paper(
            self.folder, lambda: self.now, self.backtester, self.file, make_feed=feed,
            make_quotes=lambda folder, now: IndmoneyFeed(
                folder, now, wall=now, fetch=self.api, token=TOKEN, nse_fetch=self.api.nse),
            make_history=lambda folder, now: HistoryFeed(
                folder, now, fetch=self.api, token=TOKEN, nse_fetch=self.api.nse))

    def restart(self):
        self.paper = self.new()

    def inputs(self):
        return inputs(holidays=self.holidays)

    def round(self, *matches, worked=True, intraday=()):
        feed = SimpleNamespace(
            get_candles=lambda company, tf: list(intraday) if tf is M15 else [])
        scan = report.Scan(self.now, feed, list(matches), [], self.market_open, "") if worked else None
        self.paper.after_round(self.inputs(), scan)

    def go(self, now=None):
        """One round of each thread's work."""
        self.now = now or self.now
        self.paper.follow()
        self.paper.refresh_quotes()

    def quote(self, symbol, price, high=None, low=None, opened=None, prev=None):
        code = f"NSE_{self.api.symbols.index(symbol) + 1}"
        self.api.quotes[code] = {
            "live_price": price, "day_high": high or price, "day_low": low or price,
            "day_open": opened or price, "prev_close": prev}

    def state(self):
        return self.paper.state()[0]

    def hold(self, number=0):
        return self.state()["holds"][number]

    def port(self, number=0):
        return {row["symbol"]: row for row in self.hold(number)["portfolio"]["rows"]}

    def groups(self, number=0):
        return {
            g["name"]: {row["symbol"]: row for row in g["rows"]}
            for g in self.hold(number)["setups"]["groups"]
        }

    def path(self):
        return self.folder / "paper" / "ipo-breakout.json"

    def saved(self):
        return history.load(self.path())


def bought(tmp_path, *bars, now=None, price="100", stop="90", **chart):
    """One trade of day 2 at 09:15, added on its buy day, followed at `now`."""
    world = World(tmp_path, candles(*(bars or (100,)), **chart), at(2, "14:00"))
    world.round(match(price=price, stop=stop))
    world.go(now or at(2 + len(bars or (100,)), "08:00"))
    return world


def test_encube_by_hand(tmp_path):
    world = bought(
        tmp_path, (1040.15, 1050, 1030, 1045), (1050, 1133, 1045, 1096),
        price="1040.15", stop="924.12")
    row = world.port()["TEST"]
    assert (row["buy"], row["shares"], row["price"], row["price_text"]) == (
        "1,040.15", "96 of 96", "1,096.00", "CLOSE of 06 Aug 2025")
    assert (row["open"], row["costs"], row["pnl"], row["pnl_pct"], row["booked"]) == (
        "+5,361.60", "499.27", "+4,862.33", "+4.87%", "+0.00")
    assert row["target"] == "1,300.19, +18.63%"
    assert row["highest"] == "1,133.00, 06 Aug 2025" and row["drop"] == "3.27%"
    assert row["trail"] == "963.05, price 13.81% above"
    assert row["stop"] == "924.12 first stop, price 18.60% above"
    assert (row["days"], row["days_left"], row["status"]) == ("1", "119", "HOLD")
    assert world.port(1)["TEST"]["trail"].startswith("849.75, ")
    assert world.port(1)["TEST"]["days_left"] is None
    assert dict(world.hold()["portfolio"]["totals"]) == {
        "OPEN TRADES": "1", "MONEY STILL IN": "99,854.40", "VALUE NOW": "105,216.00",
        "BOOKED P&L": "+0.00", "OPEN P&L": "+5,361.60", "COSTS": "499.27",
        "TOTAL P&L": "+4,862.33"}
    row = world.groups()["OPEN"]["TEST"]
    assert (row["origin"], row["day"], row["window"], row["chart"], row["amount"]) == (
        "LIVE", "2", "MAIN WINDOW", "15-minute", "99,854.40")
    assert (row["target_25"], row["target_50"]) == ("1,300.19", "1,560.23")
    assert world.groups(1)["OPEN"]["TEST"]["target_50"] is None


def test_a_new_trade_starts_below_zero_by_its_costs(tmp_path):
    world = World(tmp_path, candles(100), at(2, "09:20"))
    world.round(match())
    row = world.port()["TEST"]
    assert (row["pnl"], row["days"], row["status"]) == ("-500.00", "0", "HOLD, PRICE OLD")
    assert "Waiting for its first daily candle." in row["notes"]


def test_a_share_above_one_lakh(tmp_path):
    world = bought(tmp_path, 150000, price="150000", stop="135000")
    row = world.port()["TEST"]
    assert (row["shares"], row["pnl"], row["pnl_pct"], row["costs"]) == (
        "0 of 0", "+0.00", None, "0.00")
    assert "One share costs more than Rs 1,00,000, so 0 shares." in row["notes"]
    totals = world.hold()["setups"]["totals"][0]
    assert (totals["trades"], totals["pnl"]) == ("0", "+0.00")
    assert dict(world.hold()["portfolio"]["totals"])["OPEN TRADES"] == "0"


def test_a_part_sale_in_both_holds(tmp_path):
    world = bought(tmp_path, 100, (101, 130, 100.5, 128), price="100.10", stop="90.09")
    short, longer = world.port()["TEST"], world.port(1)["TEST"]
    assert short["shares"] == "500 of 999" and longer["shares"] == "666 of 999"
    assert short["target"].startswith("+25% done, 150.15, +")
    assert longer["target"] == "+25% done, none, trail only"
    assert short["sales"] == ["06 Aug 2025: 499 shares at 125.13, +25%"]
    assert short["booked"] == "+12,487.48"  # 499 x (125.125 - 100.10)
    assert short["stop"].startswith("101.10 raised stop")


def test_the_trail(tmp_path):
    """Below the level during the day but closing above it: held. Closing below: sold next day."""
    bars = [100, (100, 110, 93, 94)]  # the level is 93.50
    world = bought(tmp_path, *bars)
    assert world.port()["TEST"]["status"] == "NEAR trail level 0.53%"
    world.api.charts[("TEST", D1)].append(d1(4, 95, 96, 92, 93))
    world.go(at(5, "08:00"))
    assert world.port()["TEST"]["status"] == "SELL AT NEXT OPEN: 15% trail"
    assert world.saved()["trades"]["TEST"]["closed"] == {}
    world.quote("TEST", 92, high=93, low=91, opened=91)
    world.go(at(5, "11:00"))
    assert world.port()["TEST"]["status"] == (
        "SELL AT NEXT OPEN: 15% trail, opened at 91.00, provisional")
    assert world.saved()["trades"]["TEST"]["closed"] == {}  # nothing from a quote is saved
    world.api.charts[("TEST", D1)].append(d1(5, 91, 93, 90, 92))
    world.go(at(6, "08:00"))
    assert "TEST" not in world.port()
    row = world.groups()["CLOSED"]["TEST"]
    assert (row["status"], row["exit"], row["pnl"]) == (
        "CLOSED", "15% trail, 08 Aug 2025", "-9,500.00")
    assert world.saved()["trades"]["TEST"]["closed"]["Shorter hold"]["sales"] == [
        {"day": "2025-08-08", "price": "91.00", "share": "1", "reason": "15% trail"}]


def test_a_high_before_the_buy_does_not_count(tmp_path):
    quarters = [m15(2, "09:15", 100, 140, 80, 100), m15(2, "09:30", 100, 102, 99, 101)]
    world = World(tmp_path, candles((99, 140, 80, 101), m15_=quarters), at(2, "14:00"))
    world.round(match(hhmm="09:30"))
    world.go(at(3, "08:00"))
    row = world.port()["TEST"]
    assert row["highest"] == "102.00, 05 Aug 2025" and row["status"] == "HOLD"


def test_the_buy_day_counts_only_prices_after_the_buy(tmp_path):
    world = World(tmp_path, candles(100), at(2, "10:00"))
    after = [m15(2, "09:30", 100, 103, 98, 101)]
    world.round(match(hhmm="09:30"), intraday=[m15(2, "09:15", 100, 140, 80, 100), *after])
    world.quote("TEST", 101, high=140, low=80, opened=99)  # the whole day, with what was before
    world.go()
    row = world.port()["TEST"]
    assert (row["highest"], row["status"]) == ("103.00, 05 Aug 2025", "HOLD")
    world.quote("TEST", 89, high=140, low=80, opened=99)
    world.go(at(2, "10:01"))
    world.quote("TEST", 101, high=140, low=80, opened=99)
    world.go(at(2, "10:02"))
    assert world.port()["TEST"]["status"] == "STOP TOUCHED TODAY, provisional"


def test_todays_official_candle(tmp_path):
    world = bought(tmp_path, 100, now=at(3, "15:45"))
    world.api.charts[("TEST", D1)].append(d1(3, 100, 101, 88, 89))
    world.restart()
    world.round()
    world.go(at(3, "16:05"))
    row = world.groups()["CLOSED"]["TEST"]
    assert row["exit"] == "stop, 06 Aug 2025"
    assert world.saved()["trades"]["TEST"]["closed"] == {}  # saved from the completed day only
    world.go(at(4, "08:00"))
    assert world.saved()["trades"]["TEST"]["closed"] == {}  # read again from 09:00
    world.go(at(4, "09:00"))
    assert world.saved()["trades"]["TEST"]["closed"]["Shorter hold"]["reason"] == "stop"


def test_todays_candle_from_the_quote(tmp_path):
    world = bought(tmp_path, 100, now=at(3, "08:00"))
    world.quote("TEST", 103, high=104, low=99, opened=100)
    world.go(at(3, "15:45"))
    row = world.port()["TEST"]
    assert (row["price"], row["price_text"], row["highest"]) == (
        "103.00", "LAST QUOTE of 06 Aug 2025, provisional, official close awaited",
        "104.00, 06 Aug 2025")
    assert row["status"] == "HOLD, provisional (live quote)"


# Keeping them


def without_times(saved):
    for trade in saved["trades"].values():
        del trade["saved_at"]
        del trade["diary"]  # it holds the times at which the app noticed something
    return saved


def test_five_days_closed_and_then_caught_up(tmp_path):
    bars = [100, (101, 122, 100.5, 118), (118, 126, 115, 125), (125, 127, 110, 112),
            (111, 112, 105, 106), (106, 108, 102, 103), (104, 105, 102, 103), (103, 104, 102, 103)]
    every = bought(tmp_path / "every", *bars[:1])
    idle = bought(tmp_path / "idle", *bars[:1])
    for number in range(1, len(bars)):
        for world in (every, idle):
            world.api.charts[("TEST", D1)].append(
                d1(2 + number, *bars[number]))
        every.now = at(3 + number, "08:00")
        every.round()
        every.go()
    idle.restart()
    idle.now = every.now
    idle.round()
    idle.go()
    assert idle.state() == every.state()
    assert without_times(idle.saved()) == without_times(every.saved())
    assert idle.groups()["CLOSED"] and idle.groups(1)["OPEN"]  # one hold sold, the other not


def test_a_restart_keeps_every_trade_and_adds_none_twice(tmp_path):
    world = bought(tmp_path, 100)
    first = world.saved()
    world.restart()
    world.round(match(price="105", stop="94.5"))  # a later scan sees another price
    world.go()
    assert world.saved()["trades"] == first["trades"]
    assert first["trades"]["TEST"]["buy_price"] == "100"
    assert list(world.port()) == ["TEST"]


@pytest.mark.parametrize("saved_at, origin", [
    (at(2, "14:00"), "LIVE"), (at(3, "09:00"), "REBUILT"), (at(8, "11:00"), "REBUILT")])
def test_live_only_on_the_buy_day(tmp_path, saved_at, origin):
    world = World(tmp_path, candles(100), saved_at)
    world.round(match())
    assert world.saved()["trades"]["TEST"]["origin"] == origin


@pytest.mark.parametrize("damage", [
    lambda path: path.write_text("nonsense", "utf-8"),
    lambda path: path.write_bytes(path.read_bytes()[:-3]),
    lambda path: history.save(path, {"version": 2, "trades": {}}),
    lambda path: history.save(path, {**history.load(path), "trades": {"TEST": {}}}),
])
def test_a_damaged_file_is_left_alone(tmp_path, damage):
    world = bought(tmp_path, 100)
    damage(world.path())
    before = world.path().read_bytes()
    world.restart()
    world.round(match(), match("OTHER"), match("LATE", breakout_day=12, n=8))
    world.now = at(8, "11:00")
    assert "is damaged or cannot be read" in world.paper.add(1, "LATE")
    world.go()
    state = world.state()
    assert state["holds"] == [] and state["error"].startswith(
        "ipo-breakout.json is damaged or cannot be read, so no paper trade is shown or saved.")
    assert world.path().read_bytes() == before


def test_a_save_that_fails(tmp_path, monkeypatch):
    world = World(tmp_path, candles(100), at(2, "14:00"))
    real = history.save

    def full(path, data):
        raise PermissionError("no")

    monkeypatch.setattr(history, "save", full)
    world.round(match())
    state = world.state()
    assert state["error"] == "The paper trades could not be saved (PermissionError)."
    assert state["holds"][0]["portfolio"]["rows"] == [] and not world.path().exists()
    monkeypatch.setattr(history, "save", real)
    world.round(match())
    assert world.state()["error"] is None and list(world.port()) == ["TEST"]


def test_without_live_data_and_without_exit_plans(monkeypatch):
    second = SimpleNamespace(NAME="Second")
    monkeypatch.setattr(report, "STRATEGIES", [ipo_breakout, second])
    made = Paper(None, lambda: NOW)
    made.after_round(inputs(), None)
    made.follow()
    made.refresh_quotes()
    first, other = made.state()
    assert first["status"] == paper.NEEDS_LIVE and first["holds"] == []
    assert made.add(1, "TEST") == paper.NEEDS_LIVE
    assert other["status"] == made.add(2, "TEST") == paper.NO_PLANS


# Adding


def test_a_main_window_signal_is_added_by_itself(tmp_path):
    world = World(tmp_path, candles(100), at(2, "11:00"))
    world.round(
        match(), match("LATE", breakout_day=11), match("SKIP", state=State.SKIPPED),
        match("WAIT", state=State.BREAKOUT_CLOSED), match("LOST", state=State.ENTRY_UNKNOWN))
    assert list(world.saved()["trades"]) == ["TEST"]
    waiting = world.groups()["WAITING"]
    assert {s: (row["status"], row["can_add"]) for s, row in waiting.items()} == {
        "LATE": ("LATE, NOT ADDED", True), "WAIT": ("WAITING FOR THE NEXT OPEN", False),
        "LOST": ("ENTRY PRICE UNKNOWN", False)}
    assert waiting["WAIT"]["bought"] == "expected 05 Aug 2025 09:15"
    assert waiting["LATE"]["shares"] == "1,000" and waiting["LATE"]["origin"] is None
    assert world.hold()["setups"]["totals"][0]["trades"] == "1"


def test_a_late_signal_only_with_add(tmp_path):
    late = match("LATE", breakout_day=11)
    world = World(tmp_path, candles(100, symbol="LATE"), at(2, "11:00"))
    world.round(late)
    assert world.paper.add(1, "NOPE") == "NOPE has no late signal that can be added."
    assert world.paper.add(1, "LATE") == ""
    assert world.paper.add(1, "LATE") == "LATE is already a paper trade."
    saved = world.saved()["trades"]["LATE"]
    assert (saved["origin"], saved["by_hand"], saved["buy_price"], saved["breakout_day"]) == (
        "LIVE", True, "100", 11)
    assert world.groups()["WAITING"] == {}
    assert world.groups()["OPEN"]["LATE"]["window"] == "LATE: weak for the shorter hold"


@pytest.mark.parametrize("now, status", [
    (at(2, "15:30"), "LATE, NOT ADDED"), (at(2, "15:31"), "NOT TAKEN"),
    (at(3, "09:20"), "NOT TAKEN")])
def test_no_add_after_the_buy_day(tmp_path, now, status):
    world = World(tmp_path, candles(100, symbol="LATE"), at(2, "11:00"))
    world.round(match("LATE", breakout_day=11))
    world.now = now
    row = world.groups()["WAITING"]["LATE"]
    assert (row["status"], row["can_add"]) == (status, now == at(2, "15:30"))
    reason = world.paper.add(1, "LATE")
    assert reason == ("" if now == at(2, "15:30") else
                      "LATE could be added only until the close of 05 Aug 2025.")


def test_no_add_of_a_main_window_signal_or_after_a_failed_scan(tmp_path):
    world = World(tmp_path, candles(100), at(2, "11:00"))
    assert world.paper.add(1, "TEST") == paper.LAST_FAILED  # no scan yet
    world.paper.after_round(world.inputs(), None)
    assert world.paper.add(1, "TEST") == paper.LAST_FAILED
    world.round(match("LATE", breakout_day=11))
    world.round(worked=False)
    assert world.paper.add(1, "LATE") == paper.LAST_FAILED
    row = world.groups()["WAITING"]["LATE"]  # the rows stay, without ADD
    assert row["can_add"] is False


def test_add_refuses_a_main_window_signal_that_is_not_saved_yet(tmp_path, monkeypatch):
    world = World(tmp_path, candles(100), at(2, "11:00"))
    real = history.save

    def full(path, data):
        raise OSError("full")

    monkeypatch.setattr(history, "save", full)
    world.round(match())
    monkeypatch.setattr(history, "save", real)
    assert world.paper.add(1, "TEST") == "TEST has no late signal that can be added."
    assert not world.path().exists()


def test_a_round_of_the_scan_sends_no_request(tmp_path):
    world = World(tmp_path, candles(100), at(2, "11:00"))
    world.round(match(), match("LATE", breakout_day=11))
    world.state()
    assert world.api.urls == []


def test_two_adds_at_the_same_moment(tmp_path):
    world = World(tmp_path, candles(100, symbol="LATE"), at(2, "11:00"))
    world.round(match("LATE", breakout_day=11))
    answers, start = [], threading.Barrier(2)

    def add():
        start.wait(5)
        answers.append(world.paper.add(1, "LATE"))

    threads = [threading.Thread(target=add) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(10)
    assert sorted(answers) == ["", "LATE is already a paper trade."]
    assert list(world.saved()["trades"]) == ["LATE"]


# A token that has ended


def test_an_ended_token_sells_nothing_and_marks_old_prices(tmp_path):
    world = bought(tmp_path, 100, (100, 110, 99, 105), now=at(4, "09:30"))
    world.quote("TEST", 104, high=106, low=103, opened=105)
    world.go()
    assert world.port()["TEST"]["price_text"] == "LIVE 09:30:00"
    refused = (403, json.dumps({"message": "no"}).encode())
    world.api.answers = [refused] * 50
    before = world.saved()
    world.go(at(4, "09:32"))
    row = world.port()["TEST"]
    assert (row["price_text"], row["price_old"], row["status"]) == (
        "PRICE OLD 09:30:00", True, "HOLD, PRICE OLD")
    assert "refused the access token" in world.state()["message"]
    assert TOKEN not in json.dumps(world.state())
    world.restart()
    world.go(at(7, "08:00"))  # no new candles can be had
    row = world.port()["TEST"]
    assert (row["price"], row["price_text"]) == ("105.00", "PRICE OLD, close of 06 Aug 2025")
    assert row["highest"] == "110.00, 06 Aug 2025"
    assert world.saved() == before


# Splits and bonuses


def rescale(api, symbol, ratio, after=None):
    """INDmoney multiplies old prices; with `after`, only the candles from that day on change."""
    for tf in (D1, M15, H1):
        api.charts[(symbol, tf)] = [
            c if after and c.start.date() < day(after) else replace(
                c, **{name: (getattr(c, name) * ratio).quantize(Decimal("0.01"))
                      for name in ("open", "high", "low", "close")})
            for c in api.charts.get((symbol, tf), [])
        ]


@pytest.mark.parametrize("ratio, shares, words", [
    (Decimal("0.5"), "2,000 of 2,000", "prices x 1/2, shares x 2"),
    (Decimal("0.2"), "5,000 of 5,000", "prices x 1/5, shares x 5"),
])
def test_a_split(tmp_path, ratio, shares, words):
    world = bought(tmp_path, 100, (100, 110, 99, 105))
    before = world.port()["TEST"]
    rescale(world.api, "TEST", ratio)
    world.api.charts[("TEST", D1)].append(d1(4, *[(105 * ratio)] * 4))
    world.go(at(5, "08:00"))
    row = world.port()["TEST"]
    assert row["shares"] == shares
    assert row["buy"] == f"{100 * ratio:,.2f}"
    assert row["highest"].startswith(f"{110 * ratio:,.2f}, ")
    assert row["stop"].startswith(f"{90 * ratio:,.2f} first stop")
    assert row["pnl"] == before["pnl"]
    assert any(words in note for note in row["notes"])
    saved = world.saved()["trades"]["TEST"]
    assert saved["buy_price"] == "100" and saved["shares"] == 1000
    assert world.groups()["OPEN"]["TEST"]["amount"] == "100,000.00"


def test_a_fraction_of_a_share_stays_in_the_value(tmp_path):
    world = bought(tmp_path, 99, (99, 105, 98, 102), price="99", stop="89.10")
    before = world.port()["TEST"]
    rescale(world.api, "TEST", Decimal(2) / 3)
    world.api.charts[("TEST", D1)].append(d1(4, 68, 68, 68, 68))
    world.go(at(5, "08:00"))
    row = world.port()["TEST"]
    assert row["shares"] == "1,515 of 1,515"  # 1010 x 3/2
    assert any("shares x 3/2" in note for note in row["notes"])
    assert row["pnl"] == before["pnl"]
    rescale(world.api, "TEST", Decimal("0.5"))  # 1010 x 3 = 3030, whole again
    world.api.charts[("TEST", D1)].append(d1(5, 34, 34, 34, 34))
    world.go(at(6, "08:00"))
    assert world.port()["TEST"]["pnl"] == before["pnl"]


def test_a_split_after_a_part_sale(tmp_path):
    world = bought(tmp_path, 100, (101, 130, 100.5, 128))
    before = world.port()["TEST"], world.port(1)["TEST"]
    rescale(world.api, "TEST", Decimal("0.2"))
    world.api.charts[("TEST", D1)].append(d1(4, 25.6, 25.6, 25.6, 25.6))
    world.go(at(5, "08:00"))
    after = world.port()["TEST"], world.port(1)["TEST"]
    for old, new in zip(before, after):
        assert (new["pnl"], new["booked"], new["open"]) == (old["pnl"], old["booked"], old["open"])
    assert after[1]["shares"] == "3,335 of 5,000"  # 667 x 5 of 1000 x 5
    assert after[1]["sales"] == ["06 Aug 2025: 1,665 shares at 25.00, +25%"]


@pytest.mark.parametrize("change", ["all", "one candle"])
def test_a_ratio_that_is_not_clean(tmp_path, change):
    world = bought(tmp_path, 100, (100, 110, 99, 105))
    if change == "all":
        rescale(world.api, "TEST", Decimal("0.8437"))
    else:
        world.api.charts[("TEST", D1)][0] = d1(2, 100, 101, 70, 100)
    before = world.saved()
    world.api.charts[("TEST", D1)].append(d1(4, 60, 61, 40, 45))  # would be a stop
    world.go(at(5, "08:00"))
    row = world.port()["TEST"]
    assert (row["status"], row["tone"], row["buy"], row["price"]) == (
        "CHECK PRICES", "warn", "100.00", "105.00")
    assert any("no clear split or bonus" in note for note in row["notes"])
    after = world.saved()
    assert after["trades"]["TEST"]["changed"] and after["trades"]["TEST"].pop("changed")
    before["trades"]["TEST"].pop("changed")
    assert row["pnl"] is None and after == before  # nothing else: no sale, no other scale
    assert dict(world.hold()["portfolio"]["totals"])["LEFT OUT (CHECK PRICES)"] == "1"
    assert world.hold()["setups"]["totals"][0]["pnl"] == "+0.00 (1 left out, CHECK PRICES)"


def test_the_candles_fit_again_after_a_check(tmp_path):
    world = bought(tmp_path, 100, (100, 110, 99, 105))
    good = list(world.api.charts[("TEST", D1)])
    rescale(world.api, "TEST", Decimal("0.8437"))
    world.go(at(5, "08:00"))
    world.api.charts[("TEST", D1)].append(d1(4, 84, 90, 80, 88))
    world.go(at(5, "08:00") + timedelta(minutes=1))
    world.go(at(5, "09:30"))
    assert world.port()["TEST"]["status"].startswith("CHECK PRICES")
    world.api.charts[("TEST", D1)] = good + [d1(4, 105, 106, 104, 105)]
    world.go(at(5, "11:00"))  # asked again an hour later
    assert not world.port()["TEST"]["status"].startswith("CHECK PRICES")


def test_a_split_before_the_first_witness(tmp_path):
    world = World(tmp_path, candles((50, 51, 49, 50)), at(2, "14:00"))
    world.round(match())  # bought at 100, and INDmoney has already halved the old prices
    world.go(at(3, "08:00"))
    row = world.port()["TEST"]
    assert (row["buy"], row["shares"], row["price"]) == ("50.00", "2,000 of 2,000", "50.00")
    assert any("prices x 1/2" in note for note in row["notes"])
    assert world.saved()["trades"]["TEST"]["factor"] == "1/2"


def test_a_jump_that_is_rescaled_three_days_later(tmp_path):
    world = bought(tmp_path, 100, (100, 101, 99, 100))
    world.api.charts[("TEST", D1)] += [d1(4, 50, 51, 49, 50), d1(5, 50, 51, 49, 50)]
    for n in (5, 6):
        world.go(at(n, "08:00"))
        row = world.port()["TEST"]
        assert (row["status"], row["price"]) == ("CHECK PRICES", "50.00"), n
        assert row["sales"] == [] and row["pnl"] is None
        assert world.saved()["trades"]["TEST"]["closed"] == {}
    rescale(world.api, "TEST", Decimal("0.5"))
    for c in (4, 5):
        world.api.charts[("TEST", D1)][c - 2] = d1(c, 50, 51, 49, 50)
    world.api.charts[("TEST", D1)].append(d1(6, 50, 51, 49, 50))
    world.go(at(7, "08:00"))
    row = world.port()["TEST"]
    assert (row["status"], row["buy"], row["shares"], row["pnl"]) == (
        "HOLD", "50.00", "2,000 of 2,000", "-500.00")


def test_a_jump_that_is_never_rescaled(tmp_path):
    bars = [100, 100] + [50] * 12
    world = bought(tmp_path, *bars[:2])
    world.api.charts[("TEST", D1)] += candles(*bars[2:], first=4)[("TEST", D1)]
    world.go(at(10, "08:00"))
    assert world.port()["TEST"]["status"] == "CHECK PRICES"
    world.go(at(16, "08:00"))
    row = world.groups()["CLOSED"]["TEST"]
    assert row["exit"] == "stop, 07 Aug 2025"
    assert row["notes"] == ["Price jumped -50% overnight on 07 Aug 2025. A split? Check it."]


# Quotes


def two(tmp_path, now=at(3, "11:00")):
    charts_ = candles(100) | candles(100, symbol="OTHER")
    world = World(tmp_path, charts_, at(2, "14:00"))
    world.round(match(), match("OTHER"))
    world.go(at(3, "09:00"))
    world.now = now
    return world


def quote_urls(world):
    return [url for url in world.api.urls if "quotes" in url]


def test_one_request_for_all_and_one_share_missing(tmp_path):
    world = two(tmp_path)
    world.quote("TEST", 104, opened=101)
    world.paper.refresh_quotes()
    assert len(quote_urls(world)) == 1 and "NSE_1%2CNSE_2" in quote_urls(world)[0]
    rows = world.port()
    assert rows["TEST"]["price_text"] == "LIVE 11:00:00" and rows["TEST"]["pnl"] == "+3,500.00"
    assert rows["OTHER"]["price_text"] == "PRICE OLD, close of 05 Aug 2025"
    assert rows["OTHER"]["status"] == "HOLD, PRICE OLD"
    world.now = at(3, "11:02")  # no refresh for two minutes
    assert world.port()["TEST"]["price_text"] == "PRICE OLD 11:00:00"


@pytest.mark.parametrize("now, holiday", [
    (at(3, "09:15"), False), (at(3, "15:31"), False), (at(3, "11:00"), True),
    (at(6, "08:00"), False)])
def test_no_quotes_outside_market_hours(tmp_path, now, holiday):
    world = two(tmp_path, now)
    if holiday:
        world.holidays, world.market_open = {day(3)}, False
        world.round()
    world.quote("TEST", 104)
    world.paper.refresh_quotes()
    assert quote_urls(world) == []


def test_after_the_close(tmp_path):
    world = two(tmp_path, at(3, "15:29"))
    world.quote("TEST", 104, opened=101)
    world.paper.refresh_quotes()
    for hhmm, text in (("15:40", "LAST PRICE 15:29:00, official close awaited"),
                       ("16:30", "PRICE OLD 15:29:00")):
        world.now = at(3, hhmm)
        assert world.port()["TEST"]["price_text"] == text
    assert world.port()["OTHER"]["price_text"] == "PRICE OLD, close of 05 Aug 2025"


def test_yesterdays_figures_are_not_used(tmp_path):
    world = two(tmp_path, at(3, "09:16"))
    world.quote("TEST", 100, high=101, low=99, opened=100)  # the candle of the day before
    world.paper.refresh_quotes()
    assert world.port()["TEST"]["price_text"] == "PRICE OLD, close of 05 Aug 2025"


@pytest.mark.parametrize("opened, prev", [(50, None), (100, 50)])
def test_a_quote_on_another_scale(tmp_path, opened, prev):
    world = two(tmp_path)
    world.quote("TEST", 50, high=51, low=49, opened=opened, prev=prev)
    before = world.saved()
    world.paper.refresh_quotes()
    row = world.port()["TEST"]
    status = "CHECK PRICES" if opened == 50 else "HOLD, PRICE OLD"
    assert (row["price"], row["price_old"], row["status"]) == ("100.00", True, status)
    assert any("different scales" in note for note in row["notes"])
    asked = len(world.api.urls)
    world.paper.follow()  # asked again
    assert len(world.api.urls) > asked
    asked = len(world.api.urls)
    world.paper.follow()
    assert len(world.api.urls) == asked and world.saved() == before


# Statuses


def test_every_status_and_their_order(tmp_path):
    flat = (100, 101, 99, 100)
    bars = {
        "HOLD": [flat, (101, 106, 100, 105)],
        "CHECK": [flat, (50, 51, 49, 50)],
        "SELL": [flat, (105, 110, 92, 93)],
        "STOP": [flat, (100, 101, 98, 100)],
        "BELOW": [flat, (105, 111, 104, 110)],
        "TARGET": [flat, (105, 115, 104, 112)],
        "NEAR": [flat, (100, 106, 95, 96)],
    }
    charts_ = {}
    for symbol, found in bars.items():
        charts_ |= candles(*found, symbol=symbol)
    world = World(tmp_path, charts_, at(2, "14:00"))
    world.round(*(match(symbol) for symbol in bars))
    world.go(at(4, "08:00"))
    world.now = at(4, "11:00")
    world.quote("HOLD", 105, high=106, low=104)
    world.quote("CHECK", 50, high=51, low=49)
    world.quote("SELL", 93, high=94, low=92)
    world.quote("STOP", 95, high=101, low=89, opened=100)
    world.quote("BELOW", 94, high=108, low=93, opened=108)
    world.quote("TARGET", 122, high=126, low=111, opened=112)
    world.quote("NEAR", 92, high=97, low=91, opened=96)
    world.paper.refresh_quotes()
    rows = world.hold()["portfolio"]["rows"]
    assert [(row["symbol"], row["status"], row["tone"]) for row in rows] == [
        ("CHECK", "CHECK PRICES", "warn"),
        ("SELL", "SELL AT NEXT OPEN: 15% trail, opened at 93.00, provisional", "warn"),
        ("STOP", "STOP TOUCHED TODAY, provisional", "warn"),
        ("BELOW", "BELOW TRAIL LEVEL, sold only if today's close is below 94.35", "wait"),
        ("TARGET", "TARGET TOUCHED TODAY, provisional", "signal"),
        ("NEAR", "NEAR trail level 2.11%, stop 2.22%", "wait"),
        ("HOLD", "HOLD", ""),
    ]
    assert rows[4]["highest"] == "126.00, 07 Aug 2025"  # with today's high


# Filling in the past


def filled(tmp_path, now=NOW, found=None, rows=("TEST,Test Ltd,2025-08-04,mainboard,112.4",),
           backtester=None):
    world = World(tmp_path, found or charts(), now, rows=rows, backtester=backtester)
    world.round()
    world.go()
    return world


def history_urls(world):
    return [url for url in world.api.urls if "historical" in url]


def test_the_past_trades_are_filled_in(tmp_path):
    world = filled(tmp_path)
    saved = world.saved()
    trade = saved["trades"]["TEST"]
    assert (trade["origin"], trade["by_hand"], trade["buy_at"], trade["buy_price"],
            trade["first_stop"], trade["shares"], trade["breakout_day"]) == (
        "REBUILT", False, "2025-08-05T09:30:00+05:30", "1006.00", "900.00", 99, 2)
    assert saved["filled_through"] == "2025-08-31" and saved["unfilled"] == []
    assert trade["witness"] and trade["closed"] == {}
    assert world.groups()["OPEN"]["TEST"]["origin"] == "REBUILT"
    assert world.hold()["setups"]["totals"][1]["trades"] == "0"  # LIVE ONLY
    assert world.state()["message"] == ""


def test_a_second_start_asks_for_nothing_again(tmp_path):
    world = filled(tmp_path)
    asked = len(history_urls(world))
    world.restart()
    world.round()
    world.go()
    assert len(history_urls(world)) == asked and list(world.port()) == ["TEST"]


def test_other_companies_are_looked_for_once_and_no_trade_is_changed(tmp_path, monkeypatch):
    rows = ("TEST,Test Ltd,2025-08-04,mainboard,112.4", "LOW,Low Ltd,2025-08-04,mainboard,3")
    found = charts() | charts("LOW")
    rule = paper.report.ipo_breakout
    with monkeypatch.context() as old:  # as saved while the QIB still decided
        old.setattr(rule, "is_excluded", lambda c: c.board == "sme" or c.qib <= 50)
        old.setattr(rule, "UNIVERSE", "")
        world = filled(tmp_path, found=found, rows=rows)
    saved = world.saved()
    del saved["universe"]  # a file from before had none
    assert list(saved["trades"]) == ["TEST"]
    saved["trades"]["TEST"] |= {"origin": "LIVE", "by_hand": True}
    history.save(world.path(), saved)
    before = world.saved()["trades"]["TEST"]

    world.restart()
    world.round()
    world.go()
    after = world.saved()
    assert sorted(after["trades"]) == ["LOW", "TEST"]
    assert after["trades"]["LOW"]["origin"] == "REBUILT"
    assert after["trades"]["TEST"] == before
    shown = world.groups()["OPEN"]
    assert (shown["LOW"]["qib"], shown["TEST"]["qib"]) == ("3.00x", "112.40x")

    asked = len(history_urls(world))
    world.restart()
    world.round()
    world.go()
    assert len(history_urls(world)) == asked


def test_a_short_pause_is_left_to_the_scan(tmp_path):
    world = filled(tmp_path)
    asked = len(history_urls(world))
    world.now = datetime(2025, 9, 10, 8, 0, tzinfo=IST)  # 7 trading days later
    world.round()
    assert world.saved()["filled_through"] == "2025-09-09" and len(history_urls(world)) == asked


def test_a_buy_during_a_long_closed_time_is_found(tmp_path):
    world = World(tmp_path, charts(), datetime(2025, 8, 4, 8, 0, tzinfo=IST))
    history.save(world.path(), {
        "version": 1, "filled_through": "2025-08-04", "unfilled": [], "trades": {}})
    world.file = history_file(tmp_path, "TEST,Test Ltd,2025-08-04,mainboard,112.4")
    world.restart()
    world.now = NOW
    world.round()
    world.go()
    assert world.saved()["trades"]["TEST"]["origin"] == "REBUILT"
    assert world.saved()["filled_through"] == "2025-08-31"


def test_companies_that_could_not_be_filled_in(tmp_path):
    rows = ("TEST,Test Ltd,2025-08-04,mainboard,112.4",
            "GONE,Gone Ltd,2025-08-04,mainboard,112.4")
    world = filled(tmp_path, rows=rows)
    assert world.saved()["unfilled"] == ["GONE"]
    assert world.state()["labels"][-1].endswith("may be missing: GONE.")
    world.go()
    world.restart()
    world.round()
    asked = len(world.api.urls)
    world.go()  # tried once at each start
    assert world.saved()["unfilled"] == ["GONE"]
    assert [url for url in world.api.urls[asked:] if "historical" in url] == []


def test_a_filling_in_that_fails_changes_nothing(tmp_path):
    world = World(tmp_path, charts(), NOW, rows=("TEST,Test Ltd,2025-08-04,mainboard,112.4",))
    world.api.answers = [(403, json.dumps({"message": "no"}).encode())] * 3
    world.round()
    world.paper.follow()
    assert not world.path().exists()
    assert world.state()["message"].startswith(
        "The past trades could not be filled in: INDmoney refused the access token")
    world.api.answers = []
    world.now = NOW + timedelta(minutes=14)
    world.paper.follow()
    assert not world.path().exists()
    world.now = NOW + timedelta(minutes=15)
    world.paper.follow()
    assert list(world.saved()["trades"]) == ["TEST"] and world.state()["message"] == ""


def test_no_filling_in_beside_a_backtest(tmp_path):
    tester = Backtester(tmp_path / "data", lambda: NOW, history_file(tmp_path))
    rows = ("TEST,Test Ltd,2025-08-04,mainboard,112.4",)
    with tester.borrow("A run.") as free:
        assert free
        world = filled(tmp_path, rows=rows, backtester=tester)
        assert not world.path().exists()
    world.go()
    assert list(world.saved()["trades"]) == ["TEST"]


def test_no_backtest_while_filling_in(tmp_path):
    tester = Backtester(tmp_path / "data", lambda: NOW, history_file(tmp_path))
    world = World(tmp_path, charts(), NOW, rows=("TEST,Test Ltd,2025-08-04,mainboard,112.4",),
                  backtester=tester)
    seen = []
    fetch = world.api

    def watched(url, token):
        if not seen:
            seen.append((tester.start(1, inputs()), tester.state(True)[0], world.state()))
        return fetch(url, token)

    watched.nse, watched.urls = fetch.nse, fetch.urls
    world.api = watched
    world.restart()
    world.round()
    world.paper.follow()
    reason, entry, state = seen[0]
    assert reason == entry["status"] == paper.FILLING and not entry["can_run"]
    assert state["message"].startswith("Filling in the past trades: 0 of 1 companies")
    assert tester.state(True)[0]["status"] != paper.FILLING


def test_filling_in_waits_for_a_live_scan(tmp_path, monkeypatch):
    limiter = Limiter()
    monkeypatch.setattr(indmoney, "LIMITER", limiter)
    world = World(tmp_path, charts(), NOW, rows=("TEST,Test Ltd,2025-08-04,mainboard,112.4",))
    world.round()
    with limiter.live_scan():
        worker = threading.Thread(target=world.paper.follow, daemon=True)
        worker.start()
        worker.join(0.3)
        assert worker.is_alive() and history_urls(world) == []
    worker.join(10)
    assert not worker.is_alive() and list(world.saved()["trades"]) == ["TEST"]


def test_a_finished_hold_is_saved_at_once(tmp_path):
    world = filled(tmp_path, found=charts(after=[d1(3, 1000, 1010, 880, 890)]))
    closed = world.saved()["trades"]["TEST"]["closed"]
    assert {name: c["reason"] for name, c in closed.items()} == {
        "Shorter hold": "stop", "Longer hold": "stop"}
    assert world.port() == {}


def test_open_trades_are_followed_long_after_day_60(tmp_path):
    """One request a day for each open trade, none for a finished one."""
    bars = [(100, 101, 99, 100)] * 80
    bars[10] = (100, 101, 88, 89)  # would stop it: left out below for the open one
    charts_ = candles(*([(100, 101, 99, 100)] * 80)) | candles(*bars, symbol="SOLD")
    for symbol in ("TEST", "SOLD"):
        charts_[(symbol, M15)] = [m15(2, "09:15", 100, 101, 99, 100)]
        charts_[(symbol, H1)] = [h1(2, "09:15", 100, 101, 99, 100)]
    world = World(tmp_path, charts_, at(2, "14:00"))
    world.round(match(), match("SOLD"))
    world.go(at(80, "08:00"))
    assert list(world.port()) == ["TEST"] and world.port()["TEST"]["days"] == "77"
    for n in (81, 82):
        asked = len(history_urls(world))
        world.go(at(n, "08:00"))
        world.go(at(n, "08:30"))
        new = history_urls(world)[asked:]
        assert len(new) == 1 and "1day" in new[0] and "NSE_1&" in new[0]
