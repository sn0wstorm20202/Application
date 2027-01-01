"""The app's own jobs on the real price pack give the results of `expected`.

One shared run: the setup and the evening job before 31 December is added, as the version before
5 MIN did it, the daily backtest, the evening job of 31 December, which adds 5 MIN, and the
backtest of all eight books.
"""

from __future__ import annotations

import csv
import json
import shutil
from datetime import datetime

import numpy as np
import pytest
from cup_helpers import PACK, needs_pack, rows_of

from scanner import history
from scanner.cup import backtest, books, files, jobs, ledger, store
from scanner.cup import cup_handle_rules as R
from scanner.feed import load_holidays
from scanner.market import IST

pytestmark = needs_pack
ROOT = jobs.Path(__file__).resolve().parent.parent
BOOKS = [(v, c) for c in files.CHARTS for v in files.VERSIONS]
BEFORE = [(v, c) for v, c in BOOKS if c != "FIVE"]  # the books of the version before 5 MIN
SLUG = {"DAILY": "2012-2026", "HOUR": "1-hour", "QUARTER": "15-min", "FIVE": "5-min"}


def expected(name: str) -> list[list[str]]:
    with open(PACK / "expected" / name, newline="", encoding="utf-8") as file:
        return list(csv.reader(file))[1:]


def figures() -> dict:
    return json.loads((PACK / "expected" / "figures.json").read_text(encoding="utf-8"))


def read(folder, name: str) -> dict:
    return json.loads((folder / name).read_text(encoding="utf-8"))


def live_views(folder, books_=BOOKS) -> dict:
    return {(v, c): read(folder, f"views/{files.slug(v, c)}-live.json") for v, c in books_}


def of_hour_and_quarter(folder) -> dict:
    """The bytes of the books and views of 1 HOUR and 15 MIN."""
    return {p.name: p.read_bytes() for part in ("books", "views") for p in (folder / part).iterdir()
            if "-hour" in p.name or "-quarter" in p.name}


def no_internet(url: str):
    raise AssertionError(f"asked for {url}")


@pytest.fixture(scope="session")
def app(tmp_path_factory):
    folder = tmp_path_factory.mktemp("cup-pack") / "cup"
    holidays = load_holidays(ROOT / "nse_holidays.csv")[0]
    found = {"folder": folder, "ledger": {}}
    patch = pytest.MonkeyPatch()
    market = {}
    one_book, advance, run = jobs._one_book, ledger.advance, backtest.run

    def seen(run_, daily, q, version, chart, *rest):
        market.update(q=q, version=version, chart=chart)
        one_book(run_, daily, q, version, chart, *rest)

    def against_r(account, q, records):
        """The first filling-in: R.account() of R's own trades on the same market."""
        advance(account, q, records)
        version, chart = market["version"], market["chart"]
        start = 20260101 if chart == "DAILY" else 202601010000 if chart == "HOUR" else 0
        p0 = int(np.searchsorted(q.days, start))
        trades = [books.make(q, version, g)
                  for g in books.signals(q, version, books.first_position(q))]
        paper = [t for t in trades if t.buy >= 0 and t.stock.day[t.buy] >= p0]
        curve, taken, left = R.account(q, paper, p0)
        keys = [books.key_of(q, t.stock, t.line) for t in paper]
        found["ledger"][(version, chart)] = (
            (dict(account["taken"]), dict(account["left"]), round(account["value"], 2)),
            ({keys[k]: n for k, n in taken.items()}, {keys[k]: w for k, w in left.items()},
             round(float(curve[-1]), 2)))

    def kept(*args, **kwargs):
        results = run(*args, **kwargs)
        found["results"] = results
        return results

    def evening(hour: int, minute: int) -> None:
        now = datetime(2026, 12, 31, hour, minute, tzinfo=IST)
        assert jobs.evening(folder, lambda: now, get=no_internet, pack=PACK,
                            holidays=holidays) == 0

    def run_backtest(charts) -> None:
        now = datetime(2027, 1, 1, 20, 15, tzinfo=IST)
        assert jobs.backtest(folder, lambda: now, charts) == 0

    try:
        patch.setattr(jobs, "_one_book", seen)
        patch.setattr(ledger, "advance", against_r)
        patch.setattr(backtest, "run", kept)
        # 31 December, 10:00: NSE's files of the day are not asked for before 18:00. The pack
        # has no 5-minute folder for this job: an installation of the version before.
        with pytest.MonkeyPatch.context() as before:
            before.setitem(store.CANDLE_FOLDERS, "five", "not-there")
            evening(10, 0)
        patch.setattr(ledger, "advance", advance)
        found["state_30"] = history.load(files.store(folder))
        found["books_30"] = {(v, c): history.load(files.book(folder, v, c)) for v, c in BEFORE}
        found["live_30"] = live_views(folder, BEFORE)
        found["short_30"] = of_hour_and_quarter(folder)
        run_backtest(("DAILY",))
        found["results_30"] = found["results"]
        for version in files.VERSIONS:
            name = f"views/{files.slug(version, 'DAILY')}-backtest.csv"
            shutil.copyfile(folder / name, folder.parent / f"{version}-30.csv")
        patch.setattr(ledger, "advance", lambda account, q, records: (
            against_r if market["chart"] == "FIVE" else advance)(account, q, records))
        evening(20, 10)
        patch.setattr(ledger, "advance", advance)
        found["state_31"] = history.load(files.store(folder))
        found["short_31"] = of_hour_and_quarter(folder)
        found["books_five"] = {v: history.load(files.book(folder, v, "FIVE"))
                               for v in files.VERSIONS}
        found["live_31"] = live_views(folder)
        run_backtest(files.CHARTS)
        found["results_31"] = found["results"]
    finally:
        patch.undo()
    return found


