"""Intraday timeframe study (pre-registered in INTRADAY_STUDY.md): literal bar-by-bar port of
tradingview/weekly_ma_strategy.pine (Steady = trendSim(false), Agile = trendSim(true), Snapback)
run on daily, 4h and 1h bars.

Usage:
  python research/weekly_trend/intraday_backtest.py gate     # daily Steady/Agile vs harness trade lists
  python research/weekly_trend/intraday_backtest.py run      # full study -> intraday_result.json / intraday_trades.csv
Run with PYTHONPATH=. from the repo root.
"""
import json
import logging
import math
import os
import pickle
import sys

import numpy as np
import pandas as pd

logging.disable(logging.CRITICAL)

HERE = os.path.dirname(os.path.abspath(__file__))
CACHE = r"C:\Users\ertug\AppData\Local\Temp\claude\s\514583557291\scratchpad\intraday_cache"
SCRATCH = r"C:\Users\ertug\AppData\Local\Temp\claude\s\514583557291\scratchpad"

BASKETS = {"semi_AMD": ["NVDA", "AVGO", "MRVL", "AMD", "ORCL"], "first_noAPP": ["UBER", "NFLX", "RDDT"],
           "b3_etf": ["GLD", "SLV", "USO", "BTC-USD"],
           "sectors": ["XLK", "XLF", "XLE", "XLV", "XLY", "XLP", "XLU", "XLI"],
           "b5": ["HIMS", "EOSE", "RKLB", "SOFI", "HOOD"]}
ALL_TICKERS = [t for v in BASKETS.values() for t in v]
CRYPTO = {"BTC-USD"}
SIM_COST = 0.001
WINDOW_START = pd.Timestamp("2024-09-03")

# Pine inputs (defaults)
VOLK, BUFMIN, BUFMAX, STOPPCT = 1.0, 0.02, 0.12, 0.05
MR_RSI_LEN, MR_BUY, MR_SEL, MR_BB_LEN, MR_BB_MULT, MR_STOP = 5, 30.0, 70.0, 20, 1.5, 0.10

NAN = float("nan")


def isnan(x):
    return x != x


# ------------------------------------------------------------------ data
def load_daily(t):
    from sec_analyzer.fetch.prices import get_price_history
    df, _ = get_price_history(t)
    df = df[["Open", "High", "Low", "Close"]].copy()
    df.columns = ["open", "high", "low", "close"]
    df = df.dropna()
    df.index = pd.DatetimeIndex(df.index).tz_localize(None).normalize()
    return df


def load_1h(t):
    os.makedirs(CACHE, exist_ok=True)
    p = os.path.join(CACHE, f"{t}_1h.pkl")
    if os.path.exists(p):
        return pickle.load(open(p, "rb"))
    import yfinance as yf
    d = yf.download(t, interval="1h", period="730d", auto_adjust=True, progress=False)
    if len(d) == 0:   # Yahoo rejects period=730d for recent IPOs (start clamps to the IPO date): fall back to an explicit start
        d = yf.download(t, interval="1h", start=(pd.Timestamp.now().normalize() - pd.Timedelta(days=727)).strftime("%Y-%m-%d"),
                        auto_adjust=True, progress=False)
        print(f"NOTE {t}: period=730d returned nothing; used explicit start fallback", flush=True)
    if len(d) == 0:
        raise RuntimeError(f"no 1h data for {t}")
    if isinstance(d.columns, pd.MultiIndex):
        d.columns = d.columns.get_level_values(0)
    d = d[["Open", "High", "Low", "Close"]].copy()
    d.columns = ["open", "high", "low", "close"]
    d = d.dropna()
    pickle.dump(d, open(p, "wb"))
    return d


def local_index(df, t):
    """Index converted to exchange time (New York) for stocks/ETFs, UTC for crypto, tz-naive."""
    idx = df.index
    if idx.tz is None:
        idx = idx.tz_localize("UTC")
    tz = "UTC" if t in CRYPTO else "America/New_York"
    return idx.tz_convert(tz).tz_localize(None)


