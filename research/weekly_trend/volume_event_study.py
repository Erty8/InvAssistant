"""Volume event study (stage 1) -- implements research/weekly_trend/VOLUME_STUDY.md exactly.

Usage:
  PYTHONPATH=. PYTHONIOENCODING=utf-8 python research/weekly_trend/volume_event_study.py REF.json [--reconcile-only] [--refetch]

REF.json = output of `weekly_trend_backtest.py REF.json H2_V10` (default baskets/periods).
Step 1 reconciles this file's own H2_V10 simulator against it (exit code 2 and no study output on mismatch).
Step 2 runs the study over the point-in-time S&P 500 universe.
"""
import json
import logging
import os
import pickle
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date

import numpy as np
import pandas as pd

logging.disable(logging.CRITICAL)
from sec_analyzer.fetch.prices import get_price_history, load_cached_history  # noqa: E402
from sec_analyzer.fetch.sp500_history import load_membership_history  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
OUT_CSV = os.path.join(HERE, "volume_study_trades.csv")
OUT_JSON = os.path.join(HERE, "volume_study_result.json")
FRAME_CACHE = os.environ.get("VOLSTUDY_CACHE", os.path.join(HERE, "_volstudy_frames.pkl"))

CAPITAL, COST = 100_000.0, 0.001
VOLK = 1.0  # H2_V10
HARNESS_LAST = pd.Timestamp("2026-11-03")
HPERIODS = {"train": (pd.Timestamp("2020-11-02"), pd.Timestamp("2025-10-31")),
            "test": (pd.Timestamp("2025-11-03"), pd.Timestamp("2026-11-03")),
            "crisis": (pd.Timestamp("2007-01-03"), pd.Timestamp("2012-12-31")),
            "val": (pd.Timestamp("2015-01-02"), pd.Timestamp("2020-10-30"))}
BASKETS = {"semi_AMD": ["NVDA", "AVGO", "MRVL", "AMD", "ORCL"], "first_noAPP": ["UBER", "NFLX", "RDDT"],
           "b3_etf": ["GLD", "SLV", "USO", "BTC-USD"],
           "sectors": ["XLK", "XLF", "XLE", "XLV", "XLY", "XLP", "XLU", "XLI"],
           "b5": ["HIMS", "EOSE", "RKLB", "SOFI", "HOOD"]}
# study periods by signal date (spec)
SPERIODS = {"crisis": (pd.Timestamp("2007-01-03"), pd.Timestamp("2012-12-31")),
            "val": (pd.Timestamp("2015-01-02"), pd.Timestamp("2020-10-30")),
            "train": (pd.Timestamp("2020-11-02"), pd.Timestamp("2025-10-31")),
            "test": (pd.Timestamp("2025-11-03"), pd.Timestamp("2100-01-01"))}
PERIOD_ORDER = ["crisis", "val", "train", "test"]
SIM_START = pd.Timestamp("2006-01-01")
FEATURES = ["F1_RVOL_wk", "F2_UD20", "F3_DD25_stock", "F4_DD25_mkt"]
HYPO = {"F1_RVOL_wk": +1, "F2_UD20": +1, "F3_DD25_stock": -1, "F4_DD25_mkt": -1}  # sign of (top - bottom)
SEED, NBOOT = 20261204, 2000


# ----------------------------------------------------------------------------------------------
# indicators (copied from the harness' frame(), plus volume features)
# ----------------------------------------------------------------------------------------------
def frame(df):
    c, h, l = df["Close"], df["High"], df["Low"]
    f = pd.DataFrame({"close": c, "open": df["Open"], "high": h, "low": l})
    for n in (50, 200):
        f[f"sma{n}"] = c.rolling(n).mean()
    f["ema8"] = c.ewm(span=8, adjust=False).mean()
    f["ema21"] = c.ewm(span=21, adjust=False).mean()
    tr = pd.concat([h - l, (h - c.shift()).abs(), (l - c.shift()).abs()], axis=1).max(axis=1)
    f["atr"] = tr.ewm(alpha=1 / 14, adjust=False).mean()
    f["atrp252"] = (f["atr"] / c).rolling(252, min_periods=200).mean()
    return f


