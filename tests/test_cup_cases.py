"""CUP-AND-HANDLE.md section 11, one test for each row, in that order."""

from __future__ import annotations

import threading
from datetime import date, datetime

import pytest
from cup_helpers import (
    DONE, HANDLE, RIM, SIGNAL, FakeCandles, Short, World, bars, bonus, cup, make_store, market,
    narrow, number, quiet, rows, rows_of, setup, signal_today, snapshot, stocks, weekdays,
)

from scanner import history, indmoney
from scanner.cup import books, candles, files, jobs, ledger, nse
from scanner.cup import cup_handle_rules as R
from scanner.cup.app import Cup
from scanner.cup.feed import CupFeed
from scanner.indmoney import IndmoneyFeed, Limiter
from scanner.market import IST, Timeframe

END = date(2026, 6, 30)
RIM_CANDLE = (98.0, 101.0, 97.5, 100.0)


def line_of(version: str, candles: list[tuple]) -> R.Line:
    """The line of a rim at the first candle, 100."""
    o, h, low, c = (list(x) for x in zip(*candles))
    hi = [max(a, b) for a, b in zip(o, c)]
    lo = [min(a, b) for a, b in zip(o, c)]
    follow = R.final_line if version == "FINAL" else R.raw_line
    return follow(o, h, low, c, hi, lo, 0)


def falling(days: int, price: float = 85.0) -> list[tuple]:
    return [(price, price + 1, price - 1, price)] * days


def trades(candles: list[tuple], version: str = "FINAL") -> tuple[R.Market, list[R.Trade]]:
    m = market({"CUPCO": candles}, weekdays(len(candles), END))
    return m, [books.make(m, version, g) for g in books.signals(m, version, 0)]


def final(*after: tuple) -> R.Trade:
    return trades(setup(*after))[1][0]


def test_cup_not_complete_on_day_19():
    high = (95.0, 97.0, 94.0, 96.0)
    early = line_of("FINAL", [RIM_CANDLE, *falling(18), high])
    assert (early.state, early.done) == ("cup", -1)
    assert line_of("FINAL", [RIM_CANDLE, *falling(19), high]).done == 20


def test_body_above_the_line_drops_it():
    x = line_of("FINAL", [RIM_CANDLE, *falling(10), (99.0, 103.0, 98.0, 102.0)])
    assert (x.state, x.why) == ("dropped", "price went above the line before the cup was complete")


def test_no_signal_on_the_day_the_cup_completes():
    x = line_of("FINAL", [RIM_CANDLE, *falling(19), (95.0, 102.0, 94.0, 101.0)])
    assert (x.done, x.signal) == (20, -1)


def test_red_close_above_then_green_close_above():
    x = line_of("FINAL", [RIM_CANDLE, *falling(19), (95.0, 97.5, 94.0, 96.0),
                          (95.0, 96.0, 93.0, 94.0), (94.0, 96.0, 93.5, 95.0),
                          (103.0, 104.0, 100.5, 101.0), (101.5, 103.0, 101.0, 102.5)])
    assert x.ready >= 0 and x.signal == -1


@pytest.mark.parametrize("handle_days,passes", [(25, True), (26, False)])
def test_signal_on_handle_day_25_and_26(handle_days, passes):
    m = market({"CUPCO": setup()}, weekdays(SIGNAL + 1, END))
    s = m.stocks["CUPCO"]
    done = SIGNAL - handle_days
    x = R.Line(done - 40, 100.0, 78.0, "signal", SIGNAL, done=done, handle_low=93.0)
    bad = R.limits(s, x, SIGNAL, True)
    assert bad == ([] if passes else ["the handle is 26 trading days long, more than 25"])


def test_rejected_by_the_market_and_not_bought_when_it_recovers(tmp_path):
    candles = setup(*quiet(3))
    nifty = [10_000.0 + 10 * i for i in range(len(candles))]
    nifty[SIGNAL] = 5_000.0
    world = World(tmp_path, stocks(candles), SIGNAL, nifty=nifty)
    assert world.run(SIGNAL - 1) == 0
    assert world.run(SIGNAL) == 0
    crossed = rows_of(world.view("final-daily-live"), "JUST CROSSED")
    assert crossed[0]["STATUS"] == "REJECTED: Nifty 50 is not above its 200-day average"
    assert world.run(SIGNAL + 3) == 0
    assert world.book()["trades"] == {}
    assert [e["kind"] for e in world.events() if e["of"].startswith("FINAL")][-1] == "rejected"