@pytest.mark.parametrize("name,path", [
    ("CUP-AND-HANDLE.md", "CUP-AND-HANDLE.md"),
    ("cup_handle_rules.py", "scanner/cup/cup_handle_rules.py"),
    ("5-MINUTE.md", "5-MINUTE.md"),
    ("five_minute.py", "scanner/cup/five_minute.py"),
])
def test_the_copies_are_the_packs_byte_for_byte(name, path):
    assert (ROOT / path).read_bytes() == (PACK / name).read_bytes()


def test_the_setup_has_the_price_history_up_to_30_december(app):
    state = app["state_30"]
    assert (state["days_through"], state["candles_through"]) == (20261230, 20261231)
    assert (app["state_31"]["days_through"], app["state_31"]["splits"]) == (20261231, [])


def paper_rows(book: dict) -> list[list[str]]:
    out = []
    for key, r in book["trades"].items():
        if r["buy"] is None:
            continue
        price = r["sold"] if r["state"] == "closed" else r["last"]
        out.append([
            r["symbol"], r["signal"], f"{r['line']:.2f}", f"{r['cup_low']:.2f}",
            f"{r['handle_low']:.2f}", r["buy"], f"{r['price']:.2f}",
            f"{r['stop']:.2f}" if r["stop"] else "",
            f"{r['target']:.2f}" if r["target"] else "", r["sell"] or "", f"{price:.2f}",
            r["why"] or "open", f"{(price / r['price'] - 1 - R.COST) * 100:.2f}", r["held"],
            book["account"]["taken"].get(key, "")])
    return [[str(x) for x in row] for row in out]


@pytest.mark.parametrize("version", files.VERSIONS)
def test_the_paper_trades_of_30_december(app, version):
    want = expected(f"{version.lower()}-paper-from-1-jan-2026.csv")
    have = paper_rows(app["books_30"][(version, "DAILY")])
    assert sorted(have) == sorted(want)


def test_the_first_filling_in_is_all_rebuilt(app):
    marks = {r["mark"] for book in app["books_30"].values() for r in book["trades"].values()}
    assert marks == {"REBUILT"}


def number(text: str) -> float:
    return float(text.replace(",", ""))


