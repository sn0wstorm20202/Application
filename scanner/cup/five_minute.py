"""The 5 MIN chart of CUP AND HANDLE: its sizes, and 5-minute candles put together to longer ones.

cup_handle_rules.py stays as it is. Every function there takes FIVE like QUARTER, for example
q = R.intraday(daily, FIVE, candles), then R.radar(q, "RAW").
"""
import numpy as np

try:
    from scanner.cup import cup_handle_rules as R  # inside the app
except ImportError:
    import cup_handle_rules as R  # inside the pack

# name, raw cup depth, raw handle, final cup depth from and to, final handle ready, handle low below the line,
# highest open, stop, near the line
FIVE = R.Frame("5 MIN", .035, .99, .025, .10, .995, .035, 1.015, .98, .015)
BACK = 74  # JUST CROSSED: the last 75 candles, which is one day


def together(candles, minutes):
    """5-minute candles put together to 15 or 60 minutes, counted from 09:15. A slot without trades has no candle."""
    out = {}
    for symbol, (t, p) in candles.items():
        if not len(t): continue
        slot = (t % 10000 // 100 * 60 + t % 100 - 555) // minutes; day = t // 10000
        first = np.flatnonzero(np.r_[True, (day[1:] != day[:-1]) | (slot[1:] != slot[:-1])]); last = np.r_[first[1:], len(t)] - 1; at = 555 + minutes * slot[first]
        out[symbol] = day[first] * 10000 + at // 60 * 100 + at % 60, np.array([p[0][first], np.maximum.reduceat(p[1], first), np.minimum.reduceat(p[2], first), p[3][last]])
    return out