def prep_1h(t):
    d = load_1h(t).copy()
    d.index = local_index(d, t)
    d = d[~d.index.duplicated(keep="last")].sort_index()
    if t not in CRYPTO:   # regular session only (yfinance already is; enforce)
        mins = d.index.hour * 60 + d.index.minute
        d = d[(mins >= 9 * 60 + 30) & (mins < 16 * 60)]
    return d


def agg(g):
    return pd.Series({"open": g["open"].iloc[0], "high": g["high"].max(), "low": g["low"].min(), "close": g["close"].iloc[-1]})


def make_4h(d1h, t):
    d = d1h.copy()
    if t in CRYPTO:
        key = d.index.floor("4h")
    else:
        mins = d.index.hour * 60 + d.index.minute
        sess = np.where(mins < 13 * 60 + 30, 0, 1)
        key = pd.to_datetime(d.index.date) + pd.to_timedelta(np.where(sess == 0, 9.5, 13.5), unit="h")
        key = pd.DatetimeIndex(key)
    out = d.groupby(key).agg(open=("open", "first"), high=("high", "max"), low=("low", "min"), close=("close", "last"))
    return out


# ------------------------------------------------------------------ Pine indicator helpers
def p_sma(x, n):
    return pd.Series(x).rolling(n).mean().to_numpy()


def p_rma(x, n):
    """ta.rma: seed = SMA of the first n values, then alpha = 1/n recursion."""
    x = np.asarray(x, float)
    out = np.full(len(x), np.nan)
    first = np.flatnonzero(~np.isnan(x))
    if len(first) == 0:
        return out
    s = first[0]
    if len(x) < s + n:
        return out
    out[s + n - 1] = x[s:s + n].mean()
    a = 1.0 / n
    for i in range(s + n, len(x)):
        out[i] = a * x[i] + (1 - a) * out[i - 1]
    return out


def p_ema(x, n):
    x = np.asarray(x, float)
    out = np.full(len(x), np.nan)
    if len(x) < n:
        return out
    out[n - 1] = x[:n].mean()
    a = 2.0 / (n + 1)
    for i in range(n, len(x)):
        out[i] = a * x[i] + (1 - a) * out[i - 1]
    return out


def p_rsi(x, n):
    x = np.asarray(x, float)
    ch = np.full(len(x), np.nan)
    ch[1:] = np.diff(x)
    up = np.where(np.isnan(ch), np.nan, np.maximum(ch, 0))
    dn = np.where(np.isnan(ch), np.nan, np.maximum(-ch, 0))
    u, d = p_rma(up, n), p_rma(dn, n)
    out = np.full(len(x), np.nan)
    for i in range(len(x)):
        if isnan(u[i]) or isnan(d[i]):
            continue
        out[i] = 100.0 if d[i] == 0 else (0.0 if u[i] == 0 else 100 - 100 / (1 + u[i] / d[i]))
    return out


def p_atr(h, l, c, n):
    tr = np.empty(len(c))
    tr[0] = h[0] - l[0]
    pc = c[:-1]
    tr[1:] = np.maximum.reduce([h[1:] - l[1:], np.abs(h[1:] - pc), np.abs(l[1:] - pc)])
    return p_rma(tr, n)