@pytest.mark.parametrize("open_,buys", [(109.08, True), (109.09, False)])
def test_next_open_at_8_percent_above_the_signal_close(open_, buys):
    t = final((open_, open_ + 1, open_ - 1, open_))
    assert (t.buy >= 0) is buys
    assert t.why == ("" if buys else "opened more than 8% above the signal close")


def test_low_touches_the_stop_on_the_buy_day():
    t = final((101.5, 102.0, 90.0, 92.0))
    assert (t.sell, t.why) == (t.buy, "stop")
    assert t.sold == pytest.approx(.9 * 101.5)


def test_open_below_the_stop_on_a_later_day():
    t = final((101.5, 102.0, 100.0, 101.0), (80.0, 82.0, 79.0, 81.0))
    assert (t.sell, t.sold, t.why) == (t.buy + 1, 80.0, "stop")


def test_a_close_exactly_at_the_line_is_not_above_it():
    x = line_of("FINAL", [RIM_CANDLE, *falling(19), (95.0, 97.5, 94.0, 96.0),
                          (95.0, 96.0, 93.0, 94.0), (94.0, 96.0, 93.5, 95.0),
                          (95.0, 100.5, 94.0, 100.0)])
    assert x.ready >= 0 and x.signal == -1


@pytest.mark.parametrize("later,signals", [(7, True), (8, False)])
def test_raw_second_green_close_7_and_8_days_after_the_first(later, signals):
    green = (99.0, 102.0, 98.5, 101.0)
    wait = (96.0, 97.0, 94.0, 95.0)  # the handle: a low at or below 95
    x = line_of("RAW", [RIM_CANDLE, *falling(29, 75.0), (95.0, 98.0, 94.0, 96.0),
                        *[wait] * 4, green, *[wait] * (later - 1), green])
    assert (x.signal >= 0) is signals
    if not signals:  # it counts as a new first close
        assert (x.state, x.first) == ("first close", x.row)


def raw_after(*after: tuple) -> R.Trade:
    """A RAW signal at line 100 with target 122, then `after`."""
    candles = setup(*after)
    m = market({"CUPCO": candles}, weekdays(len(candles), END))
    x = R.Line(RIM, 100.0, 78.0, "signal", SIGNAL, done=DONE, handle_low=93.0, signal=SIGNAL)
    return R.raw_trade(R.Signal(m.stocks["CUPCO"], x, SIGNAL, [], m.frame))


def test_raw_a_low_exactly_at_1_01_x_line_buys():
    t = raw_after((103.0, 104.0, 101.0, 102.0))
    assert (t.buy, t.price) == (SIGNAL + 1, 101.0)


def test_raw_retest_and_target_on_the_same_day():
    t = raw_after((103.0, 123.0, 100.0, 102.0))
    assert (t.buy, t.sell) == (SIGNAL + 1, -1)


def test_raw_target_before_a_retest_runs_away():
    t = raw_after((103.0, 123.0, 102.0, 110.0), (101.0, 103.0, 99.0, 100.0))
    assert (t.buy, t.why) == (-1, "reached the target without a retest")


def test_raw_has_no_stop():
    t = raw_after((103.0, 104.0, 100.0, 101.0), (45.0, 46.0, 40.0, 40.4))
    assert (t.sell, t.stop) == (-1, 0.0)
    assert t.result() < -.6


def test_same_stock_two_lines_two_trades_one_place_in_the_account():
    candles = setup((101.5, 102.5, 100.0, 102.0), *quiet(2))
    m = market({"CUPCO": candles}, weekdays(len(candles), END))
    s = m.stocks["CUPCO"]
    records = {}
    for rim, line in ((RIM, 100.0), (RIM - 20, 97.0)):
        x = R.Line(rim, line, 78.0, "signal", SIGNAL, low_row=RIM + 15, done=DONE,
                   handle_low=93.0, signal=SIGNAL)
        t = R.final_trade(R.Signal(s, x, SIGNAL, [], m.frame))
        records[books.key_of(m, s, x)] = books.record(m, m, t, True, jobs.datetime(2026, 7, 1))
    account = books.new_book(m, "FINAL", jobs.datetime(2026, 7, 1), int(m.days[-1]))["account"]
    ledger.advance(account, m, records)
    assert len(records) == 2 and len(account["taken"]) == 1
    assert list(account["left"].values()) == ["already held"]


