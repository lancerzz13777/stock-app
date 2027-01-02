"""Live paper fund (quant Phase 5) on a throwaway database.  Run with:  python -m unittest discover tests"""
import os
import sys
import tempfile
import unittest
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from screener import db, fund
from screener.config import load_config

DAYS = [d.date().isoformat() for d in pd.bdate_range("2026-01-01", periods=50)]
STOCKS = [f"S{i:02d}" for i in range(60)]


class Fund(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.cfg = load_config()
        self.cfg["fund"]["enabled"] = True  # the fund's own logic, whether or not it runs now
        self.con = db.connect(os.path.join(self.dir.name, "t.db"))
        self.addCleanup(self.con.close)
        # stock i grows i/1000 a day: a higher number really does do better
        rows = [(s, d, 1, 1, 1, 100 * (1 + i / 1000) ** k, 1e6) for i, s in enumerate(STOCKS) for k, d in enumerate(DAYS)]
        rows += [("^NSEI", d, 1, 1, 1, 20000 + k, 1) for k, d in enumerate(DAYS)]
        self.con.executemany("INSERT INTO prices VALUES (?, ?, ?, ?, ?, ?, ?)", rows)
        fund.ensure(self.con)

    def research(self, best_first):
        """A plan as the PC sends it (through JSON, as on the real wire)."""
        import json
        latest = pd.Series(range(len(best_first), 0, -1), index=best_first, dtype=float)
        r = {"latest": latest, "vol_latest": pd.Series(0.02, index=best_first), "sectors": {}, "as_of": DAYS[0],
             "spec": {"n": 10, "calmer": False, "per_sector": None}, "picks": best_first[:10], "combo_test": {"ic": 0.06},
             "learned_test": {"ic": 0.07}, "use_learned": True, "best": "Top 10", "port": {"test": {}}, "dsr": float("nan")}
        return json.loads(json.dumps(fund.make_plan(r)))

    def test_server_waits_for_a_fresh_plan_from_the_pc(self):
        from screener.db import set_state
        import json
        msg = fund.evening(self.con, self.cfg, DAYS[0])
        self.assertIn("waiting for fresh picks", msg)
        self.assertEqual(fund._positions(self.con), {})
        set_state(self.con, "fund_plan", json.dumps(self.research(STOCKS[::-1])))
        self.assertIn("tomorrow's opening prices", fund.evening(self.con, self.cfg, DAYS[1]))  # decided, not traded
        self.assertEqual(fund._positions(self.con), {})
        self.con.execute("UPDATE prices SET open = close * 1.01 WHERE date=?", (DAYS[2],))   # a gap up overnight
        self.assertIn("rebalanced", fund.evening(self.con, self.cfg, DAYS[2]))
        held = fund._positions(self.con)
        self.assertEqual(len(held), 10)
        opened = dict(self.con.execute("SELECT symbol, open FROM prices WHERE date=?", (DAYS[2],)).fetchall())
        self.assertTrue(all(abs(cost - opened[s]) < 1e-9 for s, (q, cost) in held.items()))  # paid the open, not the close
        self.assertNotIn("rebalanced", fund.evening(self.con, self.cfg, DAYS[3]))  # traded once, not every evening
        self.assertEqual(fund._positions(self.con), held)

    def test_buys_the_top_ten_pays_charges_and_waits_a_month(self):
        self.assertTrue(fund.due(self.con, DAYS[0]))
        fund.rebalance(self.con, self.cfg, self.research(STOCKS[::-1]), DAYS[0])
        held = fund._positions(self.con)
        self.assertEqual(sorted(held), sorted(STOCKS[-10:]))
        fund.mark(self.con, self.cfg, DAYS[0])
        nav = self.con.execute("SELECT nav FROM fund_nav").fetchone()[0]
        self.assertLess(nav, self.cfg["fund"]["capital"])           # charges were paid
        self.assertGreater(nav, self.cfg["fund"]["capital"] * 0.99)
        self.assertGreaterEqual(fund._cash(self.con, self.cfg), 0)
        self.assertFalse(fund.due(self.con, DAYS[20]))
        self.assertTrue(fund.due(self.con, DAYS[21]))

    def test_a_split_changes_the_share_count_not_the_value(self):
        fund.rebalance(self.con, self.cfg, self.research(STOCKS[::-1]), DAYS[0])
        fund.mark(self.con, self.cfg, DAYS[1])
        s = STOCKS[-1]
        q, cost = fund._positions(self.con)[s]
        self.con.execute("UPDATE prices SET close = (SELECT close FROM prices WHERE symbol=? AND date=?) / 5 WHERE symbol=? AND date=?",
                         (s, DAYS[1], s, DAYS[2]))
        self.con.execute("UPDATE prices SET open = close WHERE symbol=?", (s,))
        self.assertEqual(len(fund._splits(self.con, DAYS[2])), 1)
        self.assertEqual(fund._positions(self.con)[s], (q * 5, cost / 5))
        self.assertEqual(fund._splits(self.con, DAYS[2]), [])            # only once
        fund.mark(self.con, self.cfg, DAYS[2])
        nav = dict(self.con.execute("SELECT date, nav FROM fund_nav").fetchall())
        self.assertAlmostEqual(nav[DAYS[2]] / nav[DAYS[1]], 1.055, delta=0.01)  # the stocks' normal ~5.5% rise, no 8% hole

    def test_a_split_is_found_even_when_the_day_has_no_price_yet(self):
        fund.rebalance(self.con, self.cfg, self.research(STOCKS[::-1]), DAYS[0])
        fund.mark(self.con, self.cfg, DAYS[1])
        s = STOCKS[-1]
        q = fund._positions(self.con)[s][0]
        self.con.execute("UPDATE prices SET close = close / 2 WHERE symbol=?", (s,))  # history restated for a 1:1 bonus
        self.con.execute("UPDATE prices SET open = close WHERE symbol=?", (s,))
        self.con.execute("DELETE FROM prices WHERE symbol=? AND date=?", (s, DAYS[2]))  # today's bar missing
        fund._splits(self.con, DAYS[2]), fund.mark(self.con, self.cfg, DAYS[2])
        fund._splits(self.con, DAYS[3])
        self.assertEqual(fund._positions(self.con)[s][0], q * 2)

    def test_a_suspended_stock_keeps_its_last_price_not_its_cost(self):
        fund.rebalance(self.con, self.cfg, self.research(STOCKS[::-1]), DAYS[0])
        s = STOCKS[-1]
        self.con.execute("UPDATE fund_positions SET last = 1.0 WHERE symbol=?", (s,))
        self.con.execute("DELETE FROM prices WHERE symbol=?", (s,))
        fund.mark(self.con, self.cfg, DAYS[1])
        h = [x for x in fund.summary(self.con, self.cfg)["holdings"] if x["symbol"] == s]
        self.assertEqual(h[0]["price"], 1.0)

    def test_days_missed_while_the_server_was_off_are_filled_in_when_nothing_traded_since(self):
        fund.rebalance(self.con, self.cfg, self.research(STOCKS[::-1]), DAYS[0])
        fund.mark(self.con, self.cfg, DAYS[1])
        fund.mark(self.con, self.cfg, DAYS[5])                         # off on DAYS[2..4]
        self.con.execute("INSERT INTO fund_trades VALUES (?, 'X', 'BUY', 0, 0, 0)", (DAYS[3],))  # it traded on DAYS[3]
        self.assertEqual(fund.fill_gaps(self.con, self.cfg, DAYS[6]), [DAYS[3], DAYS[4]])  # DAYS[2] had other holdings
        nav = dict(self.con.execute("SELECT date, nav FROM fund_nav").fetchall())
        self.assertTrue(nav[DAYS[1]] < nav[DAYS[3]] < nav[DAYS[4]] < nav[DAYS[5]])  # the stocks rise every day
        self.assertEqual(fund.fill_gaps(self.con, self.cfg, DAYS[6]), [])   # once
        self.con.execute("DELETE FROM fund_trades")                     # a split since the missed day: not filled
        self.con.execute("UPDATE prices SET close = close / 5 WHERE symbol=? AND date>=?", (STOCKS[-1], DAYS[5]))
        self.assertEqual(fund.fill_gaps(self.con, self.cfg, DAYS[6]), [])

    def test_the_dashboard_never_reads_the_whole_price_table(self):
        fund.rebalance(self.con, self.cfg, self.research(STOCKS[::-1]), DAYS[0])
        seen = []
        self.con.set_trace_callback(seen.append)
        fund.summary(self.con, self.cfg)
        self.con.set_trace_callback(None)
        for q in (x for x in seen if "FROM prices" in x):
            plan = str(self.con.execute("EXPLAIN QUERY PLAN " + q).fetchall())
            self.assertIn("SEARCH", plan, q)                             # a SCAN took 50 s on the laptop

    def test_weekly_scorecard_compares_the_week_with_the_nifty(self):
        self.assertIsNone(fund.scorecard(self.con, self.cfg, DAYS[4]))          # nothing valued yet
        fund.rebalance(self.con, self.cfg, self.research(STOCKS[::-1]), DAYS[0])
        from screener import agents
        agents.ensure(self.con)
        fri, last_fri = DAYS[11], DAYS[6]                                      # Fri 16 Jan, Fri 9 Jan
        for d in DAYS[:12]:
            fund.mark(self.con, self.cfg, d)
        self.con.execute("INSERT INTO agent_trades (day, agent, symbol, mode, pnl) VALUES (?, 'breakout', 'X', 'live', 12.5)",
                         (fri,))
        self.con.execute("INSERT INTO agent_trades (day, agent, symbol, mode, pnl) VALUES (?, 'quant', 'Y', 'live', -3)",
                         (last_fri,))                                         # last week: left out
        from unittest import mock
        with mock.patch.object(agents, "RECORD_FROM", "2026-01-01"):
            card = fund.scorecard(self.con, self.cfg, fri)
        navs = dict(self.con.execute("SELECT date, nav FROM fund_nav").fetchall())
        self.assertIn(f"this week: <b>{(navs[fri] / navs[last_fri] - 1) * 100:+.2f}%</b> vs Nifty", card)  # from last Friday
        self.assertIn("Breakout Bot: ₹+12.50 (1 trades, 100% won)", card)
        self.assertNotIn("Quant Bot", card)

    def test_scorecard_still_sends_the_agents_week_while_the_fund_is_paused(self):
        from unittest import mock
        from screener import agents
        agents.ensure(self.con)
        self.con.execute("INSERT INTO agent_trades (day, agent, symbol, mode, pnl) VALUES (?, 'quant', 'Y', 'live', -3)",
                         (DAYS[11],))
        with mock.patch.object(agents, "RECORD_FROM", "2026-01-01"):
            card = fund.scorecard(self.con, self.cfg, DAYS[11])                # no fund_nav rows: fund paused
        self.assertIn("Quant Bot: ₹-3.00 (1 trades, 0% won)", card)
        self.assertNotIn("Paper fund", card)

    def test_live_ic_is_measured_a_month_later_and_dropped_stocks_are_sold(self):
        fund.rebalance(self.con, self.cfg, self.research(STOCKS[::-1]), DAYS[0])
        fund.mark(self.con, self.cfg, DAYS[20])
        self.assertIsNone(self.con.execute("SELECT ic FROM fund_ic").fetchone())   # month not over yet
        fund.mark(self.con, self.cfg, DAYS[21])
        self.assertAlmostEqual(self.con.execute("SELECT ic FROM fund_ic").fetchone()[0], 1.0)  # ranking was perfect

        moved = fund.rebalance(self.con, self.cfg, self.research(STOCKS), DAYS[21])  # ranking flipped
        self.assertEqual(len(moved["sold"]), 10)
        self.assertEqual(sorted(fund._positions(self.con)), STOCKS[:10])
        s = fund.summary(self.con, self.cfg)
        self.assertEqual(len(s["holdings"]), 10)
        self.assertEqual(s["live_ic"], 1.0)


class ServerCare(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.con = db.connect(os.path.join(self.dir.name, "t.db"))
        self.addCleanup(self.con.close)

    def test_backup_keeps_the_tables_that_cant_be_downloaded_again(self):
        import sqlite3
        from screener import agents
        agents.ensure(self.con)
        self.con.execute("INSERT INTO agent_trades (day, agent, symbol, mode) VALUES ('2026-11-20', 'quant', 'SBIN', 'live')")
        self.con.execute("INSERT INTO prices VALUES ('SBIN', '2026-11-20', 1, 1, 1, 1, 1)")
        path = os.path.join(self.dir.name, "b.sqlite")
        fund.backup(self.con, path)
        b = sqlite3.connect(path)
        self.assertEqual(b.execute("SELECT symbol FROM agent_trades").fetchall(), [("SBIN",)])
        self.assertNotIn("prices", {r[0] for r in b.execute("SELECT name FROM sqlite_master")})  # re-downloadable
        b.close()

    def test_health_flags_a_dead_main_loop(self):
        from screener.intraday import IST
        self.con.execute("CREATE TABLE IF NOT EXISTS bot_state (key TEXT PRIMARY KEY, value TEXT)")
        old = (pd.Timestamp.now(tz=IST) - pd.Timedelta(hours=2)).isoformat()
        self.con.execute("INSERT INTO bot_state VALUES ('heartbeat', ?)", (old,))
        self.assertTrue(any("main loop" in x for x in fund.health(self.con)))
        self.con.execute("UPDATE bot_state SET value=? WHERE key='heartbeat'", (pd.Timestamp.now(tz=IST).isoformat(),))
        self.assertFalse(any("main loop" in x for x in fund.health(self.con)))

    def test_health_flags_unclosed_trades_and_a_missing_report(self):
        from screener import agents
        agents.ensure(self.con)
        self.con.execute("CREATE TABLE IF NOT EXISTS bot_state (key TEXT PRIMARY KEY, value TEXT)")
        self.con.execute("INSERT INTO agent_trades (day, agent, symbol, mode) VALUES ('2026-01-05', 'quant', 'SBIN', 'live')")
        db.set_state(self.con, "agents_last_cycle", "2026-01-05T15:25:00+05:30")
        bad = " ".join(fund.health(self.con))
        self.assertIn("never closed", bad)
        self.assertIn("report for 2026-01-05 was not sent", bad)

    def test_a_dead_tunnel_is_restarted_but_not_when_the_internet_is_down(self):
        from unittest import mock
        import requests
        from screener import tunnel
        proc, ends = mock.Mock(), []
        proc.poll = lambda: 0 if ends or len(asked) > 20 else None
        proc.terminate = lambda: ends.append(1)
        asked = []

        def get(url, timeout):
            asked.append(url)
            if "cdn-cgi" in url and internet or "trycloudflare" in url and alive:
                return mock.Mock(status_code=403)
            raise requests.ConnectionError()
        with mock.patch.object(tunnel.requests, "get", get), mock.patch.object(tunnel.time, "sleep"):
            for internet, alive, want in ((True, False, 1), (False, False, 0), (True, True, 0)):
                ends.clear(), asked.clear()
                tunnel.watch(proc, "https://x.trycloudflare.com", lambda t: None)
                self.assertEqual(len(ends), want)

    def test_an_unreachable_telegram_delays_messages_and_one_late_price_is_no_holiday(self):
        from datetime import datetime, timedelta
        from unittest import mock
        from screener import bot
        b = bot.Bot(load_config(), self.con)
        with mock.patch.object(bot.telegram, "configured", return_value=True), mock.patch.object(bot, "log"):
            with mock.patch.object(bot.telegram, "send", return_value=False):
                b.say("one"), b.say("two")
                b.send_waiting()
            got = []
            with mock.patch.object(bot.telegram, "send", side_effect=lambda t, **k: got.append(t) or True):
                b.send_waiting()
            self.assertEqual(got, ["one", "two"])
            t = datetime(2026, 11, 30, 9, 26, tzinfo=bot.IST)
            with mock.patch.object(bot.wallet, "live_prices", return_value={}):
                self.assertFalse(b.trading_today(t))
            with mock.patch.object(bot.wallet, "live_prices", return_value={"SBIN": (1.0, t)}):
                self.assertTrue(b.trading_today(t + timedelta(minutes=6)))

    def test_a_yahoo_download_leaves_nothing_open(self):
        import weakref
        from unittest import mock
        from screener.config import yahoo_download

        class Handle:
            pass
        left = []

        def download(*a, **k):
            h = Handle()
            h.me = h  # a cycle, like yfinance's: only the garbage collector frees it
            left.append(weakref.ref(h))
            return "prices"
        with mock.patch("yfinance.download", download):
            self.assertEqual(yahoo_download(["X.NS"]), "prices")
        self.assertIsNone(left[0]())

    def test_the_dashboard_key_never_reaches_the_log(self):
        from unittest import mock
        from screener import bot
        f = Path(self.dir.name) / "b.log"
        with mock.patch.object(bot, "LOG_FILE", f), mock.patch("builtins.print"):
            bot.log("link https://a.trycloudflare.com/?k=SECRET-123_x rest")
        self.assertNotIn("SECRET", f.read_text(encoding="utf-8"))

    def test_one_failed_evening_step_does_not_stop_the_fund(self):
        from unittest import mock
        from screener import bot
        b, said = bot.Bot(load_config(), self.con), []
        today = bot.datetime.now(bot.IST).date().isoformat()
        self.con.execute("INSERT INTO prices VALUES ('^NSEI', ?, 1, 1, 1, 1, 1)", (today,))
        boom = mock.Mock(side_effect=RuntimeError("boom"))
        with mock.patch.object(bot, "log"), mock.patch.object(bot.prices, "nse_day", return_value=1), \
                mock.patch.object(bot.pipeline, "update_all"), mock.patch.object(bot.paper, "update", boom), \
                mock.patch.object(b, "refresh_strategies", boom), mock.patch.object(b, "cmd_picks", boom), \
                mock.patch.object(bot.dips, "best_dips", boom), mock.patch.object(bot.fund, "save_backup", boom), \
                mock.patch.object(bot.fund, "health", return_value=["x"]), \
                mock.patch.object(bot.fund, "evening", return_value="FUND"), \
                mock.patch.object(bot.fund, "scorecard", return_value=None), \
                mock.patch.object(b, "say", side_effect=lambda t, **k: said.append(t)):
            b.daily_job()
        self.assertIn("FUND", said)
        self.assertTrue(any("needs a look" in t for t in said))

    def test_dashboard_needs_the_key_only_from_the_internet(self):
        from screener import web
        k = web.key(self.con)
        self.assertEqual(web.key(self.con), k)                                    # made once, then kept
        net = {"Cf-Connecting-Ip": "1.2.3.4"}
        self.assertEqual(web.allowed({}, {}, k), (True, False))                   # home Wi-Fi
        self.assertEqual(web.allowed(net, {}, k), (False, False))                 # internet, no key
        self.assertEqual(web.allowed(net, {"k": ["wrong"]}, k), (False, False))
        self.assertEqual(web.allowed(net, {"k": [k]}, k), (True, True))           # Telegram link: sets the cookie
        self.assertEqual(web.allowed({**net, "Cookie": f"a=1; k={k}"}, {}, k), (True, False))

    def test_dashboard_script_has_no_syntax_error(self):
        import shutil
        import subprocess
        node = shutil.which("node")
        if not node:
            self.skipTest("node not installed")
        s = (Path(__file__).resolve().parent.parent / "screener" / "dashboard.html").read_text(encoding="utf-8")
        js = os.path.join(self.dir.name, "d.js")
        Path(js).write_text(s[s.rindex("<script>") + 8:s.rindex("</script>")], encoding="utf-8")
        r = subprocess.run([node, "--check", js], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)  # one stray quote blanks the whole page

    def test_nse_dates_and_numbers_are_read(self):
        from screener import flows
        self.assertEqual(flows._day("20-NOV-2026"), "2026-11-20")
        self.assertEqual(flows._day("04-Oct-2025 18:13"), "2025-10-04")
        self.assertIsNone(flows._day("-"))
        self.assertEqual(flows._num("1,234.5"), 1234.5)
        self.assertIsNone(flows._num("-"))


if __name__ == "__main__":
    unittest.main()
