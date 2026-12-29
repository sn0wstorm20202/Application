"""The backtest on the server and on the page."""

import http.client
import json
import shutil
import subprocess
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from scanner import __main__ as cli
from scanner import ipo_breakout, report, web
from scanner.backtest import Backtester
from scanner.history import HistoryFeed
from test_backtest import (  # noqa: F401
    NOW, TOKEN, charts, history_file, inputs, no_waiting,
)
from test_indmoney import FakeApi
from test_web import serve  # noqa: F401  (a fixture)


def monitor(backtester):
    made = web.Monitor(
        inputs, lambda found: report.Scan(NOW, None, [], [], True, ""), "INDMONEY DATA", 60,
        set(), lambda: NOW, lambda: NOW, backtester)
    made.run_round()
    return made


def make_tester(tmp_path, fetch):
    return Backtester(
        tmp_path / "data", lambda: NOW, history_file(tmp_path),
        lambda folder, now: HistoryFeed(folder, now, fetch=fetch, token=TOKEN))


def ask(server, path="/api/backtest/1", method="POST", **changes):
    host = f"127.0.0.1:{server.server_port}"
    headers = {"Host": host, "Origin": f"http://{host}", "X-Scanner": "run"}
    headers |= {name.replace("_", "-"): value for name, value in changes.items()}
    connection = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=5)
    connection.putrequest(method, path, skip_host=True)
    for name, value in headers.items():
        for one in value if isinstance(value, list) else [value]:
            if one is not None:
                connection.putheader(name, one)
    connection.endheaders()
    response = connection.getresponse()
    answer = response.read()
    connection.close()
    assert response.headers["X-Content-Type-Options"] == "nosniff"
    assert not any(name.startswith("Access-Control") for name in response.headers)
    return response, answer


def test_starting_a_run(tmp_path, serve):  # noqa: F811
    release = threading.Event()
    api = FakeApi(charts())

    def fetch(url, token):
        release.wait(5)
        return api(url, token)

    made = make_tester(tmp_path, fetch)
    server = serve(monitor(made))
    assert ask(server, "/api/backtest/1.csv", "GET")[0].status == 404
    port = server.server_port

    for changes, status in (
        (dict(Host="evil.example"), 403), (dict(Origin=None), 403), (dict(Origin="null"), 403),
        (dict(Origin="http://evil.example"), 403),
        (dict(Origin=f"https://127.0.0.1:{port}"), 403),
        (dict(Origin=[f"http://127.0.0.1:{port}"] * 2), 403), (dict(X_Scanner=None), 403),
        # The header only: a body left unread makes Windows reset the connection now and then.
        (dict(Content_Length="1"), 400), (dict(Transfer_Encoding="chunked"), 400),
    ):
        assert ask(server, **changes)[0].status == status, changes
    assert ask(server, "/api/backtest/2")[0].status == 404
    assert ask(server, "/api/backtest/0")[0].status == 404
    for path in ("/", "/api/state", "/api/backtest/1?x=1"):
        assert ask(server, path)[0].status == 501
    assert ask(server, method="OPTIONS")[0].status == 501
    assert made.worker is None

    response, answer = ask(server, Content_Length="0")
    assert (response.status, json.loads(answer)) == (202, {"message": ""})
    response, answer = ask(server)
    assert response.status == 409 and json.loads(answer)["message"].startswith("Running since")
    release.set()
    made.worker.join(10)
    response, answer = ask(server, "/api/backtest/1.csv", "GET")
    assert response.status == 200 and response.headers["Content-Type"] == "text/csv; charset=utf-8"
    assert response.headers["Content-Disposition"] == (
        'attachment; filename="ipo-breakout-backtest-2025-09-01.csv"')
    assert answer.startswith(b"symbol,listing_date,qib,")
    state = json.loads(ask(server, "/api/state", "GET")[1])
    assert state["backtests"][0]["result"]["heading"].startswith("Run on")


def test_sample_mode_never_fetches():
    made = monitor(None)
    assert made.start_backtest(1).startswith("A backtest needs live INDmoney data.")
    assert made.state()["backtests"][0]["can_run"] is False