def prep(df, last):
    """df: raw OHLCV history -> dict of numpy arrays + date index map, cut at `last`."""
    df = df[~df.index.duplicated(keep="last")].sort_index()
    df = df[df.index <= last]
    if len(df) < 2:
        return None
    f = frame(df)
    c = f["close"].values.astype(float)
    sma50, sma200 = f["sma50"].values, f["sma200"].values
    e8, e21 = f["ema8"].values, f["ema21"].values
    atrp = f["atrp252"].values
    with np.errstate(invalid="ignore"):
        buf = np.where(np.isnan(atrp), 0.05, np.minimum(0.12, np.maximum(0.02, VOLK * atrp)))
        tier = np.where((c > sma50) & (sma50 > sma200), sma50 * (1 - buf), sma200 * (1 - buf))
        ems = e21 * (1 - buf)
        valid = ~(np.isnan(sma50) | np.isnan(sma200) | np.isnan(e8) | np.isnan(e21))
        above = c > sma200
        k1 = valid & above & (tier > 0) & (tier < c)
        k2 = valid & ~above & (e8 > e21) & (c > e8) & (c > e21) & (ems > 0) & (ems < c)
        kind = np.where(k1, 1, np.where(k2, 2, 0))
        stop_e = np.where(kind == 1, tier, ems)
        stop_lvl_e = np.where(above, tier, ems)  # stop_level() for a non-TIER position
    vol = df["Volume"].astype(float).fillna(0.0)
    return {"idx": {d: i for i, d in enumerate(f.index)}, "index": f.index,
            "open": f["open"].values.astype(float), "low": f["low"].values.astype(float),
            "close": c, "kind": kind, "stop_e": stop_e, "tier": tier, "stop_lvl_e": stop_lvl_e,
            "f": f, "vol": vol}


# ----------------------------------------------------------------------------------------------
# calendar
# ----------------------------------------------------------------------------------------------
def calendar(spy_index, drop_partial_last_week):
    """ALL_DAYS, FRIDAYS (last bar of each ISO week), PREVFRI.  `drop_partial_last_week` removes the final
    week's last bar from FRIDAYS if it is not a Friday-or-later bar (study mode only; the harness keeps it)."""
    all_days = spy_index
    wk = all_days.to_series().dt.isocalendar()
    fridays = sorted(set(all_days.to_series().groupby([wk.year, wk.week]).max()))
    if drop_partial_last_week and fridays and fridays[-1].weekday() < 4 and fridays[-1] == all_days[-1]:
        fridays = fridays[:-1]
    prevfri = {fridays[k]: fridays[k - 1] for k in range(1, len(fridays))}
    return all_days, fridays, prevfri


