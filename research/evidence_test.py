"""Four strategies with the best published evidence, tested once with rules fixed BEFORE seeing any result (1 Dec 2026).
A 70/15/15 Nifty/gold/liquid, rebalanced each March. B 30 least volatile stocks. C 30 best slow-momentum stocks (6+12
months, skipping the last month, per unit of volatility). B and C: half-yearly, top 200 by turnover, delisted included.
D dual momentum Nifty/gold/liquid, monthly. Signal at a close, traded at the next open; charges, slippage and tax paid.
Pass only if CAGR and Sharpe beat the Nifty after tax in BOTH halves, also at doubled slippage.
Run: python research/evidence_test.py
shortcut: dividends are left out of the stocks and of the Nifty alike; ETFs use Yahoo's adjusted prices vs NIFTYBEES."""
import sqlite3
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import yfinance as yf

ROOT = Path(__file__).resolve().parents[1]
STCG, LTCG, BUY, SELL, DP = .208, .13, .00119, .00104, 15.34


def simulate(targets, opens, closes, slip, capital=1e6):
    """targets: {signal day: {symbol: weight}}; traded at the next day's open. Returns (daily value after tax, turnover)."""
    lots, cash, realised, out, days = {}, capital, {"s": 0.0, "l": 0.0}, [], list(closes.index)
    orders = {days[days.index(d) + 1]: w for d, w in targets.items() if days.index(d) + 1 < len(days)}
    marks, first, turn = closes.ffill(), None, 0.0

    def held(s):
        return sum(n for n, *_ in lots.get(s, []))

    def sell(s, q, px, d):
        nonlocal cash, turn
        cash += q * px * (1 - slip - SELL) - DP
        turn += q * px
        while q > 1e-9 and lots.get(s):
            n, cost, when = lots[s][0]
            k = min(n, q)
            realised["l" if (d - when).days > 365 else "s"] += k * (px * (1 - slip - SELL) - cost)
            q -= k
            lots[s][0] = (n - k, cost, when)
            if n - k <= 1e-9:
                lots[s].pop(0)
        if not lots.get(s):
            lots.pop(s, None)

    def tax():
        nonlocal cash
        s, long = realised["s"], realised["l"]
        cash -= max(0, s) * STCG + max(0, long + min(0, s)) * LTCG
        realised["s"] = min(0.0, s + max(0, long))  # losses are carried forward
        realised["l"] = min(0.0, long)

    for i, d in enumerate(days):
        if d in orders:
            first = first or d
            o, fallback = opens.loc[d], marks.iloc[i - 1]
            price = {s: (o[s] if o[s] > 0 else fallback[s]) for s in {*lots, *orders[d]}}
            val = cash + sum(held(s) * price[s] for s in lots)
            want = {s: w * val * .995 for s, w in orders[d].items()}
            for s in list(lots):  # a stock that no longer trades is sold at its last price
                extra = held(s) - want.get(s, 0) / price[s]
                if extra * price[s] > 1:
                    sell(s, extra, price[s], d)
            for s, w in want.items():
                if not o[s] > 0:
                    continue
                q = min(w / o[s] - held(s), cash / (o[s] * (1 + slip + BUY)))
                if q * o[s] > 1:
                    lots.setdefault(s, []).append((q, o[s] * (1 + slip + BUY), d))
                    cash -= q * o[s] * (1 + slip + BUY)
        if i and d.month >= 4 and (days[i - 1].month < 4):
            tax()
        row = marks.iloc[i]
        out.append(cash + sum(held(s) * row[s] for s in lots))
    for s in list(lots):
        sell(s, held(s), marks.iloc[-1][s], days[-1])
    tax()
    out[-1] = cash
    v = pd.Series(out, index=days)
    v = v[v.index >= first]
    return v, turn / v.mean() / ((days[-1] - first).days / 365.25)