def test_a_1_to_1_bonus_while_held(tmp_path):
    before = setup((101.5, 103.0, 100.5, 102.0))
    after = [tuple(x / 2 for x in c) for c in quiet(2)]
    world = World(tmp_path, stocks(before + after), SIGNAL + 2)
    world.serve(SIGNAL + 2, [bonus("CUPCO", world.days[SIGNAL + 2])])
    assert world.run(SIGNAL + 1) == 0
    held = world.trade()
    assert world.run(SIGNAL + 2) == 0
    now = world.trade()
    shares = held["shares"]
    assert (now["price"], now["stop"]) == (held["price"] / 2, held["stop"] / 2)
    assert (now["shares"], now["line"]) == (2 * shares, held["line"] / 2)
    assert now["shares"] * now["price"] == pytest.approx(shares * held["price"])
    assert list(world.book()["account"]["held"].values()) == [2 * shares]
    assert now["check"] == now["split_check"] == ""
    assert now["notes"] == [
        f"Split or bonus on {world.days[SIGNAL + 2]:%d %b %Y}: prices x 0.5, shares x 2."]
    assert "split" in [e["kind"] for e in world.events()]
    assert world.state()["splits"][0]["why"] == "Bonus 1:1"


@pytest.mark.parametrize("on_time", [True, False])
def test_the_app_was_off_for_three_days(tmp_path, on_time):
    world = World(tmp_path, stocks(setup(*quiet(3))), SIGNAL)
    assert world.run(SIGNAL - 1) == 0
    if on_time:
        assert world.run(SIGNAL) == 0
    assert world.run(SIGNAL + 2) == 0
    assert world.state()["days_through"] == int(f"{world.days[SIGNAL + 2]:%Y%m%d}")
    assert world.trade()["mark"] == ("LIVE" if on_time else "REBUILT")


@pytest.mark.parametrize("kind,text", [
    ("price", "NSE's price file of {}"), ("index", "NSE's index file of {}"),
    ("actions", "NSE's list of splits and bonuses of {}"), ("symbols", "NSE's list of new symbols"),
])
def test_one_of_the_four_files_is_missing(tmp_path, kind, text):
    world = World(tmp_path, stocks(setup(*quiet(1))), SIGNAL)
    assert world.run(SIGNAL - 1) == 0
    before = snapshot(world.folder)
    day = world.days[SIGNAL]
    if kind == "symbols":
        world.nse.missing.add((max(world.nse.days), kind))
    else:
        world.nse.missing.add((day, kind))
    assert world.run(SIGNAL) == 0
    status = world.json("status.json")
    assert status["waiting"] == "EVENING UPDATE WAITING: " + text.format(f"{day:%d %b %Y}")
    after = snapshot(world.folder)
    after.pop("store.json"), before.pop("store.json")  # the weekend is now noted as closed
    assert after == before  # no price, book, view or event
    assert world.state()["days_through"] == int(f"{world.days[SIGNAL - 1]:%Y%m%d}")


def test_without_a_token_daily_works(tmp_path, monkeypatch):
    """The job asks only NSE, and sends nothing but its name."""
    sent = []

    class Answer:
        status = 404

        def read(self, most):
            return b""

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    monkeypatch.setattr(nse.indmoney._opener, "open",
                        lambda request, timeout: sent.append(request) or Answer())
    assert nse.get("https://nsearchives.nseindia.com/x") == (404, b"")
    assert sent[0].header_items() == [("User-agent", "candle-scanner/1.0")]
    world = World(tmp_path, stocks(setup()), SIGNAL)
    assert world.run(SIGNAL) == 0
    assert world.trade()["state"] == "waiting"


def app_of(folder, now: list, api: FakeCandles | None = None) -> Cup:
    """The app's service with the fake INDmoney, or with the real token reading."""
    make = CupFeed if api is None else (
        lambda found, at_, unknown: CupFeed(found, at_, fetch=api, token="t", unknown=unknown))
    return Cup(folder, lambda: now[0], set(), lambda *a: None, make, folder / "no-pack")