# ----------------------------------------------------------------------------------------------
# H2_V10 single-ticker simulator (faithful to harness simulate(): HYB2, CLOSE_ENTRY, FRIDAY_N=3, VOLK=1)
# ----------------------------------------------------------------------------------------------
def simulate_ticker(A, all_days, fridays, prevfri, start, end, slot):
    days = all_days[(all_days >= start) & (all_days <= end)]
    sig = {}
    for d in fridays:
        i = all_days.get_loc(d)
        if i + 1 < len(all_days) and start <= all_days[i + 1] <= end:
            sig[all_days[i + 1]] = d
    fridays_in = {d for d in fridays if start <= d <= end}
    idx, op, lo, cl = A["idx"], A["open"], A["low"], A["close"]
    kind, stop_e, tier, sle = A["kind"], A["stop_e"], A["tier"], A["stop_lvl_e"]
    cash = slot
    pos = None
    exitday = None
    last_close = None
    trades = []
    for day in days:
        j = idx.get(day)
        if day in sig and pos is None and j is not None:
            jf = idx.get(sig[day])
            if jf is not None and kind[jf] == 1:
                s, o = float(stop_e[jf]), float(op[j])
                if o > s:
                    pos = {"left": 0.0, "sh": cash * (1 - COST) / o, "stop": s, "entry": day, "cost": cash, "px": o,
                           "fri": sig[day], "sk": "TIER", "jsig": jf, "jent": j}
                    cash = 0.0
        if pos is not None and j is not None:
            if lo[j] <= pos["stop"]:
                fill = pos["stop"] if day == pos["entry"] else min(float(op[j]), pos["stop"])
                cash = cash + pos["sh"] * fill * (1 - COST)
                trades.append({"kind": pos["sk"], "entry": pos["entry"], "fri": pos["fri"], "px": pos["px"], "exit": day,
                               "fill": fill, "ret": (cash / pos["cost"] - 1) * 100, "jsig": pos["jsig"], "jent": pos["jent"]})
                pos = None
                exitday = day
        if j is not None:
            last_close = float(cl[j])
        if day in prevfri and pos is None and j is not None and exitday != day and j >= 1:
            if kind[j] == 2:
                jp = idx.get(prevfri[day])
                if jp is not None and kind[jp] != 0:
                    s, o = float(stop_e[j]), float(cl[j])
                    if o > s:
                        pos = {"left": 0.0, "sh": cash * (1 - COST) / o, "stop": s, "entry": day, "cost": cash, "px": o,
                               "fri": day, "sk": "E821", "jsig": j, "jent": j}
                        cash = 0.0
        if day in fridays_in and pos is not None and j is not None:
            n = tier[j] if pos["sk"] == "TIER" else sle[j]
            if not np.isnan(n) and n > pos["stop"]:
                pos["stop"] = float(n)
    if pos is not None:
        val = pos["sh"] * last_close + pos["left"]
        trades.append({"kind": pos["sk"], "entry": pos["entry"], "fri": pos["fri"], "px": pos["px"], "exit": None,
                       "fill": last_close, "ret": (val / pos["cost"] - 1) * 100, "jsig": pos["jsig"], "jent": pos["jent"]})
    return trades


# ----------------------------------------------------------------------------------------------
# Step 1: reconciliation gate
# ----------------------------------------------------------------------------------------------
def reconcile(ref_path):
    ref = json.load(open(ref_path))
    spy_df, _ = get_price_history("SPY")
    spyA = prep(spy_df, HARNESS_LAST)
    all_days, fridays, prevfri = calendar(spyA["index"], drop_partial_last_week=False)
    frames = {}
    for tk in sorted({x for v in BASKETS.values() for x in v}):
        df, _ = get_price_history(tk)
        frames[tk] = prep(df, HARNESS_LAST)
    report, ok_all = {}, True
    for bk, tks in BASKETS.items():
        pers = ("test", "train", "crisis") if bk == "sectors" else ("test", "train")
        for per in pers:
            key = f"E821_H2_V10_{bk}_{per}"
            if key not in ref:
                report[key] = "MISSING in reference"
                ok_all = False
                continue
            mine = []
            slot = CAPITAL / len(tks)
            for tk in tks:
                for t in simulate_ticker(frames[tk], all_days, fridays, prevfri, *HPERIODS[per], slot):
                    mine.append({"t": tk, "in": str(t["entry"].date()), "px": t["px"],
                                 "out": "open" if t["exit"] is None else str(t["exit"].date()),
                                 "fill": t["fill"], "kind": t["kind"], "ret": t["ret"]})
            hr = sorted(ref[key]["trades"], key=lambda x: (x["t"], x["in"]))
            mine.sort(key=lambda x: (x["t"], x["in"]))
            matched, issues = 0, []
            if len(hr) != len(mine):
                issues.append(f"count harness={len(hr)} mine={len(mine)}")
            for a, b in zip(hr, mine):
                good = (a["t"] == b["t"] and a["in"] == b["in"] and a["out"] == b["out"] and a["kind"] == b["kind"]
                        and abs(a["px"] - b["px"]) <= 0.01 and abs(a["fill"] - b["fill"]) <= 0.01
                        and abs(a["ret"] - b["ret"]) <= 0.011)
                if good:
                    matched += 1
                elif len(issues) < 5:
                    issues.append(f"harness={a} mine={b}")
            ok = (not issues) and matched == len(hr)
            ok_all &= ok
            report[key] = {"harness_n": len(hr), "mine_n": len(mine), "matched": matched, "ok": ok, "issues": issues}
            print("RECON", key, report[key]["harness_n"], report[key]["mine_n"], report[key]["matched"], "OK" if ok else "MISMATCH", flush=True)
            for s in issues:
                print("   ", s)
    return ok_all, report