def stats(v):
    r = v.pct_change().dropna()
    y = (v.index[-1] - v.index[0]).days / 365.25
    return (v.iloc[-1] / v.iloc[0]) ** (1 / y) - 1, r.mean() / r.std() * 252 ** .5, (v / v.cummax() - 1).min()


def line(name, v, turn, bench):
    mid = v.index[len(v) // 2]
    a = [stats(v[p]) for p in (slice(None), slice(None, mid), slice(mid, None))]
    b = [stats(bench[p]) for p in (slice(None), slice(None, mid), slice(mid, None))]
    ok = all(a[i][0] > b[i][0] and a[i][1] > b[i][1] for i in (1, 2))
    x = (np.log(v).diff() - np.log(bench).diff()).dropna().resample("ME").sum()
    print(f"{name:34} " + " | ".join(f"{100 * p[0]:5.1f} vs {100 * q[0]:5.1f}%  Sh {p[1]:.2f}/{q[1]:.2f}" for p, q in zip(a, b))
          + f" | worst fall {100 * a[0][2]:.0f}/{100 * b[0][2]:.0f}% | turnover {turn * 100:.0f}%/yr"
          + f" | t {x.mean() / x.std() * len(x) ** .5:+.2f} | {'PASS' if ok else 'fail'}")


def ends(idx, months):
    s = pd.Series(idx, index=idx)
    return [g.iloc[-1] for (_, m), g in s.groupby([idx.year, idx.month]) if m in months and g.iloc[-1] != idx[-1]]


def zscore(s):
    return ((s - s.mean()) / s.std()).clip(-3, 3)


def main():
    con = sqlite3.connect(f"file:{ROOT.as_posix()}/data/market.db?mode=ro", uri=True)
    raw = {}
    for c in ("open", "close", "volume"):
        w = pd.read_sql_query(f"SELECT symbol, date, {c} FROM pit_prices", con).pivot(index="date", columns="symbol", values=c)
        w.index = pd.to_datetime(w.index)
        raw[c] = w
    value = raw["close"] * raw["volume"]
    jump = raw["open"].fillna(raw["close"]) / raw["close"].ffill().shift(1)
    ratio = jump.where((jump - 1).abs() > .4).clip(.02, 50).fillna(1.0)  # same rule as pit.adjust
    # 1:2 bonuses and the like (jumps under 40%): taken from Yahoo's split-adjusted history
    yh = pd.read_sql_query("SELECT symbol, date, close FROM prices", con).pivot(index="date", columns="symbol", values="close")
    yh.index = pd.to_datetime(yh.index)
    k = (yh.reindex(index=raw["close"].index, columns=raw["close"].columns) / raw["close"]).ffill()
    step = k.shift(1) / k  # below 1 on the day the share count grew
    small = step.where((jump - 1).abs().gt(.1) & (jump - 1).abs().le(.4) & (step - 1).abs().gt(.1) & (step / jump - 1).abs().lt(.12)).fillna(1.0)
    print("extra bonus adjustments found:", int((small != 1).sum().sum()))
    f = (ratio * small).iloc[::-1].cumprod().iloc[::-1].shift(-1).fillna(1.0)
    close, op = raw["close"] * f, raw["open"] * f
    idx = close.index
    nifty = pd.read_sql_query("SELECT date, open, close FROM prices WHERE symbol='^NSEI'", con, index_col="date")
    nifty.index = pd.to_datetime(nifty.index)
    nifty = nifty.reindex(idx).ffill()
    vol = np.log(close.where(close > 0)).diff().rolling(252, min_periods=240).std()
    ret = {n: close.shift(21) / close.shift(21 + n) - 1 for n in (126, 252)}
    medval, age = value.rolling(126, min_periods=100).median(), raw["close"].notna().cumsum()
    targets, held = {"B": {}, "C": {}, "U": {}}, {"B": [], "C": []}
    for d in [x for x in ends(idx, (6, 12)) if x >= pd.Timestamp("2017-12-01")]:
        ok = (age.loc[d] >= 274) & (raw["close"].loc[d] >= 20) & vol.loc[d].notna() & ret[252].loc[d].notna() & ret[126].loc[d].notna()
        u = medval.loc[d][ok].nlargest(200).index
        score = {"B": -vol.loc[d][u], "C": sum(zscore(ret[n].loc[d][u] / vol.loc[d][u]) for n in (126, 252))}
        for key, sc in score.items():
            order = list(sc.sort_values(ascending=False).index)
            keep = [s for s in held[key] if s in order[:45]]
            held[key] = (keep + [s for s in order if s not in keep])[:30]
            targets[key][d] = {s: 1 / 30 for s in held[key]}
        targets["U"][d] = {s: 1 / 200 for s in u}
    start = min(targets["B"])
    no, nc = nifty[["open"]].rename(columns={"open": "N"}), nifty[["close"]].rename(columns={"close": "N"})
    print("\nAfter charges, slippage and tax. Whole | first half | second half: yearly return strategy vs Nifty, Sharpe")
    for mult in (1, 2):
        bench, _ = simulate({start: {"N": 1}}, no, nc, .0005 * mult)
        print(f"slippage x{mult}, {bench.index[0].date()} to {bench.index[-1].date()}")
        for key, name in (("B", "B low volatility 30"), ("C", "C slow momentum 30"), ("U", "(equal-weight top 200, reference)")):
            v, t = simulate(targets[key], op, close, .001 * mult)
            line(name, v, t, bench)
    e = yf.download(["NIFTYBEES.NS", "GOLDBEES.NS"], start="2016-10-01", auto_adjust=True, progress=False)
    eo, ec = e["Open"].ffill(), e["Close"].ffill()
    for x in (eo, ec):
        x.columns = [c.replace(".NS", "") for c in x.columns]
        x["LIQ"] = 1000 * 1.055 ** ((x.index - x.index[0]).days / 365.25)  # shortcut: 5.5%/yr, Yahoo lacks its daily units
    eo, ec = eo.dropna(), ec.dropna()
    for col in ("NIFTYBEES", "GOLDBEES"):  # Yahoo's split history is broken (a 99x "gain" in a day): rescale at each jump
        raw_move = ec[col] / ec[col].shift(1)
        fix = (1 / raw_move.where((raw_move - 1).abs() > .3)).fillna(1.0).cumprod()
        ec[col], eo[col] = ec[col] * fix, eo[col] * fix
    print("biggest one-day ETF moves:", ec.pct_change().abs().max().round(3).to_dict())
    months = ends(ec.index, range(1, 13))
    mix = {d: {"NIFTYBEES": .7, "GOLDBEES": .15, "LIQ": .15} for d in months if d.month == 3}
    dual, prev = {}, None
    for d in months:
        i = ec.index.get_loc(d)
        if i < 252:
            continue
        r = ec.iloc[i] / ec.iloc[i - 252] - 1
        w = "LIQ" if r["NIFTYBEES"] <= r["LIQ"] else ("NIFTYBEES" if r["NIFTYBEES"] >= r["GOLDBEES"] else "GOLDBEES")
        if w != prev:
            dual[d], prev = {w: 1}, w
    for mult in (1, 2):
        print(f"ETFs, slippage x{mult}")
        for name, t_ in (("A fixed mix 70/15/15", mix), ("D dual momentum", dual)):
            v, t = simulate(t_, eo, ec, .0005 * mult)
            bench, _ = simulate({min(t_): {"NIFTYBEES": 1}}, eo, ec, .0005 * mult)
            line(name, v, t, bench)


if __name__ == "__main__":
    ix = pd.date_range("2020-01-01", periods=420)  # self-check: 10 lakh doubles within a year, sold after it: ~13% tax
    c = pd.DataFrame({"X": np.r_[np.full(10, 100.0), np.full(410, 200.0)]}, index=ix)
    v_, _ = simulate({ix[0]: {"X": 1}}, c, c, 0.0)
    assert 1.84e6 < v_.iloc[-1] < 1.87e6, v_.iloc[-1]
    main()
