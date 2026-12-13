# SWING_TRADE_SPEC.md — Stage 2: trade-level / breakdown-event study (binding contract)

Status: **binding**. Code that contradicts this file is wrong.

Stage 1 (`SWING_STUDY_SPEC.md`) asked *does a higher swing score predict a
higher forward return?* and answered **no** — 50,036 S&P observations, a
top-minus-bottom decile spread indistinguishable from zero, hit rates below a
coin flip. That result is not repealed here and must not be re-litigated by this
study.

Stage 2 asks two different questions that Stage 1 structurally could not reach,
because it measured fixed-horizon returns with no path, no stop and no exit:

* **Q1 (ROADMAP's Stage-2 question).** Is the setup classification's value in
  *risk management* rather than raw return? A setup can carry zero edge in mean
  forward return and still be worth having if its stop geometry truncates the
  left tail — that is an expectancy question in `R`, not a return question.
* **Q2 (the breakdown question).** Does anything the indicator set already
  computes mark *where and when* an up-move breaks down? Stage 1 could not ask
  this: a 21-day return has no notion of a break. A simulated trade does — the
  stop hit **is** the breakdown event, with a date attached.

Q2 is the falsification test for the claim "this software can predict where
momentum breaks". A null result across the pre-registered flag panel (§6) is a
complete and reportable answer to that question, and is the expected outcome
given Stage 1. Designing the study so that it can only confirm is forbidden.

Governing principle, inherited from `ROADMAP.md` ("Backtest — tasarım ilkesi")
and `backtest/__init__.py`: a backtest here is an **EVALUATION** tool, never an
**OPTIMIZATION** tool.

- No threshold search. `MAX_HOLD_BARS`, the flag panel (§6), the flag
  thresholds, the intrabar tie rule and the entry/exit fill conventions are
  **pre-registered in this file before the first run** and are part of the
  contract.
- The stop and target are taken **verbatim** from the shipped
  `technical/swing.py::_trade_levels`. Stage 2 tests the levels the product
  actually emits; it does not invent better ones. Improving those levels is a
  separate, conceptually-argued change followed by a re-run.
- **Every** flag in §6 and **every** bucket in §7 is reported. Reporting the
  subset that looks good is forbidden.
- **Cross-universe replication rule.** A finding counts only if it repeats with
  the same sign in both S&P 500 and Nasdaq 100, exactly as Stage 1 treated its
  setup ranking. A single-universe result is a hypothesis, not a finding, and
  must be labelled as such in the output.

---

## 1. Known limitations that MUST be surfaced in every output

`limitations: list[str]` carries Stage 1's four verbatim (survivorship bias as
the dominant constraint, free-source price data, no costs, overlapping
observations) plus these five, which are specific to path simulation:

5. **Intrabar ambiguity.** When one daily bar's range contains both the stop and
   the target, daily data cannot say which was touched first. The rule is
   **stop wins** (§5.4) — pessimistic. The count of such bars is reported
   (`ambiguous_bars`); a large count means the `R` figures are biased low by an
   unmeasured amount.
6. **Fill optimism in the other direction.** A stop is assumed filled at the
   stop price, or at the open when the bar gapped through it. Real slippage past
   a stop in a fast break is worse. Bias (5) and bias (6) point opposite ways and
   **do not cancel**; neither is quantified.
7. **This is not a portfolio.** Trades overlap freely — one name may be in
   several simulated trades at once, there is no capital constraint, no position
   limit and no correlation control. `expectancy_r` is a per-trade statistic and
   is **not** an achievable return.
8. **Long-only**, per `SWING_SPEC.md`. Nothing here says anything about the
   short side of a breakdown.
9. **In-flight flags are a causal subset only** (§4.3). The two most
   interesting warning tells — RSI divergence and the momentum `accel` read —
   are measured at entry only, for the compute reason in §9, so the study is
   weakest on exactly the flags a reader will care most about.

---

## 2. What Stage 2 inherits unchanged from Stage 1

Non-negotiable, so that the two stages stay comparable and the Stage-1 null
remains the reference point:

