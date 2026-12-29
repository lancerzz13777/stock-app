"""Trading agents on made-up candles.  Run with:  python -m unittest discover tests"""
import sys
import unittest
from datetime import date
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from screener import agents
from screener.config import load_config

DAY = date(2026, 11, 20)
TRADING = list(agents.AGENTS)  # the bots really trading now


def candles(prices, volume=1000, day=DAY):
    idx = pd.date_range(f"{day} 09:15", periods=len(prices), freq="5min")
    return pd.DataFrame({"open": [prices[0]] + list(prices[:-1]), "high": [p * 1.001 for p in prices], "low": [p * 0.999 for p in prices],
                         "close": prices, "volume": volume}, index=idx)


def two_days(today, volume_today=1000):
    y = candles([100.0] * 75, day=date(2026, 11, 19))
    t = candles(today, volume=volume_today)
    return pd.concat([y, t])


class Agents(unittest.TestCase):
    def setUp(self):
        self.cfg = load_config()

    def run_agent(self, key, bars, picks=()):
        return agents.run_day(agents.BY_KEY[key], agents.prepare(bars, DAY), set(picks), self.cfg)

    def test_quant_bot_never_spends_more_than_its_cap_and_closes_at_315(self):
        bars = {f"S{i}": two_days([100.0 + 0.01 * k for k in range(75)]) for i in range(6)}
        trades = self.run_agent("quant", bars, picks=bars)
        self.assertEqual(len(trades), agents.BY_KEY["quant"].max_trades)
        self.assertLessEqual(sum(t["qty"] * t["entry"] for t in trades), agents.BY_KEY["quant"].cap)
        self.assertTrue(all(t["reason"] == "closed 3:10" and t["exit_time"] == "15:10" for t in trades))

    def test_stop_loss_sells_on_the_way_down(self):
        path = [100.0 + 0.01 * k for k in range(4)] + [100.05 - 0.2 * k for k in range(15)] + [97.0] * 56  # buy at 9:30, then a slow 3% fall
        trades = self.run_agent("quant", {"X": two_days(path)}, picks={"X"})
        self.assertEqual(trades[0]["reason"], "stop")
        self.assertLess(trades[0]["pnl"], 0)
        self.assertGreater(trades[0]["pnl"], -agents.BY_KEY["quant"].per_trade * 0.02)  # ~1.5% of a trade plus charges

    def test_breakout_needs_volume_and_a_range_break(self):
        flat = two_days([100.0] * 75)
        self.assertEqual(self.run_agent("breakout", {"X": flat}), [])
        path = [100.0] * 6 + [101.0] + [106.0] * 68   # a clean break then a 5% run: clears the 2x-risk target
        vol = [1000] * 6 + [5000] + [1000] * 68
        trades = self.run_agent("breakout", {"X": two_days(path, vol)})
        self.assertEqual(trades[0]["reason"], "target")
        self.assertGreater(trades[0]["pnl"], 0)

    def test_breakout_trailing_stop_keeps_most_of_a_run_that_turns(self):
        path = [100.0] * 6 + [101.0, 102.0, 103.0, 103.5] + [99.0] * 65  # up 2.5%, short of the 4x target, then a drop
        vol = [1000] * 6 + [5000] + [1000] * 68
        t = self.run_agent("breakout", {"X": two_days(path, vol)})[0]
        self.assertEqual(t["reason"], "stop")  # the trailing stop rose to ~101.4 on the way up
        self.assertGreater(t["exit"], t["entry"] * 0.995)  # sold near entry, not at the first 2% stop

    def test_live_cycles_keep_the_trailing_stop(self):
        import os, tempfile
        from screener import db
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        con = db.connect(os.path.join(d.name, "t.db"))
        self.addCleanup(con.close)
        agents.ensure(con)
        path = [100.0] * 6 + [101.0, 102.0, 103.0, 103.5] + [99.0] * 65
        bars = agents.prepare({"X": two_days(path, [1000] * 6 + [5000] + [1000] * 68)}, DAY)
        a, upto = agents.BY_KEY["breakout"], lambda n: {"X": bars["X"].iloc[:n]}
        agents.trade_live(con, str(DAY), a, upto(8), set(), self.cfg, None, lambda s, t: True)  # bought, still open
        self.assertEqual(agents.book(con, str(DAY), "breakout")[0]["trail"], 0.02)
        agents.trade_live(con, str(DAY), a, upto(12), set(), self.cfg, None, lambda s, t: True)  # a later cycle
        t = agents.book(con, str(DAY), "breakout")[0]
        self.assertEqual(t["reason"], "stop")
        self.assertGreater(t["exit"], t["entry"] * 0.995)


    def test_gap_bot_buys_the_hardest_hit_stocks_only_when_the_whole_market_opens_lower(self):
        opens = lambda p: two_days([p + 0.01 * k for k in range(75)])     # yesterday closed at 100
        bars = {"A": opens(99.0), "B": opens(95.0), "C": opens(98.0), "D": opens(97.0), "SPLIT": opens(50.0), "UP": opens(102.0)}
        trades = self.run_agent("gap", bars)
        self.assertEqual(sorted(t["symbol"] for t in trades), ["B", "C", "D"])  # not the split, not the riser
        self.assertTrue(all(t["entry_time"] == "09:30" and t["reason"] == "closed 3:10" for t in trades))
        self.assertLessEqual(sum(t["qty"] * t["entry"] for t in trades), agents.BY_KEY["gap"].cap)
        calm = {"B": opens(95.0), "X": opens(100.0), "Y": opens(100.1), "Z": opens(100.2)}
        self.assertEqual(self.run_agent("gap", calm), [])                 # one stock fell, the market didn't

    def test_gap_bot_stop_is_3_percent(self):
        path = [95.0] * 6 + [91.0] * 69
        t = self.run_agent("gap", {"X": two_days(path)})[0]
        self.assertEqual(t["reason"], "stop")
        self.assertAlmostEqual(t["exit"] / t["entry"], 0.97, places=2)