# ------------------------------------------------------------------ the simulations
class Sim:
    """Per-ticker, per-timeframe run of all strategies. Bars: DataFrame idx = tz-naive exchange-time bar start."""

    def __init__(self, df, window_start, fri_dates=None):
        self.df = df
        self.o, self.h, self.l, self.c = (df[k].to_numpy(float) for k in ("open", "high", "low", "close"))
        self.n = len(df)
        self.idx = df.index
        self.date = self.idx.normalize()
        self.allow = np.asarray(self.date >= window_start)
        iso = self.idx.isocalendar()
        self.week = (iso["year"].astype(int) * 100 + iso["week"].astype(int)).to_numpy()
        self.dow = np.asarray(self.idx.dayofweek)   # Monday=0 .. Friday=4
        if fri_dates is not None:   # GATE ONLY: harness convention = last SPY trading day of the ISO week
            self.dow = np.where(np.isin(np.asarray(self.date), fri_dates), 4, 0)
        c = self.c
        self.sma50, self.sma200 = p_sma(c, 50), p_sma(c, 200)
        self.ema8, self.ema21 = p_ema(c, 8), p_ema(c, 21)
        self.atrpct = p_sma(p_atr(self.h, self.l, c, 14) / c, 252)
        self.rsi = p_rsi(c, MR_RSI_LEN)
        s = pd.Series(c)
        self.bb_basis = s.rolling(MR_BB_LEN).mean().to_numpy()
        self.bb_dev = s.rolling(MR_BB_LEN).std(ddof=1).to_numpy()
        n = self.n
        self.buf = np.empty(n)
        for i in range(n):
            a = self.atrpct[i]
            self.buf[i] = STOPPCT if isnan(a) else max(BUFMIN, min(BUFMAX, VOLK * a))
        self.ready = ~np.isnan(self.sma200) & ~np.isnan(self.sma50)
        self.emaTurn = (c < self.sma200) & (self.ema8 > self.ema21) & (c > self.ema8) & (c > self.ema21)
        self.anyBuy = self.ready & ((c > self.sma200) | self.emaTurn)
        self.rejYest = np.zeros(n, bool)   # rejectYesterday evaluated AT bar i using bar i-1 values
        for i in range(1, n):
            self.rejYest[i] = (c[i - 1] < self.sma50[i - 1] and c[i - 1] > self.sma200[i - 1] * 1.10
                               and self.h[i - 1] >= self.sma50[i - 1] * 0.98)

    # --- state machine shared by both trend sims, then run each
    def run_trend(self, agile, daily_confirm=None):
        """agile=True -> trendSim(true) (X2 early exit + daily rule-2 confirmation).
        daily_confirm overrides the rule-2 confirmation mode (used only by the gate to isolate X2)."""
        withX2 = agile
        dconf = agile if daily_confirm is None else daily_confirm
        n, o, h, l, c = self.n, self.o, self.h, self.l, self.c
        sma50, sma200, ema21 = self.sma50, self.sma200, self.ema21
        friCondLast, friSeen = False, False
        wkC = wk50 = wk200 = wkE21 = wkBuf = NAN
        inPos = False
        stopLvl = NAN
        kind = 0
        entryBar = None
        exitBar = None
        cash, shares = 1.0, 0.0
        eq = np.empty(n)
        inm = np.zeros(n, bool)
        trades = []
        cur = None
        cost_total = 0.0

        def tier(cc, s50, s200, b):
            return s50 * (1 - b) if (cc > s50 and s50 > s200) else s200 * (1 - b)

        for i in range(n):
            newWeek = i > 0 and self.week[i] != self.week[i - 1]
            if newWeek:
                if not friSeen:
                    friCondLast = bool(self.anyBuy[i - 1])
                    wkC, wk50, wk200, wkE21, wkBuf = c[i - 1], sma50[i - 1], sma200[i - 1], ema21[i - 1], self.buf[i - 1]
                friSeen = False
            prevFriCond = friCondLast
            isFri = self.dow[i] == 4
            allow = bool(self.allow[i])
            # 1) first bar of week
            if newWeek and not isnan(wk200) and not isnan(wk50):
                if inPos:
                    cand = tier(wkC, wk50, wk200, wkBuf) if (kind == 1 or wkC > wk200) else wkE21 * (1 - wkBuf)
                    if cand > stopLvl:
                        stopLvl = cand
                if (not inPos) and wkC > wk200 and allow:
                    s = tier(wkC, wk50, wk200, wkBuf)
                    if s < wkC and o[i] > s:
                        inPos, stopLvl, kind, entryBar = True, s, 1, i
                        cost_total += cash * SIM_COST
                        cur = {"i0": i, "px0": o[i], "cash0": cash, "kind": "rule1_open"}
                        shares = cash * (1 - SIM_COST) / o[i]
                        cash = 0.0
            # 2) stop
            if inPos and l[i] <= stopLvl:
                exitPx = stopLvl if i == entryBar else min(o[i], stopLvl)
                inPos = False
                exitBar = i
                cost_total += shares * exitPx * SIM_COST
                cash = shares * exitPx * (1 - SIM_COST)
                shares = 0.0
                cur.update(i1=i, px1=exitPx, cash1=cash, how="stop")
                trades.append(cur)
                cur = None
            # 2b) early exit
            if withX2 and inPos and (not isnan(sma200[i - 1]) if i > 0 else False) and (i - 1) >= entryBar \
                    and self.rejYest[i] and c[i] < sma50[i]:
                exitPx = c[i]
                inPos = False
                exitBar = i
                cost_total += shares * exitPx * SIM_COST
                cash = shares * exitPx * (1 - SIM_COST)
                shares = 0.0
                cur.update(i1=i, px1=exitPx, cash1=cash, how="early_exit")
                trades.append(cur)
                cur = None
            # 3) buy rule 2
            if dconf:
                confirmed = bool(self.anyBuy[i - 1]) if i > 0 else False
            else:
                confirmed = isFri and prevFriCond
            if confirmed and self.ready[i] and (not inPos) and (exitBar is None or exitBar != i) and self.emaTurn[i] and allow:
                s2 = ema21[i] * (1 - self.buf[i])
                if s2 < c[i]:
                    inPos, stopLvl, kind, entryBar = True, s2, 2, i
                    cost_total += cash * SIM_COST
                    cur = {"i0": i, "px0": c[i], "cash0": cash, "kind": "rule2_close"}
                    shares = cash * (1 - SIM_COST) / c[i]
                    cash = 0.0
            eq[i] = cash + shares * c[i]
            inm[i] = inPos
            # 4) remember Friday
            if isFri:
                friCondLast = bool(self.anyBuy[i])
                friSeen = True
                wkC, wk50, wk200, wkE21, wkBuf = c[i], sma50[i], sma200[i], ema21[i], self.buf[i]
        if cur is not None:
            cur.update(i1=n - 1, px1=c[n - 1], cash1=shares * c[n - 1], how="open")
            trades.append(cur)
        return {"eq": eq, "inm": inm, "trades": trades, "cost": cost_total}

    def run_snap(self):
        n, o, h, l, c = self.n, self.o, self.h, self.l, self.c
        mrIn = False
        entryPx = NAN
        pendBuy = pendSel = False
        cash, shares = 1.0, 0.0
        eq = np.empty(n)
        inm = np.zeros(n, bool)
        trades, cur, cost_total = [], None, 0.0
        for i in range(n):
            bought = False
            allow = bool(self.allow[i])
            if pendSel and mrIn:
                mrIn = False
                cost_total += shares * o[i] * SIM_COST
                cash = shares * o[i] * (1 - SIM_COST)
                shares = 0.0
                cur.update(i1=i, px1=o[i], cash1=cash, how="signal")
                trades.append(cur)
                cur = None
            elif pendBuy and (not mrIn) and allow:
                mrIn, entryPx, bought = True, o[i], True
                cost_total += cash * SIM_COST
                cur = {"i0": i, "px0": o[i], "cash0": cash, "kind": "snap"}
                shares = cash * (1 - SIM_COST) / o[i]
                cash = 0.0
            pendBuy = pendSel = False
            stopLvl = entryPx * (1 - MR_STOP) if (mrIn and MR_STOP > 0) else NAN
            if mrIn and (not bought) and (not isnan(stopLvl)) and l[i] <= stopLvl:
                mrIn = False
                px = min(o[i], stopLvl)
                cost_total += shares * px * SIM_COST
                cash = shares * px * (1 - SIM_COST)
                shares = 0.0
                cur.update(i1=i, px1=px, cash1=cash, how="stop")
                trades.append(cur)
                cur = None
            if not isnan(self.rsi[i]) and not isnan(self.bb_dev[i]):
                upper = self.bb_basis[i] + MR_BB_MULT * self.bb_dev[i]
                lower = self.bb_basis[i] - MR_BB_MULT * self.bb_dev[i]
                if mrIn and (self.rsi[i] > MR_SEL or c[i] > upper):
                    pendSel = True
                elif (not mrIn) and (self.rsi[i] < MR_BUY or c[i] < lower):
                    pendBuy = True
            eq[i] = cash + shares * c[i]
            inm[i] = mrIn
        if cur is not None:
            cur.update(i1=n - 1, px1=c[n - 1], cash1=shares * c[n - 1], how="open")
            trades.append(cur)
        return {"eq": eq, "inm": inm, "trades": trades, "cost": cost_total}