| inherited | value |
|---|---|
| universe | `data/sp500.csv` / `data/nasdaq100.csv`, today's membership |
| rebalance dates | last trading bar of each calendar month |
| signal bar | bar `d`; score, setup, stop and target all come from `compute_swing_score(compute_indicators(slice_asof(df, d)))` |
| benchmark | `SPY`, sliced the same way |
| decile assignment | 10, **within each rebalance date** |
| low-sample marker | `low_sample: bool` when `n < 30` |
| bootstrap | `random.Random(0)`, 1000 resamples, 2.5 / 97.5 pct |
| determinism | same price inputs produce byte-identical output apart from `generated_at` |

---

## 3. Fixed configuration (pre-registered)

| knob | value | rationale |
|---|---|---|
| `MAX_HOLD_BARS` | **60** trading days (~3 months) | long enough that a swing thesis has resolved, short enough not to become a position trade; Stage 1's horizons were 10 / 21, so 60 gives the stop room to be reached |
| entry fill | **open of bar `d+1`** | the first tradable price after the signal; using it makes an overnight gap through the stop visible, which is itself a breakdown statistic |
| entry fallback | close of bar `d+1` when `Open` is missing / NaN / <= 0 | counted in `entry_fallback_close` |
| stop / target | `swing["stop"]`, `swing["target"]` at `d`, **verbatim** | §0 |
| risk unit `R` | `entry_fill - stop` | measured from the **actual fill**, not from bar `d`'s close |
| intrabar tie | **stop wins** | §1.5 |
| survival grid | bars 1, 2, 3, 4, 5, then every 5 through 60 | keeps the payload small |
| hazard window | **5 bars** — P(stop within the next 5 bars given the flag state now) | §6.2 |

`MAX_HOLD_BARS` and the hazard window are **not** swept. A caller may narrow the
date range, the universe or the ticker list, and may do nothing else.

---

## 4. Point-in-time correctness

### 4.1 Inherited, unchanged

Stage 1 §3.1–3.5 apply verbatim: slice before computing, slice the benchmark the
same way, never measure on the signal bar itself, drop rather than pad, count
`dropped_no_score`.

### 4.2 The forward path may not be sliced

The trade walk reads bars **after** `d` — that is the point. The discipline is
that *every input to a decision* (score, setup, stop, target, entry-panel flags)
comes from `slice_asof(df, d)`, and *nothing* read during the walk feeds back
into a decision. A walk that consults, say, the eventual 52-week high is a future
leak and invalidates the study.

### 4.3 The causal-precompute rule (the load-bearing one)

Re-running `compute_indicators` on every bar of every open trade is not
affordable (§9). The escape is narrow and must be stated exactly:

> An indicator whose value at bar `t` depends only on bars `<= t` (a **causal**
> rolling function) yields the same value whether it is computed on the full
> frame and read at `t`, or computed on `slice_asof(df, t)`. Only such
> indicators may be precomputed once per ticker over the full frame and read off
> during the walk.

**Causal — precompute permitted:** RSI14, MACD line / signal / histogram and
cross, SMA50 / SMA200 and their slopes, `dist_sma50_pct`, ATR14, up/down volume
ratio, relative volume, Bollinger width and its trailing percentile, rolling
52-week high / low, volume climax (trailing-average comparison).

**Non-causal — precompute FORBIDDEN:** anything built on a centred `±k` fractal —
swing pivots, therefore support / resistance zones, therefore RSI divergence.
These see `k` bars into the future by construction and are **entry-only**
throughout this study.

Test target §10.3 proves the equality for every precomputed series. If that test
cannot be made to pass for a series, that series is not causal and moves to the
entry-only set. No exceptions on judgement.

---

## 5. Trade simulation semantics

### 5.1 Admission

A `(ticker, d)` observation becomes a trade when all of the following hold;
otherwise it is dropped into exactly one counted bucket:

| condition | drop bucket |
|---|---|
| `compute_swing_score` returned `None` | `dropped_no_score` |
| `swing["stop"] is None` | `dropped_no_stop` |
| fewer than `MAX_HOLD_BARS + 1` bars exist after `d` | `dropped_no_forward` |
| `entry_fill <= stop` (gapped through the stop overnight) | `dropped_gap_through_stop` |

