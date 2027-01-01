# IPO breakout strategy: complete rules

Version 1 January 2027: **the QIB rule is gone**, every mainboard IPO is taken. Indian mainboard IPOs on NSE. Prices in rupees, times in IST.

This file is enough to build the strategy exactly. It holds the rules, tested reference code, the data rules, every data problem found so far with its fix, the words the app shows, and the results a correct build must give. Backtest data ends on 28 December 2026.

It is a set of rules to test and follow, not investment advice. The example app only watches and keeps paper trades. It places no orders. "The app" below means that example app.

**Contents:** 1 Strategy in short, 2 Words used, 3 Which IPOs, 4 Setup and breakout, 5 Entry, 6 Late breakouts, 7 After buying, 8 Tested code, 9 Candle and price data, 10 Two sources disagree, 11 Bonus, split and other price changes, 12 Paper trades, activity and backtest, 13 Test cases, 14 Expected results, 15 Answer key, 16 Limits, 17 Edge cases

In messages, `SYM`, `X`, `N` and `D` stand for a symbol, a price, a number and a date. Dates are shown as `05 Nov 2026`, prices as `1,279.22`.

## 1. Strategy in short

1. Take every mainboard IPO. The QIB subscription is shown, but it is no rule: the person decides.
2. Let price fall at least 3% below the listing-day high, and let at least 2 hours pass.
3. On trading days 2 to 10, wait for a **green** 15-minute, 1-hour or daily candle that **closes above the listing-day high**. Any one chart is enough.
4. Buy at the next candle's open. Skip it if that open is more than 12% above the listing-day high.
5. The first stop is 10% below the listing-day high.
6. Use one of two exits, chosen before buying:

| | Shorter hold | Longer hold |
|---|---|---|
| Use it when | The money is needed for the next trade | The money can stay for a year or more |
| Raised stop: 1% above the buy price | Once price has reached **+12%** | Once price has reached **+20%** |
| At +25% | Sell half | Sell one third |
| At +50% | Sell the other half, trade closed | Nothing |
| Trail, on the daily close | 15% below the highest high | 25% below the highest high |
| Time limit | 120 trading days | None |

## 2. Words used

| Word | Meaning |
|---|---|
| H | The listing-day high: the high of the listing day's official daily candle (section 9.1 if there is none) |
| Trading day | A day on which NSE traded. The listing day is day 1. A weekday that is not on NSE's holiday list counts. A Saturday, Sunday or holiday counts if it has candles |
| 15-minute candles | 09:15, 09:30 and so on to 15:15 (25 on a full day) |
| 1-hour candles | They start at 09:15, 10:15, 11:15, 12:15, 13:15, 14:15 and 15:15. The last one lasts 15 minutes |
| Daily candle | The exchange's candle of the whole day. It "starts" at 09:15 and ends at 15:30 |
| Completed candle | Its end time has passed |
| Green candle | Close above its own open. Equal is not green |
| Breakout candle | The candle that gives the signal (section 4) |
| Buy price | The open of the candle after the breakout candle |
| First stop | 10% below H |
| Raised stop | 1% above the buy price |
| Highest high | The highest price since the buy, today included. On the buy day, only prices after the buy count |
| Trail level | The highest high less 15% (shorter hold) or 25% (longer hold) |
| Chart finished | This chart can give no signal for this company any more. The other charts still can |

**Exact numbers.** Use exact decimal numbers, never binary floating point: with floating point, 100 × 1.12 is 112.00000000000001 and a high of exactly 112.00 is missed.

- Every candle price is rounded half up to the paisa when it is read.
- The buy price is that rounded open.
- The first stop and the raised stop are rounded half up to the paisa and used like that. Example: H = 1,000.05 gives a first stop of 900.05 (from 900.045). Buy 1,266.55 gives a raised stop of 1,279.22 (from 1,279.2155).
- Every other level (3% line, 12% limit, raise trigger, targets, trail level) is compared **unrounded**. Round it only to show it. Example: the raise trigger of 1,266.55 at +12% is 1,418.536, shown as 1,418.54. A high of 1,418.54 reaches it, 1,418.53 does not.

## 3. Which IPOs

- **Mainboard only.** SME IPOs are dropped first, before their data is checked, so they cause no messages.
- **QIB is only shown.** Until 31 December 2026 a final QIB above 50 was needed. Now any figure, or none, gives the same signals and paper trades. Show the figure after bidding has closed, not one from during the bidding. A figure that is not known is shown as n/a.
- **Listing date:** take the **earliest candle of all charts together** (ask for daily candles from 10 days before the listing date). If it is from before or after the listing date, the date is wrong. So is a listing date on which NSE was closed. Report the company and give no signal. A single chart that starts later is not an error (section 9.1).
- **Symbol:** match a new listing to its exchange symbol by ISIN, not by name.
- The series can be EQ, BE or BZ.

### 3.1 Data about a company

| Case | Rule | Shown |
|---|---|---|
| Board or listing date unknown | No signal | `SYM: not checked, missing or invalid listing date, board.` (only what is missing) |
| SME | Dropped silently: no line about its data, even if it is broken | Nothing |
| InvIT or REIT in the IPO list | Not a share, never checked | `Not a share (InvIT or REIT)` |
| Listing date is not a trading day | No signal | `SYM: not checked, listing date 09 Aug 2025 is not a trading day.` |
| The earliest candle of all charts is **before** the listing date | The date is wrong. No signal | `SYM: its first candle is from 04 Aug 2025, before its listing date 05 Aug 2025. Check listing_date in companies.csv.` |
| The earliest candle of all charts is **after** the listing date | The date is wrong too (or the listing day is missing on every chart). No signal | The same line with `after` |
| Only one chart starts after the listing date | Not an error: see section 9.1 | |
| Listing day not over | Nothing is shown before the listing day's close (15:30) | `Listing day, checked after the close` |
| The same symbol twice in the typed company file | The first row is used | `companies.csv row N: duplicate symbol SYM, the first row is used.` |
| A symbol is upper-case letters, digits, `&`, `_` or `-`, at most 20 | Else the row is skipped | `companies.csv row N: invalid symbol '...', row skipped.` |
| A bad value in the typed file | That value counts as unknown | `companies.csv row N: bad listing_date '5/8/25', expected YYYY-MM-DD.` |
| Exchange series | EQ, BE or BZ only, in that order of choice | `not in INDmoney's NSE list. Check the symbol in companies.csv`, or `INDmoney lists it only in NSE series N, not as a mainboard share (EQ, BE, BZ)` |

### 3.2 Where the list of IPOs comes from

These rules are those of the example app's two public sources (INDmoney's IPO pages and NSE's share list). Any other source will do if it gives the same facts.

| Case | Rule | Shown |
|---|---|---|
| Subscription figures are **final** | Bidding has closed, the total and QIB are above 0, the source's update time is 17:00 or later on the closing day, and that day is past. A final figure never changes | A final figure, else n/a |
| QIB of exactly 0 | Never final: it is read again | n/a |
| Typed file and IPO list disagree (QIB by more than 0.01, listing date, board) | The typed file wins | `SYM: companies.csv and the IPO list disagree (QIB 60 / 61.5). companies.csv is used.` |
| A share that should be listed (planned date, else closing date + 7 days) is not in NSE's list | Say so, for up to 115 days | `SYM: not scanned. It should be listed by now, but it is not in NSE's share list. Add it to companies.csv if it is listed.` |
| A source cannot be read or its layout changed | Keep and use the saved list. A changed layout is never an empty list or a zero | `IPO list: indmoney.com/ipo could not be read (HTTP 503). The list saved on D is used.` |
| Saved list older than 45 minutes, or the last update failed | Say that it is old | `IPO data is old, last updated D IST.` |
| How often | Read the sources at most every 15 minutes (NSE's list every 4 hours, 30 minutes while a listing is awaited). One request a second, at most 40 detail pages and no new one after 60 seconds in a round. A lost connection ends the round. SME pages are not asked for | |
| The last update did not finish | | `IPO list: the last update did not finish, so new listings may be missing.` |
| NSE's list cannot be read | Use the saved one | `NSE share list could not be read (HTTP 403). The one saved on D is used.` |
| A replay of a past day without a saved list | Only the typed companies are scanned | `No IPO list is saved yet, so only companies.csv is scanned. Run --live without --as-of to collect it.` |
| Market capitalisation cannot be had | It is not part of any rule | `Market cap: not available (reason).` |

Why a company is not traded, in the IPO list: `Not open yet`, `Bidding open`, `Not listed yet`, `Not in NSE's list`, `Not scanned`, `Watching, day 6`, `Watching, day 6. See data problems`, `Not checked, board unknown`, `Not checked, see data problems`.

## 4. Setup and breakout

Work on each chart separately, in time order, with completed candles only.

1. **Start.** On the 15-minute and 1-hour charts, start with the first candle after the listing-day candle that has that chart's highest high. If two are equal, use the first one. On the daily chart, start with day 2. A 15-minute or 1-hour chart without a listing-day candle gives no setup and no breakout (show it).
2. **The first candle on day 2 or later that closes above H decides the chart.** A close equal to H is not above it. A wick above H means nothing.
3. **The setup must already be ready at that candle:**
   - The lowest low of the candles **before** it is at or below 0.97 × H.
   - At least 120 minutes of candles have passed since the start, **including** this candle. A 15-minute candle counts 15. Every 1-hour candle counts 60, also the short 15:15 one. So the 8th 15-minute candle or the 2nd 1-hour candle is the earliest.
   - On the daily chart, at least one full daily candle lies between, so day 3 is the earliest breakout.
4. **Not ready:** this chart is finished, whatever the candle's colour.
5. **Ready and green:** this is the breakout.
6. **Ready but red or flat:** no breakout. The setup stays valid, and the next green close above H is the breakout.
7. **Several charts:** the breakout candle that **closes** first wins. If two close at the same time, the shorter chart wins.
8. A company gives one signal only, ever.

Small points that change results:

- A wick above H during the 2 hours does not restart the clock.
- The breakout candle's own low does not count towards the 3% fall.
- There is no retest entry. Waiting for a retest missed 12 of the first 53 trades and lowered the total profit.
- There is no volume rule. Falling volume before the breakout made no clear difference.
- The green candle is a choice of the strategy's owner. It removed 1 of the first 53 trades and is not a proven edge.

### 4.1 Counting, with examples

H = 1,000 in all of them. The 3% line is 970.

| Case | Rule | Example |
|---|---|---|
| The fall | A low of exactly the line is enough | Low 970.00 counts, 970.01 does not |
| The 2 hours | Counted from the candles there are: 15 for each 15-minute candle, 60 for each 1-hour candle. The night, a missing candle and a candle without trades add nothing | Peak at 14:15 on day 1: the 14:30 to 15:15 candles are 4, then 4 more from 09:15 on day 2 make 120 |
| First possible breakout | The 8th 15-minute candle or the 2nd 1-hour candle after the peak | 7th candle closes 1,005: chart finished |
| Equal listing-day highs | The first of them is the start | 1,000 at 09:15 and at 09:45: count from 09:15 |
| The peak candle | The listing-day candle with the high counts neither for the 2 hours nor for the fall. Only candles after it | Its low of 960 does not count |
| The rest of the listing day | On the 15-minute and 1-hour charts, the candles after the peak count for the 2 hours and the fall | |
| Daily chart | The listing day counts for nothing: the fall must be in a daily candle from day 2 on, before the breakout candle | Day 2 low 965, day 3 closes green above H: breakout |
| Day 1 | No breakout on the listing day, whatever its candles show | |
| Day 61 | Not looked at any more. A day-60 breakout at the close is bought at the day-61 open | |
| Close equal to H | Not above | Close 1,000.00: nothing |
| Red or flat close above H, setup ready | No breakout, setup stays | 1,010 to 1,005 |
| A green close whose open is unknown (built hour, section 9.2) | Not a breakout, and the chart is not finished | |
| A candle whose close is unknown | Its close decides nothing. Its high and low still count | |
| 15-minute green and 1-hour red close together | Only the 15-minute chart broke out | |
| Charts closing at the same moment | The shorter chart is the first. All breakouts are listed | 15-minute 10:00 and 1-hour 09:15 both end 10:15 |
| A later breakout on another chart | Listed, changes nothing. It does not undo a skip | |
| Holiday | Not a trading day, unless it has candles | 15 Aug does not count |
| A chart without a listing-day candle (15-minute or 1-hour) | **No setup and no breakout on it.** The daily chart is not affected | `SYM: no listing-day candles in the 15m data, so no signal is given from it.` |

## 5. Entry