class PastStockList(unittest.TestCase):
    def test_a_backtest_day_only_knows_the_stocks_popular_before_it(self):
        import os, tempfile
        from screener import db, intraday
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        con = db.connect(os.path.join(d.name, "t.db"))
        self.addCleanup(con.close)
        days = [x.date().isoformat() for x in pd.bdate_range("2026-10-01", periods=30)]
        for i, day in enumerate(days):                                    # HOT explodes on day 20, OLD is steady
            for s, vol in (("OLD", 1000), ("HOT", 1 if i < 20 else 10 ** 6)):
                con.execute("INSERT INTO prices (symbol, date, open, high, low, close, volume) VALUES (?,?,200,200,200,200,?)",
                            (s, day, vol))
        cfg = load_config()
        cfg["intraday"]["universe_size"] = 1
        got = intraday.liquid_by_day(con, cfg, days[10])
        self.assertEqual(got[days[20]], {"OLD"})                          # the very day it jumps: not known yet
        self.assertEqual(got[days[21]], {"HOT"})
        self.assertGreater(max(got), days[-1])                            # and a list for the next day


class LiveMessages(unittest.TestCase):
    def setUp(self):
        import os, tempfile
        from unittest import mock
        from screener import db, intraday, live
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.con = db.connect(os.path.join(d.name, "t.db"))
        self.addCleanup(self.con.close)
        self.cfg, self.bars = load_config(), {}
        for p in (mock.patch.object(live, "candles", lambda syms, *a, **k: {s: self.bars[s] for s in syms if s in self.bars}),
                  mock.patch("screener.bot.log"),  # never into the real log: the health check reads it
                  mock.patch.object(intraday, "liquid_universe", lambda *a: sorted(self.bars)),
                  # these check the engine (money, stops, restarts) with two bots that trade on any day
                  mock.patch.object(agents, "AGENTS", [agents.BY_KEY["breakout"], agents.BY_KEY["quant"]])):
            p.start()
            self.addCleanup(p.stop)

    def at(self, hm, picks=("X",)):
        from datetime import datetime
        from screener import intraday
        h, m = map(int, hm.split(":"))
        return agents.live_cycle(self.con, self.cfg, set(picks), datetime(2026, 11, 20, h, m, 20, tzinfo=intraday.IST))

    def rows(self):
        return self.con.execute("SELECT agent, symbol, entry_time, exit, reason FROM agent_trades WHERE mode='live'").fetchall()

    def report(self, hm):
        from datetime import datetime
        from screener import intraday
        h, m = map(int, hm.split(":"))
        return agents.report(self.con, self.cfg, datetime(2026, 11, 20, h, m, tzinfo=intraday.IST))

    def test_the_week_pot_stops_buying_at_its_limits_says_so_once_and_never_uses_more_than_it_has(self):
        w = load_config()["agents"]["week"]
        self.assertLessEqual(sum(a.cap for a in TRADING), w["money"] - w["stop_loss"])
        self.cfg = {**self.cfg, "agents": {**self.cfg["agents"], "week": {**w, "start": "2026-11-09"}}}  # weeks 9-15, 16-22 Nov
        agents.ensure(self.con)
        add = lambda day, pnl: self.con.execute("INSERT INTO agent_trades (day, agent, symbol, mode, pnl, exit) "
                                                "VALUES (?, 'quant', ?, 'live', ?, 1)", (day, f"P{day}", pnl))
        add("2026-11-13", -500)                                         # last week: a fresh pot now
        add("2026-11-18", 160)                                          # this week: up Rs 160, profit locked
        self.bars = {"X": two_days([100.0 + 0.01 * k for k in range(75)])}
        msgs = self.at("09:35")
        self.assertEqual(len(msgs), 1)
        self.assertIn("profit locked", msgs[0])
        self.assertNotIn("X", [r[1] for r in self.rows()])               # nothing bought
        self.assertEqual(self.at("09:40"), [])                          # said once
        self.con.execute("UPDATE agent_trades SET pnl=-310 WHERE day='2026-11-18'")
        wk = agents.week(self.con, self.cfg, "2026-11-20")
        self.assertEqual((wk["start"], wk["end"], wk["pnl"], wk["stop"]), ("2026-11-16", "2026-11-22", -310, "down"))
        self.con.execute("UPDATE agent_trades SET pnl=-299 WHERE day='2026-11-18'")
        self.assertIsNone(agents.week(self.con, self.cfg, "2026-11-20")["stop"])  # inside the limits: it trades
        self.assertIsNone(agents.week(self.con, self.cfg, "2026-11-08"))   # before the pot starts

    def test_each_trade_is_announced_once_even_after_a_restart(self):
        self.bars = {"X": two_days([100.0 + 0.01 * k for k in range(75)])}
        self.assertEqual(len(self.at("09:35")), 1)                      # Quant Bot bought at 9:30
        self.assertEqual(self.at("09:35"), [])                          # a restart: state is in the database
        self.assertEqual(len(self.at("15:20")), 1)                      # closed at 3:10
        self.assertEqual(self.at("15:25"), [])
        self.assertEqual(self.rows()[0][4], "closed 3:10")

    def test_a_broken_or_revised_feed_never_changes_the_record(self):
        good = two_days([100.0 + 0.01 * k for k in range(75)])
        self.bars = {"X": good}
        self.at("09:35")
        self.bars = {"X": good[good.index < f"{DAY} 00:00"]}            # only yesterday's candles arrive
        self.assertEqual(self.at("10:00"), [])
        self.bars = {}
        self.assertEqual(self.at("10:05"), [])
        self.bars = {"X": two_days([100.0, 100.0, 100.0, 99.0] + [100.0] * 71)}  # revised: no buy signal at 9:30 any more
        self.at("10:10")
        self.assertEqual([r[:4] for r in self.rows()], [("quant", "X", "09:30", None)])

    def test_stop_and_money_are_remembered_not_replayed(self):
        self.bars = {"X": two_days([100.0 + 0.01 * k for k in range(75)])}
        self.at("09:35")
        self.con.execute("UPDATE agent_trades SET stop=99.99")          # the saved stop is what counts
        msgs = self.at("09:40")
        self.assertIn("stop", msgs[0])
        self.assertEqual(len(self.rows()), 1)                           # and it isn't bought a second time
        self.at("09:45")
        self.assertEqual(len(self.rows()), 1)

    def test_nothing_is_done_on_a_past_candle(self):
        up = [100.0 + 0.01 * k for k in range(75)]
        self.bars = {s: two_days(up) for s in ("A", "B", "C", "X")}
        late = self.bars.pop("X")
        self.at("09:35", picks=())
        self.bars["X"] = late                                           # X's 9:30 candle arrives 10 minutes late
        self.assertIn("(09:40)", self.at("09:45")[0])                   # the newest price, not 9:30 at 9:45

    def test_a_revised_old_candle_ends_no_trade(self):
        good = two_days([100.0 + 0.01 * k for k in range(75)])
        self.bars = {"X": good}
        self.at("09:35"), self.at("10:00")
        revised = good.copy()
        revised.loc[f"{DAY} 09:45", "low"] = 50.0                       # appears only now
        self.bars = {"X": revised}
        self.assertEqual(self.at("10:30"), [])
        self.assertEqual([r[3] for r in self.rows()], [None])

    def test_backtest_days_and_live_days_are_never_counted_twice(self):
        t = {"symbol": "X", "qty": 1, "entry": 1.0, "entry_time": "09:30", "exit": 2.0, "exit_time": "10:00",
             "reason": "stop", "pnl": -1.0}
        for mode in ("live", "backtest"):
            agents.save(self.con, "2026-12-01", "breakout", [t], mode)
        self.assertEqual(agents.learn(self.con, "2026-12-02")["breakout"]["trades"], 1)

    def test_the_report_waits_for_candles_and_never_makes_up_a_price(self):
        good = two_days([100.0 + 0.01 * k for k in range(75)])
        self.bars = {"X": good}
        self.at("09:35")
        self.bars = {"X": good[good.index < f"{DAY} 12:00"]}            # the internet drops from noon
        self.assertIsNone(self.report("15:31"))
        self.assertIsNone(self.rows()[0][3])
        self.bars = {"X": good}                                         # it comes back
        self.assertIn("Quant Bot", self.report("16:10"))
        self.assertEqual(self.rows()[0][4], "closed 3:10")
        self.assertAlmostEqual(self.rows()[0][3], good.loc[f"{DAY} 15:10", "open"] * (1 - agents.SLIPPAGE), places=2)

    def test_the_limits_hold_over_a_whole_day_of_cycles(self):
        import json
        from screener.db import set_state
        set_state(self.con, "agents_lessons", json.dumps({"made": "2026-11-19", "breakout": {"size": 1.5, "avoid": []}}))
        path = [100.0] * 6 + [101.0] + [101.2] * 68
        self.bars = {f"S{i}": two_days(path, [1000] * 6 + [5000] + [1000] * 68) for i in range(8)}
        for k in range(4, 75):
            self.at(f"{(9 * 60 + 15 + 5 * k) // 60:02d}:{(9 * 60 + 15 + 5 * k) % 60:02d}", picks=self.bars)
        got = self.con.execute("SELECT agent, COUNT(*), MAX(qty * entry), SUM(exit IS NULL) FROM agent_trades "
                               "WHERE mode='live' GROUP BY agent").fetchall()
        for key, n, biggest, still_open in got:
            a = agents.BY_KEY[key]
            self.assertLessEqual(n, a.max_trades)                       # a leftover-cash trade too small to beat charges is skipped
            self.assertLessEqual(biggest, a.per_trade)                  # old lessons said 150%: the limit wins
            self.assertEqual(still_open, 0)

    def test_a_held_stock_without_candles_waits(self):
        up = [100.0 + 0.01 * k for k in range(75)]
        self.bars = {s: two_days(up) for s in ("A", "B", "C", "X")}
        self.at("09:35")
        del self.bars["X"]
        self.assertEqual(self.at("10:00", picks=()), [])                # 3 of 4 stocks: the cycle runs, X has no candles
        self.assertEqual([r[3] for r in self.rows()], [None])

    def test_no_exit_at_an_auction_price_and_it_is_announced(self):
        from datetime import datetime
        from screener import intraday
        good = two_days([100.0 + 0.01 * k for k in range(75)])
        self.bars = {"X": good}
        self.at("09:35")
        gap = good[~((good.index >= f"{DAY} 15:10") & (good.index < f"{DAY} 15:25"))].copy()
        gap.loc[gap.index >= f"{DAY} 15:25", ["open", "high", "low", "close"]] = 130.0   # the closing auction
        self.bars = {"X": gap}
        said = []
        agents.report(self.con, self.cfg, datetime(2026, 11, 20, 15, 31, tzinfo=intraday.IST), said.append)
        self.assertAlmostEqual(self.rows()[0][3], good.loc[f"{DAY} 15:05", "close"] * (1 - agents.SLIPPAGE), places=2)
        self.assertEqual(len(said), 1)
        self.assertIn("sold X", said[0])

    def test_another_job_saving_in_the_middle_cannot_lose_the_step(self):
        import sqlite3
        from unittest import mock
        self.bars = {"X": two_days([100.0 + 0.01 * k for k in range(75)])}
        other = sqlite3.connect(self.con.execute("PRAGMA database_list").fetchone()[2], timeout=0)
        self.addCleanup(other.close)
        real, refused = agents.run_day, []

        def run_day(*a, **k):
            try:
                other.execute("INSERT OR REPLACE INTO app_state VALUES ('news', '1')")
                other.commit()
            except sqlite3.OperationalError:
                refused.append(1)                                       # it has to wait for us, not the other way round
            return real(*a, **k)
        with mock.patch.object(agents, "run_day", run_day):
            self.assertEqual(len(self.at("09:35")), 1)
        self.assertEqual(len(refused), len(agents.AGENTS))

    def test_a_holiday_gives_no_report_and_a_day_without_trades_does(self):
        self.assertEqual(self.report("15:31"), "")
        self.bars = {"X": two_days([100.0] * 75)}
        self.at("11:00", picks=())
        text = self.report("15:31")
        self.assertIn("results", text)
        self.assertIn("No trade today", text)

    def test_gap_bot_trades_live_and_ignores_the_quant_picks(self):
        from unittest import mock
        opens = lambda p: two_days([p + 0.01 * k for k in range(75)])
        self.bars = {"A": opens(99.0), "B": opens(97.0), "PICK": opens(95.0)}
        from screener import intraday
        with mock.patch.object(agents, "AGENTS", TRADING), \
                mock.patch.object(intraday, "liquid_universe", lambda *a: ["A", "B"]):
            self.assertEqual(len(self.at("09:35", picks=("PICK",))), 2)
            self.assertEqual(sorted(r[1] for r in self.rows()), ["A", "B"])
            self.at("15:20")
        self.assertEqual({r[4] for r in self.rows()}, {"closed 3:10"})


