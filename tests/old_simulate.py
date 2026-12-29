"""`simulate` and its `Exit` as they were in commit 4aa7d11, word for word, to compare with."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from scanner.backtest import COSTS_PCT, SOLD_OUT
from scanner.market import CandleSet, ExitPlan, Match, Timeframe, session_open


@dataclass(frozen=True)
class Exit:
    reason: str  # "stop", "raised stop", "targets", "15% trail" (the plan's), "time limit", "open"
    day: date | None  # None while open
    days: int  # calendar days from the buy day to the exit, or to the last daily candle
    return_pct: Decimal  # after costs, not rounded


def simulate(plan: ExitPlan, match: Match, raw: CandleSet) -> Exit:
    """Sell what `match` bought by the rules of `plan`, on the daily candles from the buy day."""
    buy, stop = match.entry_price, match.stop_loss
    bought_on = match.entry_at.date()
    left, got, highest = Decimal(1), Decimal(0), Decimal(0)
    targets = list(plan.targets)
    raised = False
    pending = None  # the reason to sell at the next open
    reason, sold_on, last_close, days = "open", None, buy, 0

    def above(pct: Decimal) -> Decimal:
        return buy * (100 + pct) / 100

    candles = [c for c in raw[Timeframe.D1] if c.start.date() >= bought_on]
    for number, candle in enumerate(candles):
        day = candle.start.date()
        opened, high, low = candle.open, candle.high, candle.low
        if day == bought_on:
            opened = buy
            if match.entry_at != session_open(day):
                # What the price did before the buy does not count.
                for tf in (Timeframe.M15, Timeframe.H1):
                    after = [
                        c for c in raw[tf] if c.start.date() == day and c.start >= match.entry_at
                    ]
                    if after:
                        high, low = max(c.high for c in after), min(c.low for c in after)
                        break
        last_close, days = candle.close, (day - bought_on).days

        if candle.high != candle.low:  # else locked at the circuit: nothing can be sold
            sold_as = None
            if pending:
                got, sold_as = got + left * opened, pending
            elif low <= stop:
                got, sold_as = got + left * min(stop, opened), "raised stop" if raised else "stop"
            else:
                for gain, share in list(targets):
                    goal = above(gain)
                    if high >= goal:
                        part = min(share, left)
                        got, left = got + part * max(opened, goal), left - part
                        targets.remove((gain, share))
                if left <= SOLD_OUT:
                    sold_as = "targets"
            if sold_as:
                left, reason, sold_on = Decimal(0), sold_as, day
                break

        highest = max(highest, high)
        if not raised and highest >= above(plan.raise_at_pct):
            raised = True
            stop = max(stop, above(plan.raised_stop_pct).quantize(Decimal("0.01"), "ROUND_HALF_UP"))
            if candle.close <= stop:
                pending = "raised stop"
        if not pending and candle.close < highest * (100 - plan.trail_pct) / 100:
            pending = f"{plan.trail_pct}% trail"
        if not pending and plan.max_days is not None and number >= plan.max_days:
            pending = "time limit"

    return_pct = (got + left * last_close) / buy * 100 - 100 - COSTS_PCT
    return Exit(reason, sold_on, days, return_pct)
