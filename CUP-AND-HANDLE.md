# Cup and handle: rules, data and correct results

For the app in `D:\Finance\Application`. NSE main board, paper trades only.
There are two versions, and each one runs on three charts: **15 MIN, 1 HOUR and DAILY**. All six are **counted apart and never mixed**.

Version 2 of this file, 1 January 2027: the 15 MIN and 1 HOUR charts are new. Nothing changed on the daily chart.

| | **1. RAW PLAN, NO STOP** | **2. FINAL RULES** |
|---|---|---|
| What it is | The user's own plan, as they first described it | The improved version from the report of 1 January 2027 |
| Buy | At the retest, after two green closes above the line | At the next open after the first green close above the line |
| Stop | None | 10% below the buy price |
| Sell | At the target: line + cup depth | At the next open after a close below the 100-day average |
| Filters | 750 most traded stocks | 750 most traded, rising market, strong stock, averages in order |

Sections 2 and 3 are written for the daily chart. Section 4 says what differs on the other two.

`cup_handle_rules.py` is the tested code of both versions (numpy only). **If these words and the code differ, the code is right**, because it made the results in section 10. `check.py` proves that it works on this computer.

## 1. Words

- **Body**: between open and close. Body top = the higher of the two, body bottom = the lower.
- **Line**: the breakout level. It is the body top of the left rim, not its wick. One stock can have several lines at once. Each is followed separately.
- **Day**: a trading day of that stock. All counts are in trading days.
- **Cup low**: the lowest body bottom since the rim. **Handle low**: the lowest low, wicks included, since the day after the cup was complete.
- **Cup depth**: line − cup low. **All-time high**: the highest high so far, in prices from 2010.
- **Average**: simple average of closes, today included.

## 2. Version 1: RAW PLAN, NO STOP

1. **Rim**: body top above all 10 body tops before it, and not below any of the 10 after it. The line must be at least 10% below the all-time high of that day.
2. **Cup**: complete on the first day whose high reaches 0.98 × line, at least 30 days after the rim, with the cup low (before that day) at least 20% below the line. Drop the line if a body goes above it first, or after 500 days.
3. **Handle**, from the next day: formed once a low is at or below 0.95 × line. Price may run above the line before it dips. Drop the line if the handle low falls below cup low + 0.4 × depth, if a high reaches the target first, or after 250 days.
4. **Two green closes**: with a formed handle, and from the 5th day after the cup was complete, a close above the line that is also above that day's open. A second such close must come within 7 days of the first. If it does not, wait for a new first close.
5. The stock must be one of the 750 most traded on the day of the second green close. If two lines within 5% of each other confirm within 5 days, only the first one counts. On the same day, the higher line counts.
6. **Buy at the retest**: from the day after the second green close, on the first day whose low is at or below 1.01 × line. Buy price = the lower of that day's open and 1.01 × line. There is no time limit. If a high reaches the target before any retest, the stock ran away and is never bought. Do not buy if that price is at or below the handle low, or at or below 0.80 × line.
7. **Target** = line + depth. From the day after the buy, sell all when a high reaches it, at the target, or at the open if it opens higher.
8. **Nothing else sells.** No stop, no time limit. The app must not add one.

Example: Kalyan Jewellers. Line 615.00, cup low 330.80, green closes on 11 and 12 November 2026, retest on 20 November, bought at 621.15, target 899.20, still open.

## 3. Version 2: FINAL RULES

1. **Rim**: body top above all 8 body tops before it, and not below any of the 8 after it.
2. **Cup**: complete on the first day whose high reaches 0.97 × line, at least 20 days after the rim, with the cup low (before that day) at least 12% below the line. Drop the line if a body goes above it first, if the cup gets deeper than 60%, or after 500 days.
3. **Handle**, from the next day: ready once a low is at or below the line, and also at or below 0.97 × the highest price so far (the line, or the highest high from the day the cup was complete until yesterday, whichever is higher). Drop the line if the handle low falls below cup low + 0.4 × depth, if a high reaches line + depth, or after 120 days.
4. **Signal**: with a ready handle, from the 3rd day after the cup was complete, the first day that closes above the line, is green, and follows a close at or below the line. Each line gives one signal only, also when a limit rejects it.
5. **Limits on the signal day.** All must pass. With several lines on one day, take the deepest cup first and then check.