def short_world(tmp_path) -> Short:
    """A small market with 1-hour and 15-minute candles, after yesterday's evening."""
    world = Short(tmp_path, [signal_today()])
    assert world.run(RIM - 1) == 0
    return world


def todays_candles(world: Short) -> FakeCandles:
    return FakeCandles(list(world.stocks), {
        (n, "5minute"): rows(world.today, world.quarters(n, RIM)) for n in world.stocks})


def on(day: date, hhmmss: str) -> datetime:
    return datetime(day.year, day.month, day.day, *map(int, hhmmss.split(":")), tzinfo=IST)


def test_without_a_token_the_short_charts_keep_their_lists(tmp_path, monkeypatch):
    world = short_world(tmp_path)
    monkeypatch.setattr(indmoney.read_token, "__defaults__", (tmp_path / ".env",))
    kept = snapshot(world.folder)
    service = app_of(tmp_path, [on(world.today, "12:15:20")])
    assert service.fetch() is False
    state = service.state()
    assert state["message"].startswith(
        "5 MIN, 15 MIN and 1 HOUR wait for a new INDmoney token: no ")
    assert any("new INDmoney token" in p for p in state["problems"])
    assert state["charts"]["FINAL-QUARTER"]["upto"].endswith("15:30")  # of yesterday
    assert service.view("FINAL", "HOUR", "live")
    service.close()
    after = snapshot(world.folder)
    after.pop("app.lock")
    assert after == kept


def test_15_min_at_12_15_10_the_12_00_candle_is_not_final(tmp_path, monkeypatch):
    monkeypatch.setattr(indmoney, "SECONDS_BETWEEN_CALLS", 0.0)
    world = short_world(tmp_path)
    now = [on(world.today, "12:15:10")]
    service = app_of(tmp_path, now, todays_candles(world))
    while service.fetch():
        pass
    path = files.new_day(world.folder, number(world.today))
    assert files.read_json(path)["upto"] % 10000 == 1205
    now[0] = on(world.today, "12:15:20")  # 20 seconds after its end
    while service.fetch():
        pass
    assert files.read_json(path)["upto"] % 10000 == 1210
    service.close()


def test_1_hour_at_12_30_the_12_15_hour_is_still_running(tmp_path, monkeypatch):
    world = short_world(tmp_path)
    world.file(RIM, 13)  # up to the 12:15 candle
    seen = []

    real = candles.together

    def built(found, minutes):
        made = real(found, minutes)
        if minutes == 60:
            seen.append(made)
        return made

    monkeypatch.setattr(candles, "together", built)
    assert world.update(RIM, 12) == 0  # 12:30
    assert world.book("FINAL", "HOUR")["through"] % 10000 == 1115
    assert int(seen[0]["AAA"][0][-1]) % 10000 == 1215  # it was built, and left out


def test_final_1_hour_signal_on_the_15_15_candle(tmp_path):
    days = weekdays(320, END)
    daily = setup()[:RIM]
    rising = [(round(30 + 69 * (i + 1) / 320, 2),) * 4 for i in range(320)]
    rising = [(c[0], c[0] + .3, c[0] - .3, c[0]) for c in rising]
    lead = daily[-33:]  # so the signal is the last candle of a day
    hourly = lead + cup() + HANDLE + [(101.5, 102.0, 101.0, 101.8)] + quiet(6, 102.0)
    m = market({"CUPCO": rising}, days)
    assert (len(lead) + len(cup()) + len(HANDLE) - 1) % 7 == 6
    folder = tmp_path / "cup"
    make_store(folder, m, hour={"CUPCO": bars(days, hourly, 60)})
    now = jobs.datetime(2026, 6, 30, 20, 10, tzinfo=books.IST)
    assert jobs.evening(folder, lambda: now, get=lambda url: (404, b""),
                        pack=tmp_path / "no") == 0
    book = history.load(files.book(folder, "FINAL", "HOUR"))
    (trade,) = book["trades"].values()
    assert trade["signal"] % 10000 == 1515
    assert trade["buy"] % 10000 == 915 and trade["buy"] // 10000 > trade["signal"] // 10000
    assert trade["price"] == 101.5 and trade["stop"] == pytest.approx(.94 * 101.5)