# ----------------------------------------------------------------------------------------------
# Step 2: features
# ----------------------------------------------------------------------------------------------
def feature_series(A):
    """Per-bar feature arrays (value known at that bar's close)."""
    f, vol = A["f"], A["vol"]
    c = f["close"]
    prev = c.shift(1)
    ix = f.index
    iso = ix.to_series().dt.isocalendar()
    key = pd.Series(list(zip(iso.year, iso.week)), index=ix)
    wk_sum = vol.groupby(key.values, sort=False).sum()  # weekly totals in first-seen order
    prior_mean = wk_sum.shift(1).rolling(10).mean()
    pm = pd.Series(key.map(prior_mean.to_dict()).values, index=ix)
    wk_to_date = vol.groupby(key.values, sort=False).cumsum()
    with np.errstate(divide="ignore", invalid="ignore"):
        f1 = (wk_to_date / pm).where(pm > 0)
    has_prev = prev.notna()
    up = vol.where((c > prev) & has_prev, 0.0).rolling(20, min_periods=20).sum()
    dn = vol.where((c < prev) & has_prev, 0.0).rolling(20, min_periods=20).sum()
    # min_periods guards: first bar has no prior close, so need 21 bars
    f2 = (up / dn).where(dn > 0)
    f2[: 20] = np.nan
    avg50 = vol.rolling(50).mean()
    flag3 = ((c < prev) & ((prev - c) >= 0.5 * f["atr"]) & (vol > 1.0 * avg50) & avg50.notna()).astype(float)
    f3 = flag3.rolling(25, min_periods=25).sum()
    f3[:25] = np.nan
    return f1.values, f2.values, f3.values


def spy_f4(spyA):
    f, vol = spyA["f"], spyA["vol"]
    c = f["close"]
    prev = c.shift(1)
    flag = ((c <= prev * (1 - 0.002)) & (vol > vol.shift(1))).astype(float)
    s = flag.rolling(25, min_periods=25).sum()
    s[:25] = np.nan
    return s.values


# ----------------------------------------------------------------------------------------------
# data loading
# ----------------------------------------------------------------------------------------------
def load_one(sym):
    yf = sym.replace(".", "-")
    try:
        df, _ = get_price_history(yf)
        return sym, df, None
    except Exception as e:  # noqa: BLE001
        try:
            r = load_cached_history(yf)
            if r is not None and len(r[0]) > 300:
                return sym, r[0], "stale-cache-fallback"
        except Exception:  # noqa: BLE001
            pass
        return sym, None, str(e)[:120]


def load_universe(symbols, refetch):
    if os.path.exists(FRAME_CACHE) and not refetch:
        d = pickle.load(open(FRAME_CACHE, "rb"))
        if set(symbols) <= set(d["frames"]) | set(d["dropped"]):
            print("loaded frame cache", FRAME_CACHE, flush=True)
            return d["frames"], d["dropped"], d.get("fallback", [])
    frames, dropped, fallback = {}, {}, []
    t0 = time.time()
    with ThreadPoolExecutor(max_workers=6) as ex:
        for n, (sym, df, err) in enumerate(ex.map(load_one, symbols), 1):
            if df is None or len(df) < 300 or "Volume" not in df.columns:
                dropped[sym] = err or "too little history / no volume"
            else:
                frames[sym] = df
                if err:
                    fallback.append(sym)
            if n % 50 == 0:
                print(f"fetched {n}/{len(symbols)} ({len(frames)} ok) {time.time() - t0:.0f}s", flush=True)
    pickle.dump({"frames": frames, "dropped": dropped, "fallback": fallback}, open(FRAME_CACHE, "wb"))
    return frames, dropped, fallback


# ----------------------------------------------------------------------------------------------
# analysis helpers
# ----------------------------------------------------------------------------------------------
def period_of(d):
    for p in PERIOD_ORDER:
        a, b = SPERIODS[p]
        if a <= d <= b:
            return p
    return None


