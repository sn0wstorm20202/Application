"""The paper trades on the server and on the page."""

import json
import shutil
import subprocess
import threading
from pathlib import Path

import pytest

from helpers import at
from scanner import __main__ as cli
from scanner import report, web
from scanner.paper import Paper
from test_backtest import inputs
from test_backtest_web import ask
from test_indmoney import TOKEN
from test_paper import World, candles, match, no_waiting  # noqa: F401
from test_web import serve  # noqa: F401  (a fixture)

LATE = match("LATE", breakout_day=11)
ADD = "/api/paper/1/add/LATE"


def monitor(world, *matches, worked=True):
    def take(found):
        if not worked:
            raise ValueError("no")
        return report.Scan(world.now, None, list(matches), [], True, "")

    made = web.Monitor(
        inputs, take, "INDMONEY DATA", 60, set(), lambda: world.now, lambda: world.now,
        None, world.paper)
    made.run_round()
    return made


def late_world(tmp_path, now=at(2, "11:00")):
    return World(tmp_path, candles(100, symbol="LATE"), now)


def post(server, path=ADD, **changes):
    changes.setdefault("X_Scanner", "add")
    response, answer = ask(server, path, **changes)
    return response.status, answer


def test_a_round_of_the_scan_adds_the_signals(tmp_path):
    world = World(tmp_path, candles(100), at(2, "11:00"))
    made = monitor(world, match(), LATE)
    state = made.state()
    assert [row["symbol"] for row in state["papers"][0]["holds"][0]["portfolio"]["rows"]] == [
        "TEST"]
    assert state["papers"][0]["number"] == 1
    assert TOKEN not in json.dumps(state)


def test_adding_over_the_server(tmp_path, serve):  # noqa: F811
    world = late_world(tmp_path)
    made = monitor(world, LATE, match("M&M", breakout_day=12))
    server = serve(made)
    port = server.server_port
    for changes, status in (
        (dict(Host="evil.example"), 403), (dict(Origin=None), 403), (dict(Origin="null"), 403),
        (dict(Origin="http://evil.example"), 403),
        (dict(Origin=f"https://127.0.0.1:{port}"), 403),
        (dict(Origin=[f"http://127.0.0.1:{port}"] * 2), 403), (dict(X_Scanner=None), 403),
        (dict(X_Scanner="run"), 403),
        (dict(Content_Length="1"), 400), (dict(Transfer_Encoding="chunked"), 400),
    ):
        assert post(server, **changes)[0] == status, changes
    name = f"evil.example:{port}"  # a web site whose name leads to 127.0.0.1
    assert post(server, Host=name, Origin=f"http://{name}")[0] == 403
    for path in ("/api/paper/2/add/LATE", "/api/paper/0/add/LATE", "/api/paper/1/add/late",
                 "/api/paper/1/add/%3Cb%3E", "/api/paper/1/add/" + "A" * 21):
        assert post(server, path)[0] == 404, path
    for path in ("/api/paper/1/add/LATE?x=1", "/api/paper/1/add/", "/api/paper/1/add/A/B"):
        assert post(server, path)[0] == 501, path
    assert post(server, "/api/backtest/1")[0] == 403  # "add" does not start a backtest
    assert post(server, method="GET")[0] == 404
    assert not world.path().exists() or "LATE" not in world.saved()["trades"]

    status, answer = post(server, "/api/paper/1/add/NOPE")
    assert (status, json.loads(answer)) == (
        409, {"message": "NOPE has no late signal that can be added."})
    status, answer = post(server, "/api/paper/1/add/M%26M", Content_Length="0")
    assert (status, json.loads(answer)) == (200, {"message": ""})
    assert post(server)[0] == 200
    status, answer = post(server)
    assert (status, json.loads(answer)["message"]) == (409, "LATE is already a paper trade.")
    assert sorted(world.saved()["trades"]) == ["LATE", "M&M"]


def test_no_add_after_the_close_or_a_failed_scan(tmp_path, serve):  # noqa: F811
    world = late_world(tmp_path)
    made = monitor(world, LATE)
    server = serve(made)
    world.now = at(2, "15:31")
    status, answer = post(server)
    assert status == 409 and "only until the close" in json.loads(answer)["message"]
    world.now = at(2, "11:00")
    failed = serve(monitor(world, worked=False))
    status, answer = post(failed)
    assert status == 409 and "last scan did not work" in json.loads(answer)["message"]
    status, answer = post(server, "/api/paper/1/add/TEST")
    assert status == 409