Buy at the open of the **exact next candle** of the chart that gave the breakout (5.1 says which chart's candle counts). After a daily breakout or a day's last candle, that is the next trading day's 09:15 open.

| Next open | What to do |
|---|---|
| More than 12% above H | Skip, for good. Exactly 12% is allowed |
| From H up to 12% above | Buy |
| Below H, above the stop | Buy, with a note that it opened below the high |
| At or below the stop (0.90 × H) | Skip, for good |
| That candle has one price only (high = low) | Buy signal, with a warning that the share may be locked at its circuit |
| No chart has a candle starting at that moment (5.1) | "Entry price unknown, data missing". Never use a later candle's price |

- Wait 15 minutes for a missing entry candle before showing "unknown". If it arrives later, fill in the price.
- A breakout on day 10 is bought on day 11 when the next candle is on day 11. That is still a main-window trade.
- Show a skipped trade with its reason. If it just vanishes, it looks like a fault.
- Show a signal or a skipped trade for 9 trading days after the breakout day.

### 5.1 Which candle gives the price

The buy price is the open at one exact moment: the start of the candle after the breakout candle. Take it from the **breakout chart's** candle that starts then. If that chart lacks it, take the candle of **another chart that starts at the same moment**, the shorter chart first (15-minute, 1-hour, daily). If **no chart** has a candle that starts then, it is "Entry price unknown, data missing". A later candle is never used.

| Example (a 15-minute breakout in the 15:15 candle of day 2; the moment is 09:15 of day 3) | Result |
|---|---|
| The 15-minute chart lacks 09:15, but the daily candle of day 3 has started and opens at 1,006.00 | Buy at 1,006.00 |
| No chart has a candle starting at 09:15; the 15-minute chart has one at 09:30 | "Entry price unknown, data missing". The 09:30 open is not used |

| Case | Rule |
|---|---|
| An hour built from 15-minute candles | Never gives the buy price |
| The candle has only started | Its open is the buy price. High, low and close are not looked at |
| A candle without trades | It is no candle: the same rule goes on to the next chart |
| Breakout at the day's last candle, or a daily breakout | The moment is the next trading day's 09:15. A Friday breakout is bought on Monday, or later after holidays |

### 5.2 The limits and the words

H = 1,211.00: stop 1,089.90, 12% limit 1,356.32.

| Case | Limit | Shown |
|---|---|---|
| Waiting for the open | | `Breakout closed, waiting for the next open` |
| Candle not there 15 minutes after the expected time | | `Entry price unknown, data missing` and `Check the real open.` If it arrives later the price is filled in |
| Open too high | above H × 1.12, unrounded. 1,356.32 buys, 1,356.33 does not | `Skipped, do not buy`: `the next open, 1,380.00, was 13.96% above the listing-day high. The limit is 12%.` |
| Open at or below the stop | ≤ the rounded stop | `the next open, 1,089.90, was at or below the stop loss.` |
| Open below H, above the stop | | Note `Opened below the buy range. The PDF still buys at this open.` (the "PDF" is the strategy owner's first description; you do not need it, and your own build can leave that second sentence out) |
| Entry candle has one price only, once completed | high = low | Note `One price only, may be locked at the circuit. Check that you can buy.` |
| A completed candle after the buy reached the first stop before the trade was noticed | low ≤ stop | `Stop loss already hit at D` |

The buy range is shown as H to H × 1.12, both rounded. Where the rounded top is above the unrounded limit, an open at exactly the shown top is skipped: H = 1,000.05 shows 1,120.06 and skips 1,120.06.

A signal shows: listing-day high, each breakout candle with chart, time, open and close, buy range, first stop, buy price and time, the price at which each hold raises its stop (`once price reaches 1,418.54 (+12%), move the stop to 1,279.22 from the next trading day`), and the targets.

Signals are listed in this order: confirmed, breakout closed, entry unknown, setup formed (nearest to H first), skipped.

## 6. Late breakouts

The main window is days 2 to 10. Keep watching until the close of day 60 and label later breakouts. The person decides on those. All other rules stay the same.

| Breakout day | Label | Past trades | Shorter hold | Longer hold |
|---|---|---|---|---|
| 2 to 10 | Main window | 58 | +8.1%, 76% won | +11.3%, 59% won |
| 11 to 20 | Late: weak for the shorter hold | 17 | +1.1%, 47% won | +12.3%, 53% won |
| 21 to 60 | Very late: few past trades | 24 | +8.3%, 71% won | +32.4%, 62% won |

A few big winners lift the late longer-hold results. Without the best 3 trades they are −1.5% (days 11 to 20) and +6.8% (days 21 to 60). Days after 60 were not tested.

While a company waits, show its trading day and how far its last price is below H. List the nearest first.

### 6.1 When a company is finished

| Case | Condition | Shown |
|---|---|---|
| All three charts finished | and no doubtful or missing data | `Finished, broke out before the setup was ready` |
| No breakout | day 60 has closed (15 minutes ago), its candle is there, no doubtful data | `No breakout in 60 days` |
| Signal or skip is old | after the close of the 9th trading day after the breakout day | `Breakout on day 4 (07 Aug 2025), no longer shown`, `Skipped after day 4 (D), no longer shown` |
| Old listing | after the close of day 69 (60 + 9) | `Past day 69, no longer shown` |
| A closure may be missing from the holiday list | the day count would end a day early | The company stays, with `SYM: no candles for D, counted as a trading day. If NSE was closed, add it to nse_holidays.csv.` until the real last day has closed |

A company that is already finished keeps its reason (for example `No breakout in 60 days`) after day 69. `Past day 69, no longer shown` is said only where there is no earlier reason.

The labels on a breakout are `MAIN WINDOW` (days 2 to 10), `LATE: weak for the shorter hold` (11 to 20) and `VERY LATE: few past trades` (21 to 60). A waiting company shows `Now 4.2% below.` or `Now 1.3% above.` and `Trading day 6 of 10.`, after day 10 `Trading day 14 of 60. The main window ended on day 10.`

## 7. After buying

Do these checks in this order on every trading day, starting on the buy day.

**During the day**

1. **Stop.** Low at or below the current stop: sell everything left at the stop. If the day opened below the stop, sell at the open.
2. **Targets.** High at or above the target: sell that part at the target. If the day opened above it, sell at the open. Shorter hold: half at 1.25 × buy price, the other half at 1.50 ×. Longer hold: one third at 1.25 ×. The sale price is the **unrounded** target: 1.25 × 1,266.55 = 1,583.1875, shown as 1,583.19, and 39 shares book 12,348.86.
3. If the stop and a target were both touched on one day, **count the stop first**, also when the day opened above the target: everything is then sold at the stop.

**After the close**

4. **Highest high.** Update it with today's high.
5. **Raised stop.** Once the highest high is at least **1.12 × buy price (shorter hold)** or **1.20 × buy price (longer hold)**, the stop becomes 1.01 × buy price **from the next trading day**. If today's close is already at or below that new stop, sell everything left at the next open. The stop never moves down.
6. **Trail.** If today's close is more than 15% (shorter) or 25% (longer) below the highest high, sell everything left at the next open. The trail works from the buy day on, not only after a target.
7. **Time limit, shorter hold only.** The buy day is day 0. After the close of the 120th trading day after the buy day, sell everything left at the next open.

Special days:

- **Buy day:** use only prices after the buy. The day's high or low may have come before it.
- **Locked at the circuit** (high = low for the whole day): nothing can be sold. Try again on the next trading day. A sale that was already due stays due.
- **A sale that is due** happens at the next day's open, before that day's stop and targets are looked at.
- Only a completed daily candle sells, raises the stop or triggers the trail.

**Costs:** take 0.5% of the buy amount off each trade once. Results are before tax.

**Position size:** shares = rupees you are ready to lose ÷ (buy price − stop). This is advice for a real buy; the paper trades always use ₹1,00,000. With ₹5,000 at risk, a buy at 160.90 and a stop at 141.30, that is 255 shares.

### 7.1 Borders and order

Buy price 100, H 100, first stop 90, unless said.

| Case | Rule | Example |
|---|---|---|
| Stop | low ≤ stop sells | Low 90.00 sells, 90.01 does not |
| Target | high ≥ target sells that part | High 125.00 sells, 124.99 does not |
| Both targets on one day (shorter) | Both halves are sold that day | High 150: half at 125, half at 150, reason `targets` |
| Gap over a target | Sold at the open | Open 160: that day's parts sold at 160 |
| Raise trigger | highest high ≥ buy × 1.12 (longer 1.20) | 112.00 raises, 111.99 does not |
| Raised stop | From the next day. It never moves down | Close 100.50 on the day: sell at the next open. Low 100 that day with close 105: nothing sold |
| Trail | close **below** the trail level, strictly | Highest 140, shorter: 119.00 holds, 118.99 sells at the next open |
| Time limit | Counts the **daily candles** of the trade, buy day = 0, special sessions too. A missing daily candle moves it by a day. The date shown in advance counts trading days on the calendar | Bought 26 Oct 2026: 23 Apr 2027 (one special session on the way, Sunday 08 Nov 2026) |
| Several reasons at one close | One is due, in this order: raised stop, trail, time limit | |
| Sale due | Next open, before stop and targets. It stays due over locked days | Exit reason `15% trail`, `25% trail`, `raised stop` or `time limit` |
| Exit reasons | `stop`, `raised stop`, `targets`, the trail, `time limit`, `open` | |

### 7.2 The buy day

Only prices after the buy count for the stop, the targets and the highest high. The close counts as usual.

| Case | Rule |
|---|---|
| The "open" of the buy day | Is the buy price: a stop or target sale that day is never at the day's own open |
| Bought at the 09:15 open | The whole day counts |
| Later buy | High and low of the 15-minute candles that start at or after the buy time, else of such 1-hour candles |
| Later buy, neither there, in a backtest | The whole day counts. State this as a limit |
| Later buy, neither there, a paper trade whose app saw prices after the buy | Those prices, the buy price and the day's close. `INDmoney has no candle of the buy day from after the buy, so the prices the app saw that day count.` |
| Nothing seen, buy day less than 10 trading days ago | Only the buy price and the close. `No prices of the buy day from after the buy are known, so its high and low are not counted. Check it.` |
| Nothing seen, 10 or more | The whole day. `No prices of the buy day from after the buy are known, so its whole range counts. The exit may be wrong.` |

### 7.3 Circuit days

A day whose daily candle has high = low (on the buy day too, the whole day's candle is meant): no sale at all, also none that is due. The checks after the close still run, so such a day can raise the stop (H 100, buy 100, locked at 112: stop becomes 101) or make the trail due. A live price below the stop on such a day shows `BELOW STOP, locked, not sold`.

## 8. Tested code

This Python code is taken from this file and run by the app's tests. On the test pack (section 14.1) it gives 58 signals, 2 skipped and 153 without a signal, with the charts, times and buy prices of those 58. On thousands of invented price series its exits are those of the app. The candles must already be cleaned as section 9 says, and prices must be `Decimal` (section 2).

```python
from collections import namedtuple
from decimal import ROUND_HALF_UP, Decimal
from fractions import Fraction

# start: datetime of the candle's start (IST). day: trading day, the listing day is 1.
# Prices are Decimal, rounded half up to the paisa. open or close is None where it is not known
# (a 1-hour candle built without its first or last 15-minute candle).
Candle = namedtuple("Candle", "start day open high low close")
MINUTES = {"15m": 15, "1h": 60}          # the short 15:15 one-hour candle also counts 60

def paisa(value):
    return value.quantize(Decimal("0.01"), ROUND_HALF_UP)

def breakout(chart, candles, H, last_day=60):
    """The breakout candle of one chart, or None. chart: "15m", "1h" or "1d".
    candles: only completed ones, oldest first."""
    if chart == "1d":
        rows = [c for c in candles if c.day >= 2]
    else:
        first_day = [c for c in candles if c.day == 1]
        if not first_day:
            return None                   # no listing-day candles: do not guess, report it
        peak = max(first_day, key=lambda c: c.high)      # the first one, if equal
        rows = [c for c in candles if c.start > peak.start]
    minutes = seen = 0
    lowest = None                         # of the candles BEFORE the current one
    for c in rows:
        if c.day > last_day:
            return None
        minutes += MINUTES.get(chart, 0)  # this candle's own time counts
        long_enough = seen >= 1 if chart == "1d" else minutes >= 120
        if c.day >= 2 and c.close is not None and c.close > H:
            if not long_enough or lowest is None or lowest * 100 > H * 97:
                return None               # closed above too early: this chart is finished
            if c.open is not None and c.close > c.open:
                return c                  # green: this is the breakout
        seen += 1
        lowest = c.low if lowest is None else min(lowest, c.low)
    return None

def entry(open_price, H):
    """open_price: the open of the exact next candle, rounded to the paisa."""
    if open_price * 100 > H * 112:
        return "SKIP: more than 12% above the listing-day high"
    if open_price <= paisa(H * 90 / 100):
        return "SKIP: at or below the stop"
    return "BUY"

HOLDS = {  # raise_at, trail: per cent. parts: (gain in per cent, share of the first quantity)
    "shorter": dict(raise_at=12, parts=[(25, Fraction(1, 2)), (50, Fraction(1, 2))],
                    trail=15, max_days=120),
    "longer":  dict(raise_at=20, parts=[(25, Fraction(1, 3))], trail=25, max_days=None),
}

def follow(buy, H, days, hold, after_buy=None):
    """days: daily candles, the buy day first. after_buy: (high, low) of the buy day from
    after the buy. None: the whole day counts. For "only the buy price and the close"
    (section 7.2) pass (max(buy, close), min(buy, close)).
    Returns (sales, share left, stop, highest high, pending sale).
    A sale is (start of the day's candle, price, share of the first quantity, reason)."""
    rule = HOLDS[hold]
    stop, highest, left = paisa(H * 90 / 100), Decimal(0), Fraction(1)
    parts, sales, pending, raised = list(rule["parts"]), [], None, False
    for number, d in enumerate(days):     # the buy day is 0
        open_ = buy if number == 0 else d.open
        high, low = after_buy if number == 0 and after_buy else (d.high, d.low)
        if d.high != d.low:               # else locked at the circuit: nothing can be sold
            if pending:                   # decided at an earlier close
                sales.append((d.start, open_, left, pending))
                return sales, Fraction(0), stop, highest, None
            if low <= stop:               # the stop comes before the targets
                sales.append((d.start, min(stop, open_), left, "raised stop" if raised else "stop"))
                return sales, Fraction(0), stop, highest, None
            for part in list(parts):
                goal = buy * (100 + part[0]) / 100
                if high >= goal:
                    share = min(part[1], left)
                    sales.append((d.start, max(open_, goal), share, f"+{part[0]}%"))
                    left -= share
                    parts.remove(part)
            if not left:
                return sales, left, stop, highest, None
        # after the close
        highest = max(highest, high)
        if not raised and highest * 100 >= buy * (100 + rule["raise_at"]):
            raised, stop = True, max(stop, paisa(buy * 101 / 100))   # from the next trading day
            if d.close <= stop:
                pending = "raised stop"
        if not pending and d.close * 100 < highest * (100 - rule["trail"]):
            pending = f"{rule['trail']}% trail"
        if not pending and rule["max_days"] is not None and number >= rule["max_days"]:
            pending = "time limit"
    return sales, left, stop, highest, pending

def result(buy, sales, left, last_close):
    """Return in per cent after 0.5% costs. What is left counts at the last close."""
    parts = [(price, share) for _, price, share, _ in sales] + [(last_close, left)]
    got = sum((price * share.numerator / share.denominator for price, share in parts), Decimal(0))
    return got / buy * 100 - 100 - Decimal("0.5")
```

`breakout` runs once per chart. Use `last_day=10` for the main window and `60` to keep watching. Then take the breakout whose candle **closes** first; on a tie the shorter chart. `entry` gets the open of the exact next candle (section 5). `follow` gets the daily candles from the buy day on; a sale that is still due (`pending`) happens at the next open.

## 9. Candle and price data

| Case | Rule |
|---|---|
| Unfinished candle | Never use its high, low or close. Only its open may be used, as an entry price |
| Daily close | Use only the exchange's daily candle, never the last 15-minute price. The two can differ |
| Daily candles missing completely | Never build a daily breakout from smaller candles |
| Internet or data login fails | Say "not scanned". Never show an old scan as a new one |

### 9.1 The listing day

| Case | Rule | Shown |
|---|---|---|
| Official daily candle there | H is its high | |
| None | A **full** listing day of 15-minute candles, else of 1-hour candles. Full means every slot that ends after 10:00 is there. Hours built from 15-minute candles do not count here | `Listing-day high taken from 15-minute candles.` or `Listing-day high taken from 1-hour candles.` |
| Neither | No signal | `SYM: not checked, candles are missing on the listing day D, so its high is not certain. Add the daily candle.` |
| Auction noise | Where there is a daily candle: ignore listing-day 15-minute and 1-hour candles whose high is below the daily low. Normal listing-day trading starts at 10:00 | Daily low 950, a print at 800 at 09:30: ignored |
| No listing-day candle on the 15-minute or 1-hour chart | Do not guess that chart: no signal from it. The others still count | `SYM: no listing-day candles in the 15m and 1h data, so no signal is given from it.` |
| The daily high does not fit the day's intraday candles | section 10 | |

### 9.2 Intraday candles

| Case | Rule | Shown |
|---|---|---|
| A 1-hour candle is missing | Build it from the 15-minute candles of its hour. A 1-hour candle of the provider wins over a built one | |
| Built hour without its first 15-minute candle | Its open is unknown: it cannot be green. This is so on the listing day too, where it changes nothing, as no breakout is possible then | |
| Built hour without its last 15-minute candle | Its close is unknown: it cannot be a close above H and gives no last price | |
| Built hour that ended, last slot missing and nothing later | Not completed yet: the feed may be late | |
| Daily candle | Never built | |
| Times | A candle ends 15 minutes (15-minute), 1 hour (1-hour, never past 15:30) or at 15:30 (daily) after its start. Nothing is ever "up to" a time after now | |
| A chart is not there at all | The others work. A file that is open in another program is skipped | `X.csv: cannot be opened (is it open in Excel?), file skipped.` |
| Slot without trades (a share locked at its circuit) | Not missing, never used as a price | |
| Candle with high below low, a zero price, open or close outside high-low, or a time outside 09:15 to 15:30 | Not used | `SYM: 2 15-minute candle(s) from INDmoney could not be used, first: high is below low.` (outside the session: silently) |
| Two candles for one time | One is used and the other reported: from the provider the first is kept, from a typed CSV file the later row | `SYM: 1 15-minute candle(s) from INDmoney could not be used, first: two candles for 05 Aug 2025 09:15.` or `X.csv row N: duplicate start '2025-08-05 09:15', the later row is used.` |
| Candles missing from the start to the breakout, on the breakout chart | Keep the signal. A missed early close could have finished that chart | Note `Candles missing, check the chart.` |
| Candles missing on any chart before the breakout (due 15 minutes ago) | Report | `SYM: 3 candle(s) missing in the 1h data, first 05 Aug 2025 10:15. An earlier breakout may be hidden.` |
| Candles missing after the breakout | Report: they cannot change the buy | `SYM: 2 candle(s) missing in the 15m data after the breakout, first D. A stop that was hit may not be shown.` |
| Special session | Its missing slots are not "missing candles": it may last only an hour | |
| Newest candle older than it should be | Report, still show the result | `SYM: data is behind, last candle ends 06 Aug 2025 11:00.` |
| A chart is empty 15 minutes after the listing day's close | Report | `SYM: INDmoney returned no 1-hour candles, so a breakout on that chart cannot be seen.` |

### 9.3 Daily candles: late, missing, wrong

| Case | Rule | Shown |
|---|---|---|
| Today's daily candle | Use it from 15:45. The official close can come after 15:30 | |
| Daily candle corrected later | Read it again at 09:00 of the next calendar day or later. Only then is a sale final | `CLOSED, not final` |
| A day on which the share traded (it has intraday candles) without a daily candle | Take it from NSE's official daily file (bhavcopy), series EQ, BE, BZ in that order, with the closing price, never the last traded price. NSE's prices are not rescaled after a split | `Daily candles of 2 day(s), first 05 Aug 2025, come from NSE's official daily file, because INDmoney has none.` |
| No daily chart at all (backtest) | NSE's file for every trading day since | The same |
| Today's is missing at 15:45 or later, live scan | The live quote stands in. It **can** give a daily breakout, and on a listing day it gives H | `Today's daily candle comes from INDmoney's quote, because its chart has none.` |
| Today's is missing, paper trade | The quote is a price only: it never sells, raises a stop or closes a trade | `LAST QUOTE of D, provisional, official close awaited` |
| A quote answer without a usable price (0, text, missing) | No price, no candle | |
| It cannot be replaced | Say so. The result can still change | `SYM: 1 daily candle(s) that INDmoney lacks could not be replaced, first D (NSE's daily file: HTTP 404).` and `A daily candle is missing, so this result can still change.` |
| NSE's file is refused, broken or for another day | No candle from it, ask again after 1 hour. At most 8 files for one scan, 60 for one backtest, one a second | |
| A daily candle that does not cover the day's intraday prices (by more than 0.5%; on the listing day only the lows from 10:00 are compared) | Probably saved before the close | `SYM: the daily candle of D does not cover that day's intraday prices. It may have been saved before the close, so replace it.` |

### 9.4 Holidays and special sessions

| Case | Rule | Shown |
|---|---|---|
| Holidays | Use NSE's official list for every year scanned | No dates for the year: `WARNING: nse_holidays.csv has no dates for 2028. Trading days may be counted wrongly. Add NSE's official list.` |
| A weekday without a candle of a company | It still counts as a trading day | `SYM: no candles for D, counted as a trading day. If NSE was closed, add it to nse_holidays.csv.` |
| Special session (Saturday, Sunday or holiday with candles) | A trading day. It counts for the window and the time limit | |
| Paper trades: two or more followed shares lack a weekday that the list calls open, and a later candle exists | Taken as a day NSE was closed | `No share followed has a daily candle of D, so it is taken as a day NSE was closed. If NSE was closed, add it to nse_holidays.csv.` |
| The same, no later candle yet | The statuses are not marked, one line says it | `... so the statuses may be old.` |
| Only one share lacks it | It is that share's missing candle | `... so a status may be old.` |
| No followed share has traded by 09:30 | | `No share followed has traded today so far. If NSE is closed today, add it to nse_holidays.csv.` |

### 9.5 Clock and access

| Case | Rule | Shown |
|---|---|---|
| Live scan | Look at the market as it was 20 seconds ago, so that a finished candle is final | |
| Computer clock more than 10 seconds fast or 60 seconds slow (against the data server) | Do not scan | `this computer's clock is 30 seconds fast, so unfinished candles would look finished...` / `... slow, so signals would come late...` |
| Token missing, refused or expired | Not scanned | `NOT SCANNED`, `INDmoney refused the access token (HTTP 401: ...). A token ends at 07:00 IST each day.` |
| No internet, or server errors | 3 tries (after 2 and 4 seconds), then not scanned | `INDmoney cannot be reached (TimeoutError). Check the internet connection.` |
| Request limit reached | Not scanned | `INDmoney's request limit was reached (...). Scan less often.` |
| One company fails | Only that one is left unchecked | `SYM: could not be checked (ValueError: ...)` |
| Outside 09:00 to 16:00 | The page scans every 15 minutes; after a failed scan it tries again as usual | |
| The page | With a scan every minute, a result older than about 6 minutes is marked overdue; the first live scan may take 10 minutes | |

### 9.6 Special to INDmoney

Another provider needs only the rules above.

| Point | Fact |
|---|---|
| Token | Ends at 07:00 IST every day |
| Request limit | 5 a second and 100,000 a day. The app sends at most 4 a second, and background work waits while a live scan runs |
| One request | A window that is too wide is cut short **without an error**. Ask at most 6 days of 15-minute, 14 days of 1-hour or 364 days of daily candles |
| Intraday candles | Only since August 2024. Older listings have daily candles only |
| Rows without volume | All four prices equal: a locked slot. Prices that differ: a fault, the candle counts as missing. A daily row without volume is missing |
| A day's first candle | Stamped with the first trade (09:38 after an auction). Move it to its normal slot |
| Today's daily candle | The chart may not have the official close before 15:45 |
| Old prices | Rescaled after a bonus or split, on the morning it takes effect or some days later |

### 9.7 Candles that are kept

| Case | Rule |
|---|---|
| Completed days | Fetch once and keep. Ask only for new days |
| Kept days | Compare with the provider's (the last 7 days at each live scan, a year each morning at 09:00 and with every new daily request). Any other price: fetch all charts of the company again, never join two scales |
| The daily answer lacks the last trading day | INDmoney can repeat an old answer for the same request. Ask once more for another moment, and add the day only if the days that both answers have are equal | |
| Two answers disagree about a finished day, even after that | No result for this company: `INDmoney gives different prices for the same finished day` |
| An empty answer for a window with weekdays | Do not trust it: ask again after 1 hour (backtest: at the next run) |
| A company with doubtful or missing candles | Ask for all of it again, at most once an hour |
| Kept file damaged | `SYM: the kept daily candles were damaged, so they were fetched again.` |
| Listing date corrected, or kept days dated after today (clock was ahead) | Throw the file away |
| Rows outside the asked days, rows without a time, days given twice | Not kept | |
| A fetch that stops half way | Keep what came and go on from there | |
| How far a live scan follows a listing | 115 calendar days; later nothing is asked | |
| Today's candles for several companies | Ask in groups of five; one bad code or a failed group costs only those companies | `INDmoney has no daily data for NSE_1` |

## 10. Two sources disagree

Candles from different providers differ a little. A close very near H can therefore count as a breakout with one provider and not with another.

- Use **one** provider for all candles of a trade. Do not mix two providers inside one chart, except for the missing daily candles in section 9.
- H comes from the daily candle. If the daily high is **below** the highest intraday price, or **more than 2% above** it, show a warning and ask the person to check the listing-day high.
- If other parts of the daily and intraday price range differ by more than 0.5%, show a warning.
- A warning does not change H and does not hide the signal.
- If a price that was already saved comes back different, compare the open, high, low and close of the buy day with the saved ones. A change of up to 2% is a small correction: use the new candles, and leave a buy that is already booked as it was. A larger change goes to section 11.
- If two sources disagree about a company's listing date, board or QIB, show it as a data problem. A figure that the person typed in wins.

| Case | Rule | Shown |
|---|---|---|
| 1-hour and 15-minute candles of the same hour differ by more than 0.5% in range or close | Warn | `SYM: 1 1-hour candle(s) do not match the 15-minute ones, first D. One may have been saved before it finished, so replace both.` |
| Daily high below the highest intraday high, or more than 2% above it | Warn. H does not change. Compare with **all** completed listing-day 15-minute and 1-hour candles, also those ignored as auction noise (9.1): a daily high that is far too high would make all of them look like noise | `SYM: the listing-day high is 1,030.00, but the highest intraday candle that day is 1,000.00. Check both, because every price here depends on it.` (1,020.00 is still accepted, 1,020.01 is not) |

## 11. Bonus, split and other price changes

A bonus issue or a split makes the price jump without any loss. Taken as a real fall, it would trigger the stop by mistake. There are two moments to handle.

### A. The provider has already rescaled its old prices

Compare the saved candle of the buy day with the new one.

1. The ratio is `b ÷ (a + b)`, with a and b whole numbers from 1 to 10: a new shares for every b held. A 1:1 bonus gives 1/2. A split from ₹10 to ₹2 gives 1/5.
2. The ratio fits if every new open, high, low and close is within ₹0.06 of the old price × ratio. If several fit, take the one with the smallest a + b.
3. If it fits, change the trade like this:

| Value | Change |
|---|---|
| Buy price, stop, raised stop, targets, highest high, H | × ratio |
| Number of shares | ÷ ratio |
| Rupees invested, profit already booked | No change |
| A fraction of a share | Stays in the value of the trade |

4. Show a note on the trade: `Split or bonus found on D: prices x 1/2, shares x 2. The amount is unchanged. Check it.`
5. Fetch **all** old candles of that company again. Never join rescaled and old prices in one chart.

**Example:** bought 100 shares at 1,000, stop 900. After a 1:1 bonus: 200 shares at 500, stop 450. The rupees invested stay 1,00,000.

### B. The price jumps overnight and nothing is rescaled yet

This applies when a day after the buy day opens **18% or more below** the last close (at or below 0.82 ×) or **more than 35% above** it.

1. Show **CHECK PRICES** and the stop price. Sell nothing because of this jump, and leave the trade out of the profit totals.
2. Add one of these sentences, whichever is true:
   - "Check for a bonus or split. If there is none, your stop was hit."
   - "Check for a bonus or split. If there is none, your stop was not hit."
   - "The app cannot tell if the stop was hit, so compare the price with your stop yourself."
3. If the provider rescales its prices, use part A and carry on.
4. If nothing is rescaled within **10 trading days**, the day of the jump included, treat the jump as real. Count the prices as they are.
5. Save what the message needs, so that a restart shows the same message.

### C. No clean ratio fits

A demerger, a rights issue or a wrong candle gives no clean ratio. Show CHECK PRICES, sell nothing, and leave the trade out of the totals. There is no button to confirm it: it stays until the provider's prices fit again (checked every hour). Also CHECK PRICES: the daily candle of the buy day is gone.

Shown: `INDmoney changed the old prices of this share by -16%, which is no clear split or bonus. Nothing is counted as sold until this is solved.` or `INDmoney no longer gives the daily candle of the buy day. Nothing is counted as sold until this is solved.`

### D. Details of parts A to C

| Case | Rule | Example |
|---|---|---|
| Small correction | All four prices of the buy day within 2%: same scale. The buy price stays | 1,000 becomes 1,005 |
| Which day is compared | The buy day's daily candle as saved, once it was read at 09:00 of the next day or later | |
| Before that is saved | Compare the open of the candle at the buy time (15-minute, 1-hour; daily for a 09:15 buy) with the buy price. Without one, the buy price must lie in the buy day's range, with 0.5% to spare | |
| Fraction of a share | Shares shown are rounded down | `A fraction of a share is part of the value.` |
| A split, then a part sale | The part is decided on the shares as bought, so the money is the same as without the split | 1:1 bonus after the raise: stop 101 becomes 50.50, same profit |
| Jump seen during the day | The quote's open is 18% lower or over 35% higher than yesterday's close: CHECK PRICES at once | |
| Yesterday's close in the quote differs by more than 5%, open does not jump | Do not use the quote or today's candle: `PRICE OLD` | `The quote and the saved candles are on different scales. A split or bonus?` |
| A jump on the buy day | Not a jump: the rule starts after the buy day | |
| A hold that was sold before the jump | Not affected | |
| Jump older than 10 trading days, the jump day counted | The prices count as they are, and the trade has a note | `Price jumped -20% overnight on D. A split? Check it.` |
| While CHECK PRICES shows for a young jump | | `Price jumped -20% overnight on D. A split? Nothing is counted as sold because of it while INDmoney may still work it in, for 10 trading days.` |
| Live signals and the backtest | No CHECK PRICES there. The backtest only notes the jump | |

**The stop shown at CHECK PRICES.** `Stop price 90.00 (first).` or `(raised)`. If a day that could not be read may have raised it: `Stop price 90.00 (first), or 101.00 if it was raised before the change.` After a restart with nothing saved: `(first; a raised stop is not known after a restart)`.

**Hit or not.** Days traded after the change are certain. Days between the last good candle and the change may or may not have been rescaled: read each both as given and divided by the ratio (new price ÷ old price of the buy day).

| Answer | When |
|---|---|
| `If there is none, your stop was hit.` | A certain day is at or below the stop, or an earlier day is in both readings. A certain day below every possible stop is enough |
| `If there is none, your stop was not hit.` | No day is at or below it in any reading (with rounding to spare), the stop is known, every trading day is there, and in market hours there is a price of today no older than a minute |
| `The app cannot tell if the stop was hit, so compare the price with your stop yourself.` | All else: a day is lacking, no price today, no ratio (the four prices did not change alike), or the prices changed a second time |

It may add: `A sale was already due before that: 15% trail.`, `Another rule would sell: 15% trail.`, `Before the stop was reached another rule had sold: 15% trail.`, and `Provisional, from the live quote.`

### What this cannot see

- A small bonus such as 1 new share for every 5 held lowers the price by about 17%. That is under the 18% line, so until the provider rescales its prices it looks like a real fall. A person must check the company's announcements.
- A real crash of 18% or more also shows CHECK PRICES first. The message gives the stop, so the person can act at once.
- None of the 67 trades in the check on INDmoney's data had an overnight fall of 18% or more while it was open.
- The backtest is simpler: it only notes an open **more than 25% below** or **more than 35% above** the close before, while the trade was held: `Price jumped -30% overnight on D. A split? Check it.`

## 12. Paper trades, activity and backtest

### 12.1 Trades and money

- **Amount:** ₹1,00,000 for each trade and each hold. The views say: `PAPER TRADES: nothing is bought or sold for real. Rs 1,00,000 for each trade and hold.`
- **Shares:** ₹1,00,000 ÷ buy price, rounded down. If one share costs more: 0 shares, in no total, `One share costs more than Rs 1,00,000, so 0 shares.`
- **Costs:** 0.5% of the amount actually invested (shares × buy price), taken off from the start. A new trade begins at about −₹500.
- **Part sales:** whole shares, rounded down from the shares as bought. One third of 27 is 9, not 8: use an exact third. A part can be 0 shares: `sold 0 shares, because half of 1 is no whole share`. The last sale takes everything left.
- **Money:** costs, booked and open profit are each rounded half up to the paisa. P&L = booked + open − costs. Per cent is of the amount invested.
- **Example:** 96 shares at 1,040.15, price 1,096.00: open +5,361.60, costs 499.27, P&L +4,862.33, +4.87%.

### 12.2 Which trades are kept

| Case | Rule | Shown |
|---|---|---|
| Main-window signal | Added by itself at the signal's price and time, once for each company | |
| Late signal (day 11 to 60) | Only if the person asks, until the close of the buy day | `LATE, NOT ADDED`, after that `NOT TAKEN` |
| Refused | | `The last scan did not work, so the signal cannot be checked.`, `SYM is already a paper trade.`, `SYM has no late signal that can be added.`, `SYM could be added only until the close of D.` |
| Skipped | No trade | |
| Waiting for the open, or price unknown | Listed, not yet a trade | `WAITING FOR THE NEXT OPEN`, `ENTRY PRICE UNKNOWN` |
| `LIVE` or `REBUILT` | LIVE: saved on the buy day. REBUILT: worked out later from old candles. A rebuilt trade never becomes live | Totals for all trades and for live ones alone |
| First start, or more than 8 trading days without a scan | The missed buys are worked out from the history, as in the backtest, and saved together | `Filling in the past trades: ...` / `The past paper trades are being filled in. Wait until that is done.` |
| A company that cannot be worked out | Named, tried once at each start | `Could not be filled in, so past trades may be missing: SYM.` |
| The filling-in fails | Nothing is saved, tried again after 15 minutes | `The past trades could not be filled in: ...` |
| One faulty answer while filling in | Fetch that company once more before saving | |
| Win rate | Closed trades with P&L above 0, of the closed trades | |

A trade is followed until both holds are sold, however old the listing is.

### 12.3 Final and provisional

| Case | Rule |
|---|---|
| During the day | Nothing is sold or raised. The status says only what price has touched |
| Only a completed daily candle | sells, raises the stop, triggers the trail |
| A sale is **final** | when the candle of that day was read at 09:00 of the next calendar day or later, and the daily chart reaches that day. A Friday sale can be final on Saturday |
| Until then | `CLOSED, not final` and `Not final: the daily candle is read again after 09:00 on D.` or `Not final: the loaded daily chart has not reached that day yet.` |
| The corrected candle removes the sale | The trade is open again |
| Today's official candle in the evening, not yet in the daily chart | Save it with the trade, so that a due sale stays due after a restart. It never makes a sale final. A candle with the same open, high and low as the day before means the share did not trade |
| A finished hold | Its candles are not asked for again |
| A raised stop from today's candle | Shown with `from the next trading day` |

### 12.4 Prices

| Case | Rule | Shown |
|---|---|---|
| Market hours, 09:16 to 15:30 | Ask every 15 seconds, one request for all open trades | `LIVE 11:02:15` |
| No new price for more than 60 seconds, or the share is missing from the answer | Old price, with its time | `PRICE OLD 10:41:07` |
| The quote's open, high and low equal yesterday's candle | The share has not traded today: not used | `PRICE OLD, close of D` |
| Token ended or no internet | Old at once, ask again after 60 seconds | The message of section 9.5 |
| 15:30 until today's official candle | | `LAST PRICE 15:29:50, official close awaited`. From 16:30, or if the price is from before 15:29:00: `PRICE OLD 15:29:50` |
| Trading day, from 09:15, only an earlier close | | `PRICE OLD, close of D` |
| Before 09:15, holidays | | `CLOSE of D` |
| On the buy day before any candle | | `The buy price, no candle yet` |
| App started on a trading day at 09:15 or later, it is 15:30 or later, and a trade has no price of today | Ask once, only to see an overnight jump. An app started before the opening, or a holiday: do not ask | If none: `No price of today can be had, so a jump of today cannot be seen.` |
| Quote's high and low on the buy day | May be from before the buy: count only what was seen after it | |
| Drop from the highest high | (highest high − price) ÷ highest high | `6.73%` |
| Open trades | Valued at the last price, shown apart from closed ones | |

### 12.5 Status, first match wins

| No. | Status | When |
|---|---|---|
| 1 | `CHECK PRICES` | section 11 |
| 2 | `SELL AT NEXT OPEN: 15% trail` (or `25% trail`, `raised stop`, `time limit`) | A completed candle made a sale due. After today's open it adds `, opened at X, provisional`. Once that day is past without the sale in the candles: `SELL WAS DUE ON 07 Aug: ...` |
| 3 | `STOP TOUCHED TODAY, provisional` | today's low ≤ stop |
| 3 | `BELOW STOP, locked, not sold` | last candle had one price, at or below the stop |
| 4 | `BELOW TRAIL LEVEL, sold only if today's close is below X` | no official candle of today yet and the price is below the trail level |
| 5 | `TARGET TOUCHED TODAY, provisional` | today's high ≥ next target |
| 6 | `NEAR stop 1.20%, trail level 2.80%` | price within 3% above the stop or trail level (price ÷ level − 1 ≤ 3%), or a target within 3% (target ÷ price − 1) |
| 7 | `HOLD` | else |

Endings: `, provisional (live quote)`, `, CANDLE OF 07 Aug MISSING`, `, PRICE OLD`. What was touched earlier today stays. The stop works during the day, the trail level counts on the daily close only.

A completed trading day since the buy without a candle: `The daily candle of D is missing, so the status may be old.` and `This trade is left out of the P&L totals until the candle is there.` The app asks again every 15 minutes in market hours, else hourly. A share that could not be fetched: after 2 minutes in market hours, else 15.

Other notes on a row: `Waiting for its first daily candle.`, `Its candles could not be had (reason).` Totals say what they leave out: `+1,234.00 (1 left out, CHECK PRICES)`, `... CANDLE MISSING`, `... BEING WORKED OUT AGAIN`.

### 12.6 Restarts and files

| Case | Rule | Shown |
|---|---|---|
| Restart, or days without the app | Save only what was bought and what has finished. Work out the rest again from the daily candles: the result is that of an app that ran every day | |
| Restart without a token | Show the trades from the kept candles | |
| Saving fails | Do not take the change; try again later | `The paper trades could not be saved (OSError).` |
| Damaged file, or a newer version | Show no trade, change nothing | `... is damaged or cannot be read, so no paper trade is shown or saved. The file was not changed. ...` |
| File gone but its candles are there | Rebuild, and say what is lost | `... is missing although candles of paper trades are kept. The trades are rebuilt, but LIVE marks and trades added with ADD are lost. ...` |
| Two copies of the app on the same data | The second never writes over the first | `Another copy of the scanner changed the paper trades, so nothing is saved here. Close one and restart.` |
| Started while it already runs | It ends and never takes another port by itself | `The scanner is already running at http://127.0.0.1:8765/` |
| Another program on the port | | `Cannot start the page: port 8765 is used by another program. Close that program, or name another port, for example --web 8766.` |

### 12.7 A selling rule that changes

Save with each trade and hold which raise rule it uses. On the first start with a new rule, make a dated backup of the paper trades before anything is written; if the backup or the save fails, change and show nothing (`The paper trades could not be copied to a backup (OSError), so nothing was changed and they are not shown. Free some space and restart.`). The "next completed daily candle" is today's if the start is before 15:30, else the next day's.

| Saved trade | What happens |
|---|---|
| REBUILT, open or finished | Worked out again with the new rule for its whole life. Until a finished one is done: `CLOSED, OLDER RULE`, `Worked out with the older rule (+20%). It is being worked out again.`, left out of the totals, and `2 rebuilt trades are being worked out again with the new rule.` |
| LIVE, open | The old rule judges the days before, the new one from the next completed daily candle. A high already above the new trigger raises the stop with that candle. No sale is booked in the past |
| LIVE, sale final | Stays. `Sold under the older rule (+20%)` |
| LIVE, sold but not final | As LIVE open. It becomes final with the old rule. If the sale disappears, the new rule applies |
| An older app version opens the new file | It refuses it and changes nothing. The backup is the way back |
| A saved backtest result made with other rules | Not shown, no download: `OLDER RULES, RUN AGAIN. The saved result was made with other rules, so it is not shown.` |

### 12.8 The activity list of a stock

A click on a stock shows three blocks: **ENTRY**, **EXIT** and **ACTIVITY**. ENTRY is the same for both holds; EXIT and ACTIVITY follow the hold switch.

**ENTRY**, bought:

> Bought at 1,266.55 on 26 Oct 2026, 09:30, trading day 2.
> Why: the 15-minute candle of 09:15 closed green at 1,267.00, above the listing-day high of 1,211.00. Before that, price had fallen 16.3% below that high, and more than 2 hours had passed.
> First stop 1,089.90, which is 10% below the listing-day high.

A daily breakout says `the daily candle of D` and `a full day had passed`; exactly 120 minutes says `2 hours had passed`. An older save without the reason: `Breakout: ... candle of D, trading day N.` and `More was not kept, because an older version saved this trade.`

Not bought:

| Case | Text |
|---|---|
| Setup ready | `Waiting: needs a green close above 1,211.00. Now 4.2% below. Trading day 6 of 10.` |
| No 3% fall yet | `Waiting: price must first fall to 1,174.67 or lower, 3% below the listing-day high of 1,211.00, and at least 2 hours must pass. Lowest so far 1,190.00.` and the trading day |
| Fallen, 2 hours not over | `Waiting: at least 2 hours must pass after the high.` |
| Breakout closed | The Why line, then `Waiting for the next open, expected D. It is bought up to 1,356.32, 12% above the listing-day high, and only above the stop of 1,089.90.` |
| Skipped | `Skipped: the 15-minute candle of D broke out. The next open, 1,380.00, was 13.96% above the listing-day high. The limit is 12%.` |
| Price unknown | The Why line, then `Entry price unknown, no candle for D.` |
| Finished or no data | The text of section 6.1 or 3.2 |

A stock that is not bought has no EXIT rows: `Not bought, so there is nothing to sell yet.`

**EXIT**, one row for each rule, each with its price and a state: waiting, done or not used.

| Rule | Text | State |
|---|---|---|
| Stop now | `1,279.22. Sells everything if touched.` | `The first stop.` or `Raised once, on 05 Nov 2026. It was 1,089.90.` (today: `Works from the next trading day.`) |
| Stop moves up | `At 1,418.54 (+12%), to 1,279.22 (+1%).` After a changed rule add `Until D it was +20%.` | `Done on 05 Nov 2026` |
| First profit | `Half at 1,583.19 (+25%).` Longer: `One third at ...` | `Done on D`, or `Done on D, at the open of 1,600.00` |
| Second profit | `The other half at 1,899.83 (+50%).` Longer: `None. The rest follows the trail.` | |
| Trail | `Sell if a day closes below 1,422.31, 15% under the highest high of 1,673.30.` While the trade is open and no trail sale is due, the highest high and the level are those of the row, today's high so far included, and while they rest on a running price the text ends `, reached today, provisional.` At CHECK PRICES no price of today counts | `Done on D` (day of the close) |
| Time limit | `120 trading days after the buy, 23 Apr 2027.` Longer: `None.` | |

A rule not reached says `Waiting` while the trade is open and `Not reached` once it has ended; a rule the hold lacks says `Not used`. A level touched today says `Touched today, provisional.` An older save that did not keep a row says `Not kept`. For a paper trade the line `Status now: ...` above the table repeats the status of its row, so that both always say the same.

**ACTIVITY**, newest first. Each line: date and time, chart and candle, what happened, price, profit, and what it means.

| No. | Event | Line |
|---|---|---|
| 1 | Listed | `Listed. The listing-day high was made.` with the first completed listing-day 15-minute candle that reached it, else 1-hour (built hours do not count), else the date alone |
| 2 | 3% fall, setup ready | `Price fell 3% below the high, to 1,174.67 or lower.` `The lowest was 1,013.70 at 14:15, 16.3% below. Setup ready from 12:00.` |
| 3 | Chart finished early | `The 1-hour chart is finished: it closed above the high before price had fallen 3%.` (or `before 2 hours had passed`, `before a full day had passed`) `The other charts still count.` |
| 4 | Red close above H | `Red close above the high, so no breakout.` (or `Flat close`) `The setup stays ready.` |
| 5 | Breakout | `Breakout on trading day 2: green close above the high.` |
| 6 | Bought or skipped | `Bought 78 shares for Rs 98,790.90.` `First stop 1,089.90. Added by the app itself. REBUILT: worked out on D from old candles.` (or `Added by you with ADD.`, `LIVE: saved on D.`). `Skipped, not bought.` or `Entry price unknown.` |
| 7 | Stop raised | `+12% reached. Stop moved from 1,089.90 to 1,279.22.` `From 06 Nov 2026.` If only a changed rule (12.7) moved it: `New rule: stop moved from 90.00 to 101.00.` `+12% had been reached on 07 Aug 2025, under the older rule. From 14 Aug 2025.` |
| 8 | Profit booked | `First profit booked: sold 39 shares.` / `Second profit booked: ...` with profit and `39 shares left.` |
| 9 | New highest high | `New highest high.` `Trail level now X.` Days that follow each other in the list are one line: `Highest high rose on 6 days, from 1,530.30 to 1,673.30.` A click shows each day |
| 10 | Sale due | `Closed below the trail level of 1,422.31.`, `Closed at or below the raised stop.` or `Time limit reached.` `Will be sold at the next open.` |
| 11 | Sold | `Sold 39 shares: 15% trail.`, `Stop touched, sold ...`, `Raised stop touched, sold ...`; the last sale: `Trade closed, +17,644.46 (+17.86%) after costs of 493.95.` Until the sale is final (12.3) it adds `Not final yet: the daily candle is read again.` |
| 12 | Circuit day | `Locked at the circuit, so nothing could be sold.` `The sale stays due.` if one was |
| 13 | Bonus or split | `Bonus or split: prices x 1/2.` `Buy price 1,000.00 to 500.00, shares 100 to 200, stop 900.00 to 450.00.` |
| 14 | CHECK PRICES | `CHECK PRICES appeared.` with the reason, and `CHECK PRICES ended.` with `INDmoney worked in the bonus or split.`, `The old prices fit again.` or `Nothing was worked in within 10 trading days, so the prices count as they are.` |
| 15 | Final, corrected | `The sale became final.` (LIVE only) `The daily candle was read again and still shows it.` `A candle was corrected later.` `Close 1,404.00 instead of 1,420.00. This changed the trade.` (only if it changed the trade) |
| 16 | Today, before the close | `Stop touched` or `Target touched`, marked provisional: `Provisional. Only today's completed candle counts.` |

**Rules of the list**

| Rule | Detail |
|---|---|
| It agrees with the trade | Its events come from the same calculation as the trade's figures. There is no second copy of the rules |
| The daily candle decides | The time of day is extra information. It never changes a price, a sale or a result |
| The time of a touched level | The first 15-minute candle of that day (on the buy day, from the buy on) that reached it. A sale at an open: `09:15`, `open of the day` |
| Unknown time | Never guessed: `during the day, time not known` (before August 2024; a 15-minute candle of that day before the one that reached the level is missing; or the 15-minute candles do not reach the daily candle's level: their highest high or lowest low must be within 2% of it). While asked: `time is being looked up`. No answer: `time not looked up yet (INDmoney does not answer)` |
| Old days | Ask for that one day, once, in the background, and keep it. The page never waits |
| Order on one day | By time; unknown times after known ones; events of the close last. At equal times: stop sale, raise, targets from the lowest |
| Stop and target on one day | `A target was touched on the same day. The stop is counted first.` |
| Sums | The shown profit of a sale is the rounded total so far less the rounded total before it, so the parts add up to the booked P&L to the paisa |
| Split | Old events are shown in today's prices, said once: `Prices from before the bonus or split are shown in today's prices.` |
| Saved | What cannot be worked out again: added, LIVE, CHECK PRICES, split, corrected candle, sale final. An older save without them still loads: `The other events were not kept, because an older version saved this trade.` |
| Backtest, or a signal that is no paper trade | Parts, not whole shares: `Sold half`, `Half left`, `+12.50% (Rs +12,500.00 on Rs 1,00,000)`, `+17.86% after 0.5% costs`. The signal adds `Not a paper trade. Counted as if it had been bought at the signal.` |
| Old backtest result without details | `Run the backtest again to see what happened to its trades.` |

**Example: TONBO, shorter hold, 78 shares**

This example uses INDmoney's candles, with a 15-minute breakout: bought 09:30 at 1,266.55, +17.86%. The answer key of section 15 uses the test pack, which has no 15-minute candles for TONBO: there the 1-hour chart breaks out, the buy is 10:15 at 1,257.30, and the shorter hold ends at +18.3%.

| When | Chart and candle | Event |
|---|---|---|
| 23 Oct 2026 | 15-minute, 10:00 | Listing-day high 1,211.00 |
| 23 Oct 2026 | 15-minute, 10:15 | Fell more than 3% below it (1,174.67). The lowest was 1,013.70 at 14:15, 16.3% below |
| 26 Oct 2026 | 15-minute, 09:15 | Breakout on day 2. Green close at 1,267.00 |
| 26 Oct 2026, 09:30 | Open of the next candle | Bought 78 at 1,266.55. First stop 1,089.90 |
| 05 Nov 2026 | 15-minute, 11:30 | +12% reached (1,418.54). Stop 1,089.90 to 1,279.22, from 06 Nov |
| 06 Nov 2026 | 15-minute, 09:30 | +25% reached. Sold 39 at 1,583.19, booked +12,348.86. 39 left |
| 23 Nov 2026 | Daily close 1,404.00 | Below the trail level 1,422.31 (highest high 1,673.30). Sell at the next open |
| 25 Nov 2026, 09:15 | Open of the day | Sold 39 at 1,415.00, booked +5,789.55. Trade closed: 12,348.86 + 5,789.55 − 493.95 = +17,644.46, +17.86% |

24 November was a holiday, so the next open was on the 25th. In the longer hold the stop is raised at 1,519.86 (+20%) on 05 Nov, 12:30, 26 shares are sold at 1,583.19, and 52 were still held on 28 December 2026.

### 12.9 Backtest

The backtest and the answer key of section 15 sell **exact parts** of a trade (half, one third), not whole shares. Whole shares (section 12.1) are for paper trades only, so after a part sale the two can differ a little.

| Case | Rule | Shown |
|---|---|---|
| Who | Every mainboard IPO listed before today, split into QIB above 50x, 50x or less, and not known | |
| Window | Main window only (days 2 to 10), bought by day 11 | |
| Candles | Completed days only, today is never used. A second run without the 15-minute chart | |
| Returns | After 0.5% costs, before tax. Open trades at the last close. Win: return above 0 | |
| A company that cannot be tested | Named | `SYM: no daily candle`, `... no listing date`, `... its first candle is from D, not from its listing date D`, `... entry price unknown, no candle for D`, `... no daily candle on the buy day, D` |
| Days without a daily candle while held | Noted | `2 daily candle(s) missing while held, first D. The exit may be wrong.` |
| Data problems of a traded company | Noted | `The buy may be wrong, see DATA NOTES.` |
| A listing since August 2024 without a chart | Noted | `SYM: no 15-minute and no 1-hour candles.` |
| 5 companies in a row, or more than 10% and more than 5, cannot be fetched; or no candle at all | Keep the old result | `The run of D stopped: ...` |
| The history list got shorter | Warn | `Only N companies this time, N in an earlier run. Is ipo_history.csv complete?` |
| Second run without the 15-minute chart | The download says for each trade `same buy`, `no`, or the other buy time and price | |
| A run that goes over midnight | Keeps the day on which it started | |
| Always said above the tables | | `Only breakouts in the main window, trading days 2 to 10, are counted...`, `Open trades are valued at the last close, not sold.`, `Small sample: N trades.`, `Before about August 2024 only the daily chart exists, so results before and after are not alike.`, `The rules were chosen on this same data, so expect less from new trades.` |

### 12.10 Other points

- **Sell level:** the higher of the stop and the trail level is where the trade would end. The app shows both.
- **If a rule changes later:** say which rule each finished trade used. Never change a LIVE sale that was already final.

## 13. Test cases

| Case | Correct result |
|---|---|
| Day 2: a 1-hour candle closes above H before a 3% fall. A perfect breakout follows on day 4 | No signal from the 1-hour chart. The other charts can still signal |
| A wick goes above H during the 2 hours, and the candle closes below | The 2 hours keep counting |
| Listing-day peak in the 14:15 1-hour candle, 3% fall in the 15:15 candle, and the 09:15 candle of day 2 closes green above H | Breakout |
| A 15-minute candle closes above H as the 7th candle after the peak | Chart finished. As the 8th, after a 3% fall, it is a breakout |
| The breakout candle itself makes the 3% low | Not ready, chart finished |
| Ready, a red candle closes above H, then a green one does | Breakout on the green one |
| Not ready, a red candle closes above H | Chart finished |
| Close exactly at H | Not above, no breakout |
| Entry moment 09:15: the breakout chart (15-minute) lacks the candle, the daily candle of that day has started and opens at 1,006.00 | Buy at 1,006.00 |
| Entry moment 09:15: no chart has a candle starting then, the 15-minute chart has one at 09:30 | "Entry price unknown, data missing" |
| Next open 12.00% above H, and 12.01% above H | Buy, and skip |
| Final QIB 0.4, 50.00 or unknown | The same trade as with any other QIB |
| SME company with a broken candle | No output at all |
| Stop and target touched on one day | Stop |
| Day opens below the stop | Sold at the open, not at the stop |
| Shorter hold, highest high +11.99%, then +12.00% | Stop unchanged, then 1.01 × buy price from the next day |
| Longer hold, highest high +12% | Stop unchanged. It moves at +20% |
| Shorter hold reaches +12% and closes at +0.5% on that day | Sold at the next open |
| Price falls below the new stop on the day it is raised, and closes above it | Nothing sold. The new stop works from the next day |
| Half sold at +25%, then price falls | The other half is sold by the raised stop or the 15% trail |
| Close exactly 15% below the highest high, shorter hold | No sale. It must be more than 15% |
| Sale due, but the next day is locked at one price | Sold at the open of the first day that is not locked |
| 1:1 bonus, old prices halved by the provider | Shares doubled, all levels halved, same profit |
| Opens 19% lower, prices not rescaled | CHECK PRICES. After 10 trading days, the prices count as they are |
| 15-minute or 1-hour chart without a listing-day candle | No signal from it, with a data line. The daily chart still can |
| Highest high exactly 112.00 on a buy of 100.00 | Stop raised (not with binary floating point) |

## 14. Expected results

After 0.5% costs, before tax. "Won" includes trades that end near +0.5% at the raised stop.

**Main test:** 213 mainboard IPOs from 2020 to 28 December 2026 with QIB above 50x. Correct result: **58 signals, 2 skipped (ROUTE, SGLTL), 153 without a signal.**

| 58 trades | Shorter hold | Longer hold |
|---|---|---|
| Average per trade | +8.1% | +11.3% |
| Won | 76% | 59% |
| Average win / average loss | +14.1% / −10.8% | +28.1% / −12.6% |
| Finished trades only | +8.3% (54) | +2.7% (48) |
| Still open on 28 December 2026 | +5.5% (4) | +52.4% (10) |
| Average / longest hold, calendar days | 36 / 121 | 84 / 571 |

**Second check, on INDmoney's candles:** this source has 15-minute candles since August 2024, so more signals come from the 15-minute chart, and some trades and prices differ.

| 67 trades | Shorter hold | Longer hold |
|---|---|---|
| Average per trade | +7.01% | +9.38% |
| Won | 74.6% | 53.7% |
| Still open | 4 | 10 |

### 14.1 The test pack

The test pack `replay-pack.zip` is a separate file, not part of the example app's code.

| File | Content |
|---|---|
| `companies.csv` | `symbol,name,listing_date,board,qib_subscription`: the 213 companies |
| `nse_holidays.csv` | `date` |
| `candles/SYMBOL_1d.csv` | `start,open,high,low,close`, one for each company |
| `candles/SYMBOL_1h.csv`, `SYMBOL_15m.csv` | The same columns. There are 1-hour files for 95 companies and 15-minute files for 8 |
| `expected.csv` | `symbol,listing_date,result` (`SIGNAL`, `SKIPPED` or `NONE`)`,first_chart,breakout_candle_start,entry_at,entry_price,listing_day_high,stop_loss,note` |

- **It proves entries only.** Count breakouts up to day 10 (bought by day 11). The candles end by trading day 12, so no exit and no return of section 15, no figure of this section and no late window of section 6 can be computed from it.
- Its prices have up to three decimals: round them half up to the paisa (section 2).
- One listed high does not follow that rounding: MAZDOCK is 108.47 in `expected.csv`, 108.48 by section 2 (108.475). Its result is `NONE` either way.

## 15. Answer key

The returns here sell **exact parts** (half, one third), not the whole shares of section 12.1.

Prices are adjusted for bonuses and splits up to 28 December 2026, so for some older IPOs they are lower than the prices of that day. The results are after 0.5% costs. "Open" is valued at the 28 December 2026 close.

Exit date and reason are those of the last sale. "+50%" is the second target (the code calls such an exit `targets` when both halves are sold), "trail" the 15% or 25% trail. "Stop" is the first stop, "raised stop" is 1% above the buy price.

| Symbol | Listed | H | Chart | Breakout candle | Bought at | Buy price | Shorter hold | Shorter exit | Longer hold | Longer exit |
|---|---|---|---|---|---|---|---|---|---|---|
| ANURAS | 2021-03-24 | 548.95 | 1d | 2021-04-06 | 2021-04-07 09:15 | 558.75 | +37.0% | 2021-07-12, +50% | +43.7% | 2022-02-25, trail |
| NYKAA | 2021-11-10 | 374.67 | 1d | 2021-11-12 | 2021-11-15 09:15 | 376.83 | +0.5% | 2021-12-03, raised stop | -11.0% | 2021-12-14, stop |
| MAPMYINDIA | 2021-12-21 | 1590.00 | 1d | 2021-12-28 | 2021-12-29 09:15 | 1630.00 | +0.5% | 2022-01-21, raised stop | -12.7% | 2022-01-24, stop |
| BIKAJI | 2022-11-16 | 334.70 | 1d | 2022-11-23 | 2022-11-24 09:15 | 351.60 | +14.5% | 2022-12-22, trail | +8.5% | 2022-12-22, raised stop |
| UNIPARTS | 2022-12-12 | 577.00 | 1d | 2022-12-19 | 2022-12-20 09:15 | 588.70 | -12.3% | 2023-03-13, stop | -12.3% | 2023-03-13, stop |
| CONCORDBIO | 2023-08-18 | 987.70 | 1d | 2023-08-22 | 2023-08-23 09:15 | 994.90 | +37.0% | 2023-12-22, +50% | +72.5% | 2024-10-03, trail |
| VPRPL | 2023-09-05 | 165.00 | 1d | 2023-09-07 | 2023-09-08 09:15 | 170.00 | +16.0% | 2023-10-25, trail | +8.5% | 2023-10-26, raised stop |
| RRKABEL | 2023-09-20 | 1212.70 | 1d | 2023-09-28 | 2023-09-29 09:15 | 1285.00 | +22.3% | 2024-01-04, trail | +10.5% | 2024-03-14, trail |
| EMSLIMITED | 2023-09-21 | 291.00 | 1d | 2023-10-05 | 2023-10-06 09:15 | 313.05 | +41.2% | 2023-11-23, +50% | +36.8% | 2024-03-06, trail |
| INNOVACAP | 2023-12-29 | 542.50 | 1d | 2024-01-02 | 2024-01-03 09:15 | 565.50 | -14.2% | 2024-03-13, stop | -14.2% | 2024-03-13, stop |
| MOTISONS | 2023-12-26 | 10.98 | 1d | 2024-01-03 | 2024-01-04 09:15 | 11.89 | +37.0% | 2024-01-10, +50% | +42.1% | 2024-01-24, trail |
| RPTECH | 2024-02-14 | 342.70 | 1d | 2024-02-16 | 2024-02-19 09:15 | 346.25 | +0.5% | 2024-02-29, raised stop | -11.4% | 2024-03-12, stop |
| BLSE | 2024-02-06 | 366.00 | 1d | 2024-02-19 | 2024-02-20 09:15 | 389.95 | -12.0% | 2024-03-06, trail | -16.0% | 2024-03-06, stop |
| PARKHOTELS | 2024-02-12 | 223.20 | 1d | 2024-02-22 | 2024-02-23 09:15 | 229.30 | -12.9% | 2024-03-06, stop | -12.9% | 2024-03-06, stop |
| AWFIS | 2024-05-30 | 451.45 | 1d | 2024-06-11 | 2024-06-12 09:15 | 463.95 | +37.0% | 2024-07-18, +50% | +43.8% | 2024-09-17, trail |
| DEEDEV | 2024-06-26 | 365.70 | 1d | 2024-07-08 | 2024-07-09 09:15 | 373.40 | -12.4% | 2024-09-04, trail | -12.4% | 2024-09-04, stop |
| STANLEY | 2024-06-28 | 509.40 | 1d | 2024-07-08 | 2024-07-09 09:15 | 544.45 | +0.5% | 2024-07-23, raised stop | -16.3% | 2024-10-07, stop |
| PREMIERENE | 2024-09-03 | 994.55 | 1d | 2024-09-05 | 2024-09-06 09:15 | 1010.00 | +15.0% | 2024-09-25, trail | +8.5% | 2024-09-26, raised stop |
| WAAREEENER | 2024-10-28 | 2624.40 | 1d | 2024-10-31 | 2024-11-01 09:15 | 2780.00 | +17.2% | 2024-11-11, trail | +8.5% | 2024-11-12, raised stop |
| EIEL | 2024-11-29 | 233.70 | 1d | 2024-12-03 | 2024-12-04 09:15 | 259.45 | +37.0% | 2024-12-17, +50% | +13.5% | 2025-01-13, trail |
| IKS | 2024-12-19 | 2031.00 | 1d | 2024-12-26 | 2024-12-27 09:15 | 2150.00 | -14.0% | 2025-01-23, trail | -15.5% | 2025-01-23, stop |
| TRANSRAILL | 2024-12-27 | 605.00 | 1d | 2025-01-02 | 2025-01-03 09:15 | 658.00 | -8.6% | 2025-01-14, trail | -17.7% | 2025-01-24, stop |
| DENTA | 2025-01-29 | 341.25 | 1d | 2025-01-31 | 2025-02-01 09:15 | 343.00 | -11.0% | 2025-02-11, stop | -11.0% | 2025-02-11, stop |
| BELRISE | 2025-05-28 | 102.40 | 1h | 2025-06-05 09:15 | 2025-06-05 10:15 | 102.70 | +37.0% | 2025-08-19, +50% | +129.1% | open |
| OSWALPUMPS | 2025-06-20 | 652.00 | 1h | 2025-06-25 09:15 | 2025-06-25 10:15 | 655.90 | +19.3% | 2025-09-26, trail | +8.8% | 2025-11-07, raised stop |
| ELLEN | 2025-07-01 | 534.60 | 1h | 2025-07-03 11:15 | 2025-07-03 12:15 | 539.05 | +0.5% | 2025-07-28, raised stop | -11.2% | 2025-09-29, stop |
| SAMBHV | 2025-07-02 | 111.00 | 1h | 2025-07-08 15:15 | 2025-07-09 09:15 | 115.36 | +16.0% | 2025-08-04, trail | +8.5% | 2025-09-26, raised stop |
| CRIZAC | 2025-07-09 | 309.15 | 1h | 2025-07-10 09:15 | 2025-07-10 10:15 | 329.35 | -6.3% | 2025-08-06, trail | -16.0% | 2025-10-06, stop |
| ANTHEM | 2025-07-21 | 747.00 | 1h | 2025-07-23 09:15 | 2025-07-23 10:15 | 759.65 | +0.5% | 2025-09-29, raised stop | -12.0% | 2025-11-10, stop |
| CPPLUS | 2025-08-05 | 1104.00 | 1h | 2025-08-07 14:15 | 2025-08-07 15:15 | 1135.15 | +37.0% | 2025-11-14, +50% | +200.4% | open |
| SHANTIGOLD | 2025-08-01 | 238.23 | 1h | 2025-08-08 11:15 | 2025-08-08 12:15 | 239.21 | +0.5% | 2025-08-25, raised stop | -10.9% | 2025-09-25, stop |
| SHRINGARMS | 2025-09-17 | 191.00 | 1h | 2025-09-18 10:15 | 2025-09-18 11:15 | 192.36 | +0.5% | 2025-12-11, raised stop | +0.5% | 2025-12-11, raised stop |
| URBANCO | 2025-09-17 | 179.00 | 1h | 2025-09-19 09:15 | 2025-09-19 10:15 | 179.15 | +0.5% | 2025-09-23, raised stop | -10.6% | 2025-10-09, stop |
| ATLANTAELE | 2025-09-29 | 865.00 | 1h | 2025-10-01 12:15 | 2025-10-01 13:15 | 871.90 | +15.1% | 2025-11-20, trail | +8.5% | 2025-12-02, raised stop |
| GKENERGY | 2025-09-26 | 174.70 | 1h | 2025-10-03 13:15 | 2025-10-03 14:15 | 181.76 | +17.3% | 2025-10-30, trail | +8.5% | 2025-11-19, raised stop |
| STUDDS | 2025-11-07 | 585.00 | 1h | 2025-11-18 12:15 | 2025-11-18 13:15 | 585.50 | -10.6% | 2025-12-08, stop | -10.6% | 2025-12-08, stop |
| CAPILLARY | 2025-11-21 | 633.90 | 1h | 2025-11-25 09:15 | 2025-11-25 10:15 | 655.20 | +3.4% | 2025-11-28, trail | +0.5% | 2025-11-28, raised stop |
| MEESHO | 2025-12-10 | 177.49 | 1h | 2025-12-16 09:15 | 2025-12-16 10:15 | 187.27 | +12.9% | 2025-12-23, trail | +8.5% | 2025-12-23, raised stop |
| AEQUS | 2025-12-10 | 157.00 | 1h | 2025-12-17 11:15 | 2025-12-17 12:15 | 160.90 | -12.7% | 2025-12-22, stop | -12.7% | 2025-12-22, stop |
| ICICIAMC | 2025-12-19 | 2663.40 | 1h | 2025-12-31 11:15 | 2025-12-31 12:15 | 2669.90 | +0.5% | 2026-03-23, raised stop | +8.5% | 2026-10-21, raised stop |
| KNACK | 2026-07-08 | 192.00 | 1h | 2026-07-09 09:15 | 2026-07-09 10:15 | 200.70 | -6.6% | 2026-09-03, trail | -14.4% | 2026-09-16, stop |
| RAMBHAJO | 2026-07-01 | 192.00 | 1h | 2026-07-14 09:15 | 2026-07-14 10:15 | 196.89 | +0.5% | 2026-07-17, raised stop | +37.3% | 2026-11-05, trail |
| LASERPOWER | 2026-07-16 | 270.00 | 1h | 2026-07-17 09:15 | 2026-07-17 10:15 | 288.66 | +0.5% | 2026-09-04, raised stop | -11.5% | 2026-10-15, trail |
| INDOMIM | 2026-07-30 | 757.75 | 1h | 2026-07-31 09:15 | 2026-07-31 10:15 | 772.55 | +37.0% | 2026-09-21, +50% | +74.2% | open |
| DHOOTTRANS | 2026-08-17 | 1205.00 | 1h | 2026-08-18 11:15 | 2026-08-18 12:15 | 1211.55 | +22.4% | 2026-10-05, trail | +44.7% | open |
| MOLBIO | 2026-08-17 | 1064.75 | 1h | 2026-08-18 13:15 | 2026-08-18 14:15 | 1092.40 | +0.5% | 2026-08-28, raised stop | +16.2% | 2026-09-22, trail |
| SUNSHINE | 2026-08-25 | 395.90 | 1h | 2026-08-28 10:15 | 2026-08-28 11:15 | 429.75 | +0.5% | 2026-09-11, raised stop | +0.5% | 2026-09-11, raised stop |
| LALITHAA | 2026-08-24 | 274.40 | 1h | 2026-09-01 09:15 | 2026-09-01 10:15 | 275.50 | +1.1% | 2026-09-18, trail | +0.5% | 2026-09-18, raised stop |
| GLASSWALL | 2026-09-16 | 229.00 | 1h | 2026-09-17 09:15 | 2026-09-17 10:15 | 243.98 | +14.2% | 2026-10-06, trail | +8.5% | 2026-10-15, raised stop |
| KANOHAR | 2026-09-16 | 787.00 | 1h | 2026-09-17 09:15 | 2026-09-17 10:15 | 811.25 | +0.5% | 2026-09-28, raised stop | +13.4% | 2026-10-26, trail |
| ARCIL | 2026-09-17 | 141.50 | 1h | 2026-09-23 09:15 | 2026-09-23 10:15 | 144.20 | +0.5% | 2026-10-13, raised stop | -12.2% | 2026-10-22, stop |
| MONEYVIEW | 2026-10-01 | 62.00 | 1h | 2026-10-09 11:15 | 2026-10-09 12:15 | 62.08 | -10.6% | 2026-10-19, stop | -10.6% | 2026-10-19, stop |
| BONFIG | 2026-10-23 | 607.00 | 1h | 2026-10-26 09:15 | 2026-10-26 10:15 | 607.35 | +21.4% | 2026-12-21, trail | +19.8% | open |
| TONBO | 2026-10-23 | 1211.00 | 1h | 2026-10-26 09:15 | 2026-10-26 10:15 | 1257.30 | +18.3% | 2026-11-25, trail | +33.6% | open |
| JPL | 2026-10-28 | 1423.90 | 1d | 2026-10-30 | 2026-11-02 09:15 | 1465.00 | -6.6% | open | -6.6% | open |
| MONOMARK | 2026-12-09 | 80.85 | 15m | 2026-12-11 13:15 | 2026-12-11 13:30 | 81.01 | +19.9% | open | +19.9% | open |
| ENCUBE | 2026-12-10 | 1026.80 | 15m | 2026-12-21 12:45 | 2026-12-21 13:00 | 1040.15 | +4.9% | open | +4.9% | open |
| LALBABA | 2026-12-17 | 559.00 | 15m | 2026-12-24 11:30 | 2026-12-24 11:45 | 561.90 | +3.9% | open | +3.9% | open |

## 16. Limits

- **The expected results of sections 14 and 15 are for the 213 IPOs with QIB above 50x only.** The rules were chosen on them.
- **It is not proven.** There are only 58 trades, and the rules were chosen after seeing them. Expect less from new trades.
- **The +12% raised stop was chosen on these trades too.** It cut the losing trades of the shorter hold from 26 to 14 and moved its average from +7.6% to +8.1%. On 151 trades with any QIB it **lowered** the average from +7.1% to +5.5%. Its main use is fewer losing trades, not more profit.
- **The longer hold depends on open trades and a few big winners.** Its finished trades averaged only +2.7%.
- A search of 100,000 other exits found nothing that held up on trades it had not seen.
- Before August 2024 there were mostly daily candles, and only 3 of the 58 trades came from the 15-minute chart. A live app will signal on that chart more often.
- Real buys and sells can fill at worse prices than the open or the stop, above all on days locked at the circuit.

## 17. Edge cases

Each case, the section that gives its rule, and the test of the example app that covers it.

| No. | Edge case | Section | Test |
|---|---|---|---|
| 1 | Every price is read rounded half up to the paisa | 2 | `tests/test_feed.py::test_bom_extra_columns_and_half_up_rounding` |
| 2 | Candle prices from the provider are exact, no binary rounding | 2 | `tests/test_indmoney.py::test_candles_arrive_exact_and_only_once` |
| 3 | Targets and other levels are compared unrounded | 2 | `tests/test_backtest.py::test_targets_are_not_rounded` |
| 4 | A highest high of exactly the raise trigger raises the stop | 2, 7.1 | `tests/test_ipo_md.py::test_the_borders_of_the_raised_stop` |
| 5 | SME IPOs are dropped before their data is checked | 3, 3.1 | `tests/test_rules.py::test_sme_is_silently_excluded`, `tests/test_cli.py::test_excluded_company_with_broken_rows_gives_no_output_at_all` |
| 6 | SME IPOs are not shown, fetched or named in any list | 3.1 | `tests/test_web.py::test_sme_ipos_are_not_sent_to_the_page`, `tests/test_ipos.py::test_no_detail_page_of_an_sme_ipo_is_asked_for`, `tests/test_ipos.py::test_a_bad_sme_row_on_a_page_is_no_problem_line` |
| 7 | Which row decides that an IPO is SME | 3.1 | `tests/test_window.py::test_which_ipos_are_sme`, `tests/test_window.py::test_an_sme_row_that_cannot_be_read_is_not_named` |
| 8 | A low QIB, or none, changes nothing | 3 | `tests/test_rules.py::test_any_qib_or_none_gives_the_same_result`, `tests/test_paper.py::test_other_companies_are_looked_for_once_and_no_trade_is_changed` |
| 9 | Board or listing date unknown | 3.1 | `tests/test_rules.py::test_case14_missing_input_gives_one_problem_line`, `tests/test_cli.py::test_case14_problems_listed_while_other_companies_still_scan` |
| 10 | Listing date on a day NSE was closed | 3.1 | `tests/test_rules.py::test_listing_date_on_a_weekend_is_a_problem` |
| 11 | Candles before the listing date | 3.1 | `tests/test_rules.py::test_candles_before_the_listing_date_are_reported`, `tests/test_rules.py::test_a_listing_date_typed_late_never_gives_a_signal` |
| 12 | First candle after the listing date | 3.1 | `tests/test_rules.py::test_a_listing_date_typed_too_early_is_reported` |
| 13 | A wrong listing date is reported even before that date | 3.1 | `tests/test_rules.py::test_a_listing_date_typed_late_is_reported_before_that_date` |
| 14 | A wrong listing date is noticed with kept candles too | 3.1 | `tests/test_live.py::test_a_wrong_listing_date_is_still_noticed` |
| 15 | One chart that starts after the listing date is no wrong date | 3, 9.1 | `tests/test_ipo_md.py::test_one_chart_that_starts_late_is_no_wrong_listing_date` |
| 16 | A corrected listing date | 3.1, 9.7 | `tests/test_live_faults.py::test_a_corrected_listing_date`, `tests/test_backtest.py::test_a_new_listing_date_makes_the_kept_file_useless` |
| 17 | Nothing before the listing day's close | 3.1 | `tests/test_rules.py::test_nothing_before_the_listing_day_close` |
| 18 | InvIT or REIT, not open, bidding open, not listed yet, not scanned | 3.2 | `tests/test_web.py::test_how_the_strategy_sees_an_ipo` |
| 19 | Invalid symbol, bad board, date or QIB, and a duplicate row | 3.1 | `tests/test_feed.py::test_companies_rows_are_validated` |
| 20 | A row that conflicts with a ruled-out one | 3.1 | `tests/test_feed.py::test_a_row_that_conflicts_with_an_excluded_one_is_reported` |
| 21 | Only NSE series EQ, BE, BZ | 3.1 | `tests/test_indmoney.py::test_symbols_are_found_on_nse_in_a_mainboard_series`, `tests/test_nse_daily.py::test_only_mainboard_series_count` |
| 22 | The best series wins (EQ, then BE, then BZ) | 3.1 | `tests/test_nse_daily.py::test_the_best_series_wins` |
| 23 | A new listing is matched by ISIN, not by name | 3 | `tests/test_ipos.py::test_only_the_isin_matches` |
| 24 | A list row without an ISIN keeps the known one | 3.2 | `tests/test_review.py::test_a_list_row_without_an_isin_keeps_the_known_one` |
| 25 | The symbol list is refreshed, and a new symbol is looked for again | 3.2 | `tests/test_indmoney.py::test_the_instrument_list_is_saved_and_refreshed` |
| 26 | Typed file and IPO list disagree: the typed file wins | 3.2, 10 | `tests/test_web.py::test_companies_csv_wins_and_a_disagreement_is_reported`, `tests/test_faults.py::test_the_ipo_view_follows_companies_csv` |
| 27 | A company ruled out by the list is not scanned | 3 | `tests/test_faults.py::test_only_the_kind_of_share_decides_what_is_scanned` |
| 28 | Figures are final only after 17:00 of the closing day | 3.2 | `tests/test_ipos.py::test_final_figures` |
| 29 | Final figures never change | 3.2 | `tests/test_ipos.py::test_final_figures_never_change` |
| 30 | A zero QIB is never final and is read again | 3.2 | `tests/test_faults.py::test_a_zero_qib_is_never_final`, `tests/test_review.py::test_a_zero_qib_is_read_again_until_it_is_real` |
| 31 | A share due for listing that NSE's list lacks | 3.2 | `tests/test_review.py::test_an_ipo_missing_from_nse_is_reported`, `tests/test_ipos.py::test_a_due_listing_is_awaited_while_a_breakout_can_still_come` |
| 32 | NSE's list is read more often while a listing is awaited | 3.2 | `tests/test_review.py::test_the_nse_list_is_read_more_often_while_a_listing_is_awaited` |
| 33 | A source layout that changed is an error, never an empty list | 3.2 | `tests/test_ipos.py::test_a_changed_layout_is_reported_and_keeps_what_was_saved`, `tests/test_faults.py::test_a_home_page_list_that_is_gone_is_reported` |
| 34 | One bad row does not lose the others | 3.2 | `tests/test_ipos.py::test_one_bad_row_does_not_lose_the_others` |
| 35 | A refused detail page is tried again after an hour | 3.2 | `tests/test_ipos.py::test_a_refused_detail_page_is_tried_again_after_an_hour` |
| 36 | A damaged saved IPO list | 3.2 | `tests/test_faults.py::test_a_damaged_value_in_the_saved_list_is_noticed` |
| 37 | A failed update leaves the old list, marked old | 3.2 | `tests/test_review.py::test_an_interrupted_update_is_reported_and_soon_repeated`, `tests/test_review.py::test_an_unexpected_error_stays_reported_until_the_next_round` |
| 38 | Recent listings from the history list are followed too | 3.2 | `tests/test_window.py::test_the_live_scan_takes_recent_listings_from_the_history_file`, `tests/test_cli.py::test_live_scans_a_company_known_only_from_the_ipo_list` |
| 39 | Sources are read only so often | 3.2 | `tests/test_ipos.py::test_nothing_is_fetched_within_15_minutes`, `tests/test_ipos.py::test_at_most_40_detail_pages`, `tests/test_ipos.py::test_no_detail_page_is_started_after_60_seconds` |
| 40 | A lost connection ends the round | 3.2 | `tests/test_ipos.py::test_a_lost_connection_ends_the_round` |
| 41 | Only a safe prospectus link is kept | 3.2 | `tests/test_ipos.py::test_only_https_prospectus_links_are_kept` |
| 42 | A saved list that cannot be written or is locked | 3.2 | `tests/test_ipos.py::test_the_attempt_is_saved_first_and_nothing_is_fetched_if_it_cannot_be`, `tests/test_review.py::test_a_locked_file_never_costs_the_saved_list` |
| 43 | A replay without a saved IPO list says so | 3.2 | `tests/test_review.py::test_a_replay_without_a_saved_list_says_so` |
| 44 | A 3% fall of exactly the line is enough | 4.1 | `tests/test_rules.py::test_case3_fall_must_reach_3_percent`, `tests/test_rules.py::test_a_fall_of_exactly_3_percent_is_enough_at_the_breakout` |
| 45 | The breakout candle's own low does not count for the fall | 4 | `tests/test_rules.py::test_the_breakout_candles_own_low_does_not_make_the_3_percent_fall` |
| 46 | The 120 minutes include the breakout candle | 4, 4.1 | `tests/test_rules.py::test_case3_the_breakout_candles_own_time_counts`, `tests/test_rules.py::test_case3_setup_is_ready_once_the_next_candle_would_make_120_minutes` |
| 47 | Close equal to H is not above it | 4.1 | `tests/test_rules.py::test_case3_close_must_be_strictly_above_the_high` |
| 48 | A wick above H does not restart the clock | 4 | `tests/test_rules.py::test_case5_a_touch_or_wick_does_not_restart_the_clock` |
| 49 | The count goes on overnight | 4.1 | `tests/test_rules.py::test_case5_time_continues_overnight` |
| 50 | The 15:15 one-hour candle counts 60 minutes | 4 | `tests/test_rules.py::test_case5_the_1515_hour_candle_counts_as_a_full_hour` |
| 51 | The first hour after the peak is too early | 4.1 | `tests/test_rules.py::test_case5_the_first_hour_after_the_peak_is_too_early` |
| 52 | A 15:15 one-hour candle can be the breakout | 4 | `tests/test_rules.py::test_case5_1515_hour_candle_can_be_a_breakout` |
| 53 | The search starts after the first candle with the chart's high | 4 | `tests/test_rules.py::test_search_starts_after_the_first_candle_with_the_days_high`, `tests/test_rules.py::test_the_search_starts_after_the_first_of_two_equal_highs` |
| 54 | A 15-minute or 1-hour chart without listing-day candles gives no setup | 4.1, 9.1 | `tests/test_rules.py::test_chart_without_listing_day_candles_gives_no_setup` |
| 55 | Such a chart gives no breakout either | 4.1, 9.1 | `tests/test_rules.py::test_a_chart_without_listing_day_candles_gives_no_breakout` |
| 56 | No breakout on day 1 | 4.1 | `tests/test_rules.py::test_case3_breakout_on_day_1_does_not_count` |
| 57 | Breakouts on days 2 to 60 count | 6 | `tests/test_rules.py::test_case3_breakout_on_days_2_to_60_counts` |
| 58 | A day-60 breakout at the close is bought on day 61 | 4.1 | `tests/test_rules.py::test_case3_day_60_close_breakout_is_bought_at_day_61_open` |
| 59 | A breakout on day 61 does not count | 4.1 | `tests/test_rules.py::test_case3_breakout_on_day_61_does_not_count`, `tests/test_window.py::test_ended_after_day_60_without_a_breakout` |
| 60 | Red or flat close above H with a ready setup: no breakout | 4 | `tests/test_rules.py::test_case4_red_or_flat_close_above_is_not_a_breakout` |
| 61 | The next green close above H is then the breakout | 4 | `tests/test_rules.py::test_case4_next_green_close_after_a_red_one_is_the_breakout` |
| 62 | Green on one chart, red on another, closing together | 4.1 | `tests/test_rules.py::test_case4_green_15m_and_red_1h_closing_together_gives_15m_only` |
| 63 | Day 2 cannot be both setup and breakout on the daily chart | 4 | `tests/test_rules.py::test_case9_day_2_cannot_be_both_setup_and_breakout` |
| 64 | Daily chart: day 3 is the earliest breakout | 4 | `tests/test_rules.py::test_case9_one_full_day_sets_up_and_day_3_breaks_out`, `tests/test_cli.py::test_case9_daily_file_only` |
| 65 | A green close above H before the setup finishes that chart only | 4 | `tests/test_rules.py::test_case10_close_above_before_the_setup_finishes_that_chart_only` |
| 66 | A red close above H before the setup also finishes it | 4 | `tests/test_rules.py::test_red_close_above_before_the_setup_also_finishes_the_chart` |
| 67 | Charts closing at the same moment: one signal, shorter chart first | 4.1 | `tests/test_rules.py::test_case8_charts_closing_together_give_one_match_with_equal_ends`, `tests/test_cli.py::test_case8_all_charts_closing_together_are_marked_first` |
| 68 | A later breakout is listed and changes nothing | 4.1 | `tests/test_rules.py::test_case8_later_1h_breakout_is_listed_second_and_entry_unchanged` |
| 69 | A later breakout does not undo a skip | 4.1 | `tests/test_rules.py::test_case8_later_breakout_does_not_revive_a_skip` |
| 70 | The chart that completed its setup first is named while waiting | 6 | `tests/test_rules.py::test_setup_formed_reports_the_chart_that_completed_first` |
| 71 | A holiday is not a trading day | 4.1, 9.4 | `tests/test_rules.py::test_case13_holiday_does_not_count_as_a_trading_day`, `tests/test_candles.py::test_case13_calendar_counts_listing_as_day_1_and_skips_holidays` |
| 72 | A date with candles counts, holiday list or not | 2, 9.4 | `tests/test_rules.py::test_case13_date_with_candles_counts_even_if_listed_as_holiday`, `tests/test_candles.py::test_case13_special_session_counts` |
| 73 | A forming candle is no breakout | 9 | `tests/test_rules.py::test_case6_forming_candle_above_the_high_is_no_breakout`, `tests/test_candles.py::test_case6_changing_a_forming_candle_changes_nothing` |
| 74 | A forming hour is no breakout | 9.2 | `tests/test_candles.py::test_an_hour_still_forming_is_no_breakout` |
| 75 | The levels of a signal from a real trade | 5.2 | `tests/test_rules.py::test_case1_aditya_infotech_levels` |
| 76 | Both raise prices are shown with a signal and in the download | 5.2, 12.9 | `tests/test_stop_12.py::test_both_raise_prices_in_the_terminal_and_on_the_page`, `tests/test_stop_12.py::test_both_raise_prices_in_the_csv` |
| 77 | A closed breakout waits for the next open | 5.2 | `tests/test_rules.py::test_case7_breakout_closed_becomes_signal_when_next_candle_appears`, `tests/test_cli.py::test_case7_replay_moves_from_breakout_closed_to_signal` |
| 78 | A Friday close is bought on the next trading day | 5.1 | `tests/test_rules.py::test_case7_friday_close_expects_the_next_trading_day` |
| 79 | 12.00% above H buys, more skips | 5.2 | `tests/test_rules.py::test_case3_next_open_up_to_12_percent_above` |
| 80 | An open below H and above the stop is bought, with a note | 5.2 | `tests/test_rules.py::test_case11_open_below_the_high_is_still_a_signal` |
| 81 | An open at or below the stop is skipped | 5.2 | `tests/test_rules.py::test_case11_open_at_or_below_the_stop_is_skipped` |
| 82 | The breakout chart's open counts, then the shorter chart's | 5.1 | `tests/test_rules.py::test_entry_prefers_the_trigger_chart_when_two_opens_start_together` |
| 83 | A later candle is never the entry | 5.1 | `tests/test_rules.py::test_a_later_candle_is_never_used_as_the_entry` |
| 84 | The breakout chart lacks the entry candle: another chart's candle of the same moment counts | 5.1 | `tests/test_ipo_md.py::test_the_entry_examples_of_section_5` |
| 85 | The high open of a later candle does not skip the company | 5 | `tests/test_rules.py::test_a_late_high_open_does_not_skip_the_company` |
| 86 | A built hour never gives the buy price | 5.1 | `tests/test_rules.py::test_an_hour_built_without_its_first_part_is_not_the_entry` |
| 87 | A candle without trades never gives the buy price | 5.1 | `tests/test_window.py::test_no_entry_price_from_a_candle_without_trades`, `tests/test_window.py::test_live_no_entry_price_from_a_row_without_volume` |
| 88 | A missing entry candle: unknown after 15 minutes | 5.2 | `tests/test_backtest.py::test_a_missing_entry_candle_is_reported`, `tests/test_cli.py::test_skipped_and_unknown_entries_are_printed_with_the_reason` |
| 89 | A short answer can hide the entry candle and must not fix it for good | 5, 9.7 | `tests/test_live_faults.py::test_one_short_answer_does_not_hide_the_entry_for_good` |
| 90 | An entry candle of one price is flagged once it has closed | 5.2 | `tests/test_rules.py::test_one_price_entry_candle_is_flagged_only_once_it_has_closed` |
| 91 | The stop hit after the entry is shown, from completed candles after the buy | 5.2 | `tests/test_rules.py::test_stop_hit_ignores_candles_before_entry_and_takes_the_first` |
| 92 | The breakout candle touching the stop is no stop hit | 5.2 | `tests/test_rules.py::test_the_breakout_candle_touching_the_stop_is_not_a_stop_hit` |
| 93 | A candle trading exactly at the stop hits it | 7.1 | `tests/test_rules.py::test_case2_aequs_stop_hit_when_candle_trades_at_the_stop`, `tests/test_rules.py::test_case2_aequs_stop_not_hit_one_paisa_above` |
| 94 | A skipped trade is shown until the close of the 9th day after | 6.1 | `tests/test_rules.py::test_skip_of_day_2_is_shown_until_the_end_of_day_11`, `tests/test_window.py::test_shown_until_the_9th_trading_day_after_the_breakout` |
| 95 | Labels: main window, late, very late | 6, 6.1 | `tests/test_window.py::test_a_breakout_in_each_part_of_the_window` |
| 96 | A company is followed for the whole window | 6 | `tests/test_window.py::test_a_company_is_followed_for_the_whole_window` |
| 97 | A setup disappears at the close of day 60 | 6.1 | `tests/test_rules.py::test_case12_formed_setup_disappears_at_day_60_close` |
| 98 | A signal disappears after its 9th day | 6.1 | `tests/test_rules.py::test_case12_signal_of_day_2_disappears_after_day_11`, `tests/test_window.py::test_ended_once_a_breakout_is_no_longer_shown` |
| 99 | All charts closed above before the setup: finished | 6.1 | `tests/test_window.py::test_ended_when_every_chart_closed_above_before_the_setup` |
| 100 | A day without candles keeps a finished company open | 6.1 | `tests/test_live_faults.py::test_every_chart_closed_early_but_a_day_without_candles` |
| 101 | No breakout is said only once day 60 is certain | 6.1 | `tests/test_live_faults.py::test_no_breakout_is_not_said_while_day_60_may_not_be_the_real_one` |
| 102 | The reason stays after day 69 | 6.1 | `tests/test_live_faults.py::test_the_reason_stays_after_day_69` |
| 103 | After day 69 a data fault does not keep a company | 6.1 | `tests/test_live_faults.py::test_after_day_69_a_fault_does_not_keep_a_company` |
| 104 | Without a listing-day high the days in doubt still count | 6.1 | `tests/test_live_faults.py::test_without_a_listing_day_high_the_days_in_doubt_still_count` |
| 105 | Distance to H, below, at and above | 6.1 | `tests/test_window.py::test_the_last_price_below_at_and_above_the_high` |
| 106 | Waiting companies: nearest first | 5.2, 6 | `tests/test_window.py::test_those_waiting_are_sorted_by_the_distance_to_the_high` |
| 107 | Confirmed signals are listed by symbol | 5.2 | `tests/test_live_faults.py::test_signals_stay_sorted_by_symbol` |
| 108 | The shorter chart gives the last price on a tie | 6.1 | `tests/test_live_faults.py::test_the_shorter_chart_gives_the_last_price_on_a_tie` |
| 109 | An hour without its last candle gives no last price | 9.2 | `tests/test_live_faults.py::test_an_hour_without_its_last_candle_gives_no_last_price` |
| 110 | An unlisted closure is reported on the real last shown day | 6.1, 9.4 | `tests/test_rules.py::test_an_unlisted_closure_is_reported_on_the_real_last_shown_day`, `tests/test_rules.py::test_two_unlisted_closures_are_both_reported_on_the_real_last_shown_day` |
| 111 | The stop is counted before a target on one day | 7 | `tests/test_paper.py::test_the_stop_counts_first`, `tests/test_activity.py::test_the_stop_and_a_target_on_one_day` |
| 112 | A day that opens below the stop sells at the open | 7, 7.1 | `tests/test_backtest.py::test_exits`, `tests/test_activity.py::test_a_gap_is_sold_at_the_open` |
| 113 | A target reached by a gap is sold at the open | 7.1 | `tests/test_paper.py::test_a_target_reached_by_a_gap_is_sold_at_the_open` |
| 114 | Targets at exactly their price | 7.1 | `tests/test_ipo_md.py::test_targets_at_exactly_their_price` |
| 115 | +11.99% and +12.00%, +19.99% and +20.00% | 7.1 | `tests/test_stop_12.py::test_the_highest_high_that_raises_the_stop` |
| 116 | The two holds have their own raise trigger | 1, 7 | `tests/test_stop_12.py::test_the_two_holds_have_their_own_trigger` |
| 117 | The raised stop works from the next day | 7.1 | `tests/test_paper.py::test_the_raised_stop_starts_on_the_next_day` |
| 118 | A day that reaches the trigger and closes at or below the new stop: sell next open | 7.1 | `tests/test_stop_12.py::test_a_day_that_reaches_the_trigger_and_closes_below_is_sold_at_the_next_open` |
| 119 | A fall under the new stop before the close sells nothing | 7.1 | `tests/test_stop_12.py::test_a_fall_under_the_new_stop_before_the_close_sells_nothing` |
| 120 | A gap through the raised stop sells at the open | 7.1 | `tests/test_stop_12.py::test_a_gap_through_the_raised_stop_is_sold_at_the_open` |
| 121 | A close exactly at the trail level does not sell | 7.1 | `tests/test_ipo_md.py::test_a_close_exactly_at_the_trail_level_does_not_sell` |
| 122 | The trail counts on the close only | 7, 12.5 | `tests/test_paper.py::test_the_trail` |
| 123 | The time limit: buy day is day 0, sale at the next open | 7.1 | `tests/test_backtest.py::test_the_time_limit` |
| 124 | The time limit counts daily candles, not calendar days | 7.1 | `tests/test_backtest.py::test_the_time_limit_counts_candles_not_calendar_days` |
| 125 | Highs before the buy do not count | 7.2 | `tests/test_backtest.py::test_what_happened_before_the_buy_does_not_count`, `tests/test_paper.py::test_a_high_before_the_buy_does_not_count` |
| 126 | Only prices after the buy count on the buy day | 7.2 | `tests/test_stop_12.py::test_on_the_buy_day_only_what_came_after_the_buy_counts`, `tests/test_paper.py::test_the_buy_day_counts_only_prices_after_the_buy` |
| 127 | 15-minute candles come before 1-hour ones on the buy day | 7.2 | `tests/test_backtest.py::test_the_15_minute_candles_come_before_the_1_hour_ones_on_the_buy_day` |
| 128 | On the buy day a target is not sold at the day's own open | 7.2 | `tests/test_backtest.py::test_the_open_of_the_buy_day_is_the_buy_price` |
| 129 | A locked day sells nothing | 7.3 | `tests/test_paper.py::test_a_day_locked_at_one_price_sells_nothing` |
| 130 | The high of a locked day raises the stop | 7.3 | `tests/test_backtest.py::test_the_high_of_a_locked_day_raises_the_stop`, `tests/test_stop_12.py::test_a_locked_day_that_reaches_the_trigger_raises_and_sells_nothing` |
| 131 | A sale that is due stays due over locked days | 7.1, 7.3 | `tests/test_activity.py::test_a_locked_day_and_the_sale_that_stays_due` |
| 132 | Part sales and the raised stop or trail after them | 7 | `tests/test_ipo_md.py::test_the_exits_of_ipo_md_are_those_of_the_app` |
| 133 | H comes from 15-minute candles of a full day from 10:00, with a note | 9.1 | `tests/test_rules.py::test_high_from_15m_needs_a_full_listing_day_from_10` |
| 134 | H from 1-hour candles alone, with a note | 9.1 | `tests/test_rules.py::test_1_hour_data_alone_is_enough_and_noted` |
| 135 | 15-minute candles give H before 1-hour ones | 9.1 | `tests/test_rules.py::test_the_high_comes_from_15m_before_1h` |
| 136 | An incomplete listing day never gives H | 9.1 | `tests/test_rules.py::test_hours_built_from_holed_15m_data_do_not_give_the_high`, `tests/test_rules.py::test_missing_listing_day_daily_candle_is_a_problem` |
| 137 | Auction noise below the daily low is ignored | 9.1 | `tests/test_rules.py::test_auction_noise_below_the_daily_low_is_ignored` |
| 138 | A first candle stamped with the first trade is moved to its slot | 9.6 | `tests/test_indmoney.py::test_the_first_candle_is_moved_to_its_normal_start` |
| 139 | A daily high far above all intraday prices is still warned about | 10 | `tests/test_rules.py::test_an_auction_print_above_the_daily_high_is_still_questioned` |
| 140 | Only the open of a forming candle is read | 9 | `tests/test_candles.py::test_forming_candle_keeps_only_its_open`, `tests/test_indmoney.py::test_only_the_open_of_a_forming_candle_is_read` |
| 141 | Candles after the scan time are not seen | 9 | `tests/test_candles.py::test_future_candles_are_dropped` |
| 142 | A replay cannot see a breakout still forming | 9 | `tests/test_candles.py::test_replay_cannot_see_a_breakout_that_is_still_forming` |
| 143 | A built hour: first open, highest high, lowest low, last close | 9.2 | `tests/test_candles.py::test_hour_is_built_first_high_low_last` |
| 144 | A built hour waits for a late last slot | 9.2 | `tests/test_candles.py::test_built_candle_incomplete_when_final_slot_missing_and_nothing_later`, `tests/test_candles.py::test_built_candle_complete_when_a_later_candle_exists` |
| 145 | A built hour with an unknown open cannot be green | 4.1, 9.2 | `tests/test_candles.py::test_an_hour_with_an_unknown_open_cannot_be_called_green` |
| 146 | A built hour with an unknown close cannot break out | 4.1, 9.2 | `tests/test_candles.py::test_an_hour_with_a_late_last_part_is_no_breakout`, `tests/test_candles.py::test_an_hour_without_its_last_part_has_no_close_to_judge` |
| 147 | A provider's 1-hour candle wins over a built one | 9.2 | `tests/test_candles.py::test_supplied_candle_wins_over_built_one` |
| 148 | Daily candles are never built | 9, 9.2 | `tests/test_candles.py::test_daily_candles_are_never_built` |
| 149 | Slots without trades are not missing | 9.2, 9.6 | `tests/test_window.py::test_rows_without_trades_are_remembered_only_if_flat`, `tests/test_window.py::test_flat_rows_from_the_api_are_no_candles_and_no_holes` |
| 150 | A locked share is not missing or behind | 9.2 | `tests/test_window.py::test_a_locked_share_is_not_missing_or_behind` |
| 151 | An hour built around a no-trade slot is whole | 9.2 | `tests/test_window.py::test_an_hour_built_around_a_candle_without_trades_is_whole`, `tests/test_window.py::test_live_an_hour_indmoney_lacks_is_built_around_a_locked_candle` |
| 152 | No volume with moving prices is a gap | 9.6 | `tests/test_window.py::test_a_gap_with_moving_prices_is_still_reported` |
| 153 | A row of zeros is reported | 9.2 | `tests/test_window.py::test_a_row_of_zeros_is_still_reported` |
| 154 | A locked hour does not hide a hole in the 15-minute chart | 9.2 | `tests/test_window.py::test_a_locked_hour_does_not_hide_a_hole_in_the_15_minute_chart` |
| 155 | A lock before the breakout is no gap note | 9.2 | `tests/test_window.py::test_a_lock_before_the_breakout_is_not_noted_as_a_gap` |
| 156 | Pre-open, after-close and no-trade rows are left out | 9.2 | `tests/test_indmoney.py::test_candles_outside_the_session_or_without_trades_are_left_out` |
| 157 | A broken candle is not used and reported | 9.2 | `tests/test_indmoney.py::test_a_bad_candle_is_reported`, `tests/test_feed.py::test_bad_row_is_skipped_with_file_and_row` |
| 158 | A 1-hour candle off the grid | 9.2 | `tests/test_feed.py::test_hour_candle_must_start_on_the_hour_grid` |
| 159 | Two candles of one time in a file: the later row | 9.2 | `tests/test_feed.py::test_duplicate_start_keeps_the_last_row` |
| 160 | Two candles of one time from the provider: the first is kept | 9.2 | `tests/test_ipo_md.py::test_of_two_provider_candles_of_one_time_the_first_is_kept` |
| 161 | A missing column or a file that is not text is reported | 9.2 | `tests/test_feed.py::test_missing_column_skips_the_file`, `tests/test_feed.py::test_non_utf8_file_is_a_problem` |
| 162 | Candles missing on the breakout chart: signal kept, with a note | 9.2 | `tests/test_rules.py::test_gap_note_only_when_the_trigger_chart_has_a_hole`, `tests/test_rules.py::test_gap_note_when_the_trigger_hour_was_built_from_incomplete_data` |
| 163 | A hole on another chart is reported | 9.2 | `tests/test_rules.py::test_a_hole_on_another_chart_is_reported`, `tests/test_rules.py::test_a_hole_in_the_1h_data_is_reported` |
| 164 | No hole line on full data or after the breakout | 9.2 | `tests/test_rules.py::test_no_hole_is_reported_on_full_data_or_after_the_breakout` |
| 165 | A candle only just due is not yet a hole | 9.2 | `tests/test_rules.py::test_a_candle_that_is_only_just_due_is_not_yet_a_hole` |
| 166 | Candles missing after the breakout are reported | 9.2 | `tests/test_live_faults.py::test_candles_missing_after_the_breakout_are_reported_live_and_asked_for_again` |
| 167 | A special session may last an hour: nothing is missing | 9.2, 9.4 | `tests/test_rules.py::test_a_short_special_session_has_no_missing_candles`, `tests/test_live_faults.py::test_a_special_session_before_the_breakout_is_no_gap` |
| 168 | Holes after day 60 do not matter | 9.2 | `tests/test_rules.py::test_holes_after_day_60_do_not_matter` |
| 169 | Data behind is reported, the match stays | 9.2 | `tests/test_rules.py::test_stale_data_is_reported_but_does_not_block_the_match`, `tests/test_rules.py::test_a_feed_that_stops_during_the_day_is_reported` |
| 170 | An empty chart is reported only when it should have candles | 9.2 | `tests/test_indmoney.py::test_an_empty_chart_is_reported_only_when_it_should_have_candles` |
| 171 | A trading day without candles is reported | 9.4 | `tests/test_rules.py::test_trading_day_without_candles_is_reported` |
| 172 | Where each candle ends (the 15:15 hour at 15:30) | 9.2 | `tests/test_candles.py::test_candle_end`, `tests/test_feed.py::test_daily_candle_spans_the_session` |
| 173 | A built hour knows that parts or its open are missing | 9.2 | `tests/test_candles.py::test_built_hour_knows_when_parts_or_its_open_are_missing` |
| 174 | A chart that is not there at all is no problem | 9.2 | `tests/test_feed.py::test_missing_candle_file_is_empty_and_not_a_problem` |
| 175 | A file open in another program | 9.2 | `tests/test_feed.py::test_file_locked_by_excel_is_a_problem` |
| 176 | Data is never up to a time after now | 9.2 | `tests/test_window.py::test_data_is_never_up_to_a_time_after_now` |
| 177 | A missing daily row is reported while intraday data is current | 9.2, 9.3 | `tests/test_rules.py::test_a_missing_daily_row_is_reported_while_15m_data_is_current` |
| 178 | Today's daily candle is used from 15:45 | 9.3 | `tests/test_indmoney.py::test_todays_daily_candle_waits_for_the_official_close` |
| 179 | A replay keeps the last daily candle | 9.3 | `tests/test_indmoney.py::test_a_replay_keeps_the_last_daily_candle` |
| 180 | Daily candles before the listing date are asked for, to see a wrong date | 3.1 | `tests/test_indmoney.py::test_daily_candles_before_the_listing_date_are_fetched` |
| 181 | A finished day without a daily candle is noted on the signal | 9.3 | `tests/test_window.py::test_a_finished_day_without_a_daily_candle_is_noted` |
| 182 | A late daily candle is taken | 9.3, 9.7 | `tests/test_live.py::test_a_daily_candle_that_comes_late_is_taken` |
| 183 | Missing past days are taken from NSE's file | 9.3 | `tests/test_nse_daily.py::test_both_missing_days_are_replaced` |
| 184 | Today's is taken from the quote from 15:45 | 9.3 | `tests/test_nse_daily.py::test_the_quote_is_used_from_1545` |
| 185 | Never a quote in a replay, or without a candle today | 9.3 | `tests/test_nse_daily.py::test_no_quote_without_a_candle_today_and_a_replay_uses_the_file`, `tests/test_nse_daily.py::test_a_replay_in_the_middle_of_a_day_takes_nothing_of_that_day` |
| 186 | A day the provider has is never replaced | 9.3 | `tests/test_nse_daily.py::test_a_day_that_indmoney_has_is_never_replaced` |
| 187 | A quote that cannot be used gives no candle | 9.3 | `tests/test_nse_daily.py::test_a_quote_that_cannot_be_used_is_one_line`, `tests/test_nse_daily.py::test_a_quote_that_fails_with_http_500_is_one_line` |
| 188 | NSE's file: never a wrong price | 9.3 | `tests/test_nse_daily.py::test_never_a_wrong_price` |
| 189 | A missing NSE file is asked for again after an hour | 9.3 | `tests/test_nse_daily.py::test_a_missing_file_is_asked_for_again_after_an_hour` |
| 190 | A refusal by NSE stops all NSE requests, not the scan | 9.3 | `tests/test_nse_daily.py::test_a_refusal_stops_every_nse_request`, `tests/test_nse_daily.py::test_a_refusal_by_nse_does_not_stop_the_scan` |
| 191 | At most 8 NSE files a scan and 60 a backtest, one a second | 9.3 | `tests/test_nse_daily.py::test_at_most_eight_files_for_each_feed`, `tests/test_backtest.py::test_one_run_asks_nse_for_at_most_60_files`, `tests/test_nse_daily.py::test_requests_to_nse_are_a_second_apart` |
| 192 | A share NSE does not list is reported | 9.3 | `tests/test_nse_daily.py::test_a_share_that_nse_does_not_list_is_reported_and_the_file_kept` |
| 193 | A damaged kept NSE file, or one that cannot be written | 9.3, 9.7 | `tests/test_nse_daily.py::test_a_damaged_kept_file_is_fetched_again`, `tests/test_nse_daily.py::test_a_folder_that_cannot_be_written_gives_no_candle_and_one_request` |
| 194 | No NSE file for a day without intraday candles | 9.3 | `tests/test_nse_daily.py::test_a_day_without_intraday_candles_is_not_asked_for` |
| 195 | The NSE note goes with the signal | 9.3 | `tests/test_nse_daily.py::test_the_note_is_with_the_match_and_not_a_problem` |
| 196 | Without a daily chart the backtest follows the trade with NSE's files | 9.3 | `tests/test_backtest.py::test_without_a_daily_chart_the_trade_is_followed_with_nse_candles` |
| 197 | A later gap in the provider's daily chart is left | 9.3 | `tests/test_backtest.py::test_a_later_gap_in_indmoneys_daily_chart_is_left` |
| 198 | A daily candle that does not cover the intraday prices | 9.3 | `tests/test_rules.py::test_a_daily_row_saved_during_a_spike_is_questioned`, `tests/test_rules.py::test_a_daily_row_saved_before_the_rise_is_questioned`, `tests/test_rules.py::test_a_listing_day_row_saved_before_the_low_is_questioned` |
| 199 | Half a per cent outside the daily range is allowed | 10 | `tests/test_rules.py::test_half_a_percent_outside_the_daily_range_is_allowed` |
| 200 | A forming daily row, or one after the breakout, is not questioned | 9.3 | `tests/test_rules.py::test_a_daily_row_is_not_questioned_while_forming_or_after_the_breakout` |
| 201 | Listing-day high that does not fit the intraday candles | 10 | `tests/test_rules.py::test_a_daily_high_that_does_not_fit_the_intraday_one_is_questioned` |
| 202 | 1-hour candle saved before it finished | 10 | `tests/test_rules.py::test_a_1h_row_saved_before_it_finished_is_questioned`, `tests/test_rules.py::test_half_a_percent_between_the_1h_and_15m_candles_is_allowed` |
| 203 | No comparison while an hour is forming or its last part is missing | 10 | `tests/test_rules.py::test_an_hour_is_not_compared_while_it_is_forming`, `tests/test_rules.py::test_the_close_is_not_compared_when_the_last_15m_candle_is_missing` |
| 204 | A quote answer without a usable price | 9.3 | `tests/test_indmoney.py::test_a_bad_quote_answer` |
| 205 | A bad NSE answer is not asked again by the next scan | 9.3 | `tests/test_nse_daily.py::test_a_bad_answer_for_one_day_is_not_asked_again_by_the_next_scan` |
| 206 | A live scan asks NSE for at most 8 files and goes first | 9.3 | `tests/test_live_faults.py::test_a_live_scan_asks_nse_for_at_most_8_files_and_goes_first` |
| 207 | A year without holiday dates gives a warning | 9.4 | `tests/test_cli.py::test_warning_when_the_holiday_file_has_no_dates_for_the_year` |
| 208 | A bad holiday row is skipped | 9.4 | `tests/test_feed.py::test_bad_holiday_row_is_skipped` |
| 209 | A closure the holiday list lacks, in the live scan | 9.4 | `tests/test_live_faults.py::test_a_closure_that_the_holiday_file_lacks` |
| 210 | A holiday added while running closes the market | 9.4 | `tests/test_review.py::test_a_holiday_added_while_running_closes_the_market` |
| 211 | Yesterday's special session does not open the market today | 9.4 | `tests/test_faults.py::test_yesterdays_special_session_does_not_open_the_market_today` |
| 212 | Paper: a closure that the list lacks | 9.4 | `tests/test_paper_hardening.py::test_a_holiday_missing_from_the_file_is_not_a_trading_day`, `tests/test_paper_review2.py::test_with_a_later_candle_the_day_counts_as_closed` |
| 213 | Paper: on that day itself no sale is said to be due | 9.4, 12.5 | `tests/test_paper_review2.py::test_on_the_closed_day_itself_no_sale_is_said_to_be_due` |
| 214 | Paper: it is said once the morning after | 9.4 | `tests/test_paper_review2.py::test_the_morning_after_it_is_said_once` |
| 215 | Paper: one share alone does not make a closed day | 9.4 | `tests/test_paper_review2.py::test_one_share_alone_keeps_the_mark_and_the_message`, `tests/test_paper_review2.py::test_a_candle_that_one_share_lacks_is_still_missing` |
| 216 | Paper: the live scan's charts are a second witness | 9.4 | `tests/test_paper_review2.py::test_the_scan_is_a_second_witness` |
| 217 | Failed requests are no sign of a closed day | 9.4 | `tests/test_paper_review2.py::test_failed_requests_are_no_sign_of_a_closed_day` |
| 218 | A wrong clock stops the scan | 9.5 | `tests/test_review.py::test_a_wrong_clock_stops_the_scan` |
| 219 | The 20-second look back covers late changes | 9.5 | `tests/test_review.py::test_the_wait_covers_the_settling_seen_live`, `tests/test_indmoney.py::test_a_live_scan_looks_a_moment_back` |
| 220 | Refused token, or no connection: not scanned | 9.5 | `tests/test_indmoney.py::test_when_nothing_can_be_fetched_the_scan_stops`, `tests/test_backtest.py::test_a_refused_token_is_reported_without_it` |
| 221 | No token | 9.5 | `tests/test_indmoney.py::test_token_file` |
| 222 | Server trouble is tried again | 9.5 | `tests/test_indmoney.py::test_server_trouble_is_retried` |
| 223 | One failed chart stops that company only | 9.5 | `tests/test_indmoney.py::test_one_failed_chart_is_an_error_for_that_company_only`, `tests/test_cli.py::test_one_company_error_does_not_stop_the_others` |
| 224 | Companies that could not be checked are counted | 9.5 | `tests/test_review.py::test_companies_that_could_not_be_checked_are_counted` |
| 225 | Repeated scans survive a failure | 9.5 | `tests/test_cli.py::test_watch_survives_a_failed_scan_and_exits_cleanly` |
| 226 | Old results are never shown as current | 9.5 | `tests/test_faults.py::test_the_page_never_shows_old_data_as_current`, `tests/test_faults.py::test_overdue_when_the_first_scan_never_finishes`, `tests/test_window.py::test_the_first_live_scan_may_take_some_minutes` |
| 227 | A clock set back never gives a negative age | 9.5 | `tests/test_faults.py::test_a_clock_set_back_never_gives_a_negative_age` |
| 228 | A scan from before the open is not current for long, and a woken computer scans soon | 9.5 | `tests/test_review.py::test_a_scan_from_before_the_open_is_not_current_for_long`, `tests/test_review.py::test_a_sleeping_computer_scans_soon_after_waking` |
| 229 | One company with several faults does not stop the scan | 9.5 | `tests/test_live_faults.py::test_one_company_with_three_faults_does_not_stop_the_scan` |
| 230 | The token is never sent to another site or shown | 9.6 | `tests/test_indmoney.py::test_real_http_sends_the_token_and_never_follows_a_redirect`, `tests/test_faults.py::test_the_token_never_goes_to_nse`, `tests/test_web.py::test_the_token_is_in_no_answer` |
| 231 | Fewer scans outside market hours, a failed one repeated soon | 9.5 | `tests/test_review.py::test_fewer_scans_while_nothing_trades`, `tests/test_review.py::test_a_failed_scan_is_repeated_soon_at_night` |
| 232 | No signals or market caps are left after a failed round | 9.5 | `tests/test_faults.py::test_signals_go_after_an_unexpected_error`, `tests/test_faults.py::test_market_caps_go_after_a_failed_round` |
| 233 | Long ranges are asked in windows under the limit | 9.6 | `tests/test_indmoney.py::test_long_ranges_are_fetched_in_windows_under_the_limit` |
| 234 | No intraday candles before August 2024 | 9.6 | `tests/test_backtest.py::test_an_old_listing_has_no_intraday_candles` |
| 235 | Background work waits for a live scan | 9.6 | `tests/test_backtest.py::test_background_work_waits_for_a_live_scan`, `tests/test_backtest.py::test_history_requests_wait_for_a_live_scan` |
| 236 | All requests of the program share one limit | 9.6 | `tests/test_backtest.py::test_two_feeds_share_the_limit`, `tests/test_backtest.py::test_a_repeated_request_goes_through_the_limiter_too` |
| 237 | Each completed day is asked for once | 9.7 | `tests/test_backtest.py::test_a_day_is_asked_for_once`, `tests/test_live.py::test_a_second_scan_asks_only_for_today` |
| 238 | Kept candles give the same result as fresh ones | 9.7 | `tests/test_live.py::test_the_same_candles_as_a_direct_feed`, `tests/test_live.py::test_the_same_signals_as_a_direct_feed_at_every_moment` |
| 239 | The kept daily chart is compared each morning | 9.7 | `tests/test_live.py::test_the_daily_chart_is_compared_again_each_morning` |
| 240 | A split is noticed on its morning | 9.7, 11 | `tests/test_live.py::test_a_split_is_noticed_on_its_morning` |
| 241 | A split during the day is noticed at the next scan | 9.7, 11 | `tests/test_live.py::test_a_split_during_the_day_is_noticed_at_the_next_scan` |
| 242 | A split worked in late is noticed | 9.7, 11 | `tests/test_backtest.py::test_a_split_worked_in_late_is_noticed`, `tests/test_backtest.py::test_one_changed_price_of_the_last_kept_day_is_noticed` |
| 243 | Old and new scale are never joined | 9.7, 11 | `tests/test_backtest.py::test_changed_prices_throw_all_three_charts_away`, `tests/test_backtest.py::test_a_rescaling_seen_on_an_intraday_chart_leaves_one_scale` |
| 244 | A moved candle time counts as changed prices | 9.7 | `tests/test_backtest.py::test_a_moved_candle_time_counts_as_changed_prices` |
| 245 | Two answers that contradict give no result | 9.7 | `tests/test_live.py::test_two_prices_for_one_finished_day_are_reported`, `tests/test_live_faults.py::test_a_contradiction_gives_no_result_rather_than_a_wrong_one` |
| 246 | A lasting contradiction is asked at most once an hour | 9.7 | `tests/test_live_faults.py::test_a_contradiction_that_lasts_is_not_fetched_again_at_every_scan` |
| 247 | An empty daily answer is no contradiction | 9.7 | `tests/test_live_faults.py::test_an_empty_daily_answer_is_no_contradiction` |
| 248 | A split whose new candles cannot be had: not checked | 9.7 | `tests/test_live_faults.py::test_a_split_whose_new_candles_cannot_be_had_leaves_the_company_unchecked` |
| 249 | A hole or empty window is asked for again | 9.7 | `tests/test_live.py::test_a_hole_is_asked_for_again_after_an_hour`, `tests/test_live.py::test_an_empty_window_is_asked_for_again_after_an_hour`, `tests/test_backtest.py::test_one_empty_window_is_not_kept_for_good` |
| 250 | An empty weekend window is no hole | 9.7 | `tests/test_live_faults.py::test_an_empty_window_of_a_weekend_is_no_hole` |
| 251 | A lost candle cannot make up a breakout that hides the real one | 9.7 | `tests/test_live_faults.py::test_a_lost_candle_cannot_hide_a_company_behind_a_made_up_breakout` |
| 252 | Kept candles that stop early do not finish a company | 6.1, 9.7 | `tests/test_live_faults.py::test_kept_candles_that_stop_early_are_not_enough_to_leave_a_company_out` |
| 253 | A finished company is asked for no more | 6.1, 9.7 | `tests/test_live.py::test_a_finished_company_asks_nothing_also_after_a_restart`, `tests/test_live.py::test_day_69_asks_nothing_even_without_kept_files` |
| 254 | A damaged or unusable kept file | 9.7 | `tests/test_live.py::test_a_damaged_kept_file_is_one_line_and_fetched_again`, `tests/test_live.py::test_a_kept_file_that_cannot_be_used_is_one_line`, `tests/test_backtest.py::test_a_damaged_file_is_fetched_again` |
| 255 | A kept file that cannot be written or deleted | 9.7 | `tests/test_live_faults.py::test_a_rescale_whose_old_file_cannot_be_deleted_still_checks_the_company` |
| 256 | A clock that was set forward | 9.7 | `tests/test_live.py::test_a_clock_that_was_set_forward`, `tests/test_backtest.py::test_days_kept_while_the_clock_was_ahead_are_asked_for_again`, `tests/test_live_faults.py::test_a_time_saved_ahead_of_the_clock_does_not_count` |
| 257 | Midnight with the program running | 9.7 | `tests/test_live.py::test_midnight_with_the_program_running` |
| 258 | A long closed stretch | 6, 9.4 | `tests/test_window.py::test_live_over_a_long_holiday_stretch`, `tests/test_live.py::test_closed_for_two_weeks_around_day_60` |
| 259 | A breakout at the close is found the same way overnight | 9.7 | `tests/test_live.py::test_a_breakout_at_the_close_is_the_same_as_direct_overnight` |
| 260 | One bad code, one empty answer, one failing group | 9.7 | `tests/test_live.py::test_one_bad_code_one_empty_and_a_failing_batch` |
| 261 | Listings past the window are not asked for | 9.7 | `tests/test_indmoney.py::test_companies_outside_the_window_are_not_requested`, `tests/test_live_faults.py::test_a_company_past_its_time_is_not_prepared` |
| 262 | A finished company is not asked on a weekend, or for NSE days | 6.1, 9.7 | `tests/test_live.py::test_a_finished_company_is_not_asked_on_a_weekend_either`, `tests/test_live_faults.py::test_a_finished_company_with_a_daily_candle_from_nse_asks_nothing` |
| 263 | A company that cannot be judged on kept candles is asked for | 9.7 | `tests/test_live_faults.py::test_a_company_that_cannot_be_judged_on_kept_candles_is_asked_for` |
| 264 | An empty later window is asked for again | 9.7 | `tests/test_live_faults.py::test_an_empty_later_window_is_asked_for_again`, `tests/test_backtest.py::test_an_empty_answer_is_not_kept_for_good` |
| 265 | Later fetches keep the doubt; a damaged file is no doubt | 9.7 | `tests/test_live_faults.py::test_later_fetches_keep_the_time_and_the_doubt`, `tests/test_live_faults.py::test_a_damaged_file_does_not_mark_the_company_as_doubtful` |
| 266 | Rows already kept, outside the asked days or without a time | 9.7 | `tests/test_live_faults.py::test_older_rows_in_todays_answer_are_not_taken_twice`, `tests/test_backtest.py::test_candles_outside_the_asked_days_are_not_kept`, `tests/test_backtest.py::test_a_candle_without_a_time_is_not_kept`, `tests/test_backtest.py::test_a_later_run_stores_no_day_twice_and_cuts_at_the_asked_day` |
| 267 | A bad row of a kept day is reported once | 9.7 | `tests/test_live_faults.py::test_a_bad_row_of_a_kept_day_is_reported_once` |
| 268 | A fetch that stopped goes on where it stopped | 9.7 | `tests/test_backtest.py::test_a_stopped_fetch_goes_on_where_it_stopped` |
| 269 | Only a year of kept days is compared | 9.7 | `tests/test_backtest.py::test_only_a_year_of_kept_days_is_compared` |
| 270 | A clean split or bonus changes price, stop, highest high and shares | 11 A | `tests/test_paper.py::test_a_split` |
| 271 | A fraction of a share stays in the value | 11 A, 11 D | `tests/test_paper.py::test_a_fraction_of_a_share_stays_in_the_value` |
| 272 | A split after a part sale | 11 D | `tests/test_paper.py::test_a_split_after_a_part_sale` |
| 273 | A split gives the money of no split | 11 D | `tests/test_paper_hardening.py::test_a_sale_after_a_split_gives_the_money_of_no_split` |
| 274 | A 1:1 bonus after the stop was raised | 11 D | `tests/test_stop_12.py::test_a_bonus_after_the_stop_was_raised` |
| 275 | A split before the buy-day candle was saved | 11 D | `tests/test_paper.py::test_a_split_before_the_first_witness` |
| 276 | A split is not used while it cannot be saved | 12.6 | `tests/test_paper_hardening.py::test_a_split_is_not_used_while_its_factor_cannot_be_saved` |
| 277 | A ratio that is not clean | 11 C | `tests/test_paper.py::test_a_ratio_that_is_not_clean` |
| 278 | The buy-day candle is gone | 11 C | `tests/test_paper_hardening.py::test_the_buy_day_candle_gone_means_check_prices` |
| 279 | The prices fit again | 11 C | `tests/test_paper.py::test_the_candles_fit_again_after_a_check`, `tests/test_paper_third.py::test_prices_that_fit_again_remove_what_was_saved` |
| 280 | A corrected buy-day candle is no CHECK PRICES | 11 D | `tests/test_paper_fixes.py::test_a_corrected_buy_day_candle_is_no_check_prices` |
| 281 | A wrong buy-day candle of the night is forgotten | 11 D, 12.3 | `tests/test_paper_round2.py::test_a_wrong_buy_day_candle_of_the_night_is_forgotten` |
| 282 | The limits of a jump: 0.82 and 1.35 | 11 B | `tests/test_paper_fixes.py::test_the_limits_of_a_jump` |
| 283 | A jump is young for 10 trading days | 11 B, 11 D | `tests/test_paper_fixes.py::test_a_jump_is_young_for_10_trading_days`, `tests/test_paper.py::test_a_jump_that_is_never_rescaled` |
| 284 | A jump rescaled some days later | 11 B | `tests/test_paper.py::test_a_jump_that_is_rescaled_three_days_later` |
| 285 | A rescaling on the same day clears the row | 11 B | `tests/test_paper_fixes.py::test_a_rescaling_on_the_day_clears_the_row` |
| 286 | A fall on the buy day is no jump | 11 D | `tests/test_paper_fixes.py::test_a_fall_on_the_buy_day_is_no_jump` |
| 287 | A quote on another scale | 11 D | `tests/test_paper.py::test_a_quote_on_another_scale` |
| 288 | Another close of yesterday keeps today's candle out | 11 D | `tests/test_paper_round2.py::test_another_close_of_yesterday_keeps_todays_candle_out` |
| 289 | A jump that only the stand-in shows | 11 D | `tests/test_paper_round2.py::test_a_jump_that_only_the_stand_in_shows` |
| 290 | A jump seen in a quote taken before the candles | 11 D | `tests/test_paper_part0.py::test_a_quote_taken_before_the_candles_still_shows_the_jump` |
| 291 | A jump shows after a restart after the close | 11 B, 12.4 | `tests/test_paper_part0.py::test_a_jump_shows_after_a_restart_after_the_close` |
| 292 | Without a price after the restart the note says so | 12.4 | `tests/test_paper_part0.py::test_without_a_price_after_the_restart_the_note_says_so`, `tests/test_paper_part0.py::test_an_ended_token_after_the_restart` |
| 293 | The late quote decides nothing but the jump | 12.4 | `tests/test_paper_part0.py::test_the_late_quote_decides_nothing_but_the_jump`, `tests/test_paper_round4.py::test_the_request_after_the_close_is_made_once` |
| 294 | Yesterday's figures after a restart are no jump | 11 B | `tests/test_paper_part0.py::test_yesterdays_figures_after_a_restart_are_no_jump` |
| 295 | The official candle is used after a jump in the quote | 11 B | `tests/test_paper_round2.py::test_after_a_jump_in_the_quote_the_official_candle_is_used` |
| 296 | A young jump looks the same after a restart | 11 B, 12.6 | `tests/test_paper_third.py::test_a_young_jump_in_the_candles_looks_the_same_after_a_restart`, `tests/test_paper_third.py::test_a_jump_in_the_quote_looks_the_same_after_a_restart` |
| 297 | The backtest notes falls of more than 25% and rises of more than 35% | 11 | `tests/test_backtest.py::test_the_limits_of_a_price_jump`, `tests/test_paper_fixes.py::test_backtest_jump_at_20_per_cent_says_nothing` |
| 298 | A jump counts only while the trade is held | 11 D | `tests/test_backtest.py::test_a_jump_counts_only_while_the_trade_is_held`, `tests/test_backtest.py::test_a_price_jump` |
| 299 | An old fall of 20% is noted on a paper trade | 11 D | `tests/test_paper_round2.py::test_an_old_fall_of_20_per_cent_is_noted` |
| 300 | Hit, from the stop down | 11 D | `tests/test_paper_fixes.py::test_hit_from_the_stop_down` |
| 301 | Not hit, but another rule would sell | 11 D | `tests/test_paper_fixes.py::test_far_in_profit_not_hit_but_another_rule` |
| 302 | A rise | 11 B | `tests/test_paper_fixes.py::test_a_rise` |
| 303 | A locked day under the stop is hit | 11 D | `tests/test_paper_fixes.py::test_a_locked_day_under_the_stop_is_hit` |
| 304 | A sale already due before the change | 11 D | `tests/test_paper_fixes.py::test_a_sale_already_due` |
| 305 | Only the live quote says so: provisional | 11 D | `tests/test_paper_fixes.py::test_only_the_live_quote_says_so` |
| 306 | Old prices that changed | 11 C, 11 D | `tests/test_paper_fixes.py::test_old_prices_that_changed`, `tests/test_paper_fixes.py::test_old_prices_that_changed_and_a_restart` |
| 307 | A sale not saved yet when prices change | 11 C | `tests/test_paper_fixes.py::test_a_sale_that_was_not_saved_and_then_changed_prices`, `tests/test_paper_hardening.py::test_nothing_is_saved_as_sold_while_the_prices_are_in_doubt` |
| 308 | Each answer: hit, not hit, cannot tell | 11 D | `tests/test_paper_third.py::test_each_row_of_the_rule`, `tests/test_paper_round3.py::test_not_hit_needs_both_readings_and_a_margin` |
| 309 | Days the app did not see are not guessed | 11 D | `tests/test_paper_third.py::test_days_the_app_did_not_see_are_not_guessed` |
| 310 | Days rescaled before the app saw them are no hit | 11 D | `tests/test_paper_defects_2.py::test_days_rescaled_before_the_app_saw_them_are_not_a_hit` |
| 311 | Days from the change on are certain | 11 D | `tests/test_paper_round2.py::test_old_prices_that_changed_count_only_from_the_change_on`, `tests/test_paper_round2.py::test_every_day_since_the_change_counts` |
| 312 | Today's candle counts, and replaces the quote | 11 D | `tests/test_paper_round2.py::test_todays_candle_counts_when_old_prices_changed`, `tests/test_paper_round2.py::test_the_candle_of_today_replaces_the_quote_in_the_text` |
| 313 | A low before the buy is no hit | 11 D | `tests/test_paper_round2.py::test_a_low_before_the_buy_is_not_a_hit_after_a_restart`, `tests/test_paper_round3.py::test_a_low_before_the_buy_is_no_hit_when_nothing_is_known_from_before` |
| 314 | A second change of prices | 11 D | `tests/test_paper_round3.py::test_after_a_second_change_nothing_is_added_and_not_hit_is_not_said`, `tests/test_paper_round3.py::test_not_hit_is_not_said_from_the_moment_of_a_second_change` |
| 315 | Buy-day prices that did not change alike give no ratio | 11 D | `tests/test_paper_round3.py::test_buy_day_prices_that_did_not_change_alike_give_no_ratio` |
| 316 | Two possible stops: first, or raised | 11 D | `tests/test_paper_part0.py::test_a_raise_on_a_day_never_read`, `tests/test_paper_defects_3.py::test_the_first_stop_is_not_given_after_a_raise_on_a_day_never_read` |
| 317 | A stop raised on a day never read is not called not hit | 11 D | `tests/test_paper_defects_3.py::test_a_stop_raised_on_a_day_never_read_is_not_called_not_hit` |
| 318 | A stop raised on a day seen after the change | 11 D | `tests/test_paper_part0.py::test_a_raise_on_a_day_seen_after_the_change` |
| 319 | A stop reached before a missing day stays hit | 11 D | `tests/test_paper_part0.py::test_a_stop_reached_before_a_missing_day_stays_hit` |
| 320 | A certain day far under every possible stop is hit | 11 D | `tests/test_paper_round4.py::test_a_certain_day_far_under_every_possible_stop_is_hit` |
| 321 | Not hit needs a price of this share today | 11 D | `tests/test_paper_part0.py::test_not_hit_needs_a_price_of_this_share_today`, `tests/test_paper_defects_3.py::test_a_share_without_a_quote_today_is_not_called_not_hit` |
| 322 | No not hit before a quote of today in market hours | 11 D | `tests/test_paper_round4.py::test_no_not_hit_in_market_hours_before_a_quote_of_today`, `tests/test_paper_third.py::test_today_after_the_close_without_a_price_is_not_known` |
| 323 | A morning quote does not say how the day ended | 11 D | `tests/test_paper_round3.py::test_a_quote_of_the_morning_does_not_say_how_the_day_ended`, `tests/test_paper_round3.py::test_a_past_day_known_from_a_quote_only_is_never_not_hit` |
| 324 | A missing day is not taken for not hit | 11 D | `tests/test_paper_third.py::test_a_day_that_is_missing_is_not_taken_for_not_hit`, `tests/test_paper_review2.py::test_a_hole_in_the_loaded_chart_is_not_taken_for_not_hit`, `tests/test_paper_review2.py::test_a_hole_before_a_jump_is_not_taken_for_not_hit` |
| 325 | The evening candle hides no unread day | 11 D, 12.3 | `tests/test_paper_review2.py::test_the_evening_candle_hides_no_unread_day` |
| 326 | At CHECK PRICES the evening candle is known | 11 D | `tests/test_paper_review.py::test_at_check_prices_the_evening_candle_is_known` |
| 327 | A candle of another scale is not kept | 11 D | `tests/test_paper_review2.py::test_a_candle_of_another_scale_is_not_kept` |
| 328 | A bonus that cannot be seen yet is not counted | 11 B | `tests/test_paper_review.py::test_a_bonus_that_cannot_be_seen_yet_is_not_counted` |
| 329 | Another rule is named beside cannot tell | 11 D | `tests/test_paper_round3.py::test_another_rule_is_named_beside_cannot_tell` |
| 330 | A sale by the trail before the stop is named | 11 D | `tests/test_paper_review.py::test_a_sale_of_the_trail_before_the_stop_is_named` |
| 331 | Without the days before, the stop is unknown | 11 D | `tests/test_paper_round3.py::test_without_the_days_before_the_stop_is_called_unknown`, `tests/test_paper_round3.py::test_without_the_days_before_and_without_the_scan_nothing_is_certain` |
| 332 | The same text after a restart | 11 D, 12.6 | `tests/test_paper_third.py::test_the_same_text_after_a_restart`, `tests/test_paper_third.py::test_a_raised_stop_after_a_restart` |
| 333 | After a restart a stop hit since the change stays hit | 12.6 | `tests/test_paper_defects_2.py::test_after_a_restart_a_stop_hit_since_the_change_is_still_hit`, `tests/test_paper_defects_2.py::test_after_a_restart_a_raised_stop_is_not_called_not_hit` |
| 334 | CHECK PRICES stays without kept files and token | 12.6 | `tests/test_paper_round3.py::test_the_check_stays_without_kept_files_and_without_a_token` |
| 335 | A price back in the range that would sell is kept | 11 D | `tests/test_paper_round4.py::test_a_price_back_inside_the_range_that_would_sell_is_saved`, `tests/test_paper_part0.py::test_a_last_price_that_changes_what_would_sell_is_saved` |
| 336 | A stop seen by the quote stays hit after a restart without a token | 11 D, 12.6 | `tests/test_paper_round3.py::test_a_stop_seen_by_the_stand_in_is_still_hit_after_a_restart_without_a_token` |
| 337 | Random histories: never a false hit or not hit | 11 D | `tests/test_paper_third.py::test_random_histories`, `tests/test_paper_part0.py::test_random_histories_with_raised_stops` |
| 338 | Old prices in doubt are not asked for all the time | 11 C | `tests/test_paper_round2.py::test_old_prices_in_doubt_are_not_asked_for_at_every_pass` |
| 339 | The late quote leaves no doubt about another close of yesterday | 11 D, 12.4 | `tests/test_paper_round4.py::test_the_late_quote_leaves_no_doubt_about_another_close_of_yesterday` |
| 340 | No late quote on a holiday or in an app started before the opening | 12.4 | `tests/test_paper_part0.py::test_no_late_request_on_a_holiday_or_in_an_app_started_before_the_opening` |
| 341 | Costs from the start: a new trade is below zero | 12.1 | `tests/test_paper.py::test_a_new_trade_starts_below_zero_by_its_costs` |
| 342 | A share above Rs 1,00,000: 0 shares | 12.1 | `tests/test_paper.py::test_a_share_above_one_lakh` |
| 343 | One third in whole shares | 12.1 | `tests/test_paper.py::test_one_third_in_whole_shares` |
| 344 | The last sale takes every share left | 12.1 | `tests/test_paper.py::test_the_last_sale_takes_every_share_left` |
| 345 | A part of 0 shares | 12.1, 12.8 | `tests/test_activity.py::test_a_part_of_no_whole_share` |
| 346 | A worked example to the paisa | 12.1 | `tests/test_paper.py::test_encube_by_hand` |
| 347 | Part sales in both holds | 12.1 | `tests/test_paper.py::test_a_part_sale_in_both_holds` |
| 348 | Totals after a part sale and of closed trades | 12.1 | `tests/test_paper_hardening.py::test_totals_after_a_part_sale_and_of_the_closed` |
| 349 | Shown gains add up to the booked profit | 12.8 | `tests/test_activity.py::test_the_gains_add_up_for_many_trades` |
| 350 | A main-window signal is added by itself | 12.2 | `tests/test_paper.py::test_a_main_window_signal_is_added_by_itself`, `tests/test_paper_web.py::test_a_round_of_the_scan_adds_the_signals` |
| 351 | A late signal only on request | 12.2 | `tests/test_paper.py::test_a_late_signal_only_with_add` |
| 352 | No late add after the buy day | 12.2 | `tests/test_paper.py::test_no_add_after_the_buy_day`, `tests/test_paper_web.py::test_no_add_after_the_close_or_a_failed_scan` |
| 353 | No add of a main-window signal or after a failed scan | 12.2 | `tests/test_paper.py::test_no_add_of_a_main_window_signal_or_after_a_failed_scan`, `tests/test_paper.py::test_add_refuses_a_main_window_signal_that_is_not_saved_yet` |
| 354 | Two requests to add at once give one trade | 12.2 | `tests/test_paper.py::test_two_adds_at_the_same_moment` |
| 355 | LIVE only on the buy day | 12.2 | `tests/test_paper.py::test_live_only_on_the_buy_day` |
| 356 | A later scan does not change a saved buy | 12.2 | `tests/test_paper_hardening.py::test_a_later_scan_on_a_later_day_does_not_change_the_buy` |
| 357 | A restart keeps every trade and adds none twice | 12.6 | `tests/test_paper.py::test_a_restart_keeps_every_trade_and_adds_none_twice` |
| 358 | The past trades are filled in as in the backtest | 12.2 | `tests/test_paper.py::test_the_past_trades_are_filled_in` |
| 359 | A second start asks for nothing again | 12.2 | `tests/test_paper.py::test_a_second_start_asks_for_nothing_again` |
| 360 | A short pause is left to the scan | 12.2 | `tests/test_paper.py::test_a_short_pause_is_left_to_the_scan` |
| 361 | A buy during a long closed time is found | 12.2 | `tests/test_paper.py::test_a_buy_during_a_long_closed_time_is_found` |
| 362 | Companies that could not be filled in are named and tried again | 12.2 | `tests/test_paper.py::test_companies_that_could_not_be_filled_in`, `tests/test_paper_hardening.py::test_a_company_that_could_not_be_judged_is_named`, `tests/test_paper_hardening.py::test_a_failed_company_is_not_asked_again_at_once` |
| 363 | A filling-in that fails changes nothing | 12.2 | `tests/test_paper.py::test_a_filling_in_that_fails_changes_nothing` |
| 364 | Filling in and the backtest do not run together | 12.2 | `tests/test_paper.py::test_no_filling_in_beside_a_backtest`, `tests/test_paper.py::test_no_backtest_while_filling_in` |
| 365 | One faulty answer does not lose a buy | 12.2 | `tests/test_paper_hardening.py::test_one_faulty_answer_does_not_lose_a_buy` |
| 366 | A trade added during the filling-in stays | 12.2 | `tests/test_paper_hardening.py::test_the_filling_in_leaves_a_trade_of_the_scan_as_it_is`, `tests/test_paper_hardening.py::test_a_trade_added_by_a_scan_during_the_filling_in_stays` |
| 367 | A finished hold is saved, and its candles not asked again | 12.3 | `tests/test_paper.py::test_a_finished_hold_is_saved_at_once` |
| 368 | Trades are followed long after day 60 | 12.2 | `tests/test_paper.py::test_open_trades_are_followed_long_after_day_60` |
| 369 | CLOSED, not final until the candle is read again | 12.3 | `tests/test_paper_third.py::test_closed_not_final_until_the_candle_is_read_again` |
| 370 | A candle corrected the next morning leaves no sale | 12.3 | `tests/test_paper_defects.py::test_a_candle_corrected_the_next_morning_leaves_no_sale_behind`, `tests/test_paper_fixes.py::test_a_false_sell_is_gone_after_0900` |
| 371 | An app that runs over midnight reads again | 12.3 | `tests/test_paper_fixes.py::test_an_app_that_runs_over_midnight_reads_again` |
| 372 | A file of the night is read again after 09:00 | 12.3 | `tests/test_paper_fixes.py::test_a_restart_after_0900_reads_a_file_of_the_night_again`, `tests/test_paper_round2.py::test_a_kept_file_without_the_time_it_was_read_is_read_again` |
| 373 | An app opened only at 08:00 saves a day later | 12.3 | `tests/test_paper_fixes.py::test_an_app_opened_only_at_0800_saves_a_day_later` |
| 374 | Filling in leaves yesterday's sale to the next load | 12.3 | `tests/test_paper_fixes.py::test_the_filling_in_leaves_a_sale_of_yesterday_to_the_next_load` |
| 375 | A sale read in time is saved later, without a token too | 12.3 | `tests/test_paper_round2.py::test_a_sale_read_in_time_is_saved_from_the_kept_files`, `tests/test_paper_round3.py::test_a_sale_read_in_time_is_closed_even_if_it_could_not_be_saved` |
| 376 | A stop or sale of the evening stays over a restart | 12.3 | `tests/test_paper_review.py::test_a_stop_of_yesterday_stays`, `tests/test_paper_review.py::test_a_confirmed_sell_stays_before_the_open` |
| 377 | The evening candle goes when the chart has the day | 12.3 | `tests/test_paper_review.py::test_the_evening_candle_goes_when_the_chart_has_the_day`, `tests/test_paper_review.py::test_the_morning_candle_still_decides` |
| 378 | A quote is not saved as the evening candle | 12.3 | `tests/test_paper_review.py::test_a_quote_that_stands_in_is_not_saved_as_the_evening_candle` |
| 379 | A quote that stands in sells nothing | 9.3, 12.3 | `tests/test_paper_fixes.py::test_a_quote_that_stands_in_sells_nothing`, `tests/test_paper_defects.py::test_a_quote_is_not_shown_as_the_close_when_the_chart_request_fails` |
| 380 | The official candle replaces the quote | 12.3 | `tests/test_paper_fixes.py::test_the_official_candle_replaces_the_quote`, `tests/test_paper.py::test_todays_official_candle` |
| 381 | Today's candle from the quote when the chart has none | 9.3 | `tests/test_paper.py::test_todays_candle_from_the_quote` |
| 382 | A row of today that cannot be used brings no quote | 9.3 | `tests/test_paper_round2.py::test_a_row_of_today_that_cannot_be_used_does_not_bring_the_quote` |
| 383 | A failed request keeps the stand-in | 9.3 | `tests/test_paper_fixes.py::test_a_failed_request_keeps_the_stand_in`, `tests/test_paper_fixes.py::test_one_share_fails_while_others_of_the_batch_are_served` |
| 384 | Yesterday's figures never stand in | 9.3, 12.4 | `tests/test_paper_round2.py::test_yesterdays_figures_never_stand_in`, `tests/test_paper_round3.py::test_figures_of_the_day_before_are_not_saved_as_today` |
| 385 | A stand-in is gone the next day | 9.3 | `tests/test_paper_round2.py::test_a_stand_in_is_gone_the_next_day` |
| 386 | A stand-in on the buy day counts nothing from before the buy | 7.2 | `tests/test_paper_round2.py::test_a_stand_in_on_the_buy_day_counts_nothing_from_before_the_buy` |
| 387 | Nothing of today is asked before 15:45 | 9.3 | `tests/test_paper_hardening.py::test_nothing_of_today_is_asked_before_1545` |
| 388 | A stop raised today says from when | 12.3 | `tests/test_paper_hardening.py::test_a_stop_raised_today_says_from_when` |
| 389 | Prices seen after the buy are kept | 7.2 | `tests/test_paper_fixes.py::test_what_was_seen_after_the_buy_is_kept`, `tests/test_paper_fixes.py::test_after_buy_after_a_split_and_in_an_old_file` |
| 390 | No price after the buy known: 9 and 10 trading days | 7.2 | `tests/test_paper_fixes.py::test_no_price_after_the_buy_at_9_and_10_trading_days` |
| 391 | A close under the stop sells on such a buy day | 7.2 | `tests/test_paper_fixes.py::test_a_close_under_the_stop_sells_on_a_buy_day_without_prices` |
| 392 | A low before the buy never sells when intraday candles are gone | 7.2 | `tests/test_paper_defects.py::test_a_low_before_the_buy_never_sells_when_the_intraday_candles_are_gone`, `tests/test_paper_round2.py::test_a_low_before_the_buy_is_not_saved_after_0900_either` |
| 393 | No official candle on such a buy day after the close | 7.2 | `tests/test_paper_hardening.py::test_no_official_candle_on_the_buy_day_without_prices_after_the_buy` |
| 394 | A trade added by hand keeps what the scan saw | 7.2 | `tests/test_paper_round2.py::test_a_late_trade_added_by_hand_keeps_what_the_scan_saw` |
| 395 | The buy day given again reads lower than what was seen | 7.2, 11 D | `tests/test_paper_round3.py::test_a_buy_at_the_open_whose_day_the_scan_saw` |
| 396 | A stop touched today stays when a later round has no candles | 12.5 | `tests/test_paper_defects.py::test_a_stop_touched_today_stays_when_a_later_round_has_no_candles` |
| 397 | Kept candles of another buy day are not used | 7.2, 9.7 | `tests/test_paper_hardening.py::test_a_kept_file_of_another_buy_day_is_not_used` |
| 398 | One request for all, one share missing | 12.4 | `tests/test_paper.py::test_one_request_for_all_and_one_share_missing` |
| 399 | No quotes outside market hours | 12.4 | `tests/test_paper.py::test_no_quotes_outside_market_hours` |
| 400 | The last price after the close | 12.4 | `tests/test_paper.py::test_after_the_close`, `tests/test_paper_fixes.py::test_how_late_the_last_price_must_be` |
| 401 | A morning price is old after the close | 12.4 | `tests/test_paper_defects.py::test_a_price_from_the_morning_is_old_after_the_close` |
| 402 | Yesterday's close is old after the close with an ended token | 12.4 | `tests/test_paper_defects_2.py::test_yesterdays_close_is_old_after_the_close_with_an_ended_token`, `tests/test_paper_third.py::test_yesterdays_close_from_the_opening_on` |
| 403 | A holiday is no lack of a price | 12.4 | `tests/test_paper_third.py::test_a_holiday_is_no_lack_of_a_price` |
| 404 | Yesterday's figures are not used | 12.4 | `tests/test_paper.py::test_yesterdays_figures_are_not_used`, `tests/test_paper_hardening.py::test_yesterdays_quote_is_never_shown_today` |
| 405 | A quote of zero is no price | 12.4 | `tests/test_paper_hardening.py::test_a_quote_of_zero_is_no_price` |
| 406 | A missed share is old at once, else after 60 seconds | 12.4 | `tests/test_paper_hardening.py::test_a_missed_share_is_old_at_once_and_a_price_is_old_after_60_seconds` |
| 407 | An ended token: old prices, nothing sold | 12.4 | `tests/test_paper.py::test_an_ended_token_sells_nothing_and_marks_old_prices`, `tests/test_paper_hardening.py::test_an_ended_token_marks_the_price_old_at_once` |
| 408 | A share the list lacks is not asked for at every refresh | 12.4 | `tests/test_paper_review.py::test_a_share_the_list_does_not_have_is_not_asked_for_at_every_refresh` |
| 409 | Every status and their order | 12.5 | `tests/test_paper.py::test_every_status_and_their_order` |
| 410 | A price exactly on a level | 12.5 | `tests/test_paper_hardening.py::test_a_price_exactly_on_a_level` |
| 411 | Exactly 3% is near | 12.5 | `tests/test_paper_hardening.py::test_exactly_three_per_cent_is_near` |
| 412 | Nearest first, newest setup first | 12.5 | `tests/test_paper_hardening.py::test_the_nearest_comes_first_and_the_newest_setup_first` |
| 413 | BELOW STOP, locked | 7.3, 12.5 | `tests/test_paper_review.py::test_locked_below_the_stop` |
| 414 | SELL WAS DUE ON | 12.5 | `tests/test_paper_review.py::test_a_sale_whose_open_has_passed` |
| 415 | Where the price stands against a level | 12.5 | `tests/test_paper_fixes.py::test_where_the_price_stands` |
| 416 | Days held count today in market hours | 12.5 | `tests/test_paper_hardening.py::test_days_held_count_today_in_market_hours` |
| 417 | A missing daily candle is named and left out of totals | 12.5 | `tests/test_paper_hardening.py::test_a_missing_daily_candle_is_named`, `tests/test_paper_review.py::test_the_other_statuses_say_it_too`, `tests/test_paper_review.py::test_a_day_the_app_was_not_there_for` |
| 418 | How soon a failed share is asked again | 12.5 | `tests/test_paper_review.py::test_how_soon_a_failed_share_is_asked_again`, `tests/test_paper_review.py::test_the_first_load_of_a_new_trade_fails` |
| 419 | Five days without the app, then caught up | 12.6 | `tests/test_paper.py::test_five_days_closed_and_then_caught_up` |
| 420 | Random closed days give the same as running | 12.6 | `tests/test_paper_hardening.py::test_random_closed_days_give_the_same_as_running`, `tests/test_paper_round2.py::test_corrections_and_jumps_give_the_same_as_one_look_at_the_end` |
| 421 | A closed time around a price change | 11 D, 12.6 | `tests/test_paper_third.py::test_closed_for_days_around_the_change` |
| 422 | A damaged file is left alone | 12.6 | `tests/test_paper.py::test_a_damaged_file_is_left_alone`, `tests/test_paper_hardening.py::test_a_whole_file_with_one_wrong_value_is_damaged`, `tests/test_paper_review.py::test_a_file_without_the_key_and_a_wrong_value`, `tests/test_paper_third.py::test_a_book_without_the_key_and_a_wrong_value`, `tests/test_paper_round3.py::test_a_mark_of_the_record_that_is_no_mark_is_damaged` |
| 423 | A save that fails | 12.6 | `tests/test_paper.py::test_a_save_that_fails`, `tests/test_paper_review.py::test_a_locked_folder_is_a_failed_save_and_the_lock_does_not_stay`, `tests/test_backtest.py::test_a_save_that_is_cut_off_leaves_the_old_file` |
| 424 | Two copies never write over each other | 12.6 | `tests/test_paper_review.py::test_a_copy_never_writes_over_the_other`, `tests/test_paper_review.py::test_the_other_copy_is_said_without_a_save`, `tests/test_paper_review.py::test_two_copies_saving_at_the_same_moment` |
| 425 | A book gone beside its candles | 12.6 | `tests/test_paper_review.py::test_a_book_gone_beside_its_candles_is_said` |
| 426 | A second start ends and changes nothing | 12.6 | `tests/test_activity_web.py::test_a_second_start_says_so_and_changes_nothing`, `tests/test_activity_web.py::test_who_has_the_port` |
| 427 | Paper trades need live data | 12.6 | `tests/test_paper.py::test_without_live_data_and_without_exit_plans`, `tests/test_paper_web.py::test_sample_mode_has_no_paper_trades` |
| 428 | Older saved trades load | 12.7 | `tests/test_stop_12.py::test_the_old_books_load` |
| 429 | Backup first, then the new rule is saved | 12.7 | `tests/test_stop_12.py::test_the_first_start_fixes_the_steps_and_keeps_a_backup`, `tests/test_stop_12.py::test_the_backup_is_there_before_the_first_write` |
| 430 | One backup for each switch | 12.7 | `tests/test_stop_12.py::test_two_starts_on_one_day_make_one_backup_and_write_once`, `tests/test_stop_12.py::test_another_book_on_the_same_day_gets_its_own_backup` |
| 431 | A backup or save that fails changes nothing | 12.7 | `tests/test_stop_12.py::test_a_backup_or_save_that_fails_changes_nothing` |
| 432 | LIVE open: new rule from the next candle | 12.7 | `tests/test_stop_12.py::test_live_trades_get_the_new_rule_from_the_next_candle` |
| 433 | No sale is booked in the past | 12.7 | `tests/test_stop_12.py::test_no_sale_is_booked_before_the_switch` |
| 434 | Before and after 15:30 | 12.7 | `tests/test_stop_12.py::test_after_the_close_the_next_day_is_the_first_under_the_new_rule`, `tests/test_stop_12.py::test_from_which_day_the_new_rule_counts` |
| 435 | A sale not final keeps the old rule | 12.7 | `tests/test_stop_12.py::test_a_sale_that_was_not_final_stays_and_becomes_final_with_the_note` |
| 436 | If that sale disappears, the new rule applies | 12.7 | `tests/test_stop_12.py::test_if_the_sale_disappears_the_trade_goes_on_under_the_new_rule` |
| 437 | REBUILT trades are worked out again | 12.7 | `tests/test_stop_12.py::test_rebuilt_trades_are_worked_out_again` |
| 438 | Without a token they stay marked | 12.7 | `tests/test_stop_12.py::test_a_stale_hold_without_a_token_stays` |
| 439 | The older app refuses the new file | 12.7 | `tests/test_stop_12.py::test_the_older_app_refuses_the_new_file` |
| 440 | The day's percentage for each candle | 12.7 | `tests/test_stop_12.py::test_the_steps_give_the_per_cent_of_each_day` |
| 441 | An old backtest result is not shown | 12.7 | `tests/test_stop_12.py::test_a_result_made_with_the_old_trigger_is_not_shown`, `tests/test_backtest.py::test_a_result_made_with_other_rules_is_not_shown` |
| 442 | Raised stop touched | 12.8 | `tests/test_activity.py::test_kanohar_the_raised_stop_is_touched` |
| 443 | A day without 15-minute candles: time not known | 12.8 | `tests/test_activity.py::test_cpplus_with_a_day_without_15_minute_candles` |
| 444 | A raise and a target on one day, in the right order | 12.8 | `tests/test_activity.py::test_a_raise_and_a_target_on_one_day_stand_in_the_right_order` |
| 445 | On the buy day only the time after the buy | 12.8 | `tests/test_activity.py::test_the_buy_day_counts_only_after_the_buy` |
| 446 | Touched today is provisional and not saved | 12.8 | `tests/test_activity.py::test_touched_today_is_provisional_and_not_saved` |
| 447 | A split between two events | 12.8 | `tests/test_activity.py::test_a_split_between_two_events` |
| 448 | The same after a restart | 12.8 | `tests/test_activity.py::test_the_same_after_a_restart` |
| 449 | A trade saved by an older version | 12.8 | `tests/test_activity.py::test_a_trade_saved_by_an_older_version` |
| 450 | Highest highs that follow each other are joined | 12.8 | `tests/test_activity.py::test_highs_that_follow_each_other_are_joined` |
| 451 | ENTRY of a stock that waits | 12.8 | `tests/test_activity.py::test_entry_of_a_setup_that_waits`, `tests/test_activity.py::test_entry_before_the_fall_and_before_two_hours` |
| 452 | ENTRY of a closed breakout, unknown price and skip | 12.8 | `tests/test_activity.py::test_entry_of_a_closed_breakout_an_unknown_and_a_skipped_one` |
| 453 | The entry events of every kind | 12.8 | `tests/test_activity.py::test_the_entry_events_of_every_kind` |
| 454 | EXIT figures follow the plan | 12.8 | `tests/test_activity.py::test_the_exit_figures_follow_the_plan` |
| 455 | CHECK PRICES by old prices and how it ends | 12.8 | `tests/test_activity.py::test_check_prices_by_old_prices_and_how_it_ends` |
| 456 | CHECK PRICES by a jump and how it ends | 12.8 | `tests/test_activity.py::test_check_prices_by_a_jump_and_how_it_ends` |
| 457 | A jump that only a quote shows saves nothing | 12.8 | `tests/test_activity.py::test_a_jump_that_only_the_quote_shows_saves_nothing` |
| 458 | A corrected candle is noted only if it changes something | 12.8 | `tests/test_activity.py::test_a_corrected_candle_is_noted_if_it_changes_something` |
| 459 | A final sale is noted once, for LIVE trades | 12.8 | `tests/test_activity.py::test_a_sale_that_becomes_final_is_noted_once_for_live_trades` |
| 460 | Each old day is looked up once and kept | 12.8 | `tests/test_activity.py::test_each_day_is_looked_up_once_and_kept` |
| 461 | No token or internet: the time comes later | 12.8 | `tests/test_activity.py::test_no_token_or_internet_then_later_there` |
| 462 | An empty day, a level not reached, a day before August 2024 | 12.8 | `tests/test_activity.py::test_an_empty_day_a_high_not_reached_and_an_old_day` |
| 463 | Prices rescaled since the day was asked | 12.8 | `tests/test_activity.py::test_prices_rescaled_since_the_day_was_asked_for` |
| 464 | A look-up waits for a live scan | 12.8 | `tests/test_activity.py::test_a_day_waits_for_a_live_scan` |
| 465 | Times change no price, total or saved trade | 12.8 | `tests/test_activity.py::test_the_times_change_no_row_no_total_and_no_book` |
| 466 | Details of a stock that is not a paper trade | 12.8 | `tests/test_activity_web.py::test_live_for_stocks_that_are_no_paper_trade`, `tests/test_activity_web.py::test_live_for_a_company_that_the_rules_leave_out` |
| 467 | The backtest finds the trade the scan finds | 12.9 | `tests/test_backtest.py::test_a_run_finds_the_trade_that_find_match_finds` |
| 468 | Main window only | 12.9 | `tests/test_window.py::test_the_backtest_counts_the_main_window_only` |
| 469 | A skipped trade is none | 12.9 | `tests/test_backtest.py::test_a_skipped_trade_is_none` |
| 470 | Today is never used | 12.9 | `tests/test_backtest.py::test_today_is_never_asked_for` |
| 471 | Holidays of the list count | 12.9 | `tests/test_backtest.py::test_holidays_come_from_the_inputs`, `tests/test_backtest.py::test_a_holiday_of_the_inputs_does_not_count_as_a_day`, `tests/test_backtest.py::test_the_holidays_decide_how_far_intraday_candles_go` |
| 472 | Who is tested | 12.9 | `tests/test_backtest.py::test_who_is_tested`, `tests/test_backtest.py::test_the_history_file` |
| 473 | Companies that cannot be tested are named | 12.9 | `tests/test_backtest.py::test_companies_that_cannot_be_tested`, `tests/test_backtest.py::test_a_company_the_strategy_could_not_check` |
| 474 | Unusable candles are reported | 12.9 | `tests/test_backtest.py::test_unusable_candles_are_reported` |
| 475 | A short answer is shown and asked for again | 12.9 | `tests/test_backtest.py::test_a_short_answer_is_shown_and_asked_for_again`, `tests/test_backtest.py::test_what_is_named_is_also_asked_for_again` |
| 476 | A hole in the 1-hour chart is named | 12.9 | `tests/test_backtest.py::test_a_hole_in_the_1_hour_chart_is_named_and_asked_for_again` |
| 477 | A note only without the 15-minute chart is shown | 12.9 | `tests/test_backtest.py::test_a_note_only_without_the_15_minute_chart_is_shown`, `tests/test_backtest.py::test_what_fails_only_without_the_15_minute_chart_is_noted` |
| 478 | A daily chart that starts late is named | 12.9 | `tests/test_backtest.py::test_a_daily_chart_that_starts_late_is_named` |
| 479 | Missing charts since August 2024 are named | 12.9 | `tests/test_backtest.py::test_missing_charts_since_august_2024_are_named` |
| 480 | Missing daily candles while held are noted | 12.9 | `tests/test_backtest.py::test_missing_days_while_holding_are_noted`, `tests/test_backtest.py::test_missing_days_after_the_sale_do_not_matter` |
| 481 | A locked candle is no data note | 12.9 | `tests/test_backtest.py::test_a_locked_candle_is_no_data_note_and_nothing_is_fetched_again`, `tests/test_backtest.py::test_a_locked_hour_is_no_data_note_without_the_15_minute_chart_either` |
| 482 | The buy price never comes from a row without volume | 5.1 | `tests/test_backtest.py::test_the_buy_price_never_comes_from_a_row_without_volume` |
| 483 | A run with many failures keeps the old result | 12.9 | `tests/test_backtest.py::test_a_run_with_many_failures_keeps_the_old_result`, `tests/test_backtest.py::test_five_failures_in_a_row_stop_a_run_that_has_other_candles`, `tests/test_backtest.py::test_failures_that_are_not_in_a_row_do_not_stop_a_run` |
| 484 | No candle at all, or a stopped run, keeps the old result | 12.9 | `tests/test_backtest.py::test_no_candle_for_any_company_keeps_the_old_result`, `tests/test_backtest.py::test_a_run_that_stops_keeps_the_old_result` |
| 485 | A shorter history list is pointed out | 12.9 | `tests/test_backtest.py::test_a_shorter_history_file_is_pointed_out` |
| 486 | Figures without trades, wins or losses | 12.9 | `tests/test_backtest.py::test_figures_without_values`, `tests/test_backtest.py::test_the_figures_of_wins_losses_and_open_trades` |
| 487 | A buy that differs without the 15-minute chart is named | 12.9 | `tests/test_backtest.py::test_the_csv_names_a_different_buy_without_the_15_minute_chart` |
| 488 | A run over midnight keeps its day | 12.9 | `tests/test_backtest.py::test_a_run_over_midnight_keeps_the_day_it_started_on` |
| 489 | The warnings shown with the results | 12.9 | `tests/test_backtest.py::test_the_labels` |
| 490 | EXIT shows the highest high and the trail level of the row, today's included | 12.8 | `tests/test_activity.py::test_exit_says_what_the_row_says`, `tests/test_activity_web.py::test_a_late_signal_with_a_new_high_today` |
| 491 | An old answer without the last trading day is completed, never mixed with another scale | 9.7 | `tests/test_live.py::test_an_old_copy_without_the_last_day_is_completed`, `tests/test_live.py::test_a_last_day_on_another_scale_is_not_mixed_in` |