The last bucket is **not** noise to be filtered away: it is the fastest possible
breakdown, and its rate per setup label is reported in `overall` and `by_setup`.

`swing["target"] is None` does **not** drop the trade. A target is never
invented; the trade simply cannot exit `TARGET` and is marked
`has_target: False`. The target-less share of each bucket is reported, because a
bucket that is mostly target-less (breakouts at 52-week highs, where there is no
resistance overhead and the shipped target falls back to ATR) has a mechanically
different exit mix.

### 5.2 The walk

From the entry bar (`d+1`) through `d+1+MAX_HOLD_BARS` inclusive, in order. The
entry bar's own range is checked — the position exists from its open.

For each bar, in this order:

1. `Low <= stop` gives exit `STOP`, filled at `min(Open, stop)`.
2. `High >= target` (when `has_target`) gives exit `TARGET`, filled at
   `max(Open, target)`.
3. Otherwise continue to the next bar.

Step 1 preceding step 2 is the §5.4 tie rule expressed as code order.

If no bar triggers, exit `TIME` at the close of bar `d+1+MAX_HOLD_BARS`.

### 5.3 Per-trade record

```python
{"ticker", "date", "score", "decile", "setup",
 "entry", "stop", "target", "has_target",
 "exit_price", "exit_date", "exit_reason",      # "STOP" | "TARGET" | "TIME"
 "bars_held", "r_multiple", "return_pct", "excess_pct",
 "mae_r", "mfe_r",                              # max adverse / favourable excursion, in R
 "entry_flags": {flag_key: bool},               # Sec.6.1, all seven, never partial
 "first_flag_bar": {flag_key: int | None}}      # Sec.6.2, causal subset only
```

`r_multiple = (exit_price - entry) / (entry - stop)`. `mae_r` uses the running
minimum `Low`, `mfe_r` the running maximum `High`, both over the held bars, both
expressed in the same `R` unit. `excess_pct` is the trade's return minus SPY
close-to-close over the identical date span.

### 5.4 The tie rule, restated because it biases everything

A bar containing both levels is scored `STOP`. This is deliberate pessimism, it
is counted (`ambiguous_bars`), and the counted figure must appear in the printed
output next to `expectancy_r` — not only in the JSON.

---

## 6. The warning-flag panel (pre-registered)

Seven flags. This list is fixed by this file. Adding an eighth after seeing
results, or dropping one, is parameter search and is forbidden; a genuinely new
hypothesis is a new spec revision and a new run.

### 6.1 Entry panel — all seven, measured at `d`

| key | condition at `d` | causal? |
|---|---|---|
| `rsi_divergence_bear` | `rsi_divergence == "bearish"` | no — entry-only |
| `momentum_slowing` | `compute_price_momentum(ind)["accel"] == "slowing"` | no — entry-only (§9) |
| `extended` | `dist_sma50_pct > 15` | yes |
| `distribution` | `updown_volume_ratio < 1.0` | yes |
| `buying_climax` | `volume_climax.detected` and `direction == "up"` and `bars_ago <= 5` | yes |
| `overbought` | `rsi14 >= 70` | yes |
| `macd_bear_cross` | `macd_cross == "bearish"` | yes |

Per flag, split the trade population on / off and report: `n`, `stop_rate_pct`,
`target_rate_pct`, `median_bars_to_stop`, `mean_r`, `expectancy_r`, and the
on-minus-off difference in `stop_rate_pct` and in `mean_r`, each with a bootstrap
CI. `low_sample` per cell.

`momentum_slowing` is the one flag that is *conceptually* a breakdown predictor
rather than a state description — it is the second derivative of return. If any
flag earns that claim in the user-facing product, this is the prior favourite,
which is precisely why it must be reported alongside six others rather than
tested alone.

### 6.2 In-flight hazard panel — causal subset only (five flags)

For each open trade and each bar `t` while it is open, read the precomputed
causal series (§4.3) and record whether the flag is on. Then estimate, pooled
over all trades and bars:

* `hazard_base_pct` — P(exit `STOP` within the next 5 bars), over all open-trade
  bars.
* `hazard_flag_pct` — the same probability restricted to bars where the flag is
  on.