def test_a_fault_in_the_paper_trades_never_hides_the_scan(tmp_path, monkeypatch):
    world = late_world(tmp_path)
    made = monitor(world, LATE)
    monkeypatch.setattr(world.paper, "state", lambda: 1 / 0)
    state = made.state()
    assert state["scan"]["status"] == "ok"
    assert state["papers"][0]["holds"] == [] and "ZeroDivisionError" in state["papers"][0]["error"]


def test_sample_mode_has_no_paper_trades():
    args = cli.parse_args(["--sample", "--web"])
    made = web.Monitor(
        lambda: cli.read_inputs(args, cli.SAMPLE_NOW),
        lambda found: cli.take_scan(cli.make_feed(args, cli.SAMPLE_NOW), found, cli.SAMPLE_NOW),
        "SAMPLE DATA", 60, set(), lambda: cli.SAMPLE_NOW, lambda: cli.SAMPLE_NOW)
    made.run_round()
    assert made.state()["papers"][0]["status"].startswith("Paper trades need live INDmoney data.")
    assert made.add_paper(1, "SIGNAL").startswith("Paper trades need")


# The page


def page(state, **paper):
    result = subprocess.run(
        [shutil.which("node"), str(Path(__file__).with_name("page_harness.js")),
         str(web.PAGE_DIR / "terminal.js")],
        input=json.dumps({**state, "paper": paper}), capture_output=True, text=True, timeout=30,
        encoding="utf-8")
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def two_states(tmp_path):
    """One open and one finished trade and two late signals; then the same with a new price."""
    charts_ = candles(100, (101, 130, 100.5, 128)) | candles(100, (90, 91, 80, 85), symbol="SOLD")
    world = World(tmp_path, charts_, at(2, "14:00"))
    lates = [match("LATE", n=4, breakout_day=11), match("MORE", n=4, breakout_day=12)]
    world.round(match(), match("SOLD"))
    world.go(at(4, "10:00"))
    made = monitor(world, *lates)
    first = made.state()
    world.quote("TEST", 127, high=129, low=126, opened=128)
    world.go(at(4, "10:05"))
    return first, made.state()


@pytest.mark.skipif(not shutil.which("node"), reason="Node.js is needed to run the page script")
def test_the_paper_views(tmp_path):
    first, later = two_states(tmp_path)
    seen = page(first, row="1 TEST", later=later)

    setups = seen["setups"]
    assert setups["views"] == ["LIVE", "BACKTEST", "TRADE SETUPS", "PORTFOLIO"]
    assert setups["body"] == ["setups"] and setups["shown"] == ["setups"]
    assert setups["title"] == "TRADE SETUPS - PAPER TRADES"
    assert "PAPER TRADES: nothing is bought or sold for real." in setups["labels"]
    assert setups["holds"] == [["SHORTER HOLD", "true"], ["LONGER HOLD", "false"]]
    for words in ("WAITING (2)", "OPEN (1)", "CLOSED (1)", "ALL TRADES", "LIVE ONLY",
                  "LATE, NOT ADDED", "+50%", "stop, 06 Aug 2025"):
        assert words in setups["setups"], words
    assert setups["adds"] == [False, False]
    assert "Booked P&L" not in setups["setups"]

    for name in ("opened", "refreshed"):
        assert "Booked P&L" in seen[name]["setups"] and "shares at" in seen[name]["setups"]
        assert seen[name]["scroll"] == 50 and seen[name]["focused"] == "1 TEST", name

    portfolio = seen["portfolio"]
    assert portfolio["body"] == ["portfolio"] and portfolio["shown"] == ["portfolio"]
    assert portfolio["title"] == "PORTFOLIO - PAPER TRADES"
    assert "NEXT TARGET" in portfolio["portfolio"] and "DAYS LEFT" in portfolio["portfolio"]
    assert "Booked P&L" in portfolio["portfolio"]  # the row stays open in both views
    assert any(text.endswith("=num signal") for text in portfolio["classes"])

    longer = seen["longer"]
    assert longer["holds"] == [["SHORTER HOLD", "false"], ["LONGER HOLD", "true"]]
    assert "DAYS LEFT" not in longer["portfolio"] and "none, trail only" in longer["portfolio"]
    assert longer["kept"] == {"scanner.hold": "Longer hold"}
    assert "+50%" not in seen["setups_longer"]["setups"]

    assert seen["add_pending"]["adds"] == [True, True]
    assert seen["posted"] == [
        {"url": "/api/paper/1/add/LATE", "headers": {"X-Scanner": "add"}, "mode": None}]
    assert seen["down"]["title"] == "TRADE SETUPS - PAPER TRADES OLD"
    assert seen["down"]["adds"] == [True, True]
    assert seen["recovered"]["adds"] == [False, False]

    for name in ("old_backend", "old_backend_portfolio"):
        old = seen[name]
        assert old["text"] == (
            "These views need the new version of the scanner. Stop it with Ctrl+C and start it "
            "again.")
        assert old["setups"] == old["portfolio"] == "" and old["holds"] == []
        assert old["adds"] == [] and old["error"] is None
    assert seen["old_backend_live"]["body"] == []
    assert "undefined" not in json.dumps(seen) and "NaN" not in json.dumps(seen)


