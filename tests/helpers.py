"""Small builders so each test reads as a few candles.

Days are trading-day numbers counted from a Monday listing on 4 Aug 2025:
1=Mon 4, 2=Tue 5, 3=Wed 6, 4=Thu 7, 5=Fri 8, 6=Mon 11, 7=Tue 12, 8=Wed 13,
9=Thu 14, 10=Fri 15, 11=Mon 18, 16=Mon 25, 20=Fri 29, 21=Mon 1 Sep, 25=Fri 5 Sep,
60=Fri 24 Oct, 61=Mon 27 Oct, 69=Thu 6 Nov, 70=Fri 7 Nov.
The listing-day high used by default is 1000.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import date, datetime, timedelta
from decimal import Decimal

from scanner.ipo_breakout import find_match
from scanner.market import IST, Candle, Company, Timeframe, TradingCalendar

M15, H1, D1 = Timeframe.M15, Timeframe.H1, Timeframe.D1

# The weekdays from the listing on.
DAYS = [date(2025, 8, 4) + timedelta(days=i) for i in range(120)]
DAYS = [d for d in DAYS if d.weekday() < 5]


def day(n) -> date:
    """A day number from the table above, or a date passed through."""
    return n if isinstance(n, date) else DAYS[n - 1]


def at(n, hhmm: str) -> datetime:
    hour, minute = map(int, hhmm.split(":"))
    d = day(n)
    return datetime(d.year, d.month, d.day, hour, minute, tzinfo=IST)


def candle(n, hhmm, o, h, low, c, tf=M15) -> Candle:
    start = at(n, hhmm)
    close = at(n, "15:30")
    if tf is M15:
        end = start + timedelta(minutes=15)
    elif tf is H1:
        end = min(start + timedelta(hours=1), close)
    else:
        end = close
    o, h, low, c = (Decimal(str(v)) for v in (o, h, low, c))
    return Candle(start, end, o, h, low, c, complete=True)


def m15(n, hhmm, o, h, low, c):
    return candle(n, hhmm, o, h, low, c, M15)


def h1(n, hhmm, o, h, low, c):
    return candle(n, hhmm, o, h, low, c, H1)


def d1(n, o, h, low, c):
    return candle(n, "09:15", o, h, low, c, D1)


def below(n, hhmm, count, low=960, high=980) -> list[Candle]:
    """`count` consecutive 15-minute candles that stay below the high."""
    first = at(n, hhmm)
    return [
        m15(n, f"{first + timedelta(minutes=15 * i):%H:%M}", 975, high, low, 975)
        for i in range(count)
    ]


def listing_daily(n=1, high=1000):
    return d1(n, 990, high, 950, 970)


def peak15(n=1):
    """The listing-day candle that makes the high of 1000."""
    return m15(n, "09:15", 990, 1000, 985, 988)


def setup15():
    """Peak, then 2 hours below it on the listing day. Complete at 11:30."""
    return [peak15(), *below(1, "09:30", 8)]


def breakout15(n=2, hhmm="09:15", o=995, c=1005):
    return m15(n, hhmm, o, max(o, c) + 5, min(o, c) - 1, c)


def opening(n, hhmm, price, tf=M15):
    """A candle whose open is what matters (the entry candle)."""
    return candle(n, hhmm, price, price + 2, price - 2, price + 1, tf)


def company(listing=1, board="mainboard", qib="112.4", symbol="TEST"):
    return Company(
        symbol,
        f"{symbol} Ltd",
        None if listing is None else day(listing),
        board,
        None if qib is None else Decimal(qib),
    )


def seen_at(candles, now):
    """What is visible at `now`: a forming candle shows only its open (spec step 1)."""
    out = []
    for c in candles:
        if c.start > now:
            continue
        if now < c.end:
            c = replace(c, high=c.open, low=c.open, close=c.open, complete=False)
        out.append(c)
    return out


def run(now, *, m15=(), h1=(), d1=None, who=None, holidays=(), untraded=()):
    """find_match on exactly the charts given, so each chart can be tested alone."""
    who = who or company()
    if d1 is None:
        d1 = [listing_daily(who.listing_date)]
    charts = {M15: list(m15), H1: list(h1), D1: list(d1)}
    calendar = TradingCalendar(
        set(holidays), {c.start.date() for chart in charts.values() for c in chart}
    )
    visible = {tf: seen_at(chart, now) for tf, chart in charts.items()}
    return find_match(who, visible, calendar, now, set(untraded))


def write_data(root, companies, candles):
    """companies: CSV lines. candles: {("SYM", "15m"): [Candle, ...] or raw CSV text}."""
    (root / "candles").mkdir(parents=True, exist_ok=True)
    header = "symbol,name,listing_date,board,qib_subscription"
    (root / "companies.csv").write_text("\n".join([header, *companies]) + "\n", "utf-8")
    for (symbol, tf), rows in candles.items():
        if not isinstance(rows, str):
            fmt = "%Y-%m-%d" if tf == "1d" else "%Y-%m-%d %H:%M"
            rows = "start,open,high,low,close\n" + "".join(
                f"{c.start:{fmt}},{c.open},{c.high},{c.low},{c.close}\n" for c in rows
            )
        (root / "candles" / f"{symbol}_{tf}.csv").write_text(rows, "utf-8")
    return root