* `lift = hazard_flag_pct - hazard_base_pct`, with a bootstrap CI **resampled by
  ticker, not by bar** — bars within a trade are heavily dependent, and bar-level
  resampling would produce fraudulently tight intervals.

`first_flag_bar` on the trade record keeps the first bar at which each causal
flag fired, so a follow-up can work per trade without re-walking.

**This panel is the answer to Q2.** If no flag's `lift` CI excludes zero in both
universes, the study's stated conclusion is: *the shipped indicator set does not
mark where an up-move breaks down* — and that sentence goes in the output.

---

## 7. Reported buckets

Always all of them, per §0:

* `overall` — every trade.
* `by_setup` — the six `SWING_SPEC.md` §3.8 labels, including `KURULUM YOK` as
  the baseline and `BREAKOUT` with its known-broken definition (§11).
* `by_decile` — the Stage-1 score decile. This is the direct bridge to the
  Stage-1 null: the score had no raw-return gradient; does it have a
  *risk-adjusted* one? If `expectancy_r` is flat across deciles too, the score is
  confirmed dead twice over, and the honest conclusion is stronger, not weaker.

Each bucket carries: `n`, `win_rate_pct`, `expectancy_r`, `mean_r`, `median_r`,
`payoff_ratio` (mean win `R` divided by the absolute mean loss `R`),
`stop_rate_pct`, `target_rate_pct`, `time_rate_pct`,
`gap_through_stop_rate_pct`, `target_less_pct`, `median_bars_held`,
`median_bars_to_stop`, `mean_mae_r`, `mean_mfe_r`, `survival` (the §3 grid) and
`low_sample`.

---

## 8. Module, persistence, CLI

**Module:** `sec_analyzer/backtest/swing_trades.py`

```python
MAX_HOLD_BARS = 60
HAZARD_WINDOW = 5
BENCHMARK = "SPY"

def run_swing_trade_study(
    index: str = "SP500",
    start: str | None = None,
    end: str | None = None,
    tickers: list[str] | None = None,
    max_workers: int | None = None,
    progress_cb=None,
) -> dict
```

The parallelisation unit is **one ticker across all rebalance dates**, identical
to Stage 1 §6: module-level picklable worker, only small dicts across the process
boundary, benchmark frame lazily cached per worker process, `progress_cb` emitted
by the parent, process-pool failure falling back to threads with identical
results, and never raising for one bad ticker.

**Shared-helper refactor (prerequisite).** `_make_executor`,
`_month_end_trading_dates`, `_close_on_or_before`, the bootstrap helpers,
`_spearman_rho` and the low-sample constant move from `swing_study.py` into a new
`sec_analyzer/backtest/_shared.py`, imported by both stages. The move is
**behaviour-preserving**: Stage 1's output on identical stubbed inputs must be
equal before and after (test target §10.9). Copy-pasting them into Stage 2
instead is not acceptable — two drifting bootstrap implementations would make the
two stages' intervals incomparable.

**DB.** New table in `init_db()`, mirroring `swing_studies` exactly:

```sql
CREATE TABLE IF NOT EXISTS swing_trade_studies (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    generated_at TEXT NOT NULL,
    universe     TEXT NOT NULL,
    start_date   TEXT,
    end_date     TEXT,
    trades       INTEGER NOT NULL,
    payload      TEXT NOT NULL
)
```

with `save_swing_trade_study` / `load_latest_swing_trade_study` following
`save_swing_scan`'s non-fatal posture. The payload stores the aggregates, **not**
the per-trade records — roughly 48k records would bloat the row; per-trade detail
is a `--dump-trades PATH` CSV side-output instead.

**CLI.**

```
python -m sec_analyzer.cli backtest swing-trades [--index sp500|ndx]
       [--start YYYY-MM-DD] [--end YYYY-MM-DD] [--workers N]
       [--dump-trades PATH] [--no-save]
```