@pytest.mark.skipif(not shutil.which("node"), reason="Node.js is needed to run the page script")
@pytest.mark.parametrize("stored, throws, pressed", [
    ("Longer hold", False, "LONGER HOLD"), ("nonsense", False, "SHORTER HOLD"),
    (None, True, "SHORTER HOLD")])
def test_the_remembered_hold(tmp_path, stored, throws, pressed):
    first, later = two_states(tmp_path)
    seen = page(first, row="1 TEST", later=later, stored=stored, throws=throws)
    assert [name for name, on in seen["setups"]["holds"] if on == "true"] == [pressed]
    if throws:  # it works, it is only not remembered
        assert seen["longer"]["holds"][1] == ["LONGER HOLD", "true"]


@pytest.mark.skipif(not shutil.which("node"), reason="Node.js is needed to run the page script")
def test_a_refused_add_and_a_damaged_file(tmp_path):
    first, _ = two_states(tmp_path)
    seen = page(first, refuse=True)["refused_add"]
    assert seen["text"] == "LATE is already a paper trade."
    assert seen["adds"] == [False, False]
    damaged = {**first, "papers": [{
        "number": 1, "status": "", "error": "x.json is damaged.", "message": "", "labels": [],
        "holds": []}]}
    seen = page(damaged, row="1 TEST", later=damaged)
    assert seen["setups"]["error"] == "x.json is damaged." and seen["nothing"]["holds"] == []


def test_a_live_page_starts_both_paper_threads(tmp_path, monkeypatch):
    started = threading.Barrier(3)

    class Server:
        def serve_forever(self):
            started.wait(5)
            raise KeyboardInterrupt

        def server_close(self):
            pass

    made = []
    monkeypatch.setattr(web, "make_server", lambda port, monitor: made.append(monitor) or Server())
    monkeypatch.setattr(web.Monitor, "run_forever", lambda self: None)
    monkeypatch.setattr(Paper, "follow_forever", lambda self: started.wait(5))
    monkeypatch.setattr(Paper, "quotes_forever", lambda self: started.wait(5))
    assert cli.main(["--live", "--data-dir", str(tmp_path), "--web", "1234"]) == 0
    assert made[0].state()["papers"][0]["status"] == ""
    assert made[0].state()["papers"][0]["holds"][0]["portfolio"]["rows"] == []


@pytest.mark.skipif(not shutil.which("node"), reason="Node.js is needed to run the page script")
def test_the_columns_and_an_answer_without_check(tmp_path):
    first, later = two_states(tmp_path)
    for state in (first, later):  # a backend of the round before sends no "check"
        for hold in state["papers"][0]["holds"]:
            rows = hold["portfolio"]["rows"] + [
                r for group in hold["setups"]["groups"] for r in group["rows"]]
            for row in rows:
                row.pop("check", None)
    seen = page(first, row="1 TEST", later=later)
    assert "SYMBOLSTATUSP&L RSP&L %COMPANYQIBMARKDAYWINDOWFIRST CHARTBOUGHTBUY" in (
        seen["setups"]["setups"])
    assert "+25%+50%EXITWAITING" in seen["setups"]["setups"]
    assert "SYMBOLSTATUSP&L RSP&L %QIBBOUGHTDAYSSHARES LEFTBUYPRICEPRICE OFNEXT TARGET" in (
        seen["portfolio"]["portfolio"])
    assert "STOP NOWDAYS LEFT" in seen["portfolio"]["portfolio"]
    assert "undefined" not in json.dumps(seen)
