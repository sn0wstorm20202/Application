"""The 8-stock account of a book: the loop of R.account(), one step at a time, so that it can go
on from a saved state. A test holds it equal to R.account()."""

from __future__ import annotations

from math import floor

import numpy as np

from scanner.cup import cup_handle_rules as R
from scanner.cup.books import day_of

TOO_LATE = "found too late for the account"


def _buy(account: dict, records: dict, keys: list[str]) -> None:
    """The buys of one step, in the order and with the checks of R.account()."""
    held, value = account["held"], account["value"]
    ready = account["cash"]
    room = R.PLACES - len(held)
    for k in sorted(keys, key=lambda k: -records[k]["score"]):
        rec = records[k]
        size = min(value / R.PLACES, ready)
        if any(records[x]["id"] == rec["id"] for x in held):
            account["left"][k] = "already held"
            continue
        if room <= 0:
            account["left"][k] = "8 stocks held"
            continue
        if size < .5 * value / R.PLACES:
            account["left"][k] = "not enough cash"
            continue
        q = floor(size / rec["price"])
        if q < 1:
            account["left"][k] = "one share costs more than the amount"
            continue
        held[k] = account["taken"][k] = q
        account["cash"] -= q * rec["price"]
        ready -= q * rec["price"]
        room -= 1


def _close_of(m: R.Market, rec: dict, d: int) -> float:
    s = m.stocks.get(rec["id"])
    if s is not None:
        row = int(np.searchsorted(s.day, d, side="right")) - 1
        if row >= 0:
            return float(s.c[row])
    return rec["last"]  # no candles of it here


def _sell_and_value(account: dict, m: R.Market, records: dict, until: int, d: int) -> None:
    """Book the sales up to time `until`, then the value at the closes of position `d`."""
    held = account["held"]
    value = 0.0
    for k in list(held):
        rec, q = records[k], held[k]
        if rec["sell"] is not None and rec["sell"] <= until:
            account["cash"] += q * rec["sold"] - R.COST * q * rec["price"]
            del held[k]
        else:
            value += q * _close_of(m, rec, d)
    account["value"] = value + account["cash"]


def advance(account: dict, m: R.Market, records: dict) -> None:
    """One step for each position of the market after `through`."""
    through = account["through"]
    first = int(np.searchsorted(m.days, through, side="right"))
    at_through = first - 1
    # Data that came late: a sale that is already past, and buys of steps that are done.
    if at_through >= 0 and any(records[k]["sell"] is not None and records[k]["sell"] <= through
                               for k in account["held"]):
        _sell_and_value(account, m, records, through, at_through)
    late = []
    for k, rec in records.items():
        if rec["buy"] is None or rec["buy"] > through:
            continue
        if k in account["taken"] or k in account["left"]:
            continue
        if day_of(rec["buy"]) == day_of(through):
            late.append(k)
        else:
            account["left"][k] = TOO_LATE
    if late and first >= len(m.days) and at_through >= 0:
        _buy(account, records, late)
        _sell_and_value(account, m, records, through, at_through)
        late = []
    by: dict[int, list[str]] = {}
    for k, rec in records.items():
        if rec["buy"] is not None and rec["buy"] > through:
            by.setdefault(rec["buy"], []).append(k)
    for d in range(first, len(m.days)):
        now = int(m.days[d])
        keys = by.get(now, [])
        if late:  # with the late ones, still in the order of the book
            keys = [k for k in records if k in late or k in keys]
        late = []
        keys = [k for k in keys if k not in account["taken"] and k not in account["left"]]
        _buy(account, records, keys)
        _sell_and_value(account, m, records, now, d)
        account["through"] = now