Turkish output, in this order: a header (index, date range, trade count and every
drop bucket); the `overall` line with `ambiguous_bars` beside it; the `by_setup`
table; the `by_decile` table; the entry-flag panel (all seven rows, on / off,
with CIs); the in-flight hazard panel (all five rows); the survival medians; then
`limitations` and `BACKTEST_DISCLAIMER`. `yetersiz örneklem` marks every
`low_sample` cell. A single-universe run prints the §0 replication warning. Never
raises out to the user: a failure prints an error line and exits 1.

---

## 9. Compute budget

The scoring pass is identical to Stage 1 — roughly 48k `compute_indicators` calls
for S&P 500 across 8.5 years, about 2 hours on a 12-core box with a warm price
cache. The walk itself is about 60 row reads per trade and is free by comparison.
The causal precompute (§4.3) is one pass of cheap rolling functions per ticker,
amortised over every date — negligible.

The rejected alternative, for the record: re-running the full
`compute_indicators` on every open-trade bar would be roughly 2.9M computations,
on the order of 800 CPU-hours. That is why §4.3 exists, and why the two most
interesting flags are entry-only (§1.9).

---

## 10. Invariants (test targets)

1. **No decision leak.** With a stubbed frame whose bars after `d` are extreme
   outliers, the trade's `score`, `setup`, `stop`, `target` and `entry_flags` are
   identical to a direct
   `compute_swing_score(compute_indicators(slice_asof(df, d)))` call.
2. **Entry is `d+1`'s open.** A synthetic frame where `d+1` opens with a gap
   produces `entry` equal to that open, not `d`'s close.
3. **Causal precompute equality.** For every precomputed series and a set of
   sampled bars `t`, the precomputed value at `t` equals the value from
   `compute_indicators(slice_asof(df, t))`. This test is what licences §4.3; a
   series that fails it must be moved to entry-only.
4. **Tie rule.** A synthetic bar straddling both levels yields
   `exit_reason == "STOP"` and increments `ambiguous_bars`.
5. **Gap through the stop.** A frame where `d+1` opens below the stop produces no
   trade and increments `dropped_gap_through_stop`.
6. **Time exit.** A flat frame produces `exit_reason == "TIME"`,
   `bars_held == MAX_HOLD_BARS`, and an `r_multiple` consistent with the close.
7. **`R` arithmetic.** Hand-verified fixture: a known entry / stop / exit gives a
   known `r_multiple`, `mae_r` and `mfe_r` to 3dp.
8. **Target-less trades.** `swing["target"] is None` admits the trade, sets
   `has_target` to `False`, and restricts `exit_reason` to `STOP` or `TIME`.
9. **The refactor is behaviour-preserving.** Stage 1 on identical stubbed inputs
   returns an equal dict before and after the `_shared.py` move.
10. **Determinism.** Two runs over identical stubbed inputs return equal dicts
    apart from `generated_at`, bootstrap bounds included.
11. **`json.dumps` round-trips** the whole result; no numpy scalars.
12. **Every flag is present.** The entry panel carries exactly the seven §6.1
    keys and the hazard panel exactly the five causal ones, even when a flag
    never fired (`n: 0`, `low_sample: True`) — a panel that silently omits a
    never-fired flag would read as if it had been dropped for looking bad.
13. **`limitations` is non-empty** and names survivorship bias and the intrabar
    tie rule; `disclaimer == BACKTEST_DISCLAIMER`.
14. **Persistence** round-trips through a temp DB, per-universe scoping works,
    and an empty DB returns `None`.

---

## 11. Run order — deliberate

`ROADMAP.md` lists two pending *conceptual* corrections to the score:
`BREAKOUT` is mislabelled (the §3.8 rule is 52-week-high proximity, with no pivot
close and no volume confirmation — it buys extension), and `SPEC §3.3a`
contradicts `§3.3c` on whether distance above the SMA50 is good or bad.

Stage 2 runs **first, against the current unmodified code**, as a baseline. Two
reasons: it measures what the product ships today, and Q2 — does anything mark
the breakdown — is largely independent of how the setup buckets are named. The
corrections then land on their own conceptual merits, and Stage 2 is re-run to
check whether coherence improved. Fixing first and running once would leave no
before-picture, and would make it impossible to say whether a correction helped.

This ordering follows `ROADMAP.md`'s rule that corrections are argued
conceptually and the study re-run afterward — never the reverse.
