"""TRADING AGENTS: robot day-traders on a PAPER account of Rs 10,000 a week (config agents.week).

Each agent watches the 100 most-traded NSE stocks on 5-minute candles and follows one strategy.
It buys only with its own day's money (no leverage, never more), uses a stop-loss on every trade
and closes everything by 3:10 PM. The next day starts again from the same amount. P&L is after intraday charges.

The same code runs on past candles (a backtest) and on live candles (the day's trading). Live, every trade is
saved the moment it is made, with its stop and target; each cycle carries on from the saved trades and may buy
only on candles it has not seen before, so a restart, an internet drop or revised candles can't rewrite the day.
Paper only: nothing here can place a real order.
"""
import json
import math
import time
from dataclasses import dataclass
from datetime import datetime, time as dtime, timedelta

import pandas as pd

from . import intraday, ui
from .db import get_state, set_state
from .intraday import IST

SLIPPAGE = 0.0005       # 0.05%: we pay a little worse than the candle close on every fill
SQUARE_OFF = dtime(15, 10)  # the 3:10 candle: F&O stocks stop normal trading at 3:15 (closing auction, since Aug 2026)
AUCTION = dtime(15, 15)
RECORD_FROM = "2026-11-30"  # live trades before this day were recorded unreliably: shown, but not counted or learned from
MAX_AGE = timedelta(minutes=12)  # a buy needs the newest candle, closed at most 7 minutes ago

SCHEMA = """
CREATE TABLE IF NOT EXISTS agent_trades (
    day TEXT, agent TEXT, symbol TEXT, qty INTEGER, entry REAL, entry_time TEXT,
    exit REAL, exit_time TEXT, reason TEXT, pnl REAL, mode TEXT,
    PRIMARY KEY (day, agent, symbol, entry_time, mode)
);
"""


@dataclass
class Agent:
    key: str
    name: str
    idea: str
    tested: str          # what testing backs it, said plainly
    per_trade: float     # Rs per trade
    max_trades: int
    start: dtime
    end: dtime           # no new trades after this
    cap: float = 10_000  # Rs it may have in trades at once: its whole day's money


AGENTS = [  # trading now
    # 3 trades x 3% stop = about the week's Rs 300 loss limit
    Agent("gap", "Gap Bot", "Only on mornings the whole market opens 0.3%+ lower (about 25 a year): buys the 3 stocks that "
          "opened down the most; stop 3%, out by 3:10",
          "the only one of 20 rules up in all three parts of 10 years after costs; not proven", 3_200, 3,
          dtime(9, 30), dtime(10, 0), 9_600),
]
RETIRED = [  # kept so their past trades still show
    # 29 Dec 2026: an average NSE stock falls 0.12% from open to close and a round trip costs 0.21%, so buying every
    # day starts 0.33% behind. All 2,720 breakouts in 106 days: -0.06% each before charges (t -2.3). See DECISIONS.md.
    Agent("breakout", "Breakout Bot", "Buys a break above the 9:15-9:30 range on strong volume, above VWAP; lets winners run with a 2% trailing stop",
          "retired 29 Dec 2026: no edge once tested on the stocks known that day", 3_300, 3, dtime(9, 30), dtime(13, 30), 6_600),
    Agent("quant", "Quant Bot", "At 9:30 buys the quant engine's top picks that trade above VWAP; stop 1.5%, out by 3:10",
          "retired 29 Dec 2026: its monthly score has no edge within a day", 1_500, 2, dtime(9, 30), dtime(10, 0), 3_000),
    Agent("bounce", "Bounce Bot", "Buys a stock down 2%+ today and 1% under VWAP when a strong green candle appears; "
          "target = back to VWAP", "retired 23 Nov 2026: lost in its backtest", 3300, 3, dtime(10, 0), dtime(14, 0)),
    Agent("rider", "Trend Rider", "Buys a stock up 1.5-6% making new day highs on strong volume; "
          "trailing stop 1% below its best price", "retired 23 Nov 2026: lost in its backtest", 3300, 3, dtime(10, 0), dtime(13, 0)),
]
BY_KEY = {a.key: a for a in AGENTS + RETIRED}


def ensure(con):
    con.executescript(SCHEMA)
    if "context" not in [r[1] for r in con.execute("PRAGMA table_info(agent_trades)")]:
        con.execute("ALTER TABLE agent_trades ADD COLUMN context TEXT")  # the conditions at entry, for learning
    for col in ("stop", "target", "trail"):  # so an open trade can be carried on after a restart
        if col not in [r[1] for r in con.execute("PRAGMA table_info(agent_trades)")]:
            con.execute(f"ALTER TABLE agent_trades ADD COLUMN {col} REAL")