@pytest.mark.skipif(not shutil.which("node"), reason="Node.js is needed to run the page script")
def test_the_two_views(tmp_path, monkeypatch):
    second = SimpleNamespace(
        NAME="Second", QIB_MUST_EXCEED=1, LAST_BREAKOUT_DAY=8, SHOWN_DAYS=1,
        is_excluded=lambda who: False, find_match=lambda *args: (None, []))
    monkeypatch.setattr(report, "STRATEGIES", [ipo_breakout, second])
    made = make_tester(tmp_path, FakeApi(charts()))
    assert made.start(1, inputs()) == ""
    made.worker.join(10)
    args = cli.parse_args(["--sample", "--web"])
    scanned = web.Monitor(
        lambda: cli.read_inputs(args, cli.SAMPLE_NOW),
        lambda found: cli.take_scan(cli.make_feed(args, cli.SAMPLE_NOW), found, cli.SAMPLE_NOW),
        "SAMPLE DATA", 60, set(), lambda: cli.SAMPLE_NOW, lambda: cli.SAMPLE_NOW, made)
    scanned.run_round()
    result = subprocess.run(
        [shutil.which("node"), str(Path(__file__).with_name("page_harness.js")),
         str(web.PAGE_DIR / "terminal.js")],
        input=json.dumps(scanned.state()), capture_output=True, text=True, timeout=30,
        encoding="utf-8")
    assert result.returncode == 0, result.stderr
    seen = json.loads(result.stdout)

    assert not seen["live"]["backtest"] and seen["live"]["pressed"] == 1
    assert "SIGNAL" in seen["live"]["signalRows"] and "Second" not in seen["live"]["iposHead"]
    test = seen["backtest"]
    assert test["backtest"] and test["heading"] == "BACKTEST" and not test["runDisabled"]
    assert test["download"] == "/api/backtest/1.csv" and test["error"] is None
    assert "Run on 01 Sep 2025" in test["result"] and "NOT TESTED (0)None." in test["result"]
    for name in ("backtest", "backtest_down"):
        assert "LAST SCAN" in seen[name]["status"]
    assert seen["backtest_overdue"]["heading"] == "BACKTEST"
    assert "SCAN OVERDUE" in seen["backtest_overdue"]["alarms"]
    down = seen["backtest_down"]
    assert down["heading"] == "BACKTEST OLD" and down["runDisabled"] and down["down"]
    assert "BACKEND NOT ANSWERING" in down["alarms"]
    assert seen["backtest_recovered"]["heading"] == "BACKTEST"
    assert not seen["backtest_recovered"]["runDisabled"]
    assert seen["run_refused"]["runText"] == "Another backtest is running."
    assert seen["run_unanswered"]["runText"] == "The backend did not answer."
    assert seen["run_started"]["runText"] == ""
    assert seen["posted"][0] == {
        "url": "/api/backtest/1", "headers": {"X-Scanner": "run"}, "mode": None}
    assert not seen["live_again"]["backtest"]
    assert seen["run_elsewhere"]["runText"] == "Running: 5 of 9."
    assert seen["run_elsewhere_done"]["runText"] == ""
    old = seen["old_backend"]
    assert "NOT SCANNED: Bad token." in old["alarms"] and "NOT SCANNED" in old["status"]
    assert not old["down"] and old["runDisabled"]
    assert "2) SECOND" in seen["second_live"]["iposHead"]
    assert "No matching companies." in seen["second_live"]["signalRows"]
    other = seen["second_backtest"]
    assert other["runText"] == "No backtest is defined for this strategy."
    assert other["runDisabled"] and other["download"] is None and other["result"] == ""


def test_another_name_for_this_computer_cannot_start_a_run(tmp_path, serve):  # noqa: F811
    made = make_tester(tmp_path, FakeApi(charts()))
    server = serve(monitor(made))
    name = f"evil.example:{server.server_port}"  # a web site whose name leads to 127.0.0.1
    assert ask(server, Host=name, Origin=f"http://{name}")[0].status == 403
    assert made.worker is None


@pytest.mark.skipif(not shutil.which("node"), reason="Node.js is needed to run the page script")
def test_what_the_backtest_view_shows_and_redraws(monkeypatch):
    second = SimpleNamespace(
        NAME="Second", QIB_MUST_EXCEED=1, LAST_BREAKOUT_DAY=8, SHOWN_DAYS=1,
        is_excluded=lambda who: False, find_match=lambda *args: (None, []))
    monkeypatch.setattr(report, "STRATEGIES", [ipo_breakout, second])
    args = cli.parse_args(["--sample", "--web"])
    scanned = web.Monitor(
        lambda: cli.read_inputs(args, cli.SAMPLE_NOW),
        lambda found: cli.take_scan(cli.make_feed(args, cli.SAMPLE_NOW), found, cli.SAMPLE_NOW),
        "SAMPLE DATA", 60, set(), lambda: cli.SAMPLE_NOW, lambda: cli.SAMPLE_NOW)
    scanned.run_round()
    state = scanned.state()
    for ipo in state["ipos"]:
        ipo["views"][1]["text"] = "SEEN BY THE SECOND"

    def answered(heading, error):
        table = {"title": "T", "headings": ["SYMBOL", "RETURN"], "numeric": [1],
                 "rows": [["A", "-1.00%"], ["B", "+1.00%"], ["C", None]]}
        result = {"heading": heading, "labels": [], "tables": [table], "lists": []}
        entry = {"number": 1, "status": "", "can_run": True, "error": error, "result": result}
        other = {**entry, "number": 2, "result": None}
        return {**state, "backtests": [entry, other]}

    given = answered("FIRST RUN", "The run stopped.")
    given["later"] = [answered("SECOND RUN", None)]
    result = subprocess.run(
        [shutil.which("node"), str(Path(__file__).with_name("page_harness.js")),
         str(web.PAGE_DIR / "terminal.js")],
        input=json.dumps(given), capture_output=True, text=True, timeout=30, encoding="utf-8")
    assert result.returncode == 0, result.stderr
    seen = json.loads(result.stdout)
    assert seen["backtest"]["error"] == "The run stopped."
    assert seen["backtest"]["negatives"] == 1
    assert seen["run_pending"]["runDisabled"]
    assert "FIRST RUN" in seen["run_pending"]["result"]
    assert "SECOND RUN" in seen["later_0"]["result"] and seen["later_0"]["error"] is None
    assert "SEEN BY THE SECOND" not in seen["live"]["iposText"]
    assert "SEEN BY THE SECOND" in seen["second_live"]["iposText"]
    assert seen["other_strategy"]["result"] == "" and seen["other_strategy"]["download"] is None
    assert "SECOND RUNNone." in seen["later_0"]["result"]  # no labels
    assert seen["message_after_change"]["runText"] == ""
