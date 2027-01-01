# IPO Breakout scanner (prototype)

Reads market data from INDmoney or from CSV files and prints only the companies that match the IPO Breakout
strategy, each labelled by state. It places no orders and is not investment advice.

The complete rules of the strategy, enough to build it from, are in [IPO.md](IPO.md).
The page also has a second strategy, [CUP AND HANDLE](#cup-and-handle), on paper only.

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
day, so nothing is shown after day 69. A main-window signal is followed as a paper trade on the page
(see "Trade setups and portfolio"). While a company waits for a breakout, the app shows how far its
last price is below the listing-day high and lists the nearest first.

Every mainboard IPO is watched. The QIB subscription is shown beside each company but rules nobody out.
SME IPOs, InvITs and REITs are left out.

## Daily use

One command, one address:

```
.venv\Scripts\python.exe -m scanner --live --web
```

Open http://127.0.0.1:8765/ . The token of INDmoney ends at 07:00 IST every day, so put a new one in
`.env` first (see "Live data from INDmoney"). Stop with Ctrl+C. If the app is started while it
already runs, it prints `The scanner is already running at http://127.0.0.1:8765/` and ends. It never
starts on another port by itself.

## Selling

Each signal is followed under two exit plans, the SHORTER HOLD and the LONGER HOLD. Per cent are of the
buy price.

| | Shorter hold | Longer hold |
|---|---|---|
| First stop | 10% below the listing-day high | the same |
| Stop moves to 1% above the buy price once price has reached | +12% | +20% |
| Sell at +25% | half | one third |
| Sell at +50% | the other half | nothing |
| Trail: sell at the next open after a daily close this far under the highest high | 15% | 25% |
| Time limit | 120 trading days | none |

The raised stop works from the next trading day.

## Setup

Windows, Python 3.12. The IPO strategy uses only the standard library. CUP AND HANDLE also needs
`numpy`, which `requirements.txt` installs together with what the tests need.

```
py -3.12 -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.txt
```

## Other commands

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
  with Ctrl+C. It cannot be combined with `--as-of`. Each strategy has four views there: LIVE,
  BACKTEST, TRADE SETUPS and PORTFOLIO.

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
minutes. About 8,000 requests a day for 25 companies, so about 20,000 for 60; INDmoney allows 100,000.

- The kept daily chart is compared with INDmoney's on the first scan after 09:00 each day. After a split or
  bonus the company's candles are fetched again.
- A company with missing or contradicting candles is asked for in full again, at most once an hour.
- A company that is finished (no longer shown, broke out before its setup was ready, or no breakout in 60
  days) is not asked for any more.
- Delete `data/live` to start afresh.
- `--as-of` neither reads nor writes kept candles.

- **The token ends at 07:00 IST every day.** Put a new one in `.env`; a running `--watch` picks
  it up. If the token is refused or the internet is down, the app prints `NOT SCANNED`.
- The scanner only downloads the instrument list, candles, quotes (for the market cap, a missing
  candle of today and the paper trades' prices), NSE's daily file (see below) and the IPO data below.
  It contains no order call, and needs no static IP.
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

- **Companies:** those in `ipo_history.csv` (mainboard IPOs since 2020, with any QIB), plus
  newer listings from the IPO list. BY QIB SUBSCRIPTION splits the result, but QIB is not a rule.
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

## Trade setups and portfolio

**Paper trades only: nothing is bought or sold for real, and the app has no order call.** Both views need
`--live --web`. Each trade is Rs 1,00,000, in whole shares, with 0.5% costs of the buy amount taken from
the start, so a new trade begins at about Rs -500. If one share costs more than Rs 1,00,000 the trade
is shown with 0 shares and is in no total.

- **SHORTER HOLD / LONGER HOLD:** the two exit plans of the backtest, each with its own Rs 1,00,000.
  The switch applies to both views and the browser remembers it. The exit rules are the backtest's own
  code. A part sale is in whole shares, rounded down, and the last sale takes all that is left, so after
  a part sale the figures can differ a little from the backtest's.
- **Buys:** a signal of a breakout in the main window becomes a paper trade by itself, at the signal's
  entry price and time. A later breakout is added only if you press ADD, until the close of its buy
  day. After that it is NOT TAKEN.
- **LIVE and REBUILT:** `LIVE` means the app saved the trade on its buy day. `REBUILT` means it was
  worked out later from old candles. A rebuilt trade never becomes live. TRADE SETUPS gives totals for
  all trades and for the live ones alone.
- **Final and provisional:** only a completed daily candle sells, raises the stop or triggers the
  trail. During the day the status says what the price has touched, for example `STOP TOUCHED TODAY,
  provisional`. From 15:45 today's official candle is used. A sale is saved for good only after the
  candle was read again after 09:00 of the next day, because it can still be corrected until then; until
  that its status is `CLOSED, not final`.
- **A daily candle that is late:** today's official candle is saved with the trade until the daily chart
  has that day, so a `SELL AT NEXT OPEN` or `CLOSED, not final` of the evening stays, also after a
  restart. It never makes a sale final. Where a completed trading day since the buy has no candle at all,
  the status says so, for example `HOLD, CANDLE OF 07 Aug MISSING`, and the trade is left out of the P&L
  totals. A share that could not be fetched is asked again after 2 minutes in market hours, else after 15.
- **A share without a daily candle of today:** only when INDmoney has none does the live quote stand in,
  marked `provisional (live quote)`. It is a price only: it never sells and never closes a trade.
- **Prices:** asked every 15 seconds from 09:16 to 15:30, in one request for all open trades. `LIVE`
  with a time is fresh. `PRICE OLD` means that there is no usable price, for example because the token
  has ended: none for over a minute in market hours, or, on a trading day from the opening on, only an
  earlier day's close. Before the opening and on holidays the last close is shown with its date.
- **Splits and bonuses:** when INDmoney rescales old prices, buy price, stop, highest high and shares
  are adjusted, the amount stays, and a note says so. If the change is no clear ratio, or a price jump
  is new and not worked in yet, the trade shows `CHECK PRICES`, nothing is sold because of it, and it is
  left out of the P&L totals. Started between 15:30 and today's candle, the app asks the quote once, only
  to see such a jump; where it cannot be had, the row's note says so.
- **The 18% rule:** an open 18% or more under the close before (or more than 35% over it) counts as such
  a jump for 10 trading days, from the first quote on. After that the rules count the prices as they are.
  This is for the paper trades only; the backtest still notes a fall from 25%.
- **What `CHECK PRICES` says:** the stop price, then `Check for a bonus or split.` and one of three
  sentences: `If there is none, your stop was hit.`, `If there is none, your stop was not hit.`, or `The
  app cannot tell if the stop was hit, so compare the price with your stop yourself.` It cannot tell, for
  example, when the old prices were changed and it had not read some days before that, or a day is
  missing, or in market hours there is no current price of the share. If a day before the change may or
  may not have raised the stop, both are named: `Stop price 90.00 (first), or 101.00 if it was raised
  before the change.` It also names a sale that was already due, or another rule that would sell, and
  says when this rests only on the live quote. What the text needs is saved with the trade, so a restart shows the same.
  A demerger shows the same text although it is neither a bonus nor a split.
- **Files:** the trades are in `data/paper/`, their candles beside them. Keep a copy: the `LIVE` marks
  cannot be rebuilt. Run one copy of the scanner for a data folder: a second one does not write over the
  trades of the first, it says `Another copy of the scanner changed the paper trades` and saves nothing
  until restarted. A damaged file is reported and left as it is. Put back the copy, or move the file
  away and restart to rebuild the trades.
- **First start:** the trades of the past are filled in from the backtest's rules and candles (folder
  `data/backtest`). It takes about 5 to 7 minutes, or 1 to 2 with the candles of a recent backtest, and
  RUN BACKTEST waits meanwhile. After more than 8 trading days closed, the next start looks for the
  missed buys the same way. Companies that could not be tested are named on the page and tried once at
  each start.

## The details of a stock

A click on a stock opens its details in LIVE, TRADE SETUPS, PORTFOLIO and in the BACKTEST list of
trades. Three blocks:

- **ENTRY:** when and why it was bought, or what is still missing.
- **EXIT:** each selling rule with its real price, as waiting, done or not used.
- **ACTIVITY:** everything that happened, newest first: listed, fall, breakout, buy, raised stop, sales,
  new highest highs (joined; a button shows each day), splits, `CHECK PRICES`, corrected candles.

EXIT and ACTIVITY follow the SHORTER HOLD / LONGER HOLD switch.

The rules use the daily candle. **The time of day is extra information** and never changes a price, a
sale or a result. It is the first 15-minute candle of that day that reached the level. Where it is not
known the list says so: before August 2024 there are no 15-minute candles, and they may not reach the
level of the daily candle. For an older day INDmoney is asked once, in the background, and the answer
is kept in `data/event_candles`; until then the list says that the time is being looked up.

In the BACKTEST the sales are shown as parts of the position, as its table counts them; the paper views
count whole shares. A backtest result saved by an older version has no details: run it again.

## Saved trades and a changed selling rule

Each paper trade keeps which raised-stop rule it uses. On the first start with a new rule:

- the app first copies `data/paper` to `data/paper-backup-YYYY-MM-DD`;
- a REBUILT trade is worked out again with the new rule, also a finished one. Until then its row says
  `CLOSED, OLDER RULE` and it is in no total;
- a LIVE trade that is still open keeps the old rule for the days before, and gets the new one from the
  next completed daily candle. No sale is booked in the past;
- a LIVE sale that is final stays, with the note `Sold under the older rule (+20%)`.

An older version of the app refuses the new file and changes nothing. To go back, put the backup folder
back in place of `data/paper`.

## CUP AND HANDLE

A second strategy on the page, on NSE's main board. **Paper trades only: nothing is bought or sold
for real, and the app has no order call.** The exact rules, the data and the results it must give
are in [CUP-AND-HANDLE.md](CUP-AND-HANDLE.md), and what differs on the 5 MIN chart is in
[5-MINUTE.md](5-MINUTE.md). It is on the page only with `--live --web`.

A switch chooses one of two versions, which are counted apart:

- **RAW PLAN, NO STOP:** two green closes above the line, buy at the retest, sell at line + cup depth.
  There is no stop, so single trades can lose almost everything.
- **FINAL RULES:** the first green close above the line, buy at the next open, stop 10% (1 HOUR 6%,
  15 MIN 3%, 5 MIN 2%), sell after a close below the 100-day (100-candle) average. Only in a rising market and
  for strong stocks.

A second switch chooses the chart: **5 MIN**, **15 MIN**, **1 HOUR** or **DAILY**. Each version on each chart has
its own LIVE lists, TRADE SETUPS, PORTFOLIO (an account of Rs 8,00,000 with at most 8 stocks) and
BACKTEST. A paper trade is Rs 1,00,000 in whole shares, with 0.4% costs. The browser remembers both
switches.

### First start

The app reads the price history once from the folder
`D:\Backktests\Cup and Handle Strategy\7 App prompt\cup-and-handle-app-pack`, or from the folder named
in `CUP_PACK`. It then works out the trades since 1 January 2026, which takes a few minutes. 15 MIN
and 5 MIN start with their first stored candle; on 5 MIN that is 6 October 2026. Without that folder
the page says `NOT SET UP`.

### Adding 5 MIN to an installation

**Before the first start of this version, copy `data/cup` to a backup folder.**

An installation without 5 MIN gets it by itself; do not set it up again. The next evening job, which
the app starts at once, reads the 5-minute candles of the folder
`candles-5-minute-to-31-dec-2026` and applies the splits and new symbols since 31 December 2026. The
app then asks INDmoney for the days after that date, and when they are there both 5 MIN books are
worked out from 6 October 2026, all marked `REBUILT`. This needs the token. Until then the page says
`5 MIN is being set up`, and the other three charts work as before; their books, trades and activity
are not touched. Without that folder the page says `5 MIN is NOT SET UP` and names it; put the folder
back and the app sets 5 MIN up by itself.

### Evening job

The app starts it by itself: from 18:00 to 23:30 every 15 minutes until the day is in, and at every
start if days are missing. It takes four files of NSE for each day (prices, index values, the list of
splits and bonuses, and the list of new symbols), one request a second and without a token. Days are
added in order, and only when all four are in. Until then the page says, for example,
`EVENING UPDATE WAITING: NSE's price file of 04 Jan 2027`, and the old lists stay with their date.

It is a process of its own, so it never slows the IPO scan. By hand:

```
.venv\Scripts\python.exe -m scanner.cup [evening|morning|update|backtest] [--data-dir data]
```

Without a word it runs the evening job. `morning` reads today's splits, `update` works out the short
charts from the candles that the app has fetched, and `backtest` does what RUN BACKTEST does.

### 5 MIN, 15 MIN and 1 HOUR

After every 5-minute candle the running app asks INDmoney for today's 5-minute candles, five stocks
in one request, and then works out the lists. One `5minute` request serves all three charts: the
15-minute and 1-hour candles are built from the 5-minute ones. IPO requests always go first. A round
is about 175 requests. 5 MIN is worked out after every round, 15 MIN when a quarter is over and 1 HOUR
when an hour is over.

This needs the token (see "Live data from INDmoney"). Without it the three short charts keep their
last lists with their date, and DAILY goes on. Missed days are fetched first. A stock with missing
candles is left out of the lists until they are there, and the page names it; a quarter or hour counts
only if all its 5-minute slots are there or had no trades. `CHARTS WAITING: ...` says what is still
missing.

INDmoney often sends a candle with moving prices and volume 0; these three charts use it, because its
prices are right and the cup rules use no volume (the IPO strategy still rejects it).

### LIVE and REBUILT

`LIVE` means the app had saved the signal in time to have bought: on DAILY before 09:00 of the buy
day, on the short charts before the next candle was over. Everything else is `REBUILT`: worked out
afterwards from old prices, also everything of the first start. A rebuilt trade never becomes live.
A saved LIVE signal, buy or sale is never changed or removed, except by a split or bonus.

Live prices during market hours are shown beside the lists, marked `provisional`. They never make a
signal, a buy or a sale.

### CHECK PRICES

Something does not fit, so look at the stock's prices yourself before you believe the figures:

- a new calculation from the prices gives another signal, buy or sale than the saved one (the saved
  one is kept);
- prices were rescaled and NSE's list gives no reason;
- a stock's 5-minute candles are more than 0.5% off NSE's high or low of the day, also after they
  were asked for a second time. This happens for many stocks on a normal day.

The trades stay in the totals at their saved prices.

### Files

Everything is in `data/cup/`: the price history and candles, `books/` (the paper trades),
`activity.jsonl` (everything that happened, only ever added to), `views/` (what the page shows, the
backtest too) and the NSE files in `nse/`. It is a few hundred MB.

**Keep a copy of `data/cup/books` and `data/cup/activity.jsonl`: the LIVE marks cannot be rebuilt.**
A damaged file is reported and left as it is. Put back the copy, or move the file away to have it built
again.

To start afresh, stop the app, delete `data/cup` and start it again. This needs the price history
folder (or `CUP_PACK`), and all trades are REBUILT again. The IPO files in the other folders of `data/`
are not touched.

## CSV formats

Save as UTF-8. Excel likes to reformat dates, so check them after editing.

`data/companies.csv`, typed by hand:

```
symbol,name,listing_date,board,qib_subscription
EXAMPLE,Example Ltd,2025-08-05,mainboard,112.4
```

`board` is `mainboard` or `sme`. `qib_subscription` is the final QIB figure in times. It is only
shown and may be empty.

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

The tests named `test_cup_*.py` that work on real prices need the cup and handle price history (its
folder as above, or in `CUP_PACK`) and are skipped without it.

## Another data source

Write a class with `label`, `problems` and `get_candles(company, timeframe)` (see
`scanner/feed.py` and `scanner/indmoney.py`) and return it from `make_feed` in
`scanner/__main__.py`. Candle times must be start times in IST, 1-hour candles must start at
09:15, and today's candles must be included during market hours. Two attributes are optional:
`untraded` (by symbol, the timeframe and start of each candle without trades) and `daily_notes` (by
symbol, a line shown with the company).