def run_strategy(sim, strat):
    if strat == "Steady":
        return sim.run_trend(False)
    if strat == "Agile":
        return sim.run_trend(True)
    if strat == "Snapback":
        return sim.run_snap()
    raise ValueError(strat)


# ------------------------------------------------------------------ gate
def gate():
    import re
    log = open(os.path.join(SCRATCH, "harness_gate.log"), encoding="utf-8").read()
    hj = json.load(open(os.path.join(SCRATCH, "harness_gate.json")))
    PER = (pd.Timestamp("2025-11-03"), pd.Timestamp("2026-11-03"))
    spy = load_daily("SPY")
    spy = spy[spy.index <= PER[1]]
    wk = spy.index.to_series().dt.isocalendar()
    fri_h = np.array(sorted(set(spy.index.to_series().groupby([wk.year, wk.week]).max())), dtype="datetime64[ns]")
    for FRI_MODE in ("pine", "harness_friday"):
      print("=== isFri convention:", FRI_MODE)
      for variant, mode, kw in (("Steady", "H2_V10", {}), ("Steady+X2(weekly rule2)", "H2_V10_X2", {"agile": True, "daily_confirm": False})):
        n_match = n_h = n_p = 0
        for bk, tk in BASKETS.items():
            htr = hj[f"E821_{mode}_{bk}_test"]["trades"]
            hset = [(x["t"], x["in"], x["px"], x["out"], x["fill"]) for x in htr]
            pset = []
            for t in tk:
                d = load_daily(t)
                d = d[d.index <= PER[1]]
                sim = Sim(d, PER[0], fri_h if FRI_MODE == 'harness_friday' else None)
                if kw:
                    r = sim.run_trend(kw["agile"], kw["daily_confirm"])
                else:
                    r = sim.run_trend(False)
                for tr in r["trades"]:
                    ent = str(sim.idx[tr["i0"]].date())
                    ex = "open" if tr["how"] == "open" else str(sim.idx[tr["i1"]].date())
                    pset.append((t, ent, round(tr["px0"], 2), ex, round(tr["px1"], 2)))
            hs, ps = sorted(hset), sorted(pset)
            m = sum(1 for x in ps if x in hs)
            n_match += m
            n_h += len(hs)
            n_p += len(ps)
            print(f"GATE {variant:26s} {bk:12s} harness={len(hs):3d} port={len(ps):3d} exact_match={m:3d}")
            if hs != ps:
                for x in hs:
                    if x not in ps:
                        print("   harness only:", x)
                for x in ps:
                    if x not in hs:
                        print("   port only   :", x)
        print(f"GATE TOTAL {variant}: harness={n_h} port={n_p} exact={n_match}")