# ---------------------------------------------------------------- learning from losses
# Every trade records the conditions when it was bought. Each evening the agent looks for a condition under which
# it keeps losing; if that pattern holds in BOTH the older and the newer half of its trades (so it isn't one bad
# week), it stops buying under that condition. Its trade size also follows its record: steady losses shrink it.
FEATURES = {"time": "time of day", "market": "the market", "move": "the stock's move today", "volume": "volume"}


def context(r: pd.Series, t, breadth: float) -> dict:
    """The conditions at the moment of buying, in buckets a person can read."""
    hm = t.hour * 60 + t.minute
    chg = r["chg"] * 100
    return {"time": "9:30-10:30" if hm < 630 else "10:30-12:00" if hm < 720 else "after 12:00",
            "market": "market up" if breadth >= 0.55 else "market down" if breadth <= 0.45 else "market flat",
            "move": "down 2%+" if chg <= -2 else "down 0-2%" if chg < 0 else "up 0-2%" if chg < 2 else "up 2%+",
            "volume": "volume 2x+ normal" if r["volume"] >= 2 * r["vol_avg"] else "volume below 2x"}


def _t(x: pd.Series) -> float:
    return x.mean() / x.std() * math.sqrt(len(x)) if len(x) > 2 and x.std() > 0 else 0.0


