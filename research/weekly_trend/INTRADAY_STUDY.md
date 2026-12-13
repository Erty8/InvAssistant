# Intraday timeframe study (1h / 4h) — pre-registration

Written 2026-12-08, BEFORE any result was looked at. Rules, data, window and the decision guide
below are fixed; any later variation is a new, separately labelled study.

## Question
What happens if the three strategies of `tradingview/weekly_ma_strategy.pine` (Steady Trend,
Agile Trend, Snapback) are run on a 4h or 1h chart instead of the daily chart, exactly as the
indicator would compute them there?

## Strategies (literal port of the Pine simulations)
- Steady = `trendSim(false)`, Agile = `trendSim(true)`, Snapback = the mean-reversion sim.
- Default inputs: Volatility buffer k = 1.0 clamped 2–12 % (fixed 5 % until 252 bars of ATR%
  exist); Snapback RSI(5) < 30 / > 70, Bollinger 20 × 1.5 (sample std), 10 % stop.
- Every length stays in BARS (SMA200 = 200 bars, ATR average = 252 bars, "2nd day" = 2nd bar,
  Friday logic = every Friday bar, week = calendar week). This is what the indicator does on an
  intraday chart; no conversion to daily-equivalent lengths.
- Per-ticker sub-account, whole slot per trade, 0.1 % cost per side, open positions marked at
  the last close. Fills exactly as in Pine (open / stop / close of the bar).

## Data
- 1h: yfinance `interval="1h"`, `period="730d"`, auto-adjusted, regular session only for stocks
  and ETFs; BTC-USD 24/7.
- 4h: resampled from 1h — US stocks/ETFs per session 09:30–13:30 and 13:30–16:00 (TradingView's
  split); BTC-USD 4h bins aligned to 00:00 UTC.
- Daily: `sec_analyzer.fetch.prices.get_price_history` (as in the harness), needed for the
  SMA200/252-bar warm-up before the window.
- Universe: the harness baskets (`semi_AMD`, `first_noAPP`, `b3_etf`, `sectors`, `b5`), 25 tickers.

## Window
Evaluation 2024-09-03 .. data end, identical for all three timeframes. Indicators use all bars
before the window for warm-up; no position may be opened before the window start.
Limitation: ~2.3 years, mostly a bull market — the result is indicative, not conclusive.

## Reported
Per strategy × timeframe × basket and pooled over all 25 tickers: total return, max drawdown
(on the basket equity sampled at each daily close), number of trades, win rate, average holding
time (days), time in market, total cost paid, buy & hold.

## Implementation gate
The port's daily Steady (and Agile, as `H2_V10_X2` if the harness supports it) must reproduce the
harness `H2_V10` trade list on the `test` period (flat at period start) for all five baskets.
If it does not, stop and report — no intraday results from an unreconciled port.

## Decision guide (fixed now)
An intraday timeframe is called "worth considering" for a strategy only if, pooled AND in at
least 4 of 5 baskets, it beats the daily version on return / |max drawdown|. Otherwise the
indicator stays daily-only.