| Check | Rule |
|---|---|
| Market | Nifty 50 closes above its 200-day average |
| Most traded | Among the 750 stocks with the highest median traded value of the last 126 days (at least 60 days) |
| Strength | 126-day return and 252-day return both in the top 20% of those 750 |
| Trend | 50-day average above the 150-day, and the 150-day above the 200-day |
| All-time high | Line at least 0.75 × the all-time high |
| Cup length | 35 to 250 days |
| Handle length | At most 25 days, from the day the cup was complete to the signal |
| Handle low | At most 20% below the line |

6. **Buy at the next open.** Skip for good if it opens above 1.08 × the signal close, or at or below the handle low.
7. **Stop** = 0.90 × buy price, from the buy day itself. If a low touches it, sell at the stop, or at the open if it opens lower.
8. **Sell** all at the next open after a close below the 100-day average. This check starts on the buy day.
9. **Nothing else sells.** No target, part sale, raised stop or time limit.

## 4. The three charts

The pattern and the order of the steps are the same on every chart. In the code each chart is a `Frame`: `DAILY`, `HOUR`, `QUARTER`.

**The same everywhere**
- Every count is in candles of that chart: 8 or 10 candles on each side of the rim, 20 or 30 before the cup can be complete, 35 to 250 in the cup, 3 to 25 in the handle, 7 between two green closes, 120, 250 and 500 before a line is dropped, and the average of 100 candles.
- RAW: the retest at 1.01 × line, the target at line + depth, no stop, two lines within 5% and 5 candles count once, the line at least 10% below the all-time high.
- FINAL: the line at least 0.75 × the all-time high.
- Next open = the open of the next candle. After the last candle of a day that is the next morning.

**These sizes differ**

| | DAILY | 1 HOUR | 15 MIN |
|---|---|---|---|
| RAW: cup depth, at least | 20% | 12% | 6% |
| RAW: handle formed at or below | 0.95 × line | 0.97 × line | 0.98 × line |
| FINAL: cup depth | 12% to 60% | 7% to 36% | 4% to 18% |
| FINAL: handle ready at or below | 0.97 × highest price | 0.98 × | 0.99 × |
| FINAL: handle low below the line, at most | 20% | 12% | 6% |
| FINAL: skip if it opens above | 1.08 × signal close | 1.05 × | 1.025 × |
| FINAL: stop | 0.90 × buy price | 0.94 × | 0.97 × |
| NEAR THE LINE: below the line by at most | 8% | 5% | 2.5% |
| JUST CROSSED: kept for | 10 trading days | 5 (35 candles) | 2 (50 candles) |

**The checks of the stock stay daily.** On 1 HOUR and 15 MIN they use the last trading day **before** the candle's day, so they are fixed before 09:15: 750 most traded, 6 and 12-month strength, 50, 150 and 200-day averages in order, Nifty 50 against its 200-day average, and `score`. The all-time high is the daily one up to the day before, or a higher candle since then. `intraday()` does all of this.

**Candles.** 15 MIN: 25 a day, starting 09:15 to 15:15. 1 HOUR: 7 a day, starting 09:15 to 15:15, the last with only 15 minutes. `hours()` builds the 1-hour candles from the 15-minute ones (99.98% the same as downloaded ones). Use a candle only when it is over. The close of the last candle can differ from NSE's official close. That is normal, do not correct it.

## 5. Amounts, for both versions

- **Every signal** is its own paper trade of Rs 1,00,000, in whole shares. Cost 0.4% of the buy amount for the buy and sale together. This is the figure of the backtest. The IPO strategies keep their own 0.5%.
- **The 8-stock account** starts with Rs 8,00,000 and holds at most 8 different stocks. Amount = account value ÷ 8. With less cash, use the cash, but skip below half of that amount. Money and places from a sale can be used from the next day.
- More buys than free places: highest value of 12-month return ÷ average daily range of 20 days first (`score`). The user's raw plan has no rule for this, so the same order is used there. Another order gives quite different yearly results, so say on the page that this order is the app's choice.

## 6. Data

