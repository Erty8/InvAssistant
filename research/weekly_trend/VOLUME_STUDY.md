# Volume event study (stage 1) — pre-registration

Written 2026-12-04, BEFORE any result was looked at. Do not change the hypotheses, features,
cut points or acceptance rule after seeing results; any later idea is a new, separately
labelled study.

## Question
Does volume information known at the moment of a Steady-Trend (H2) buy decision predict how
that trade turns out? The rule itself is NOT changed in this study.

## Strategy whose trades are studied
H2 with the volatility stop buffer (harness mode `H2_V10`; Pine "Steady Trend (weekly)",
"Volatility" buffer, k = 1, 2–12 %). Per-ticker sub-account, whole slot per trade, 0.1 % cost
per side, exit only at the stop. Trades still open at the data end are excluded from the
outcome statistics (reported as a count).

Implementation gate: the study script's own H2_V10 simulation must reproduce the harness
(`weekly_trend_backtest.py`, mode `H2_V10`) trade list exactly (ticker, entry date, entry
price, exit date, fill) for the five baskets on the `train` and `test` periods. Run the study simulator the harness's way for this check (flat at period start, same
period bounds, same data cut-off). If it does not, stop and report — no study results are produced from an unreconciled simulator.

## Universe and periods
- Point-in-time S&P 500 (`sec_analyzer.fetch.sp500_history`): a trade counts only if the
  ticker was a member on the signal date. Tickers without yfinance history are dropped and
  counted (residual survivorship bias, reported).
- Simulation runs continuously 2006-01 .. data end per ticker (SMA200 / 252-day warm-up);
  trades are assigned to a period by signal date:
  `crisis` 2007-01-03..2012-12-31, `val` 2015-01-02..2020-10-30,
  `train` 2020-11-02..2025-10-31, `test` 2025-11-03..data end. (2013–2014 trades are
  simulated but not analysed.)

## Signal date
- Rule 1 (above SMA200, buy at Monday open): the decision bar = last Friday (or the week's
  last bar on a holiday week) — the bar whose close triggered the entry.
- Rule 2 (EMA turn, buy at Friday close): the entry bar itself.
All features use data up to and including the decision bar's close only.

## Features (fixed definitions)
- **F1 RVOL_wk**: total volume of the decision bar's calendar week / mean weekly total of the
  10 completed weeks before it.
- **F2 UD20**: sum of volume on up-close days / sum on down-close days, 20 sessions ending at
  the decision bar (na if no down days).
- **F3 DD25_stock**: count over the 25 sessions ending at the decision bar of days with
  close < prior close, (prior close − close) ≥ 0.5 × ATR14 (Wilder), and volume > 1.0 ×
  50-day average volume.
- **F4 DD25_mkt**: same window on SPY, classic definition: close ≤ prior close × (1 − 0.002)
  and volume > prior day's volume.

## Outcomes
- **Primary**: trade return (net of costs, %).
- **Secondary**: excess return = trade return − SPY return over the same entry→exit dates;
  win (return > 0); holding days.

## Buckets
- F1–F3: terciles, cut points computed ONCE on the pooled `train` trades and applied
  unchanged to every period.
- F4: fixed bins 0–2 / 3–4 / ≥ 5.

## Hypotheses (directional)
- H1: high F1 (top tercile) → better trades than low F1.
- H2: high F2 → better.
- H3: high F3 → worse.
- H4: high F4 → worse.

## Acceptance rule (a feature "carries information" only if ALL hold)
1. The top-minus-bottom difference in mean primary outcome has the hypothesised sign in each
   of `crisis`, `val`, `train` and `test`.
2. On the pooled `crisis + val + train` trades, a block bootstrap of that difference
   (blocks = signal ISO week, 2,000 resamples, fixed seed 20261204) gives a 95 % interval that
   excludes 0.
3. The same sign holds for the secondary excess return on the pooled sample (guards against
   the feature merely proxying market direction).
Results are reported for all trades, and separately for rule-1 and rule-2 trades
(descriptive only; acceptance uses all trades).

## Not in scope
Any rule change (that is stage 2, only for features that pass), parameter search over the
feature definitions, other strategies (Agile, Snapback).