class PaperDayTrades(unittest.TestCase):
    def test_an_early_signal_keeps_its_volume_average_and_half_a_day_waits(self):
        import os, tempfile
        from unittest import mock
        from screener import db, intraday, live
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        con = db.connect(os.path.join(d.name, "t.db"))
        self.addCleanup(con.close)
        intraday.ensure(con)
        con.execute("INSERT INTO intraday_paper (day, symbol, direction, signal_time, status) VALUES (?, 'X', 'LONG', '09:30', 'waiting')",
                    (DAY,))
        full = two_days([100.0, 100.2, 100.1] + [101.5] + [101.6] * 71, [1000] * 3 + [9000] + [1000] * 71)
        status = lambda: con.execute("SELECT status, reason FROM intraday_paper").fetchone()
        with mock.patch.object(live, "candles", lambda *a, **k: {"X": full[full.index < f"{DAY} 12:00"]}):
            intraday.paper_resolve(con, load_config())
        self.assertEqual(status()[0], "waiting")
        with mock.patch.object(live, "candles", lambda *a, **k: {"X": full}):
            intraday.paper_resolve(con, load_config())
        self.assertEqual(status()[0], "closed")


class Dashboard(unittest.TestCase):
    def test_totals_open_trades_and_valid_json(self):
        import json, os, tempfile
        from screener import db, web
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        con = db.connect(os.path.join(d.name, "t.db"))
        self.addCleanup(con.close)
        agents.save(con, "2026-11-27", "breakout", [{"symbol": "OLD", "qty": 1, "entry": 1.0, "entry_time": "09:30",
            "exit": 2.0, "exit_time": "10:00", "reason": "target", "pnl": 999.0}], "live")  # before RECORD_FROM: shown, not counted
        agents.save(con, "2026-12-01", "breakout", [
            {"symbol": "A", "qty": 10, "entry": 100.0, "entry_time": "09:30", "exit": 102.0, "exit_time": "10:00",
             "reason": "target", "pnl": 18.5},
            {"symbol": "B", "qty": 5, "entry": 200.0, "entry_time": "10:05", "exit": None, "exit_time": None,
             "reason": "open", "pnl": None}], "live")
        out = json.loads(json.dumps(web.data(con), allow_nan=False))       # NaN would make the page fail
        self.assertEqual(out["day"], "2026-12-01")
        self.assertEqual(len(out["trades"]), 2)
        self.assertEqual(sum(a["pnl"] for a in out["all_time"]), 18.5)    # the open trade isn't counted yet

    def test_trades_page_gets_each_buy_and_sell_time_and_that_days_prices(self):
        import json, os, tempfile
        from screener import db, intraday, web
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        con = db.connect(os.path.join(d.name, "t.db"))
        self.addCleanup(con.close)
        agents.save(con, "2026-12-04", "breakout", [
            {"symbol": "A", "qty": 10, "entry": 100.0, "entry_time": "09:40", "exit": 98.0, "exit_time": "10:05",
             "reason": "stop", "pnl": -21.5, "stop": 98.5, "target": 103.0,
             "context": {"time": "9:30-10:30", "market": "market up", "move": "up 2%+", "volume": "volume below 2x"}},
            {"symbol": "B", "qty": 5, "entry": 200.0, "entry_time": "11:00", "exit": None, "exit_time": None,
             "reason": "open", "pnl": None}], "live")
        idx = pd.to_datetime(["2026-12-03 15:25", "2026-12-04 09:15", "2026-12-04 09:20"])
        intraday.save_bars(con, {"A": pd.DataFrame({"open": 1.0, "high": 1.0, "low": 1.0, "close": [7.0, 99.0, 99.5],
                                                    "volume": 1.0}, index=idx)})
        out = json.loads(json.dumps(web.trades(con, "2026-12-04"), allow_nan=False))
        self.assertEqual(out["day"], "2026-12-04")
        a, b = out["trades"]
        self.assertEqual((a["entry_time"], a["exit_time"], a["reason"], a["stop"]), ("09:40", "10:05", "stop", 98.5))
        self.assertEqual(a["context"]["market"], "market up")
        self.assertIsNone(b["exit_time"])                                   # still open
        self.assertEqual(out["bars"]["A"], [["09:15", 99.0], ["09:20", 99.5]])  # only that day's prices
        self.assertEqual(out["bars"].get("B"), None)
        self.assertEqual(web.trades(con, "2030-01-01")["day"], "2026-12-04")   # unknown day: the latest


    def test_served_over_http_fast_read_only_and_with_errors_shown(self):
        import json, os, socket, tempfile, threading, time, urllib.error, urllib.request
        from unittest import mock
        from screener import db, web
        d = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(d.cleanup)
        cfg = load_config()
        cfg["data"]["db_path"] = os.path.join(d.name, "t.db")
        with socket.socket() as k:
            k.bind(("127.0.0.1", 0))
            port = k.getsockname()[1]
        threading.Thread(target=web.serve, args=(cfg, "127.0.0.1", port), daemon=True).start()
        get = lambda path, h={}: urllib.request.urlopen(urllib.request.Request(f"http://127.0.0.1:{port}{path}", headers=h), timeout=20)
        for _ in range(50):
            try:
                page = get("/").read()
                break
            except OSError:
                time.sleep(0.1)
        self.assertIn(b"Agent trades", page)                            # the new page
        self.assertIn(b"Agents Trading Desk", get("/old").read())        # the old one stays reachable
        self.assertEqual(json.load(get("/api/trades"))["trades"], [])
        w = db.connect(cfg["data"]["db_path"])
        self.addCleanup(w.close)
        w.execute("BEGIN IMMEDIATE")                                     # the bot is in the middle of writing...
        self.assertEqual(json.load(get("/api"))["trades"], [])           # ...and the page still answers
        w.rollback()
        with self.assertRaises(urllib.error.HTTPError) as e:
            get("/api", {"Cf-Connecting-Ip": "1.2.3.4"})
        self.assertEqual(e.exception.code, 403)
        with mock.patch.object(web, "data", side_effect=RuntimeError("boom")), mock.patch("screener.bot.log"):
            with self.assertRaises(urllib.error.HTTPError) as e:
                get("/api?day=2020-01-01")
        self.assertEqual(e.exception.code, 503)                          # an error is an answer, not a dropped line