| Need | Source |
|---|---|
| Prices 2010 to 30 December 2026 | Folder `prices-2010-to-30-dec-2026` (59 MB): 3,119 stocks, delisted ones included, old names joined, split factors, and both indexes |
| Prices of each new day | NSE's price file `PRICES_URL` in the code. It has the ISIN, so funds (INF…) can be left out. No token |
| Nifty 50 and Nifty 500 | NSE's index file `INDEX_URL` |
| Splits, bonuses, demergers | NSE's list `ACTIONS_URL` |
| New symbols of renamed companies | `RENAMED_URL` |
| 1-hour candles, 16 January 2024 to 31 December 2026 | Folder `candles-1-hour-to-31-dec-2026` (30 MB), 1,230 stocks, adjusted for splits |
| 15-minute candles, 5 October to 31 December 2026 | Folder `candles-15-minute-to-31-dec-2026` (8 MB), 1,134 stocks, adjusted for splits |
| New 15-minute candles | INDmoney, `15minute`. 1-hour candles are built from them |
| Prices during the day | The app's INDmoney quotes, for display only |

1. `add_day()` adds one day. For 1 October to 30 December 2026 it gave exactly the same prices, 750-stock lists, signals and watch lists as the full rebuild.
2. Add days **in order, one at a time, never skipping one**. Add a day only when all four files are in. Until then show `EVENING UPDATE WAITING: <which file>` and try again.
3. NSE's files appear in the evening. Ask from 18:00, every 15 minutes, until 23:30, and again at the next start. One request a second. On a holiday there is no file. NSE sometimes trades on a weekend, so ask once for a weekend day too. There a 404 is normal.
4. A split or bonus rescales the older prices. `add_day()` returns the factor. Multiply buy price, stop, target and line of an open paper trade by it, divide the shares by it, and note it in the activity. If NSE's list has no reason for the factor, show `CHECK PRICES` on the trade.
5. A share without a candle that day stays as it was. After 10 trading days without one: `STOPPED TRADING`, counted at its last price.
6. A share with one price all day (open = high = low = close) may be locked at its circuit. Keep the result as in the rules, but show `LOCKED, you may not get this price`.
7. The full history needs about 1.5 GB of memory for some seconds. Run the evening job and the backtest **as a separate process that ends**, and let the page read the files it writes. Write each file under another name first and then replace the old one.

**New candles for 1 HOUR and 15 MIN**

8. After every 15-minute candle (09:30 to 15:30), wait 20 seconds as the IPO scan does, then ask for today's 15-minute candles of the 750 most traded stocks and of every stock with an open paper trade on these charts. INDmoney takes **up to 5 stocks in one request** and at most 7 days of 15-minute candles, so one round is about 150 requests, or about 40 seconds at 4 a second. IPO requests go first. A day needs about 4,000 of the 100,000 requests. A stock without candles in the answer comes back as `null` or in `errors`.
9. Save them with `add_candles()`, build the hours with `hours()` and leave out the hour that is still running. Work out 1 HOUR only when an hour is over, 15 MIN after every candle.
10. For the lists and new signals, the last 1,300 candles of each stock give the same result as the whole history and take about 2 seconds for each chart. The whole history of both charts takes about 20 seconds and 2.3 GB of memory, so do it once in the evening, in the separate process.
11. The chart lists of a day need the daily prices of the trading day before. If they are missing, show `CHARTS WAITING: daily prices of <date> are missing`.
12. On the day a split, bonus or demerger takes effect (`ACTIONS_URL`, read before 09:15), leave that stock out of the short charts until the evening. Then `add_day()` returns the factor: use `rescale()` on its stored candles and change its open paper trades as in point 4. In the evening also compare each stock's candles with NSE's high and low of the day. They must fit within 0.5%. If not, ask INDmoney once more, then show `CHECK PRICES`.
13. If the app was off, fetch the missing days first (6 days in one request), in order. Never work across a gap: a stock with missing candles is left out of the chart lists until they are there, and the page says how many are missing. A stock that is new among the 750 gets 90 days of 15-minute and 400 days of 1-hour candles, in the background.
14. Without a token the two short charts keep their last lists with their date. DAILY does not need a token.

## 7. What each view shows

