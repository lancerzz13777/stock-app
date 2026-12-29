"""Search of 2,816 simple day-trade rules on 10 years (run on the PC: python research/intraday_search.py).
Rules fixed BEFORE any result (29 Dec 2026):
- trade at the open, out at the close or at a stop; top 100 traded stocks known the evening before, price >= 100
- cost 0.211% a round trip (charges + slippage); shorts lose an extra 10% on a day locked at the upper circuit
- choose on 2016-10..2021 (TRAIN): net > 0 and t >= 3
- then 2022-24 (CHECK): net > 0 and t >= 2;  then 2025-26 (FINAL): net > 0
- report how many of all variants pass each step, and the t-stat luck alone gives for the best of N tries."""
import sys, os, pickle, itertools, math
sys.path.insert(0, "."); sys.path.insert(0, "research")
import numpy as np, pandas as pd
import intraday_10y as R
w = R.load()
o, h, l, c, v, prev = (w[k] for k in ("open", "high", "low", "close", "volume", "prev"))
C = 0.00211
y = lambda x: x.shift(1)
ret = c / prev - 1; gap = o / prev - 1
idx = (1 + ret.fillna(0)).cumprod()
turn = y((c * v).rolling(20, min_periods=15).mean())
ok = (turn.rank(axis=1, ascending=False) <= 100) & (y(c) >= 100) & (gap.abs() < 0.12) & o.notna() & c.notna()
mg = gap.where(ok).median(axis=1)
m5 = y(idx.where(ok).pct_change(5, fill_method=None).median(axis=1))  # market's last 5 days
vol = y(ret.rolling(20, min_periods=15).std())
feat = {
    "gap": gap, "gap vs market": gap.sub(mg, axis=0), "gap / its volatility": gap / vol,
    "yesterday": y(ret), "5 days": y(idx / idx.shift(5) - 1), "20 days": y(idx / idx.shift(20) - 1),
    "volatility": vol, "close in yesterday's range": y((c - l) / (h - l).replace(0, np.nan)),
    "yesterday's volume spike": y(v / v.rolling(20, min_periods=15).mean()),
    "near 52-week high": y(idx / idx.rolling(250, min_periods=200).max()),
    "yesterday's range": y((h - l) / c),
}
regime = {"any day": mg.notna(), "market gap < -0.5%": mg < -.005, "market gap -0.5..-0.2%": (mg >= -.005) & (mg < -.002),
          "market gap -0.2..+0.2%": mg.abs() <= .002, "market gap +0.2..+0.5%": (mg > .002) & (mg <= .005),
          "market gap > +0.5%": mg > .005, "market up 5 days": m5 > 0, "market down 5 days": m5 < 0}
locked = (c >= h * .9995) & ((ret * 100).round(1).isin([4.9, 5.0, 9.9, 10.0, 19.9, 20.0]))
lg, sh = c / o - 1, 1 - c / o
res = {}
for side, st in itertools.product(("long", "short"), (None, .02, .03, .05)):
    if side == "long":
        r = lg if st is None else lg.where(l / o - 1 > -st, -st)
    else:
        r = sh if st is None else sh.where(h / o - 1 < st, -st)
        r = r - .10 * locked
    res[(side, st)] = (r - C).astype("float32")
rows = []
for fn, f in feat.items():
    f = f.where(ok)
    for end in ("highest", "lowest"):
        rk = (f if end == "highest" else -f).rank(axis=1, ascending=False, method="first")
        for k in (3, 5):
            pick = rk <= k
            for (side, st), r in res.items():
                daily = r.where(pick).mean(axis=1)
                for rn, rm in regime.items():
                    rows.append((fn, end, k, side, st, rn, daily[rm.reindex(daily.index).fillna(False)]))
print("variants tried:", len(rows))
def stat(x, a, b):
    z = x.loc[a:b].dropna(); n = len(z)
    return (z.mean(), z.mean() / z.std() * math.sqrt(n) if n > 2 and z.std() > 0 else 0, n)
out = []
for fn, end, k, side, st, rn, d in rows:
    tr, ck, fi = stat(d, "2016", "2021-12-31"), stat(d, "2022", "2024-12-31"), stat(d, "2025", "2026-12-31")
    out.append(dict(rule=f"{side} {k} with {end} '{fn}', {rn}, stop {st or 'none'}", train=tr[0], t_tr=tr[1], n_tr=tr[2],
                    check=ck[0], t_ck=ck[1], n_ck=ck[2], final=fi[0], t_fi=fi[1], n_fi=fi[2]))
D = pd.DataFrame(out)
N = len(D)
print(f"luck alone: best of {N} tries reaches t about {math.sqrt(2*math.log(N)):.1f} with no edge at all")
s1 = D[(D.train > 0) & (D.t_tr >= 3) & (D.n_tr >= 60)]
s2 = s1[(s1.check > 0) & (s1.t_ck >= 2)]
s3 = s2[s2.final > 0]
print("pass TRAIN", len(s1), "| also CHECK", len(s2), "| also FINAL", len(s3))
pd.set_option("display.width", 250); pd.set_option("display.max_colwidth", 90)
f = lambda x: x.assign(train=(x.train*100).round(3), check=(x.check*100).round(3), final=(x.final*100).round(3)).round(1)
print(f(s2.sort_values("t_ck", ascending=False)).head(40).to_string(index=False))
pos = D[(D.train > 0) & (D.check > 0) & (D.final > 0) & (D.n_tr >= 60)]
print(f"\npositive in all three periods, whatever the t: {len(pos)} of {N}")
print(f(pos.assign(m=pos[["t_tr", "t_ck", "t_fi"]].min(axis=1)).sort_values("m", ascending=False)).head(15).drop(columns="m").to_string(index=False))