class Learning(unittest.TestCase):
    def setUp(self):
        from unittest import mock
        p = mock.patch.object(agents, "AGENTS", [agents.BY_KEY["breakout"]])
        p.start()
        self.addCleanup(p.stop)

    def test_a_loss_pattern_seen_in_old_and_new_trades_is_avoided_and_explained(self):
        import json, os, tempfile
        from screener import db
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        con = db.connect(os.path.join(d.name, "t.db"))
        self.addCleanup(con.close)
        agents.ensure(con)
        rows = []
        for i in range(30):  # 30 days: wins when the market is up, losses when it is down
            day = f"2026-10-{i + 1:02d}"
            for mkt, pnl in (("market up", 40.0), ("market down", -60.0)):
                ctx = {"time": "9:30-10:30", "market": mkt, "move": "up 0-2%", "volume": "volume below 2x"}
                rows.append((day, "breakout", f"S{mkt[7]}", 1, 100, "10:00", 101, "11:00",
                             "stop" if pnl < 0 else "target", pnl + i % 3, "backtest", json.dumps(ctx)))
        con.executemany("INSERT INTO agent_trades VALUES (?,?,?,?,?,?,?,?,?,?,?,?,NULL,NULL,NULL)", rows)
        les = agents.learn(con, "2026-11-05")["breakout"]
        self.assertIn(["market", "market down"], les["avoid"])
        self.assertNotIn(["market", "market up"], les["avoid"])
        self.assertTrue(any("market down" in w for w in les["why"]))
        self.assertTrue(any("'stop'" in w for w in les["why"]))
        self.assertEqual(agents.learn(con, "2026-10-01")["breakout"]["trades"], 0)  # never learns from the future
        # each loss is explained on its own: the conditions when bought, and how earlier trades did under the worst one
        loss = {"pnl": -50.0, "context": {"time": "9:30-10:30", "market": "market down", "move": "up 0-2%",
                                          "volume": "volume below 2x"}}
        note = agents.loss_note(con, "breakout", loss)
        self.assertIn("market down", note)
        self.assertIn("30 trades, 0% won", note)
        self.assertEqual(agents.loss_note(con, "breakout", {**loss, "pnl": 20.0}), "")
        self.assertEqual(agents.loss_note(con, "breakout", {**loss, "context": None}), "")


if __name__ == "__main__":
    unittest.main()