def f4_bin(v):
    if pd.isna(v):
        return None
    return "0-2" if v <= 2 else ("3-4" if v <= 4 else "5+")


def tercile_bin(v, q1, q2):
    if pd.isna(v):
        return None
    return "low" if v <= q1 else ("mid" if v <= q2 else "high")


def bucket_stats(df):
    if len(df) == 0:
        return {"n": 0, "mean_ret": None, "median_ret": None, "mean_excess": None, "win_rate": None}
    return {"n": int(len(df)), "mean_ret": float(df["ret"].mean()), "median_ret": float(df["ret"].median()),
            "mean_excess": float(df["excess"].mean()), "win_rate": float(df["win"].mean())}


def top_bottom(df, bcol, top, bottom, col="ret"):
    a, b = df[df[bcol] == top], df[df[bcol] == bottom]
    if len(a) == 0 or len(b) == 0:
        return None
    return float(a[col].mean() - b[col].mean())


def table_for(df, feat, bcol, labels):
    out = {}
    for per in PERIOD_ORDER + ["pooled_crisis_val_train"]:
        sub = df[df["period"].isin(PERIOD_ORDER[:3])] if per.startswith("pooled") else df[df["period"] == per]
        sub = sub[sub[bcol].notna()]
        t = {lab: bucket_stats(sub[sub[bcol] == lab]) for lab in labels}
        t["top_minus_bottom_ret"] = top_bottom(sub, bcol, labels[-1], labels[0], "ret")
        t["top_minus_bottom_excess"] = top_bottom(sub, bcol, labels[-1], labels[0], "excess")
        out[per] = t
    return out


def bootstrap_ci(df, bcol, top, bottom):
    sub = df[df["period"].isin(PERIOD_ORDER[:3]) & df[bcol].notna()]
    if sub.empty:
        return None
    blocks = sorted(sub["blockkey"].unique())
    bi = {b: i for i, b in enumerate(blocks)}
    nb = len(blocks)
    k = sub["blockkey"].map(bi).values
    r = sub["ret"].values
    ist = (sub[bcol] == top).values
    isb = (sub[bcol] == bottom).values
    st = np.bincount(k, weights=r * ist, minlength=nb)
    nt = np.bincount(k, weights=ist.astype(float), minlength=nb)
    sbm = np.bincount(k, weights=r * isb, minlength=nb)
    nbm = np.bincount(k, weights=isb.astype(float), minlength=nb)
    rng = np.random.default_rng(SEED)
    draws = rng.integers(0, nb, size=(NBOOT, nb))
    T, NT, B, NB = st[draws].sum(1), nt[draws].sum(1), sbm[draws].sum(1), nbm[draws].sum(1)
    okm = (NT > 0) & (NB > 0)
    diffs = T[okm] / NT[okm] - B[okm] / NB[okm]
    if len(diffs) == 0:
        return None
    lo, hi = np.percentile(diffs, [2.5, 97.5])
    return {"lo": float(lo), "hi": float(hi), "n_blocks": nb, "valid_resamples": int(okm.sum()),
            "point": float(top_bottom(sub, bcol, top, bottom)), "excludes_0": bool(lo > 0 or hi < 0)}


def verdict(df, feat, bcol, top, bottom):
    h = HYPO[feat]
    per_diff = {}
    for p in PERIOD_ORDER:
        d = top_bottom(df[df["period"] == p], bcol, top, bottom, "ret")
        per_diff[p] = d
    c1 = all(d is not None and d * h > 0 for d in per_diff.values())
    ci = bootstrap_ci(df, bcol, top, bottom)
    c2 = bool(ci and ci["excludes_0"] and (ci["lo"] * h > 0 or ci["hi"] * h > 0) and ci["point"] * h > 0)
    pooled = df[df["period"].isin(PERIOD_ORDER[:3]) & df[bcol].notna()]
    ex = top_bottom(pooled, bcol, top, bottom, "excess")
    c3 = bool(ex is not None and ex * h > 0)
    return {"hypothesised_sign_of_top_minus_bottom": h, "per_period_diff_ret": per_diff, "cond1_sign_all_periods": c1,
            "bootstrap": ci, "cond2_ci_excludes_0_with_hyp_sign": c2, "pooled_excess_diff": ex, "cond3_excess_sign": c3,
            "verdict": "PASS" if (c1 and c2 and c3) else "FAIL"}