# ------------------------------------------------------------------ study
def sample_daily(sim, series, cal, fill_before=1.0):
    """Last-bar-of-day value per local date, reindexed to `cal`, forward-filled."""
    s = pd.Series(series, index=sim.date)
    s = s.groupby(level=0).last()
    out = s.reindex(s.index.union(cal)).ffill().reindex(cal)
    return out.fillna(fill_before).to_numpy()


def maxdd(x):
    x = np.asarray(x, float)
    return float((x / np.maximum.accumulate(x) - 1).min() * 100)


def stats_for(entries, cal, strat_key=None):
    """entries: list of dict(ticker, eq_daily, inm_daily, trades(list with times), cost, sim). Equal weight."""
    n = len(entries)
    eq = np.mean([e["eq_daily"] for e in entries], axis=0)
    ret = float((eq[-1] / 1.0 - 1) * 100)
    dd = maxdd(eq)
    trades = [t for e in entries for t in e["trade_rows"]]
    closed = [t for t in trades if t["how"] != "open"]
    wins = sum(1 for t in closed if t["pnl"] > 0)
    hold = [t["hold_days"] for t in trades]
    tim = float(np.mean([e["inm_daily"].mean() for e in entries]) * 100)
    cost = sum(e["cost"] for e in entries) / n * 100
    return {"ret": ret, "dd": dd, "trades": len(trades), "closed": len(closed), "win_rate": (wins / len(closed) * 100) if closed else None,
            "avg_hold_days": float(np.mean(hold)) if hold else None, "time_in_mkt": tim, "cost_pct": cost,
            "ratio": (ret / abs(dd)) if dd != 0 else (math.inf if ret > 0 else 0.0)}


