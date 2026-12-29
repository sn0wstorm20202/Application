# IPO Breakout scanner (prototype)

Reads market data from INDmoney or from CSV files and prints only the companies that match the IPO Breakout
strategy, each labelled by state. It places no orders and is not investment advice.

| State | Meaning |
|---|---|
| Confirmed signal | Entry price, stop loss and targets are known |
| Breakout closed | Waiting for the next candle to open |
| Entry price unknown | The next candle never arrived. Check the real open yourself |
| Setup formed | Waiting for a green close above the listing-day high |
| Skipped | The next open was more than 12% above the high, or at or below the stop |

The **main window** is a breakout on trading days 2 to 10 (the listing day is day 1). A day-10 breakout
is bought at the day-11 open. The scanner keeps watching until day 60 and labels each breakout:

| Breakout on trading day | Label |
|---|---|
| 2 to 10 | MAIN WINDOW |
| 11 to 20 | LATE: weak for the shorter hold |
| 21 to 60 | VERY LATE: few past trades |

A signal or a skipped trade is shown until the close of the 9th trading day after the breakout candle's
day, so nothing is shown after day 69. The app does not follow the trade after you buy. While a company
waits for a breakout, the app shows how far its last price is below the listing-day high and lists the
nearest first.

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
.venv\Scripts\python.exe -m scanner --live [--watch SECONDS] [--as-of "YYYY-MM-DD HH:MM"]
.venv\Scripts\python.exe -m scanner [--data-dir data] [--watch SECONDS] [--as-of "YYYY-MM-DD HH:MM"]
.venv\Scripts\python.exe -m scanner --live --web [PORT]
.venv\Scripts\python.exe -m scanner --sample --web [PORT]
```

- `--sample` scans `sample_data` as of 07 Aug 2025 11:00. **All sample companies and prices
  are made up.**
- `--live` gets the candles from INDmoney. Without it they come from CSV files.
- `--watch` re-reads the data every N seconds until Ctrl+C.
- `--as-of` replays the scan at a past time (IST).
- `--web` shows the signals and the IPO list on a page at http://127.0.0.1:8765/ (or the port given),
  which only this computer can open. It scans every 60 seconds, or every `--watch` seconds. Stop it
  with Ctrl+C. It cannot be combined with `--as-of`. Each strategy has a LIVE and a BACKTEST view
  there.

## Live data from INDmoney

1. Log in at https://www.indstocks.com/app/api-trading/access-tokens and generate an access token.
2. Copy `.env.example` to `.env` and put the token after `INDSTOCKS_TOKEN=`. Git ignores `.env`.
   The token can also be used for trading, so never share or commit it.
3. Run `.venv\Scripts\python.exe -m scanner --live --watch 60`, or `--live --web` for the page.

New mainboard listings come from the IPO list by themselves (see "IPO data"), with their listing
date and final QIB figure. `data/companies.csv` (format below) is optional. A row in it wins over
the IPO list, and a disagreement between the two is listed under "Data problems". The first live
run takes up to about a minute longer, while the IPO list is collected.

The IPO list starts only some weeks before the first run, so `--live` also takes the companies of
`ipo_history.csv` that are still within 72 trading days (day 69, and 3 days for a holiday missing from
`nse_holidays.csv`). For one symbol the order is: `companies.csv`, the IPO list with a final QIB,
`ipo_history.csv`, the IPO list without one.

**Kept candles.** The candles of completed days are kept in `data/live`, and a scan asks only for today's:
3 requests for every 5 companies (15 for 25 companies, and 1 for the market caps). The first scan of a day
asks for about 3 more for each company, and the first start for about 15 to 27 each, so it takes a few
minutes. About 8,000 requests a day for 25 companies; INDmoney allows 100,000.

- The kept daily chart is compared with INDmoney's on the first scan after 09:00 each day. After a split or
  bonus the company's candles are fetched again.
- A company with missing or contradicting candles is asked for in full again, at most once an hour.
- A company that is finished (no longer shown, broke out before its setup was ready, or no breakout in 60
  days) is not asked for any more.
- Delete `data/live` to start afresh.
- `--as-of` neither reads nor writes kept candles.

- **The token ends at 07:00 IST every day.** Put a new one in `.env`; a running `--watch` picks
  it up. If the token is refused or the internet is down, the app prints `NOT SCANNED`.
- The scanner only downloads the instrument list, candles, quotes (for the market cap and a missing
  candle of today), NSE's daily file (see below) and the IPO data below. It contains no order call, and
  needs no static IP.
- Keep Windows' "Set time automatically" on. With a clock over 10 seconds fast or a
  minute slow the app says `NOT SCANNED`, because signals would be false or late.
- With `--live --web`, scans outside 09:00 to 16:00 run every 15 minutes, to save requests.
- It looks at the market as it was 20 seconds ago, so that a finished candle is final.
- Today's daily candle is used from 15:45, once the official close is known.
- INDmoney sometimes has no daily candle for a day on which the share traded. An earlier day is then
  taken from NSE's official daily file (nsearchives.nseindia.com, no token, kept in `data/nse_daily`),
  today's from INDmoney's quote from 15:45. The company's details say so. NSE's file of a day appears
  in the evening.
- A 15-minute or 1-hour candle without trades (a share locked at its circuit) is not reported as
  missing, and its price is never used.
- Only NSE mainboard shares are looked up (series EQ, BE, BZ).

## IPO data

Two public sources, neither of which needs the token:

- INDmoney's IPO pages (indmoney.com/ipo): dates, price, size, subscription, financials and the
  prospectus link.
- NSE's list of shares (nsearchives.nseindia.com): the symbol and listing date of a new mainboard
  share, matched by ISIN.

SME IPOs are not shown and their pages are not fetched.

`--live` reads them at most every 15 minutes (NSE's list every 4 hours, or 30
minutes while a new listing is awaited) and saves them in
`data/ipos.json` and `data/nse_equity_list.csv`. `--as-of`, and `--web` without `--live`, use only
what is saved. INDmoney may change the layout of its pages without notice; this is then reported
under "Data problems" and the saved list is used.

What cannot be had: a market cap before listing, the anchor book as figures (there is only a link to
NSE's document), and IPOs that closed more than about 4 weeks before the first run. The live scan takes
those from `ipo_history.csv`; one that is not in that file either can be added to `data/companies.csv`.

## Backtest

Start `.venv\Scripts\python.exe -m scanner --live --web`, choose BACKTEST beside the strategy and press
RUN BACKTEST. It needs live data and the token; with `--sample --web` the view only says so. The run
goes on in the background. The first one takes a few minutes, later ones fetch only the missing
days. The last finished result is shown again after a restart, and DOWNLOAD CSV gives its trades.

- **Companies:** those in `ipo_history.csv` (mainboard IPOs since 2020 with final QIB above 50x), plus
  newer listings from the IPO list.
- **Main window only:** only breakouts on trading days 2 to 10 are counted. Later ones are shown live,
  but not mixed in.
- **Rules:** entries come from the same code as the live signals, exits from the strategy's two exit
  plans. Only completed days are used, and a second variant leaves out the 15-minute chart.
- **Files:** candles and the result are kept in `data/backtest`. Delete that folder to start afresh.
  When INDmoney rescales old prices after a split or bonus, that company's candles are fetched again.
- **Missing daily candles:** replaced as in the live scan, with NSE's files in `data/backtest/nse_daily`.
  Days after day 11 are taken from NSE only if INDmoney has no daily chart at all. NSE's
  prices are not rescaled after a split; such a jump is noted beside the trade.
- **Doubtful candles:** a company with missing or contradicting candles is listed under DATA NOTES and
  asked for again by the next run. A run in which many companies cannot be fetched keeps the old result.
- **Beside the live scan:** both share the limit of 4 requests a second, and the backtest waits while a
  live scan runs. Start only one copy of the program: two copies together can pass INDmoney's limit.

Limits of the figures: returns are after 0.5% costs and before tax. Open trades are valued at the last
close, not sold. Before about August 2024 only the daily chart exists, so results before and after are
not alike. The sample is small, and the rules were chosen on this same data, so expect less from new
trades. Past results do not promise future ones.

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

`tests/test_replay.py` checks that the app picks the same trades as the backtest, for breakouts in the
main window (the pack's candles end after 12 days, so the test sets the last breakout day to 10). It needs
`replay-pack.zip` in the folder that holds this project (or its path in `REPLAY_PACK`) and is
skipped without it. Run it after any change to the rules.

## Another data source

Write a class with `label`, `problems` and `get_candles(company, timeframe)` (see
`scanner/feed.py` and `scanner/indmoney.py`) and return it from `make_feed` in
`scanner/__main__.py`. Candle times must be start times in IST, 1-hour candles must start at
09:15, and today's candles must be included during market hours. Two attributes are optional:
`untraded` (by symbol, the timeframe and start of each candle without trades) and `daily_notes` (by
symbol, a line shown with the company).