**Chart switch: `15 MIN | 1 HOUR | DAILY`**, beside the version switch, in all four views. Each view shows one version on one chart. The button also shows how many stocks are in SIGNAL, FIRST GREEN CLOSE and NEAR THE LINE there, for example `15 MIN (38)`.

### LIVE: DAILY after every evening update, 1 HOUR after every hour, 15 MIN after every 15-minute candle

First line: `PRICES UP TO 31 Dec 2026 · NIFTY 50 25,309.90 · 200-DAY AVERAGE 24,033.38 · BUYING ALLOWED` (or `NO NEW BUYS`; the raw plan ignores the market and says so). On the short charts: `CANDLES UP TO 31 Dec 2026, 15:30`.

| Group | FINAL RULES | RAW PLAN |
|---|---|---|
| **SIGNAL** | `BUY AT THE NEXT OPEN`: highest price to pay (daily: 1.08 × close), lowest price (handle low), stop if bought at the close, shares for Rs 1,00,000, order number | `WAITING FOR THE RETEST`: buy price (1.01 × line), how far away, target, days since the second green close |
| **FIRST GREEN CLOSE** | not used | Days left for the second one |
| **NEAR THE LINE** | Handle ready, close 0% to 8% below the line (1 HOUR 5%, 15 MIN 2.5%) | The same |
| **RADAR** | Cup complete, and the stock passes strength, trend and limits | Cup complete, 750 most traded |
| **JUST CROSSED** | Signals of the last 10 days (1 HOUR 5, 15 MIN 2) with what followed: bought, skipped, or rejected with the reason | Second green closes of the same days: bought, waiting, ran away |

- Columns: symbol, company, close, line, distance to the line, cup low and depth, handle low, days in the cup, days in the handle, days left, target (raw plan only).
- On 1 HOUR and 15 MIN every date also has its time, and days become candles (`12 candles left`).
- One row for each stock: the line nearest to a buy. `radar()` in the code makes these three groups for both versions.
- A final-rules stock whose close is above its line without a signal says `ABOVE THE LINE, must first close back at or below it`.
- Rejected signals: only stocks among the 750 most traded that failed one or two checks.
- **During market hours** (09:15 to 15:30) add the live price and distance for SIGNAL, FIRST GREEN CLOSE, NEAR THE LINE and all open trades, with these marks: `ABOVE THE LINE NOW`, `IN THE BUY ZONE NOW`, `STOP TOUCHED TODAY`, `TARGET TOUCHED TODAY`, each with `provisional`. For a buy due today, show the open and whether it was in the allowed range. **Live prices never make a signal, a buy or a sale.** Only a finished candle does: on DAILY in the evening update, on the short charts after the candle. Without a token everything else still works, and the last close is shown with its date.

### BACKTEST

- `RUN BACKTEST` runs both versions on all three charts up to the last candle. It takes about a minute. DAILY starts in January 2012, 1 HOUR on 16 January 2024, 15 MIN on 5 October 2026. Say the start date above each table.
- First table, the same in both versions: RAW PLAN, FINAL RULES and NIFTY 500 side by side, with every figure of `figures()` and `yearly()` (short charts: `period()`, which gives the whole time and not a yearly return).
- Second table: the chosen version on 15 MIN, 1 HOUR and DAILY side by side.
- Then for the chosen version: by year of buying (trades, won, average), 8-stock account by year beside the Nifty 500, how trades ended, and the trades with the newest first. The raw plan has over 6,000, so show the newest 500 and all of them in DOWNLOAD CSV.
- Lines under the result, DAILY only. Final rules: `The rules were chosen on 2012 to 2022, so those years look better than real life. Trades bought since January 2024 lost 1.4% on average.` Raw plan: `No stop: the worst 1 in 100 trades lost 98% or more. Open trades are counted at their last price.` Work these numbers out from the result, do not type them in.

### TRADE SETUPS

Every signal of the chosen chart as its own paper trade, in the groups WAITING, OPEN, CLOSED and NOT BOUGHT (with the reason). Totals for ALL and for LIVE ONLY, as in the IPO strategy. A stock can appear twice with two different lines, so show the line.

### PORTFOLIO

