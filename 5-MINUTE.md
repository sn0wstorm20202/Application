# CUP AND HANDLE: the 5 MIN chart

An addition to `CUP-AND-HANDLE.md`, 1 January 2027. Both versions, RAW PLAN and FINAL RULES, also run on 5-minute candles. Everything in `CUP-AND-HANDLE.md` that is said about 15 MIN is also true for 5 MIN, except what stands here. DAILY, 1 HOUR and 15 MIN do not change.

## 1. Sizes

The pattern, the order of the steps and all counts in candles are the same. These sizes are smaller. They were set before the test and not tuned.

| | 15 MIN | **5 MIN** |
|---|---|---|
| RAW: cup depth, at least | 6% | **3.5%** |
| RAW: handle formed at or below | 0.98 × line | **0.99 × line** |
| FINAL: cup depth | 4% to 18% | **2.5% to 10%** |
| FINAL: handle ready at or below | 0.99 × highest price | **0.995 ×** |
| FINAL: handle low below the line, at most | 6% | **3.5%** |
| FINAL: skip if it opens above | 1.025 × signal close | **1.015 ×** |
| FINAL: stop | 0.97 × buy price | **0.98 ×** |
| NEAR THE LINE: below the line by at most | 2.5% | **1.5%** |
| JUST CROSSED: kept for | 50 candles | **75 candles (1 day)** |

`five_minute.py` has them as the frame `FIVE`. Every function of `cup_handle_rules.py` takes `FIVE` like `QUARTER`. The checks of the stock stay daily, from the day before, as on the other short charts.

## 2. Candles

- 75 a day. The first starts at 09:15, the last at **15:25**. Use one only when it is over, and wait 20 seconds as on 15 MIN.
- The next open after the 15:25 candle is the next morning's 09:15 candle.
- `together(candles, 15)` and `together(candles, 60)` in `five_minute.py` make 15-minute and 1-hour candles from them. 99.99% are the same as downloaded ones.
- A slot without trades has no candle.
- Stored history: folder `candles-5-minute-to-31-dec-2026`, 1,230 stocks, 6 October to 31 December 2026, adjusted for splits. `load_candles()` reads it.
- New candles: INDmoney, interval `5minute`, at most 7 days in one request (ask for 6).

## 3. Results the app must find

Candles up to 31 December 2026, after 0.4% costs. Run `python check_5_minute.py`. It takes about 20 seconds and must end with `ALL THE SAME`.

| | RAW 5 MIN | FINAL 5 MIN |
|---|---|---|
| Signals | 2,752 | 22 |
| Trades bought | 2,635 | 22 |
| Won | 66.7% | 18.2% |
| Average result | -0.77% | -0.99% |
| Still open | 941 | 1 |
| 8-stock account, from Rs 8,00,000 | Rs 7,63,683 | Rs 7,85,905 |
| Lists at the close: FIRST GREEN CLOSE, NEAR THE LINE, RADAR | 5, 47, 86 | none, 0, 3 |
| Waiting for the retest | 3 | not used |

Files in `expected`: `raw-trades-5-min.csv`, `final-trades-5-min.csv`, `figures-5-min.json`, the watch lists and JUST CROSSED at the close (`…-5-min-31-dec-2026-close.csv`) and at 12:15 that day (`…-5-min-31-dec-2026-12-15.csv`, candles up to the one that starts at 12:10).

The weak results are correct. Do not tune a size to make them better.

## 4. Cases to test

| Case | Right |
|---|---|
| 12:15:10, the 12:10 candle is not final yet | Wait until 12:15:20 |
| 12:20:20 | 5 MIN gets the 12:15 candle. 15 MIN and 1 HOUR are not worked out again |
| 12:30:20 | 5 MIN gets the 12:25 candle, 15 MIN the 12:15 candle. The 12:15 hour is still running |
| One 5-minute slot is missing and not known to be without trades | The stock is cut before that slot on 5 MIN, and before the 15-minute and 1-hour candle that holds it |
| All three slots of a quarter had no trades | That 15-minute candle does not exist and is not missing |
| FINAL signal on the 15:25 candle | Bought at the open of the next morning's 09:15 candle |
| The signal of the 12:10 candle was saved at 12:16 | `LIVE`. It had to be saved before the next candle was over, at 12:20 |
| The signal of the 12:10 candle was saved at 12:21 | `REBUILT` |
| A round is not finished when the next candle is over | Show what is there and go on with the newest candle |
| A cup on 5 MIN and another on 15 MIN in the same stock | Two separate lines and two separate paper trades |
| A split on 4 January 2027 | The stored 5-minute candles are rescaled like the others |
| The app is updated while 15-minute day files are still in `new` | They are not read as 5-minute candles. The day is asked again |
| The 5-minute folder of the pack is not there | 5 MIN says `NOT SET UP` and names the folder. The other three charts work as before |