def watch_list(view: dict) -> list[tuple]:
    out = []
    unit = "DAYS" if view["chart"] == "DAILY" else "CANDLES"
    for group in ("FIRST GREEN CLOSE", "NEAR THE LINE", "RADAR"):
        if group == "FIRST GREEN CLOSE" and view["version"] == "FINAL":
            continue
        for row in rows_of(view, group):
            percent, side = row["TO THE LINE"].split("% ")
            out.append((
                group, row["SYMBOL"], number(row["CLOSE"]), number(row["LINE"]),
                float(percent) if side == "below" else -float(percent), number(row["CUP LOW"]),
                number(row["HANDLE LOW"]),
                number(row["TARGET"]) if "TARGET" in row else None,
                int(number(row[f"{unit} IN CUP"])), int(number(row[f"{unit} IN HANDLE"])),
                int(number(row[f"{unit} LEFT"]))))
    return out


def wanted_list(version: str, tag: str) -> list[tuple]:
    return [(g, s, float(close), float(line), float(away), float(low), float(handle),
             float(target) if version == "RAW" else None, int(cup), int(in_handle), int(left))
            for g, s, close, line, away, low, handle, target, cup, in_handle, left
            in expected(f"{version.lower()}-watch-list-{tag}.csv")]


def crossed(view: dict) -> list[tuple]:
    out = []
    for row in rows_of(view, "JUST CROSSED"):
        parts = row["SIGNAL ON"].split()
        day = datetime.strptime(" ".join(parts), "%d %b %Y" if len(parts) == 3
                                else "%d %b %Y %H:%M")
        status = row["STATUS"]
        out.append((row["SYMBOL"], f"{day:%Y%m%d}" if len(parts) == 3 else f"{day:%Y%m%d%H%M}",
                    number(row["LINE"]),
                    status[len("REJECTED: "):] if status.startswith("REJECTED: ") else "passed"))
    return out


def wanted_crossed(name: str) -> list[tuple]:
    return [(s, day, float(line), failed) for s, day, line, failed in expected(name)]


@pytest.mark.parametrize("tag,when", [("30-dec-2026", "live_30"), ("31-dec-2026", "live_31")])
@pytest.mark.parametrize("version", files.VERSIONS)
def test_the_daily_watch_lists(app, version, tag, when):
    assert watch_list(app[when][(version, "DAILY")]) == wanted_list(version, tag)


@pytest.mark.parametrize("tag,when", [("30-dec-2026", "live_30"), ("31-dec-2026", "live_31")])
def test_the_daily_just_crossed(app, tag, when):
    assert crossed(app[when][("FINAL", "DAILY")]) == wanted_crossed(
        f"final-signals-10-days-{tag}.csv")


@pytest.mark.parametrize("chart", ["HOUR", "QUARTER"])
@pytest.mark.parametrize("version", files.VERSIONS)
def test_the_short_watch_lists_at_the_close(app, version, chart):
    tag = f"{SLUG[chart]}-31-dec-2026-close"
    assert watch_list(app["live_31"][(version, chart)]) == wanted_list(version, tag)


@pytest.mark.parametrize("chart", ["HOUR", "QUARTER"])
def test_the_short_just_crossed_at_the_close(app, chart):
    assert crossed(app["live_31"][("FINAL", chart)]) == wanted_crossed(
        f"final-signals-just-crossed-{SLUG[chart]}-31-dec-2026-close.csv")


def test_the_heads_name_both_nifty_figures(app):
    head = app["live_31"][("FINAL", "DAILY")]["head"]
    want = figures()["after_31_dec"]
    assert f"NIFTY 50 {want['nifty50']:,.2f}" in head
    assert f"200-DAY AVERAGE {want['nifty50_200_day_average']:,.2f}" in head
    assert want["rescaled"] == 0


def csv_rows(path) -> list[list[str]]:
    with open(path, newline="", encoding="utf-8") as file:
        rows = list(csv.reader(file))
    assert rows[0] == backtest.HEAD
    return rows[1:]


@pytest.mark.parametrize("version", files.VERSIONS)
def test_the_daily_backtest_file_up_to_30_december(app, version):
    have = csv_rows(app["folder"].parent / f"{version}-30.csv")
    assert sorted(have) == sorted(expected(f"{version.lower()}-trades-2012-2026.csv"))


@pytest.mark.parametrize("chart", ["HOUR", "QUARTER"])
@pytest.mark.parametrize("version", files.VERSIONS)
def test_the_short_backtest_files(app, version, chart):
    have = csv_rows(files.view(app["folder"], version, chart, "backtest.csv"))
    assert sorted(have) == sorted(expected(f"{version.lower()}-trades-{SLUG[chart]}.csv"))