def test_a_stock_in_the_top_20_percent_from_today_counts_from_tomorrow():
    days = weekdays(300, END)
    m = market({"CUPCO": setup()[:300]}, days)
    d = m.stocks["CUPCO"]
    d.s6[-2], d.s6[-1] = .10, .95  # it enters the top 20% with the last day
    q = R.intraday(m, R.HOUR, {"CUPCO": bars(days, quiet(14), 60)})
    assert list(q.stocks["CUPCO"].s6[-7:]) == [.10] * 7
    assert q.stocks["CUPCO"].s6[0] == d.s6[-3]


def test_a_cup_on_15_min_and_on_daily_in_the_same_stock(tmp_path):
    candles = setup((101.5, 102.5, 100.0, 102.0), *quiet(8))
    days = weekdays(len(candles), END)
    quarter = setup()[RIM - 40:RIM] + narrow(cup() + HANDLE) + narrow(quiet(3))
    world = World(tmp_path, stocks(candles), len(candles),
                  quarter={"CUPCO": bars(days, quarter, 15)})
    assert world.run(len(candles) - 1) == 0
    daily, short = world.trade("FINAL", "DAILY"), world.trade("FINAL", "QUARTER")
    assert daily["id"] == short["id"] == "CUPCO"
    assert daily["rim"] < 10**8 < short["rim"]


def test_candles_of_one_stock_missing_for_two_hours(tmp_path):
    world = short_world(tmp_path)
    world.file(RIM, 12, gaps={"AAA": range(3, 11)})
    assert world.update(RIM, 11) == 0
    assert world.json("status.json")["update_problems"] == [
        "Today's list of splits could not be read.",
        "1 stock(s) are left out of the 1 HOUR and 15 MIN lists: AAA (candles are missing "
        "from 10:00)."]
    assert world.trade("FINAL", "QUARTER")["state"] == "open"  # all others work
    world.file(RIM, 13)  # they are there now
    assert world.update(RIM, 12) == 0
    assert world.json("status.json")["update_problems"] == [
        "Today's list of splits could not be read."]


def test_an_ipo_scan_goes_first_while_candles_are_fetched(tmp_path, monkeypatch):
    monkeypatch.setattr(indmoney, "LIMITER", Limiter())
    monkeypatch.setattr(indmoney, "SECONDS_BETWEEN_CALLS", 0.0)
    api = FakeCandles(["AAA"])
    now = on(END, "10:00:00")
    chart = CupFeed(tmp_path / "cup", now, fetch=api, token="t")
    ipo = IndmoneyFeed(tmp_path, now, fetch=api, token="t")
    found = {}
    with indmoney.LIMITER.live_scan():
        round_ = threading.Thread(target=lambda: found.update(chart.batch(
            Timeframe.M15, ["AAA"], on(END, "00:00:00"), now)), daemon=True)
        round_.start()
        ipo._get("/market/quotes/full", **{"scrip-codes": "NSE_1"})
        round_.join(0.1)
        assert round_.is_alive() and len(api.urls) == 1 and "quotes" in api.urls[0]
    round_.join(5)
    assert found == {"AAA": []} and len(api.urls) > 1


def test_two_starts_of_the_app_at_once_and_a_restart(tmp_path):
    world = short_world(tmp_path)
    before = snapshot(world.folder)
    now = [on(world.today, "09:00:00")]
    first = app_of(tmp_path, now, FakeCandles([]))
    second = app_of(tmp_path, now, FakeCandles([]))
    assert (first.read_only, second.read_only) == (False, True)
    first.close(), second.close()
    third = app_of(tmp_path, now, FakeCandles([]))
    assert not third.read_only
    third.close()
    after = snapshot(world.folder)
    after.pop("app.lock")
    assert after == before


def test_a_restart_and_two_starts_at_once(tmp_path, capsys):
    world = World(tmp_path, stocks(setup(*quiet(2))), SIGNAL)
    assert world.run(SIGNAL + 1) == 0
    before = snapshot(world.folder)
    assert world.run(SIGNAL + 1, "20:30") == 0  # a restart
    assert snapshot(world.folder) == before
    world.run(SIGNAL + 1)
    status = (world.folder / "status.json").read_bytes()
    with files.lock(world.folder / "work.lock"):  # another job is at work
        assert world.run(SIGNAL + 2) == jobs.BUSY
    assert "Another cup and handle job is running." in capsys.readouterr().out
    assert snapshot(world.folder) == before
    assert (world.folder / "status.json").read_bytes() == status
