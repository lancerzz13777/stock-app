"""Does ANY simple day-trade rule beat its costs? Buy at the open, sell at the close, long only, 3 stocks a day.
Ten years of NSE files incl. delisted stocks (pit_prices), only the 100 most-traded stocks known the evening before.
The rules were fixed before any result. Pick on 2016-2021; 2022-24 and 2025-26 are only for checking.
Run on the PC: python research/intraday_10y.py
"""
import sqlite3
import sys

import numpy as np
import pandas as pd

sys.path.insert(0, ".")
from screener import intraday
from screener.agents import SLIPPAGE
from screener.config import load_config

PERIODS = {"2016-21": ("2016", "2021-12-31"), "2022-24": ("2022", "2024-12-31"), "2025-26": ("2025", "2026-12-31")}


def load():
    con = sqlite3.connect("file:data/market.db?mode=ro", uri=True)
    d = pd.read_sql_query("SELECT symbol, date, open, high, low, close, volume, prev FROM pit_prices "
                          "WHERE volume * close > 2e7 AND open > 0 AND prev > 0", con)
    keep = (d.assign(to=d.close * d.volume).groupby("symbol")["to"].max().nlargest(1200)).index
    d = d[d.symbol.isin(keep)]
    return {c: d.pivot(index="date", columns="symbol", values=c).astype("float32")
            for c in ("open", "high", "low", "close", "volume", "prev")}


def main():
    cfg = load_config()
    w = load()
    o, h, l, c, v, prev = (w[k] for k in ("open", "high", "low", "close", "volume", "prev"))
    ret = c / prev - 1
    gap = o / prev - 1
    idx = (1 + ret.fillna(0)).cumprod()  # split-safe price line, from each day's own previous close
    y = lambda x: x.shift(1)             # known the evening before
    turn = y((c * v).rolling(20, min_periods=15).mean())
    ok = (turn.rank(axis=1, ascending=False) <= 100) & (y(c) >= 100) & (gap.abs() < 0.12)
    day = (c / o - 1).where(ok)          # what a buyer at the open earns by the close
    r1, r5, r20 = y(ret), y(idx / idx.shift(5) - 1), y(idx / idx.shift(20) - 1)
    vol = y(ret.rolling(20, min_periods=15).std())
    loc = y((c - l) / (h - l).replace(0, np.nan))
    high = y(idx / idx.rolling(250, min_periods=200).max())
    spike = y(v / v.rolling(20, min_periods=15).mean())
    mgap = gap.where(ok).median(axis=1)
    rel = gap.sub(mgap, axis=0)
    down, up = mgap < -0.003, mgap > 0.003
    rules = {  # name: (score, highest first; extra condition on the day)
        "gap up most": (gap, None), "gap down most": (-gap, None),
        "gap up vs market": (rel, None), "gap down vs market": (-rel, None),
        "gap down, market gaps down": (-gap, down), "gap up, market gaps up": (gap, up),
        "gap up 0.5-2% on yesterday's volume spike": (spike.where((gap > .005) & (gap < .02)), None),
        "gap down 1-4% in a 20-day riser": (r20.where((gap < -.01) & (gap > -.04)), None),
        "yesterday's biggest winners": (r1, None), "yesterday's biggest losers": (-r1, None),
        "5-day losers": (-r5, None), "5-day winners": (r5, None), "20-day winners": (r20, None),
        "20-day losers": (-r20, None), "nearest 52-week high": (high, None), "calmest stocks": (-vol, None),
        "wildest stocks": (vol, None), "closed at day's high": (loc, None), "closed at day's low": (-loc, None),
        "yesterday's volume spike": (spike, None),
    }
    size = 3300
    cost = -intraday.pnl("LONG", 100.0, 100.0, size // 100, cfg["charges_intraday"]) / size + 2 * SLIPPAGE
    print(f"stocks {c.shape[1]}, days {c.index[0]} to {c.index[-1]}, cost of a round trip {cost:.3%}")
    print(f"{'average stock, before costs':44}" + "".join(
        f"{day.loc[a:b].mean(axis=1).mean():+9.3%}       " for a, b in PERIODS.values()))
    print(f"{'rule (net per trade, t)':44}" + "".join(f"{p:>16}" for p in PERIODS))
    for name, (score, cond) in rules.items():
        s = score.where(ok & day.notna())
        if cond is not None:
            s = s[cond.reindex(s.index)]
        net = day.reindex(s.index).where(s.rank(axis=1, ascending=False, method="first") <= 3).mean(axis=1) - cost
        cells = []
        for a, b in PERIODS.values():
            x = net.loc[a:b].dropna()
            cells.append(f"{x.mean():+8.3%} ({x.mean() / x.std() * len(x) ** .5:+4.1f})")
        print(f"{name:44}" + "".join(f"{x:>16}" for x in cells))


if __name__ == "__main__":
    main()
