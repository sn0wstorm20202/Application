"""Runs the cup and handle code of one checkout in a process of its own, for the tests that put
the version before 5 MIN beside the new one: `python cup_five_driver.py <code root> <job.pickle>`.

Not a test file. It imports `scanner` and `cup_helpers` from the code root it is given, uses no
internet and no token, and writes only into the folder that the job names.
"""

from __future__ import annotations

import contextlib
import io
import json
import pickle
import socket
import sys
from datetime import datetime
from pathlib import Path

CODE = Path(sys.argv[1]).resolve()
JOB = pickle.loads(Path(sys.argv[2]).read_bytes())
sys.path[0] = str(CODE / "tests")
sys.path.insert(0, str(CODE))


def _refuse(*args, **kwargs):
    raise AssertionError("a test tried to reach the internet")


socket.getaddrinfo = _refuse
socket.socket.connect = _refuse

import scanner  # noqa: E402
from scanner import indmoney  # noqa: E402
from scanner.cup import files, jobs, store  # noqa: E402
from scanner.cup.app import Cup  # noqa: E402
from scanner.cup.feed import CupFeed  # noqa: E402
from scanner.market import IST  # noqa: E402

assert Path(scanner.__file__).resolve().is_relative_to(CODE), scanner.__file__
from cup_helpers import FakeCandles, FakeNse  # noqa: E402

indmoney.SECONDS_BETWEEN_CALLS = 0.0
TOKEN = "not-a-real-token"


def at(day, hhmm: str, second: int = 25) -> datetime:
    hour, minute = map(int, hhmm.split(":"))
    return datetime(day.year, day.month, day.day, hour, minute, second, tzinfo=IST)


def nse_of(job: dict) -> FakeNse:
    nse = FakeNse()
    for day, found in job["nse"].items():
        nse.add(day, found["prices"], found["previous"], found["index"], found["actions"])
    nse.renamed = job.get("renamed", [])
    return nse


class Done:
    def __init__(self, code: int) -> None:
        self.code = code

    def poll(self) -> int:
        return self.code

    def kill(self) -> None:
        pass

    def wait(self, timeout=None) -> int:
        return self.code


def week(job: dict) -> dict:
    """The app's own service decides which job runs; INDmoney and NSE are fakes."""
    data, pack = Path(job["data"]), Path(job["pack"])
    folder = data / "cup"
    store.PACK_PRICES_THROUGH = store.PACK_CANDLES_THROUGH = job["pack_through"]
    nse = nse_of(job)
    api = FakeCandles(list(job["names"]), job["charts"])
    ran: list[tuple] = []
    now = [None]
    app = None

    def get(url: str):
        """NSE publishes a day's price and index file at 18:30 of that day."""
        day = None
        if "BhavCopy" in url:
            day = datetime.strptime(url.split("_")[-3], "%Y%m%d").date()
        elif "ind_close_all" in url:
            day = datetime.strptime(url[-12:-4], "%d%m%Y").date()
        if day is not None and now[0] < at(day, "18:30", 0):
            return 404, b"<html>not yet</html>"
        return nse.get(url)

    def spawn(args: list, log: Path, env: dict) -> Done:
        clock = lambda: now[0]
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            if args[0] == "evening":
                code = jobs.evening(folder, clock, get=get, pack=pack, holidays=job["holidays"])
            elif args[0] == "morning":
                code = jobs.morning(folder, clock, get=get)
            elif args[0] == "update":
                code = jobs.update(folder, clock, int(args[2]), job["holidays"])
            else:
                code = jobs.backtest(folder, clock)
        log.write_text(out.getvalue(), encoding="utf-8")
        ran.append((now[0].isoformat(), list(args[:3]), code, out.getvalue()[-1500:]))
        return Done(code)

    def start() -> Cup:
        make = lambda where, moment, unknown: CupFeed(
            where, moment, fetch=api, token=TOKEN, unknown=unknown)
        return Cup(data, lambda: now[0], job["holidays"], spawn, make, pack)

    def tick() -> None:
        for _ in range(12):
            before = len(ran)
            app.work()
            asked = 0
            while app.fetch() and asked < 400:
                asked += 1
            if len(ran) == before and not asked:
                break

    seen: dict = {}
    days = job["days"]
    old_name, new_name, renamed_from = job["rename"]
    for op in job["ops"]:
        if op[0] == "live":
            from datetime import timedelta

            day = days[op[1]] if isinstance(op[1], int) else op[1]
            now[0] = at(day, op[2])
            if day >= days[renamed_from] and old_name in api.symbols:
                api.symbols = [new_name if n == old_name else n for n in api.symbols]
                # INDmoney's list is kept by the age of the real clock, so it is taken away.
                (folder / indmoney.INSTRUMENTS_FILE).unlink(missing_ok=True)
            if app is None:
                app = start()
            while now[0] <= at(day, op[3]):
                tick()
                now[0] += timedelta(minutes=5)
        elif op[0] == "close":
            if app is not None:
                app.close()
                app = None
        elif op[0] == "refuse":
            api.refuse = op[1]
        elif op[0] == "look":
            seen[op[1]] = {
                "state": app.state(),
                "store": json.loads(json.dumps(jobs.store.load_state(folder))),
                "wanted": files.read_json(files.wanted(folder)),
                "asked": len(api.urls),
                "fives": sorted(p.name for p in folder.glob("books/*five*")),
                "new": {p.name: files.read_json(p).get("minutes")
                        for p in (folder / "new").glob("*.json")},
            }
        else:
            raise ValueError(op)
    if app is not None:
        app.close()
    return {"ran": ran, "seen": seen, "urls": api.urls}


def steps(job: dict) -> dict:
    """Given files and jobs at given times, without the app."""
    folder = Path(job["data"]) / "cup"
    nse = nse_of(job)
    codes = []
    for step in job["ops"]:
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            if step[0] == "write":
                files.write(folder / step[1], step[2])
                continue
            if step[0] == "update":
                code = jobs.update(folder, lambda: step[1], step[2], set())
            else:
                code = jobs.evening(folder, lambda: step[1], get=nse.get,
                                    pack=folder / "no-pack", holidays=set())
        codes.append((step[0], code, out.getvalue()[-800:]))
    return {"codes": codes}


if __name__ == "__main__":
    result = {"week": week, "steps": steps}[JOB["mode"]](JOB)
    Path(JOB["result"]).write_bytes(pickle.dumps(result))