The 8-stock account of the chosen version and chart: six accounts, each with its own Rs 8,00,000. Totals: account value, cash, profit or loss, places used, trades closed, won. Open rows: bought on, days held, shares, buy price, price now, profit in Rs and %, and then
- final rules: stop, distance to the stop, 100-day average, distance to it, `SELL AT THE NEXT OPEN` after a close below it;
- raw plan: target, distance to the target, and the deepest fall since buying.

Below that, its closed trades and the signals it had to leave out, with the reason.

### A click on a stock

- **ENTRY**: every rule of that version with its real figure and PASSED, FAILED or WAITING. For example `Cup depth 18.6% (12% to 60%) PASSED`.
- **EXIT**: each selling rule with its real price, as waiting or done. For the raw plan also `NO STOP, by the plan`.
- **ACTIVITY**: everything that happened to this line, newest first.

## 8. Activity: everything is stored

- Store each event once in `data/cup/activity.jsonl` and only ever add to it: version, chart, stock, line, day and candle, kind, price, text, time it was saved, LIVE or REBUILT.
- Kinds: cup complete, handle formed, near the line, first green close, second green close, signal, rejected (reason), line dropped (reason), left the list (reason), waiting for the retest, bought, skipped (reason), ran away without a retest, closed below the 100-day average, stop, target, sold, split or bonus, stopped trading, prices to check. `story()` gives the main ones for a trade.
- Store them for stocks that reach the watch lists, a signal or a trade, not for all 3,119.

## 9. LIVE and REBUILT

- At the first start, both versions are filled in from **1 January 2026**, all marked `REBUILT`. The 8-stock accounts also start on that day. 1 HOUR the same. 15 MIN starts with its first candle, on 5 October 2026.
- `LIVE` = the app had saved the signal (raw plan: the second green close) before 09:00 on the buy day. On 1 HOUR and 15 MIN: before the candle after the signal was over. A rebuilt trade never becomes live.
- The evening job may work out all trades again from the prices, which takes some seconds. But a saved LIVE signal, buy or sale is never changed or removed, apart from a split. If the new calculation differs from it by more than Rs 0.01, keep the saved one and show `CHECK PRICES`.

## 10. Correct results

`check.py` compares all of this.

**DAILY**, prices up to 30 December 2026:

| 2012 to 2026, after 0.4% costs | RAW PLAN | FINAL RULES | Nifty 500 |
|---|---|---|---|
| Signals | 7,449 | 516 | |
| Not bought | 1,244 ran away, 6 opened too low, 8 still waiting | 2 opened too high | |
| Trades | 6,191 | 514 | |
| Won | 84.7% | 33.7% | |
| Average trade | +22.2% | +17.6% | |
| Average winner / loser | +35.4% / −51.0% | +71.1% / −9.5% | |
| Worst 1 in 100 | −98.5% | −14.5% | |
| Average days held | 404 | 60 | |
| Ended | 5,124 target, 1,067 open | 257 stop, 248 average, 9 open | |
| Bought since January 2024 | 963 trades, average 0.0% | 95 trades, average −1.4% | |
| 8-stock account, a year | 7.8% | 40.4% | 13.3% |
| Deepest fall of the account | −42% | −35% | −38% |
| From 1 January 2026: trades, open | 403, 280 | 24, 8 | |
| 8-stock account from 1 January 2026 | Rs 10,40,806 | Rs 7,92,375 | |

The PDF report says 8% and 42% a year. It used parts of shares, and for the raw plan the middle of many random orders. "Open" includes shares that stopped trading (248 raw, 1 final).

**1 HOUR and 15 MIN**, candles up to 31 December 2026:

| After 0.4% costs | RAW 1 HOUR | RAW 15 MIN | FINAL 1 HOUR | FINAL 15 MIN |
|---|---|---|---|---|
| Signals | 5,133 | 1,387 | 502 | 45 |
| Not bought | 414 ran away, 16 too low, 8 waiting | 83 ran away, 1 too low, 2 waiting | 2 opened too high | 0 |
| Trades | 4,695 | 1,301 | 500 | 45 |
| Won | 66.0% | 50.7% | 31.8% | 24.4% |
| Average trade | +0.2% | −1.9% | −0.1% | −1.4% |
| Average winner / loser | +16.3% / −30.8% | +7.9% / −12.0% | +10.3% / −5.0% | +3.0% / −2.8% |
| Average candles held | 1,001 | 479 | 62 | 55 |
| Still open | 1,719 | 706 | 5 | 0 |
| 8-stock account, whole time | −14.2% | −12.2% | −4.0% | −5.8% |
| Nifty 500, same time | +18.9% | +8.2% | +18.9% | +8.2% |
| Paper trades from the start of section 9 | 1,844 | 1,301 | 93 | 45 |
| Their 8-stock account | Rs 7,61,703 | Rs 7,02,676 | Rs 7,37,854 | Rs 7,53,561 |

