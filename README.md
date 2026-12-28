# IPO Breakout scanner (prototype)

Reads market data from CSV files and prints only the companies that match the IPO Breakout
strategy, each labelled by state. It places no orders and is not investment advice.

| State | Meaning |
|---|---|
| Confirmed signal | Entry price, stop loss and targets are known |
| Breakout closed | Waiting for the next candle to open |
| Entry price unknown | The next candle never arrived. Check the real open yourself |
| Setup formed | Waiting for a green close above the listing-day high |
| Skipped | The next open was more than 12% above the high, or at or below the stop |

A result is shown until the end of trading day 9. The app does not follow the trade after that.

## Setup

Windows, Python 3.12. The scanner itself uses only the standard library; `requirements.txt`
is for running the tests.

```
py -3.12 -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.txt
```

## Commands

```
.venv\Scripts\python.exe -m scanner --sample
.venv\Scripts\python.exe -m scanner [--data-dir data] [--watch SECONDS] [--as-of "YYYY-MM-DD HH:MM"]
```

- `--sample` scans `sample_data` as of 07 Aug 2025 11:00. **All sample companies and prices
  are made up.**
- `--watch` re-reads the data every N seconds until Ctrl+C.
- `--as-of` replays the scan at a past time (IST).

## CSV formats

Save as UTF-8. Excel likes to reformat dates, so check them after editing.

`data/companies.csv`, typed by hand:

```
symbol,name,listing_date,board,qib_subscription
EXAMPLE,Example Ltd,2025-08-05,mainboard,112.4
```

`board` is `mainboard` or `sme`. `qib_subscription` is the final QIB figure in times.

`data/candles/<SYMBOL>_15m.csv`, `_1h.csv`, `_1d.csv` (any of the three may be missing):

```
start,open,high,low,close
2025-08-05 10:00,1015.00,1027.00,1010.00,1025.00
```

`start` is the candle's start time in IST, as `YYYY-MM-DD HH:MM`, or `YYYY-MM-DD` in the
daily file. Missing 1-hour candles are built from 15-minute ones. Daily candles are never built,
so without a daily file there are no daily breakouts.

The newest row may be a candle that has just started. The app then uses only its open, as the
entry price. Replace that row when the candle finishes: once its end time has passed, the row
is treated as final. With 1-hour candles only, include the one in progress, or the entry price
stays unknown for up to an hour.

The listing-day high comes from the daily file. Without it, a full listing day of 15-minute or
1-hour candles is needed.

Anything that cannot be read or checked is listed under "Data problems".

## Holidays

`nse_holidays.csv` has one column, `date`, and covers April 2020 to 2027. NSE can add a holiday later,
so check it against NSE's official list. A scan in a year with no dates prints a warning.

## Tests

```
.venv\Scripts\python.exe -m pytest -q
```

`tests/test_replay.py` checks that the app picks the same trades as the backtest. It needs
`replay-pack.zip` in the folder that holds this project (or its path in `REPLAY_PACK`) and is
skipped without it. Run it after any change to the rules.

## Plugging in Dhan

Write a class with `label`, `problems` and `get_candles(company, timeframe)` (see `CsvFeed`
in `scanner/feed.py`) and return it from `make_feed` in `scanner/__main__.py`. Add Dhan's
instrument ID to `companies.csv` and `Company` if its API needs one. Check that its candle
times are start times in IST, that its 1-hour candles start at 09:15, and that today's candles
are included during market hours. Keep keys in `.env`, never in the repository.