def learn(con, today: str, lookback_days: int = 90) -> dict:
    """Lessons per agent from its trades before `today` (backtest, plus live from RECORD_FROM on): trade size,
    conditions to avoid, and plain-English reasons for its losses. The size only shrinks: never above its limit."""
    ensure(con)
    since = (pd.Timestamp(today) - pd.Timedelta(days=lookback_days)).date().isoformat()
    df = pd.read_sql_query("SELECT day, agent, reason, pnl, context FROM agent_trades WHERE pnl IS NOT NULL "
                           "AND day >= ? AND day < ? AND (mode='live') = (day >= ?)", con,  # backtest before, live after: no day twice
                           params=(since, today, RECORD_FROM))
    out = {"made": today}
    for a in AGENTS:
        g = df[df["agent"] == a.key]
        les = {"size": 1.0, "avoid": [], "why": [], "trades": len(g)}
        out[a.key] = les
        if len(g) < 10:
            les["why"].append(f"Only {len(g)} trades so far: too few to learn from yet (needs 10).")
            continue
        les["size"] = round(min(1.0, max(0.25, 1 + _t(g["pnl"]) / 4)), 2)  # steady losers shrink to 25%
        losers = g[g["pnl"] < 0]
        if len(losers):
            top = losers["reason"].value_counts()
            les["why"].append(f"{len(losers)} of {len(g)} trades lost; most losses ended by '{top.index[0]}' "
                              f"({top.iloc[0] / len(losers):.0%} of them).")
        ctx = g[g["context"].notna() & (g["context"] != "null")]
        if len(ctx) >= 16:
            c = pd.DataFrame([json.loads(x) for x in ctx["context"]], index=ctx.index)
            mid = ctx["day"].sort_values().iloc[len(ctx) // 2]
            found = []
            for f in FEATURES:
                for bucket, idx in c.groupby(f).groups.items():
                    sub = ctx.loc[idx]
                    old, new = sub[sub["day"] < mid]["pnl"], sub[sub["day"] >= mid]["pnl"]
                    if (len(sub) >= 8 and len(old) >= 4 and len(new) >= 4 and old.mean() < 0 and new.mean() < 0
                            and _t(sub["pnl"]) <= -1.5):
                        found.append((sub["pnl"].mean(), f, bucket, len(sub), (sub["pnl"] > 0).mean()))
            for avg, f, bucket, n, win in sorted(found)[:2]:  # at most 2 rules, the worst first
                les["avoid"].append([f, bucket])
                les["why"].append(f"Loses when {FEATURES[f]} is '{bucket}' ({n} trades, {win:.0%} won, "
                                  f"₹{avg:+,.0f} a trade, in older AND newer trades), so it now skips those.")
        if les["size"] < 1:
            les["why"].append(f"Its record is negative overall, so its trade size is cut to {les['size']:.0%}.")
    return out


def loss_note(con, key: str, t: dict) -> str:
    """For a losing trade: the conditions when it was bought, and how the agent's trades did under the worst of them.
    Only explains; avoiding a condition is learn()'s job (it must lose in older AND newer trades first)."""
    ctx = t.get("context")
    ctx = json.loads(ctx) if isinstance(ctx, str) else ctx
    if not ctx or t.get("pnl") is None or t["pnl"] >= 0:
        return ""
    try:  # only words: a failure here must never undo a trading step
        df = pd.read_sql_query("SELECT pnl, context FROM agent_trades WHERE agent=? AND pnl IS NOT NULL AND context IS NOT NULL "
                               "AND context != 'null' AND (mode='live') = (day >= ?)", con, params=(key, RECORD_FROM))
        past = [json.loads(x) for x in df["context"]]
    except Exception:
        return ""
    worst = None
    for f, bucket in ctx.items():
        p = df["pnl"][[x.get(f) == bucket for x in past]]
        if len(p) >= 5 and (worst is None or p.mean() < worst[0]):
            worst = (p.mean(), bucket, len(p), (p > 0).mean())
    note = "\n   Bought when: " + ", ".join(ctx[f] for f in FEATURES if f in ctx)
    if worst and worst[0] < 0:
        return note + (f"\n   Weak spot: '{worst[1]}' ({worst[2]} trades, {worst[3]:.0%} won, ₹{worst[0]:+,.0f} a trade). "
                       "It is skipped once it loses in older AND newer trades.")
    return note + "\n   Trades under these conditions made money on average: no pattern, likely chance."


def lessons_for(con, day: str) -> dict:
    """The lessons in force on `day` (made for this day or earlier, so a replay of today never changes)."""
    q = json.loads(get_state(con, "agents_lessons") or "null")
    return q if q and q["made"] <= day else {}


# ---------------------------------------------------------------- the strategies
def prepare(bars: dict[str, pd.DataFrame], day) -> dict[str, pd.DataFrame]:
    """Today's candles per stock with the columns the agents read. bars hold yesterday too (for volume/close)."""
    out = {}
    for s, df in bars.items():
        df = intraday.add_columns(df)
        before = df[df.index.date < day]
        today = df[df.index.date == day].copy()
        if before.empty or len(today) < 4:
            continue
        today["chg"] = today["close"] / before["close"].iloc[-1] - 1
        first = today[today.index.time < dtime(9, 30)]  # by the clock: a missing candle must not shift the range
        if first.empty:
            continue
        today["or_high"] = first["high"].max()
        today["or_low"] = first["low"].min()
        today["day_high"] = today["high"].cummax()
        today["day_low"] = today["low"].cummin()
        today["strong"] = today["volume"] >= 1.5 * today["vol_avg"]
        today["prev_close"] = today["close"].shift(1)
        opened = today.index[0].time() == dtime(9, 15)
        today["gap"] = today["open"].iloc[0] / before["close"].iloc[-1] - 1 if opened else float("nan")
        out[s] = today
    market = pd.Series({s: df["gap"].iloc[0] for s, df in out.items()}, dtype=float).median()
    for df in out.values():
        df["market_gap"] = market
    return out


def _bounded(entry, dist, lo, hi):
    return min(max(dist, entry * lo), entry * hi)


def wants(agent: Agent, r: pd.Series, picks: set) -> dict | None:
    """Entry plan if this agent buys on this (closed) candle: {stop, target or None, trail or None}."""
    c = r["close"]
    if agent.key == "breakout":
        if r["strong"] and c > r["or_high"] >= r["prev_close"] and c > r["vwap"]:
            # stop up to 2% (was 1%): on 94 days of 5-min bars the 1% stop was cut short too often.
            risk = _bounded(c, c - r["or_low"], 0.003, 0.02)
            return {"stop": c - risk, "target": c + 4 * risk, "trail": 0.02}
    elif agent.key == "bounce":
        if r["chg"] <= -0.02 and c < r["vwap"] * 0.99 and c > r["open"] and r["volume"] >= 1.2 * r["vol_avg"]:
            risk = _bounded(c, c - r["day_low"] * 0.997, 0.005, 0.015)
            return {"stop": c - risk, "target": r["vwap"], "trail": None}
    elif agent.key == "rider":
        if 0.015 <= r["chg"] <= 0.06 and r["strong"] and c > r["vwap"] and c >= r["day_high"] * 0.998:
            return {"stop": c * 0.99, "target": None, "trail": 0.01}
    elif agent.key == "quant":
        if r.name in picks and c > r["vwap"]:
            return {"stop": c * 0.985, "target": None, "trail": None}
    elif agent.key == "gap":
        if r["market_gap"] < -0.003 and -0.12 < r["gap"] < 0:  # beyond 12%: a split or real news, not a scare
            return {"stop": c * 0.97, "target": None, "trail": None}
    return None


def run_day(agent: Agent, day_bars: dict[str, pd.DataFrame], picks: set, cfg: dict, lessons: dict | None = None,
            book: list[dict] = (), can_buy=lambda s, t: True, can_sell=lambda s, t: True) -> list[dict]:
    """Plays one agent through one day of closed candles. Returns its trades (open ones have exit None).
    lessons: this agent's {size, avoid} from learn(); None = the plain rules (the backtest uses those).
    book: trades already made today, carried on from. can_buy(symbol, candle time): which candles may still be bought; can_sell: which may still end a trade."""
    size = min(1.0, (lessons or {}).get("size", 1.0))  # per_trade is a limit
    avoid = {tuple(x) for x in (lessons or {}).get("avoid", [])}
    c = cfg["charges_intraday"]
    times = sorted({t for df in day_bars.values() for t in df.index})
    open_ = {t["symbol"]: dict(t) for t in book if t["exit"] is None}
    done = [t for t in book if t["exit"] is not None]
    cash = agent.cap + sum(t["pnl"] for t in done) - sum(t["qty"] * t["entry"] for t in open_.values())
    rows = {s: df.assign(symbol=s) for s, df in day_bars.items()}
    # share of stocks up on the day at each candle: "the market"
    breadth = pd.DataFrame({s: df["chg"] > 0 for s, df in day_bars.items()}).mean(axis=1) if day_bars else pd.Series(dtype=float)

    def close(s, price, why, t):
        p = open_.pop(s)
        price = price * (1 - SLIPPAGE)
        pnl = intraday.pnl("LONG", p["entry"], price, p["qty"], c)
        done.append({**p, "exit": round(price, 2), "exit_time": t.strftime("%H:%M"), "reason": why, "pnl": round(pnl, 2)})
        return p["qty"] * p["entry"] + pnl

    for t in times:
        # 1) exits on this candle for positions bought earlier
        for s in list(open_):
            df = rows.get(s)  # None: no candles for a held stock this time, it waits
            if df is None or t not in df.index:
                continue
            b, p = df.loc[t], open_[s]
            if t.strftime("%H:%M") <= p["entry_time"] or not can_sell(s, t):
                continue
            if t.time() >= SQUARE_OFF:
                # never an auction price: without a 3:10 candle, out at the last normal price
                cash += close(s, b["open"] if t.time() < AUCTION else df[df.index < t]["close"].iloc[-1], "closed 3:10", t)
            elif b["open"] <= p["stop"]:
                cash += close(s, b["open"], "stop (gap)", t)
            elif b["low"] <= p["stop"]:
                cash += close(s, p["stop"], "stop", t)
            elif p.get("target") and b["high"] >= p["target"]:
                cash += close(s, p["target"], "target", t)
            elif p.get("trail"):
                p["stop"] = max(p["stop"], b["high"] * (1 - p["trail"]))
        # 2) entries on this candle's close
        if not (agent.start <= t.time() <= agent.end) or len(done) + len(open_) >= agent.max_trades:
            continue
        cands = []
        for s, df in rows.items():
            if s in open_ or t not in df.index or any(d["symbol"] == s for d in done) or not can_buy(s, t):
                continue
            r = df.loc[t].copy()
            r.name = s
            plan = wants(agent, r, picks)
            if plan:
                plan["context"] = context(r, t, breadth.get(t, 0.5))
                if any((f, b) in avoid for f, b in plan["context"].items()):
                    continue  # a condition this agent has learned it loses in
                rank = {"breakout": r["volume"] / r["vol_avg"], "gap": -r["gap"]}.get(agent.key, abs(r["chg"]))
                cands.append((rank, s, r, plan))
        for _, s, r, plan in sorted(cands, key=lambda x: (x[1] in picks, x[0]), reverse=True):  # quant picks first
            if len(done) + len(open_) >= agent.max_trades:
                break
            entry = r["close"] * (1 + SLIPPAGE)
            budget = min(agent.per_trade * size, cash)
            qty = math.floor(budget / entry)
            if qty < 1 or qty * entry < agent.per_trade * size * 0.5:
                continue  # skip a leftover-cash trade too small to beat its charges
            cash -= qty * entry
            open_[s] = {"symbol": s, "qty": qty, "entry": round(entry, 2), "entry_time": t.strftime("%H:%M"),
                        "stop": round(plan["stop"], 2), "target": round(plan["target"], 2) if plan["target"] else None,
                        "trail": plan["trail"], "context": plan["context"]}
    return done + [{**p, "exit": None, "exit_time": None, "reason": "open", "pnl": None} for p in open_.values()]


# ---------------------------------------------------------------- results
_COLS = ("day", "agent", "symbol", "qty", "entry", "entry_time", "exit", "exit_time", "reason", "pnl", "mode", "context",
         "stop", "target", "trail")  # trail: each 5-minute cycle replays the day, so the trailing stop is rebuilt from it


def _insert(con, day: str, agent: str, trades: list[dict], mode: str) -> None:
    con.executemany(f"INSERT OR REPLACE INTO agent_trades ({', '.join(_COLS)}) VALUES ({', '.join('?' * len(_COLS))})",
                    [(day, agent, *(t[c] for c in _COLS[2:10]), mode, json.dumps(t.get("context")), t.get("stop"),
                      t.get("target"), t.get("trail")) for t in trades])


def save(con, day: str, agent: str, trades: list[dict], mode: str) -> None:
    """Replaces a whole day. For backtests only: live trades are never deleted (see trade_live)."""
    ensure(con)
    con.execute("DELETE FROM agent_trades WHERE day=? AND agent=? AND mode=?", (day, agent, mode))
    _insert(con, day, agent, trades, mode)
    con.commit()


def book(con, day: str, agent: str) -> list[dict]:
    """The live trades recorded so far on `day`, as run_day carries them on."""
    cols = [c for c in _COLS if c not in ("day", "agent", "mode")]
    rows = [dict(zip(cols, r)) for r in con.execute(
        f"SELECT {', '.join(cols)} FROM agent_trades WHERE mode='live' AND day=? AND agent=? ORDER BY entry_time",
        (day, agent))]
    for t in rows:
        t["context"] = json.loads(t["context"] or "null")
        t["stop"] = t["stop"] or 0.0  # rows from before stops were saved: only the 3:10 exit applies
    return rows


def trade_live(con, day: str, a: Agent, today: dict, picks: set, cfg: dict, lessons: dict | None, can_buy,
               can_sell=lambda s, t: True) -> list[dict]:
    """One step of the day: carries on from the recorded trades and records what changed. A recorded trade is never
    deleted and a closed one is never touched. Returns the trades that opened or closed in this step."""
    before = book(con, day, a.key)
    was = {(t["symbol"], t["entry_time"]): t["exit"] for t in before}
    after = run_day(a, today, picks, cfg, lessons, before, can_buy, can_sell)
    changed = [t for t in after if was.get((t["symbol"], t["entry_time"]), "new") != t["exit"]]
    _insert(con, day, a.key, changed, "live")
    return changed


def settle(con, cfg: dict, now: datetime) -> list[dict]:
    """After the close: finishes every live trade still open (today's or an earlier day's) on that day's real candles.
    A trade whose candles can't be had stays open and is tried again; it is never closed at a made-up price.
    Returns the trades that closed."""
    from . import live
    ensure(con)
    naive = now.replace(tzinfo=None)
    ends = naive.date().isoformat() if naive.time() >= dtime(15, 30) else (naive.date() - timedelta(days=1)).isoformat()
    todo = con.execute("SELECT DISTINCT day, agent FROM agent_trades WHERE mode='live' AND exit IS NULL AND day <= ?",
                       (ends,)).fetchall()
    if not todo:
        return []
    symbols = sorted({r[0] for r in con.execute("SELECT symbol FROM agent_trades WHERE mode='live' AND exit IS NULL")})
    try:
        intraday.save_bars(con, live.candles(symbols, cfg, days=5))
    except Exception as e:
        ui.warn(f"Agents: no fresh candles to settle with ({type(e).__name__}); using the stored ones")
    bars, out = intraday.load_bars(con, symbols, since=min(d for d, _ in todo)), []
    for day, key in todo:
        today = {s: df[df.index.date == pd.Timestamp(day).date()] for s, df in bars.items()}
        today = {s: df.assign(chg=0.0) for s, df in today.items() if len(df) and df.index[-1].time() >= dtime(15, 5)}
        before, seen = book(con, day, key), json.loads(get_state(con, f"agents_seen:{day}") or "{}")
        for t in run_day(BY_KEY[key], today, set(), cfg, None, before, lambda s, at: False,
                         lambda s, at: at.strftime("%H:%M") > seen.get(s, "")):
            if t["symbol"] not in today or all(b["exit"] is not None for b in before if b["symbol"] == t["symbol"]):
                continue
            if t["exit"] is None:  # no candle from 3:10 on: out at the last price before it
                last = today[t["symbol"]].iloc[-1]["close"] * (1 - SLIPPAGE)
                t = {**t, "exit": round(last, 2), "exit_time": "15:10", "reason": "closed 3:10",
                     "pnl": round(intraday.pnl("LONG", t["entry"], last, t["qty"], cfg["charges_intraday"]), 2)}
            _insert(con, day, key, [t], "live")
            out.append({**t, "agent": key, "day": day})
    con.commit()
    return out


def leaderboard(con, mode: str, day: str | None = None) -> pd.DataFrame:
    """day=None: every day (live: every day from RECORD_FROM, the older records can't be trusted)."""
    ensure(con)
    since = RECORD_FROM if mode == "live" else ""
    q = "SELECT * FROM agent_trades WHERE mode=? AND pnl IS NOT NULL AND " + ("day=?" if day else "day>=?")
    df = pd.read_sql_query(q, con, params=(mode, day or since))
    rows = []
    for a in AGENTS + [r for r in RETIRED if (df["agent"] == r.key).any()]:
        g = df[df["agent"] == a.key]
        days = g.groupby("day")["pnl"].sum()
        rows.append({"agent": a.name, "key": a.key, "pnl": g["pnl"].sum(), "trades": len(g),
                     "win_rate": (g["pnl"] > 0).mean() * 100 if len(g) else float("nan"),
                     "days": len(days), "green_days": int((days > 0).sum()),
                     "best_day": days.max() if len(days) else float("nan"),
                     "worst_day": days.min() if len(days) else float("nan")})
    return pd.DataFrame(rows).sort_values("pnl", ascending=False)


# ---------------------------------------------------------------- backtest on stored candles
def backtest(con, cfg: dict, refresh: bool = True) -> pd.DataFrame:
    """Every agent except Quant (its picks are today's, so the past would be cheating) on ~60 past days."""
    symbols = intraday.liquid_universe(con, cfg)
    if refresh:
        with ui.console.status("[cyan]Downloading ~60 days of 5-minute candles (free, Yahoo)..."):
            intraday.save_bars(con, intraday.fetch_bars(symbols, cfg, period=f"{cfg['intraday']['backtest_days']}d"))
    since = (pd.Timestamp.now() - pd.Timedelta(days=130)).date().isoformat()  # ~85 trading days; the table keeps growing
    liquid = intraday.liquid_by_day(con, cfg, since)
    bars = intraday.load_bars(con, sorted(set().union(*liquid.values())), since=since)
    days = sorted({d for df in bars.values() for d in df.index.date})
    ensure(con)
    con.execute("DELETE FROM agent_trades WHERE mode='backtest'")
    for i, day in enumerate(days[1:], 1):
        window = {s: df[(df.index.date == days[i - 1]) | (df.index.date == day)] for s, df in bars.items()
                  if s in liquid.get(day.isoformat(), ())}  # only what was on the list that morning
        today = prepare(window, day)
        for a in AGENTS:
            if a.key != "quant":
                save(con, day.isoformat(), a.key, [t for t in run_day(a, today, set(), cfg) if t["pnl"] is not None],
                     "backtest")
    return leaderboard(con, "backtest")


# ---------------------------------------------------------------- live (paper) trading
def _msg_trade(a: Agent, t: dict, opened: bool) -> str:
    if opened:
        tgt = f", target ₹{t['target']:,.2f}" if t.get("target") else ""
        return (f"🤖 <b>{a.name}</b> bought {t['qty']} <b>{t['symbol']}</b> @ ₹{t['entry']:,.2f} ({t['entry_time']}) "
                f"- stop ₹{t['stop']:,.2f}{tgt}")
    icon = "✅" if t["pnl"] > 0 else "❌"
    return (f"{icon} <b>{a.name}</b> sold {t['symbol']} @ ₹{t['exit']:,.2f} ({t['exit_time']}, {t['reason']}): "
            f"<b>₹{t['pnl']:+,.2f}</b> after charges")


def week(con, cfg: dict, day: str) -> dict | None:
    """This week's pot (config agents.week, from 10 Dec 2026): its 7 days, money made or lost in it by closed trades,
    and whether buying stopped ("down": loss limit reached, "up": profit locked). None before it starts."""
    w = (cfg.get("agents") or {}).get("week")
    if not w or day < str(w["start"]):
        return None
    s0 = pd.Timestamp(str(w["start"]))
    start = s0 + pd.Timedelta(days=7 * ((pd.Timestamp(day) - s0).days // 7))
    start, end = start.date().isoformat(), (start + pd.Timedelta(days=6)).date().isoformat()
    pnl = con.execute("SELECT COALESCE(SUM(pnl), 0) FROM agent_trades WHERE mode='live' AND day BETWEEN ? AND ?",
                      (start, end)).fetchone()[0]
    stop = "down" if pnl <= -w["stop_loss"] else "up" if pnl >= w["lock_profit"] else None
    return {"start": start, "end": end, "money": w["money"], "pnl": pnl, "stop": stop,
            "stop_loss": w["stop_loss"], "lock_profit": w["lock_profit"]}


def week_line(wk: dict) -> str:
    state = {"up": "🔒 profit locked, no new trades until next week", "down": "🛑 loss limit hit, no new trades until next week",
             None: f"buying stops at −₹{wk['stop_loss']:,} or +₹{wk['lock_profit']:,}"}[wk["stop"]]
    return (f"💰 <b>Week pot</b> {wk['start'][5:]}–{wk['end'][5:]}: ₹{wk['money']:,} → <b>₹{wk['money'] + wk['pnl']:,.0f}</b> "
            f"(₹{wk['pnl']:+,.2f}) · {state}")


def board_text(con, day: str, cfg: dict | None = None) -> str:
    lb = leaderboard(con, "live", day)
    lines = [f"🏁 <b>Agents' paper results {day}</b> (paper, after charges)"]
    if not lb["trades"].sum():
        lines.append("No trade today. Gap Bot only buys on mornings the whole market opens 0.3%+ lower, "
                     "about 25 days a year: on other days buying costs more than it earns.")
    for i, r in enumerate(lb.itertuples(), 1):
        lines.append(f"{i}. {r.agent}: <b>₹{r.pnl:+,.2f}</b> ({r.trades} trades"
                     + (f", {r.win_rate:.0f}% won)" if r.trades else ")"))
    tot = leaderboard(con, "live")
    if tot["days"].max() > 1:
        lines.append(f"\nAll days since {RECORD_FROM}: " + ", ".join(f"{r.agent} ₹{r.pnl:+,.0f}" for r in tot.itertuples()))
    wk = cfg and week(con, cfg, day)
    if wk:
        lines.append("\n" + week_line(wk))
    q = json.loads(get_state(con, "agents_lessons") or "null")
    if q:
        lines.append("\n🧠 <b>What they learned</b> (used from the next trading day)")
        lines += [f"<b>{a.name}</b>: " + " ".join(q[a.key]["why"]) for a in AGENTS if q.get(a.key, {}).get("why")]
    lines.append("<i>Paper money only. One day proves nothing; watch weeks.</i>")
    return "\n".join(lines)


def live_cycle(con, cfg: dict, picks: set, now: datetime) -> list[str]:
    """Carries every agent on to the latest closed candles; returns messages for what was bought and sold."""
    from . import live
    ensure(con)
    if BY_KEY["quant"] not in AGENTS:
        picks = set()  # only Quant Bot buys them; they must not join the others' stock list
    symbols = sorted(set(intraday.liquid_universe(con, cfg)) | picks)
    naive, day = now.replace(tzinfo=None), now.date().isoformat()
    open_syms = {r[0] for r in con.execute("SELECT symbol FROM agent_trades WHERE mode='live' AND day=? AND exit IS NULL",
                                           (day,))}
    data = live.candles(sorted(set(symbols) | open_syms), cfg, days=2)
    data = {s: df[df.index + pd.Timedelta(minutes=5) <= naive] for s, df in data.items()}  # closed candles only
    today = prepare(data, now.date())
    # an internet drop or a Yahoo hiccup: do nothing now, the next cycle carries on
    upto = min(naive, naive.replace(hour=15, minute=20, second=0, microsecond=0)) - timedelta(minutes=15)
    fresh = sum(1 for df in today.values() if df.index[-1] >= upto)
    if fresh < 0.7 * len(symbols):
        if naive.time() >= dtime(9, 40):  # before that there simply aren't enough candles yet
            from .bot import log
            log(f"Agents: prices for only {fresh} of {len(symbols)} stocks are up to date - cycle skipped")
        return []
    key = f"agents_seen:{day}"
    seen = json.loads(get_state(con, key) or "{}")  # per stock: Yahoo delivers some stocks' candles later than others'
    # only what a trader at the screen could still do: buy on the newest candle, and no exit on a candle that was
    # already seen (Yahoo revises old candles: a "new" low at 9:45 appearing at 11:45 is no exit)
    can_sell = lambda s, t: t.strftime("%H:%M") > seen.get(s, "")
    can_buy = lambda s, t: can_sell(s, t) and t == today[s].index[-1] and t >= naive - MAX_AGE
    lessons, msgs = lessons_for(con, day), []
    wk = week(con, cfg, day)
    if wk and wk["stop"]:
        can_buy = lambda s, t: False  # the week's pot hit its loss limit or locked its profit: exits only
        if not get_state(con, f"agents_week_stop:{wk['start']}"):
            msgs.append(week_line(wk))  # once: the note is saved with this cycle's state below
    had = {(a.key, t["symbol"]) for a in AGENTS for t in book(con, day, a.key)}
    try:
        # take the write lock before reading the book: if another job saves in between, SQLite refuses ours at once
        # ("database is locked", without waiting), and the whole step is lost (30 Nov, 11:21)
        con.execute("BEGIN IMMEDIATE")
        for a in AGENTS:
            for t in trade_live(con, day, a, today, picks, cfg, lessons.get(a.key), can_buy, can_sell):
                if (a.key, t["symbol"]) not in had:
                    msgs.append(_msg_trade(a, t, True))
                if t["exit"] is not None:
                    msgs.append(_msg_trade(a, t, False) + loss_note(con, a.key, t))
    except Exception:
        con.rollback()  # all or nothing: the next cycle does this step again
        raise
    for k, v in ((key, json.dumps(seen | {s: df.index[-1].strftime("%H:%M") for s, df in today.items()})),
                 ("agents_last_cycle", now.isoformat()),
                 *([(f"agents_week_stop:{wk['start']}", now.isoformat())] if wk and wk["stop"] else [])):
        con.execute("INSERT OR REPLACE INTO app_state VALUES (?, ?)", (k, v))
    con.commit()  # the trades and what was seen are saved together: a crash can't keep one without the other
    return msgs


def report(con, cfg: dict, now: datetime, say=lambda text: None) -> str | None:
    """The 3:31 report: settles the day, makes the lessons. None = a trade can't be settled yet (try again soon).
    Empty text = the agents didn't run today (a holiday)."""
    day = now.date().isoformat()
    for t in settle(con, cfg, now):
        say(_msg_trade(BY_KEY[t["agent"]], t, False) + ("" if t["day"] == day else f" ({t['day']})")
            + loss_note(con, t["agent"], t))
    waiting = con.execute("SELECT COUNT(*) FROM agent_trades WHERE mode='live' AND day=? AND exit IS NULL", (day,)).fetchone()[0]
    if waiting and now.time() < dtime(20, 0):
        return None
    traded = con.execute("SELECT 1 FROM agent_trades WHERE mode='live' AND day=?", (day,)).fetchone()
    if not traded and (get_state(con, "agents_last_cycle") or "")[:10] != day:
        return ""
    set_state(con, "agents_lessons", json.dumps(learn(con, (now + timedelta(days=1)).date().isoformat())))
    return board_text(con, day, cfg) + (f"\n⚠️ {waiting} trade(s) still open: no candles to close them with yet." if waiting else "")


def quant_picks(con, cfg: dict) -> set:
    """The quant engine's current picks; recomputed if older than 7 days (takes ~2 minutes)."""
    s = get_state(con, "quant_picks")
    q = json.loads(s) if s else None
    if not q or datetime.fromisoformat(q["at"]) < datetime.now() - timedelta(days=7):
        import sys
        if sys.platform != "win32":  # the small Linux server can't rank stocks: the PC pushes picks (push-plan)
            return set(q["picks"]) if q else set()
        from . import quant
        with ui.console.status("[cyan]Quant Bot: refreshing its picks (about 2 minutes)..."):
            r = quant.research(con, cfg)
        q = {"at": datetime.now().isoformat(), "picks": r["picks"]}
        set_state(con, "quant_picks", json.dumps(q))
    return set(q["picks"])


def run(cfg: dict, con) -> None:
    """Runs all agents during market hours, every trading day, until stopped (Ctrl+C)."""
    from . import telegram
    from .bot import market_is_open
    import sys
    from .config import ROOT
    marker = ROOT / "data" / "RUNS_ON_SERVER"
    if sys.platform == "win32" and marker.exists():
        print(f"The agents run inside the bot on your server ({marker.read_text().strip()}); not starting a second copy "
              "here (it would send every trade twice). Dashboard: python main.py web")
        return
    if sys.platform == "win32":  # keep the PC from idle-sleeping while this window is open (no settings changed)
        import ctypes
        ctypes.windll.kernel32.SetThreadExecutionState(0x80000000 | 0x00000001)  # ES_CONTINUOUS | ES_SYSTEM_REQUIRED
    picks, last_candle, reported = quant_picks(con, cfg), None, None  # before 9:15, not during the first scan
    ui.ok("Agents running (paper only). They trade 9:30-3:10 on market days; results go to Telegram. Ctrl+C stops.")
    telegram.send("🤖 <b>Trading agents switched on</b> (paper only): " + ", ".join(a.name for a in AGENTS)
                  + ". Paper money only, everything closed by 3:10.", rich=True)
    while True:
        now = datetime.now(IST)
        day = now.date().isoformat()
        if market_is_open(now) and now.time() >= dtime(9, 20):
            candle = now.replace(minute=now.minute - now.minute % 5, second=0, microsecond=0)
            if candle != last_candle and now >= candle + timedelta(seconds=20):
                last_candle = candle
                try:
                    msgs = live_cycle(con, cfg, picks, now)
                    ui.info(f"{now:%H:%M} checked; {len(msgs)} new trade events")
                    for m in msgs:
                        ui.console.print(m)
                    if msgs:
                        telegram.send("\n\n".join(msgs), rich=True)
                except Exception as e:  # a bad data minute must not stop the day
                    ui.warn(f"{now:%H:%M} cycle failed: {type(e).__name__}: {str(e)[:150]}")
        elif now.time() >= dtime(15, 31) and reported != day:
            try:
                text = report(con, cfg, now, lambda m: telegram.send(m, rich=True))
            except Exception as e:
                ui.warn(f"report failed: {e}")
                text = None
            if text is not None:
                if text:
                    ui.console.print(text)
                    telegram.send(text, rich=True)
                reported, picks = day, quant_picks(con, cfg)
            else:
                time.sleep(300)
        time.sleep(15)