def rounded(values: dict) -> dict:
    return {k: ({str(y): [round(float(z), 4) for z in w] for y, w in x.items()}
                if k == "years" else round(float(x), 4)) for k, x in values.items()}


@pytest.mark.parametrize("version", files.VERSIONS)
def test_the_daily_figures(app, version):
    got, want = app["results_30"][(version, "DAILY")], figures()[version]
    assert rounded(got["figures"]) == want["all_trades"]
    assert rounded(got["account"]) == want["eight_stock_account"]
    assert (got["signals"], got["waiting"], got["never"]) == (
        want["signals"], want["waiting_for_a_buy"], want["never_bought"])
    account = app["books_30"][(version, "DAILY")]["account"]
    assert round(account["value"], 2) == want["account_from_1_jan_2026"]


@pytest.mark.parametrize("chart", ["HOUR", "QUARTER"])
@pytest.mark.parametrize("version", files.VERSIONS)
def test_the_short_figures(app, version, chart):
    got, want = app["results_31"][(version, chart)], figures()[SLUG[chart]][version]
    assert rounded(got["figures"]) == want["all_trades"]
    assert rounded(got["account"]) == want["eight_stock_account"]
    assert (got["signals"], got["waiting"], got["never"]) == (
        want["signals"], want["waiting_for_a_buy"], want["never_bought"])
    book = app["books_30"][(version, chart)]
    assert sum(r["buy"] is not None for r in book["trades"].values()) == want["paper_trades"]
    assert round(book["account"]["value"], 2) == want["paper_account"]


@pytest.mark.parametrize("version,chart", BOOKS)
def test_the_ledger_equals_r_account(app, version, chart):
    ours, theirs = app["ledger"][(version, chart)]
    assert ours == theirs


# ---------------------------------------------------------------- 5 MIN, added by the upgrade


def five_figures() -> dict:
    return json.loads((PACK / "expected" / "figures-5-min.json").read_text(encoding="utf-8"))


def test_the_upgrade_adds_5_min_and_leaves_hour_and_quarter_byte_for_byte(app):
    assert app["state_30"]["five"] is None
    assert app["state_31"]["five"] == "five-00001" and app["state_31"]["five_ready"]
    assert app["short_31"] == app["short_30"] and len(app["short_30"]) > 20


@pytest.mark.parametrize("version", files.VERSIONS)
def test_the_5_min_lists_at_the_close(app, version):
    tag = "5-min-31-dec-2026-close"
    view = app["live_31"][(version, "FIVE")]
    assert watch_list(view) == wanted_list(version, tag)
    counts = {}
    for row in watch_list(view):
        counts[row[0]] = counts.get(row[0], 0) + 1
    assert counts == five_figures()["lists"]["5-min-31-dec-2026-close"][version]


def test_the_5_min_just_crossed_at_the_close(app):
    assert crossed(app["live_31"][("FINAL", "FIVE")]) == wanted_crossed(
        "final-signals-just-crossed-5-min-31-dec-2026-close.csv")


@pytest.mark.parametrize("version,trades", [("RAW", 2635), ("FINAL", 22)])
def test_the_5_min_backtest_files(app, version, trades):
    have = csv_rows(files.view(app["folder"], version, "FIVE", "backtest.csv"))
    assert len(have) == trades
    assert sorted(have) == sorted(expected(f"{version.lower()}-trades-5-min.csv"))


@pytest.mark.parametrize("version", files.VERSIONS)
def test_the_5_min_figures_and_book(app, version):
    got, want = app["results_31"][(version, "FIVE")], five_figures()[version]
    assert rounded(got["figures"]) == want["all_trades"]
    assert rounded(got["account"]) == want["eight_stock_account"]
    assert (got["signals"], got["waiting"], got["never"]) == (
        want["signals"], want["waiting_for_a_buy"], want["never_bought"])
    book = app["books_five"][version]
    assert {r["mark"] for r in book["trades"].values()} == {"REBUILT"}
    assert sum(r["buy"] is not None for r in book["trades"].values()) == want["all_trades"]["trades"]
    assert round(book["account"]["value"], 2) == want["paper_account"]