| File in `expected` | What it holds |
|---|---|
| `raw-trades-2012-2026.csv`, `final-trades-2012-2026.csv` | Every trade |
| `raw-paper-from-1-jan-2026.csv`, `final-paper-from-1-jan-2026.csv` | The rebuilt trades, with the shares in the 8-stock account |
| `…-watch-list-30-dec-2026.csv`, `…-31-dec-2026.csv` | FIRST GREEN CLOSE, NEAR THE LINE and RADAR |
| `final-signals-10-days-….csv` | JUST CROSSED of the final rules |
| `raw-trades-1-hour.csv`, `raw-trades-15-min.csv`, `final-trades-1-hour.csv`, `final-trades-15-min.csv` | Every trade of the short charts. Days are written as yyyymmddhhmm, the start of the candle |
| `…-1-hour-31-dec-2026-close.csv`, `…-15-min-31-dec-2026-close.csv` | Watch lists and JUST CROSSED after the last candle of 31 December |
| `…-31-dec-2026-12-15.csv` | The same at 12:15 that day: 1 HOUR up to the 11:15 candle, 15 MIN up to the 12:00 candle. Use them to test an update during the day |
| `figures.json` | All figures, with more decimals |

The 31 December lists come from adding that day with the four files in `nse-31-dec-2026`. Use them as the test of the evening update.

## 11. Cases to test

| Case | Correct result |
|---|---|
| Final: the high reaches 97% of the line on day 19 after the rim | The cup is not complete yet, keep following |
| A body goes above the line before the cup is complete | The line is dropped |
| Final: the cup completes and closes above the line on the same day | No signal, the handle starts the next day |
| Final: a red close above the line, then a green close above it | No signal on either day |
| Final: signal on handle day 25, and on day 26 | Passed, and rejected |
| Final: Nifty 50 below its average on the signal day | Rejected. Not bought later when the market recovers |
| Final: next open at exactly 1.08 × the signal close, and just above | Bought, and skipped for good |
| Final: the low touches the stop on the buy day | Sold that day at the stop |
| Final: the open is below the stop on a later day | Sold at the open |
| The close is exactly at the line | Not above it |
| Raw: the next green close comes 7 days after the first, and 8 days after it | Signal, and no signal: it counts as a new first close |
| Raw: a low exactly at 1.01 × line | Bought |
| Raw: the retest and the target on the same day | Bought that day. It cannot sell before the next day |
| Raw: the target is reached before a retest | Ran away, never bought |
| Raw: price falls 60% after the buy | Still held, no stop |
| Same stock, two lines | Two trades in TRADE SETUPS, one in the 8-stock account |
| A 1:1 bonus while held | Prices halved, shares doubled, same profit |
| The app was off for three days | All three days added in order, trades marked REBUILT where the signal was not saved in time |
| One of the four files is missing | Nothing is added, the page says which one, the old lists stay with their date |
| No INDmoney token | DAILY works, only live prices are missing. 1 HOUR and 15 MIN keep their last lists, with the date |
| 15 MIN at 12:15:10, the 12:00 candle is not final yet | Wait until 20 seconds after its end |
| 1 HOUR at 12:30 | The 12:15 hour is still running and is not used |
| FINAL 1 HOUR signal on the 15:15 candle | Bought at the open of the next morning's 09:15 candle |
| A stock enters the top 20% in this evening's update | It counts on the short charts from tomorrow |
| A cup on 15 MIN and another on DAILY in the same stock | Two separate lines, one on each chart |
| The 15-minute candles of one stock are missing for two hours | Left out of the short-chart lists, shown under data problems. All others work |
| An IPO scan is due while the chart candles are being fetched | The IPO requests go first |
| A restart, and two starts at once | Nothing is lost, doubled or changed |