def buy_hold_daily(sim, cal):
    """Buy at the first bar's open inside the window (0.1% entry cost, as harness), mark at daily closes."""
    ok = np.asarray(sim.date >= WINDOW_START)
    if not ok.any():
        return np.ones(len(cal)), False
    j = int(np.flatnonzero(ok)[0])
    sh = (1 - SIM_COST) / sim.o[j]
    v = np.where(np.arange(sim.n) >= j, sh * sim.c, 1.0)
    return sample_daily(sim, v, cal), True


def run_study():
    print("loading data ...", flush=True)
    daily = {t: load_daily(t) for t in ALL_TICKERS + ["SPY"]}
    h1 = {t: prep_1h(t) for t in ALL_TICKERS + ["SPY"]}
    # common end = last full 1h session in SPY, capped by last daily date
    spy1 = h1["SPY"]
    cnt = spy1.groupby(spy1.index.normalize()).size()
    full = cnt[cnt >= 7].index
    end = min(full.max(), daily["SPY"].index.max())
    print("window", WINDOW_START.date(), "..", end.date(), flush=True)
    cal = daily["SPY"].index[(daily["SPY"].index >= WINDOW_START) & (daily["SPY"].index <= end)]
    frames = {"D": {}, "4h": {}, "1h": {}}
    cover = {}
    for t in ALL_TICKERS:
        d = daily[t]
        frames["D"][t] = d[d.index <= end]
        x1 = h1[t]
        x1 = x1[x1.index.normalize() <= end]
        frames["1h"][t] = x1
        frames["4h"][t] = make_4h(x1, t)
    for tf in frames:
        cover[tf] = {t: {"first": str(f.index[0]), "last": str(f.index[-1]), "bars": int(len(f)),
                         "bars_before_window": int((f.index.normalize() < WINDOW_START).sum()),
                         "first_sma200_valid": (str(f.index[np.flatnonzero(~np.isnan(p_sma(f['close'].to_numpy(float), 200)))[0]])
                                                if len(f) >= 200 else None),
                         "first_atr252_valid": (str(f.index[min(len(f) - 1, 13 + 251)]) if len(f) >= 265 else None)}
                     for t, f in frames[tf].items() if len(f)}
    strategies = ["Steady", "Agile", "Snapback"]
    res = {}
    trades_rows = []
    sanity = {}
    for tf in ("D", "4h", "1h"):
        sims = {t: Sim(frames[tf][t], WINDOW_START) for t in ALL_TICKERS if len(frames[tf][t])}
        # buy and hold
        bh = {}
        for t, s in sims.items():
            bh[t], _ = buy_hold_daily(s, cal)
        for strat in strategies:
            ents = {}
            maxdisc = 0.0
            for t, s in sims.items():
                r = run_strategy(s, strat)
                rows = []
                pnl_sum = 0.0
                for tr in r["trades"]:
                    pnl = tr["cash1"] - tr["cash0"]
                    pnl_sum += pnl
                    t0, t1 = s.idx[tr["i0"]], s.idx[tr["i1"]]
                    hd = (t1 - t0).total_seconds() / 86400
                    rows.append({"ticker": t, "strategy": strat, "timeframe": tf, "kind": tr["kind"], "entry_time": str(t0),
                                 "entry_px": tr["px0"], "exit_time": str(t1) if tr["how"] != "open" else "open", "exit_px": tr["px1"],
                                 "how": tr["how"], "pnl": pnl, "ret_pct": (tr["cash1"] / tr["cash0"] - 1) * 100, "hold_days": hd})
                maxdisc = max(maxdisc, abs(pnl_sum - (r["eq"][-1] - 1.0)))
                ents[t] = {"ticker": t, "eq_daily": sample_daily(s, r["eq"], cal), "inm_daily": sample_daily(s, r["inm"].astype(float), cal, 0.0),
                           "trade_rows": rows, "cost": r["cost"]}
                trades_rows.extend(rows)
            sanity[f"{strat}|{tf}"] = maxdisc
            for bk, tk in list(BASKETS.items()) + [("POOLED", ALL_TICKERS)]:
                es = [ents[t] for t in tk if t in ents]
                if len(es) != len(tk):
                    pass
                # tickers without any bars contribute a flat 1.0 sub-account
                missing = [t for t in tk if t not in ents]
                for m in missing:
                    es.append({"ticker": m, "eq_daily": np.ones(len(cal)), "inm_daily": np.zeros(len(cal)), "trade_rows": [], "cost": 0.0})
                st = stats_for(es, cal)
                b = np.mean([bh[t] if t in bh else np.ones(len(cal)) for t in tk], axis=0)
                st["bh_ret"] = float((b[-1] - 1) * 100)
                st["bh_dd"] = maxdd(b)
                st["missing_tickers"] = missing
                res[f"{strat}|{tf}|{bk}"] = st
    # decision guide
    verdicts = {}
    for strat in strategies:
        for tf in ("4h", "1h"):
            keys = list(BASKETS) + ["POOLED"]
            beats = {k: res[f"{strat}|{tf}|{k}"]["ratio"] > res[f"{strat}|D|{k}"]["ratio"] for k in keys}
            nb = sum(beats[k] for k in BASKETS)
            ok = beats["POOLED"] and nb >= 4
            verdicts[f"{strat}|{tf}"] = {"beats_daily": beats, "baskets_beating": nb, "pooled_beats": beats["POOLED"],
                                         "verdict": "WORTH CONSIDERING" if ok else "STAY DAILY-ONLY"}
    out = {"window": [str(WINDOW_START.date()), str(end.date())], "coverage": cover, "results": res, "verdicts": verdicts,
           "sanity_max_abs_pnl_vs_equity": sanity}
    json.dump(out, open(os.path.join(HERE, "intraday_result.json"), "w"), indent=1, default=lambda x: None if isinstance(x, float) and math.isinf(x) else str(x))
    pd.DataFrame(trades_rows).to_csv(os.path.join(HERE, "intraday_trades.csv"), index=False)
    # print
    print(f"{'strategy':9s} {'tf':3s} {'basket':12s} {'ret%':>8s} {'maxDD%':>8s} {'ret/DD':>7s} {'trd':>4s} {'win%':>5s} {'hold_d':>7s} {'inMkt%':>6s} {'cost%':>6s} {'BH%':>8s} {'BHdd%':>7s}")
    for strat in strategies:
        for bk in list(BASKETS) + ["POOLED"]:
            for tf in ("D", "4h", "1h"):
                r = res[f"{strat}|{tf}|{bk}"]
                wr = "-" if r["win_rate"] is None else f"{r['win_rate']:.0f}"
                hd = "-" if r["avg_hold_days"] is None else f"{r['avg_hold_days']:.1f}"
                print(f"{strat:9s} {tf:3s} {bk:12s} {r['ret']:8.1f} {r['dd']:8.1f} {r['ratio']:7.2f} {r['trades']:4d} {wr:>5s} {hd:>7s} {r['time_in_mkt']:6.1f} {r['cost_pct']:6.2f} {r['bh_ret']:8.1f} {r['bh_dd']:7.1f}")
    print()
    for k, v in verdicts.items():
        print("VERDICT", k, v["verdict"], "pooled_beats", v["pooled_beats"], "baskets_beating", v["baskets_beating"], {b: x for b, x in v["beats_daily"].items()})
    print("SANITY max abs |sum pnl - (final eq - 1)| per run:", {k: f"{v:.2e}" for k, v in sanity.items()}, "overall max", f"{max(sanity.values()):.2e}")
    print("COVERAGE first/last bar per timeframe:")
    for tf in cover:
        fs = min(v["first"] for v in cover[tf].values())
        ls = max(v["last"] for v in cover[tf].values())
        short = {t: (v["first"][:10], v["bars"]) for t, v in cover[tf].items() if v["bars_before_window"] < 300 and tf == "D" or v["bars"] < 1500 and tf != "D"}
        print(" ", tf, fs, ls, "short/late:", short, "missing:", [t for t in ALL_TICKERS if t not in cover[tf]])


if __name__ == "__main__":
    mode = sys.argv[1] if len(sys.argv) > 1 else "run"
    if mode == "gate":
        gate()
    else:
        run_study()