# ----------------------------------------------------------------------------------------------
def run_study(refetch):
    mh = load_membership_history()
    symbols = sorted(mh.all_tickers(date(2007, 1, 1), None))
    symbols = [s for s in symbols if s and s != "SPY"]
    print("universe symbols:", len(symbols), flush=True)
    spy_df, _ = get_price_history("SPY")
    data_end = spy_df.index.max()
    print("data end", data_end.date(), flush=True)
    spyA = prep(spy_df, data_end)
    all_days, fridays, prevfri = calendar(spyA["index"], drop_partial_last_week=True)
    spy_idx, spy_pos = spyA["idx"], {d: i for i, d in enumerate(all_days)}
    spy_open, spy_close = spyA["open"], spyA["close"]
    f4_arr = spy_f4(spyA)
    frames, dropped, fallback = load_universe(symbols, refetch)
    print("tickers with data:", len(frames), "dropped:", len(dropped), flush=True)

    rows, n_open, n_nonmember, n_unassigned = [], {}, 0, 0
    n_open_total = 0
    for n, sym in enumerate(sorted(frames), 1):
        A = prep(frames[sym], data_end)
        if A is None:
            dropped[sym] = "no usable bars"
            continue
        trs = simulate_ticker(A, all_days, fridays, prevfri, SIM_START, data_end, 1.0)
        f1a, f2a, f3a = feature_series(A)
        for t in trs:
            sd = t["fri"]
            if sym not in mh.members_on(sd.date()):
                n_nonmember += 1
                continue
            per = period_of(sd)
            if per is None:
                n_unassigned += 1
                continue
            if t["exit"] is None:
                n_open[per] = n_open.get(per, 0) + 1
                n_open_total += 1
                continue
            js = t["jsig"]
            ks = spy_idx.get(sd)
            if ks is None:  # decision date not an SPY bar (cannot happen on SPY calendar); use as-of
                ks = spyA["index"].searchsorted(sd, side="right") - 1
            f4 = f4_arr[ks]
            e, x = t["entry"], t["exit"]
            ke, kx = spy_idx[e], spy_idx[x]
            spy_in = spy_open[ke] if t["kind"] == "TIER" else spy_close[ke]
            spy_ret = (spy_close[kx] / spy_in - 1) * 100
            rows.append({"ticker": sym, "kind": t["kind"], "signal_date": sd.date().isoformat(),
                         "entry_date": e.date().isoformat(), "entry_px": t["px"], "exit_date": x.date().isoformat(),
                         "exit_fill": t["fill"], "period": per,
                         "F1_RVOL_wk": f1a[js], "F2_UD20": f2a[js], "F3_DD25_stock": f3a[js], "F4_DD25_mkt": f4,
                         "ret": t["ret"], "spy_ret": spy_ret, "excess": t["ret"] - spy_ret,
                         "win": int(t["ret"] > 0), "hold_days": spy_pos[x] - spy_pos[e]})
        if n % 100 == 0:
            print(f"simulated {n}/{len(frames)} tickers, {len(rows)} closed trades", flush=True)
    df = pd.DataFrame(rows).sort_values(["signal_date", "ticker"], kind="mergesort").reset_index(drop=True)
    sdt = pd.to_datetime(df["signal_date"])
    iso = sdt.dt.isocalendar()
    df["blockkey"] = iso.year.astype(str) + "-W" + iso.week.astype(str).str.zfill(2)

    # buckets
    train = df[df["period"] == "train"]
    cuts = {}
    for ft in FEATURES[:3]:
        v = train[ft].dropna()
        cuts[ft] = [float(np.percentile(v, 100 / 3)), float(np.percentile(v, 200 / 3))]
        df[ft + "_bucket"] = [tercile_bin(x, *cuts[ft]) for x in df[ft]]
    df["F4_DD25_mkt_bucket"] = [f4_bin(x) for x in df["F4_DD25_mkt"]]

    labels = {ft: ["low", "mid", "high"] for ft in FEATURES[:3]}
    labels["F4_DD25_mkt"] = ["0-2", "3-4", "5+"]
    result = {"meta": {"spec": "research/weekly_trend/VOLUME_STUDY.md", "data_end": str(data_end.date()),
                       "universe_symbols": len(symbols), "tickers_with_data": len(frames),
                       "dropped_count": len(dropped), "dropped": dropped, "stale_cache_fallback_tickers": fallback,
                       "open_trades_excluded": n_open_total, "open_trades_excluded_by_period": n_open,
                       "trades_not_member_on_signal_date": n_nonmember,
                       "trades_outside_analysed_periods": n_unassigned,
                       "closed_trades_by_period": {p: int((df["period"] == p).sum()) for p in PERIOD_ORDER},
                       "closed_trades_by_period_and_kind": {p: {k: int(((df["period"] == p) & (df["kind"] == k)).sum())
                                                                for k in ("TIER", "E821")} for p in PERIOD_ORDER},
                       "tercile_cuts_from_train": cuts,
                       "nan_feature_counts": {ft: int(df[ft].isna().sum()) for ft in FEATURES}},
              "tables": {}, "verdicts": {}}
    for scope, sub in (("all", df), ("rule1_TIER", df[df["kind"] == "TIER"]), ("rule2_E821", df[df["kind"] == "E821"])):
        result["tables"][scope] = {ft: table_for(sub, ft, ft + "_bucket", labels[ft]) for ft in FEATURES}
    for ft in FEATURES:
        top, bottom = labels[ft][-1], labels[ft][0]
        result["verdicts"][ft] = verdict(df, ft, ft + "_bucket", top, bottom)
        # descriptive by-rule pooled bootstrap + per-period diffs (not used for acceptance)
        for scope, sub in (("rule1_TIER", df[df["kind"] == "TIER"]), ("rule2_E821", df[df["kind"] == "E821"])):
            v = verdict(sub, ft, ft + "_bucket", top, bottom)
            result["verdicts"][ft][scope + "_descriptive"] = {k: v[k] for k in ("per_period_diff_ret", "bootstrap", "pooled_excess_diff")}

    df.drop(columns=["blockkey"]).to_csv(OUT_CSV, index=False)
    json.dump(result, open(OUT_JSON, "w"), indent=1, default=lambda o: None if (isinstance(o, float) and np.isnan(o)) else str(o))
    # printed summary
    m = result["meta"]
    print("\n=== SUMMARY ===")
    print("universe symbols", m["universe_symbols"], "with data", m["tickers_with_data"], "dropped", m["dropped_count"])
    print("closed trades by period", m["closed_trades_by_period"], "by kind", m["closed_trades_by_period_and_kind"])
    print("open excluded", m["open_trades_excluded"], m["open_trades_excluded_by_period"],
          "| non-member", n_nonmember, "| outside periods", n_unassigned)
    print("tercile cuts (train)", cuts)
    for ft in FEATURES:
        v = result["verdicts"][ft]
        print(f"\n{ft}: hyp sign {v['hypothesised_sign_of_top_minus_bottom']:+d}  VERDICT {v['verdict']}")
        print("  per-period top-bottom ret diff:", {p: (None if d is None else round(d, 2)) for p, d in v["per_period_diff_ret"].items()})
        print("  bootstrap:", v["bootstrap"], "| pooled excess diff:", v["pooled_excess_diff"])
        print("  conds:", v["cond1_sign_all_periods"], v["cond2_ci_excludes_0_with_hyp_sign"], v["cond3_excess_sign"])
    return 0


def main():
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    if not args:
        print(__doc__)
        return 1
    ok, _rep = reconcile(args[0])
    if not ok:
        print("RECONCILIATION FAILED -- no study output produced")
        return 2
    print("RECONCILIATION PASSED")
    if "--reconcile-only" in sys.argv:
        return 0
    return run_study("--refetch" in sys.argv)


if __name__ == "__main__":
    sys.exit(main())
