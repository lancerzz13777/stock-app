# Decisions

## Quant system (started 19 Nov 2026)

**Goal:** a personal quant research and paper-trading system in the style of a quant fund, at ₹0 cost.

**What we copy from firms like Jane Street, and what we don't:**
- Their famous edge is market making and arbitrage at microsecond speed. That needs exchange co-location and membership, which free tools can't provide, so it's out of scope.
- What we copy is the method every quant desk uses:
  1. ideas become numbers (alphas);
  2. each is measured by IC on data it was not tuned on;
  3. the alphas are combined;
  4. the combination is turned into a portfolio after costs;
  5. results are discounted for luck;
  6. live results are watched against the backtest.

**Defaults chosen (change any of them in this file):**
- **Code location:** inside stock-app (`screener/quant.py`), so it reuses the price database, charges and walk-forward split. No new repo.
- **Holding period:** monthly (21 trading days), non-overlapping, so the t-stats are honest. Daily data only.
- **Combined weights:** each alpha's mean IC in the choosing years, keeping only alphas with |t| ≥ 2. Weights are never fitted on the unseen years.
- **Luck check:** Deflated Sharpe (Bailey & López de Prado 2014), counting every alpha tried. Below 95% is labelled "could be luck".
- **Positions:** long-only. Retail delivery trades can't be shorted, so short ideas wait for F&O paper trading.

**First result (19 Nov 2026, PC data up to 22 Oct 2026):**
- The combined score predicts next month's returns on unseen years: IC +0.05, t 2.4.
- A top-10 long-only portfolio built from it did NOT beat the Nifty after charges (+5.1%/yr vs +5.8%/yr). The Deflated Sharpe says the result could be luck (19%).
- Conclusion: the signal is real, but how it is turned into trades loses it. That is Phase 2.

**Phase 2 result (19 Nov 2026):**
- Holding the top 25 instead of the top 10 turned the signal into returns: +8.9%/yr on unseen years vs Nifty +5.8%/yr, worst fall 16% vs 24%.
- The variant with sizing by calmness and max 5 per sector did slightly better on unseen years (+9.4%). It isn't used, because it wasn't the best on the choosing years.
- The luck check rose to 39% across the 13 ideas tried. Better, but still not proof. Live paper trading (Phase 5) is the real test.

**Trading agents (19 Nov 2026):**
- Four paper day-traders, ₹10,000 a day each, no leverage, stop on every trade, out by 3:15.
- They are program agents, not Claude agents: free, and they run all day without usage limits.
- They run on the PC through `agents.bat`, and the process keeps the PC awake while it runs.
- 80-day backtest after charges: Breakout +₹903, Trend Rider −₹1,471, Bounce −₹1,530. Quant can't be backtested honestly, because its picks are today's.
- The losing agents keep running on paper as the live check. No retuning on the same days.

**Phase 3 (20 Nov 2026): India-only free data.**
- NSE delivery % (the share of traded stock taken into demat) is free from 14 Nov 2019.
- FII/DII flows and bulk/block deals have no free history, so they can't be tested. Skipped.
- Results dates are events, not a ranking. Skipped.
- Delivery % is the strongest alpha found so far: t 3.8 in the choosing years and 4.0 on unseen years. Delivery surge (last week vs its 3-month normal): t 2.2 / 4.0.
- The combined score's IC on unseen years rose from 0.050 to 0.062.

**Phase 4 (20 Nov 2026): survivorship-free history.**
- Source: NSE's daily files for 10 years, every stock that traded, including delisted ones. ETFs are removed (fund ISINs start with INF).
- Found and fixed in the whole app: NSE's "previous close" is NOT split-adjusted.
  - The evening update had been missing splits since 5 Nov: 5 stocks were repaired on the PC and the laptop.
  - Splits are now detected as a 40%+ jump at the open, which daily price bands rule out for normal trading.
- Stocks that stop trading now count at their last price, not "flat".
- Results on unseen years, top 25: +11.6%/yr on all NSE stocks vs +11.7%/yr on listed-today stocks. The Nifty did +8.3%/yr. Worst fall −16% vs Nifty −14%.
  - Survivorship bias barely moved the 25-stock portfolio, but cut top 10 from +10.5% to +6.6%. Concentrated portfolios are hit hardest by stocks that die.
- Luck check (Deflated Sharpe, 15 ideas): 18%. The edge is not proven yet. Phase 5 (live paper fund) is the real test.

## Phase 5: live paper fund (20 Nov 2026)
- Runs inside the bot's evening job on the laptop: every 21 trading days it re-runs the quant engine and moves a ₹10 lakh paper portfolio to its picks, with the recipe that won on the choosing years. It is valued every evening against the Nifty.
- Fills at that evening's NSE close with every delivery charge. This flatters it slightly: a real buyer gets the next morning's price.
- Stocks it keeps are not resized, which matches the backtest and saves charges. Expensive shares round down to whole shares, and the leftover stays as cash.
- Alpha decay check: each re-balance stores the full ranking. A month later its live IC is measured and shown next to the backtest IC (about 0.06). If live IC stays near 0 for 6+ months, the edge has faded.
- 22 Nov 2026: ranking moved to the PC. On the 1.8 GB laptop the quant engine ran out of memory, slowed to a crawl and never finished, so the fund made no buy on 20 Nov. The PC now ranks using the full history including delisted stocks, and sends a small plan to the laptop over ssh (`push-plan`, daily 8:30 PM task that skips if the plan is under 6 days old). The laptop only trades the plan; a plan more than 10 days old isn't traded. The first buy was made on 20 Nov closing prices: 25 stocks, 3% cash.
- Where to see it: a Telegram line in each evening report, a message at each re-balance, and a section on the dashboard.

## Phase 6: pairs trading research (22 Nov 2026)
- Method: the distance method of Gatev, Goetzmann & Rouwenhorst (2006). A year picks the 20 closest pairs among the top 200 most-traded stocks (a stand-in for F&O). The next 6 months trade the gap: open at 2 sd (or 1.5 sd), close when the lines cross. A new set starts every month. Walk-forward only, with delisted stocks included, at 0.07% cost per leg per side.
- Result on the unseen years: the best version (same sector, 1.5 sd) made +0.8%/yr against 6.5% from a liquid fund. Sharpe was negative and the t-stat 0.5. It won 65% of trades, but the wins were tiny.
- Even with zero costs it made only +1.7%/yr, so the costs aren't what kills it: the signal itself is gone on NSE's liquid stocks. That matches later studies showing pairs profits fading as markets got faster.
- Decision: don't build F&O pairs paper trading. `python main.py pairs` re-runs the test if the data or the idea changes (for example, cointegration-based pairs).

## Server care and honest numbers (22 Nov 2026)
- Health alarm: the PC's 8:30 PM task asks the laptop how it is. A main loop silent for over 20 minutes (the bot writes a heartbeat every 5), no evening update for 4+ days, or agents that skipped a trading day all send "🚨 Stock bot needs a look" to Telegram from the PC. If the laptop doesn't answer at all, that alarms too.
- Backups: the same task has the laptop copy the tables that can't be downloaded again (agent trades, fund, wallet, state, chat, collected NSE data) into `data/backup.sqlite`, then copies it to `data/server-backups/` on the PC. 14 days are kept. Prices aren't backed up because they can be downloaded again.
- "Database is locked": long jobs held a write open while waiting on Yahoo or NSE (25 stocks at a time, and a 2-minute rate-limit sleep). They now commit after each stock, feed or day, so the bot's other jobs never wait long.
- Strategy Lab on the full history: it runs on the PC with delisted stocks included, and the result is sent to the laptop with the weekly plan. The laptop keeps the PC's result for 35 days instead of re-running on listed-today stocks. First honest run (22 Nov): the winner, Risk-adjusted momentum, made +9.9%/yr on unseen years against the Nifty's +9.3%, with a worst fall of −68%. On listed-today stocks the Lab had shown +32.9%/yr. Most of that gap came from stocks that later went bust being left out. Any number from listed stocks only is labelled "⚠️ listed stocks only, so flattered".
- Who-is-buying data collected every evening: FII/DII net buying, bulk and block deals, results dates. NSE gives these for the current day only, so collecting daily is the only free way to build a history. They become testable in a year or two.
- Insider trades: NSE's history works from 2019 up to early 2026. Recent months come back empty from the same API (checked 22 Nov from both machines), so the daily count reads 0. `python main.py flows-backfill` saves the history for testing an insider-buying alpha.

## Agents trimmed, and a better quant fund (23 Nov 2026)
- Bounce Bot and Trend Rider retired: both lost in their ~80-day backtests (−₹1,629 with 22% of trades won, −₹1,424 with 32% won) and in their first live days. Breakout Bot, the only one that made money in testing (+₹810, 157 trades), gets their money: ₹30,000 a day, up to ₹10,000 a trade, 3 trades. Quant Bot stays at ₹10,000. Their past trades stay on the dashboard.
- Next-morning prices: a re-balance is decided in the evening and traded at the next trading day's opening price, not the close already seen when deciding. This removes a small flattering bias. The backtest still uses closes, so live and backtest differ slightly.
- Weekly scorecard every Friday evening on Telegram: the fund vs the Nifty this week and since the start, best and worst holdings, live IC, and the agents' week.
- Sector-relative ranking tested (each stock ranked only against its own sector) on the full history, delisted stocks included. On the choosing years it lost: Sharpe 0.62 vs 0.77 for market-wide ranking, and test IC 0.057 vs 0.062. It did a little better on the unseen years (+12.0%/yr vs +11.6%), but choosing it for that would be peeking at the test. Not used.

## Phase 8: insider-buying research (23 Nov 2026)
- Data: about 73,000 NSE insider filings (promoters, directors, key staff, employees), Jan 2019 to early 2026, from `python main.py flows-backfill`. A filing counts only after the date it was made public, so there's no peeking.
- Test: each month, rank stocks by open-market buying minus selling by their insiders over the last 90 days (scaled by daily turnover). Two other versions: all insiders including employees, and the number of promoter/director buy filings. Same stocks, filters and one-month returns as the quant engine.
- Choosing years (Apr 2019 to Nov 2022): stocks insiders bought beat the rest by about +1% a month (t ≈ 3).
- Unseen years (Nov 2022 to Feb 2026): +0.13% a month (t 0.4) for promoters/directors, and +0.12% for buy counts. The all-insiders version showed +0.40% (t 1.4): not significant, and choosing it after seeing that would be peeking. Rank IC was about 0 in the test.
- Decision: not added to the fund. The effect faded, much like pairs trading did. NSE's insider feed has also been empty since spring 2026, so it couldn't run live anyway. `python research/insider_signal.py` re-runs the test if the data comes back.

## Research paused (23 Nov 2026)
- No new phases for now. Three ideas tested since Phase 5 (pairs, sector-relative ranking, insider buying) didn't beat the current fund, and every extra idea tried makes the kept one's luck check weaker.
- The fund and Breakout Bot run unchanged, with a check every Friday. Checkpoints: Breakout after about 3 months (100+ trades; Feb 2027), the fund's live IC at 6 months (May 2027) and 12 months (Nov 2027). Only after 12 months, consider a small real-money trial.
- Next research when there's enough history: FII/DII flows and bulk/block deals, collected daily since 22 Nov 2026 (about Nov 2027).

## Agent trades are a record, not a replay (27 Nov 2026)
- Bug: every 5 minutes the agents replayed the whole day from Yahoo's 5-minute candles and rewrote the day's trades. When the laptop's internet dropped (25 Nov) or the candles came back partial or revised, the replay changed or emptied the record. 25 and 26 Nov were wiped, so no 3:31 report was sent and the totals were wrong. Revised candles also produced "hindsight" trades: a buy stamped 9:30 that first appeared at 10:58 (MUTHOOTFIN, 25 Nov), and 9 different Quant Bot buys announced on 26 Nov for a bot allowed 4.
- Fix: a recorded trade is never deleted, a closed trade is final, and a new trade counts only if it's on a candle newer than the last cycle saw. A cycle with stale prices for more than 30% of stocks is skipped. Anything still open after 3:15 is closed at the 3:15 price. The log now keeps whole messages (it cut them at 300 characters).
- Restored from the bot's own messages: Breakout Bot's 6 trades on 25–26 Nov (−₹676.34; MUTHOOTFIN left out as hindsight). Quant Bot's trades on those days can't be rebuilt honestly and aren't counted. Its announced sells were −₹31.04 (25 Nov) and −₹29.97 and −₹15.00, plus one unknown (26 Nov).

## Full audit (29 Nov 2026)
Corrections to what was written before (the 27 Nov section above and commit d48514b are partly wrong):
- What emptied 25–26 Nov was never proven. Deleting and rewriting the day on every cycle made it possible; the internet drop is only a guess.
- The restore from the bot's messages was incomplete: the log cut messages at 300 characters. 3 of 4 announced Breakout trades (25 Nov) and 3 of 7 (26 Nov) were put back, so the −₹676.34 isn't a real total. The backup meant to be taken before that write failed (wrong file name).
- Agent profit and loss for 20–27 Nov is unreliable on every day. Nothing was deleted: `RECORD_FROM` in `agents.py` leaves those days out of totals and lessons. Setting it back undoes that.
- "₹10,000 a trade" for Breakout Bot was not true: lessons could raise it (up to ₹13,930 happened). Now it is a limit.
- +₹810 was measured on the days the rules were chosen on; it isn't evidence of an edge.

What was wrong, and the fix:
- Dashboard "Loading": every visit read all 4 million price rows (28–50 s on the laptop's disk). Now only the held stocks are looked up. It also reads without waiting for the bot's writes, answers errors instead of hanging up, explains an old link, and a dead tunnel is noticed and reopened.
- Agents carry on from the recorded trades instead of replaying the day. Stops are saved, a buy needs a candle at most 20 minutes old, and each step is saved whole or not at all. Unfinished trades are settled on real candles, never on a made-up price.
- One late quote at 9:26 could switch trading off for the whole day; one failed evening step could skip the fund; a failed Telegram send lost the message; the 3:31 report was marked done before it was sent. All fixed and tested.
- Other fixes: splits in the fund, database locks during NSE downloads, the Gemini and dashboard keys in logs, nightly backups on the laptop, and health checks for the dashboard, unclosed trades, missing reports and old picks.
- The learned or equal mix in the quant engine was picked by its unseen-years result (peeking). It is now picked on the choosing years, so the backtest figures stored before 29 Nov are slightly flattering and the next ranking can differ.

## First live day after the audit (30 Nov 2026)
- The audit's split fix missed TECHM's 1:1 bonus: it compares with the last saved price, a column that was still empty that day. Corrected by hand with the same code: 22 to 44 shares, fund value of 30 Nov from 985,824 to about 1,006,735. Days before it are unaffected. A 25-40% jump is now announced, not guessed at.
- Exits at 3:15 were not possible for F&O stocks: since 3 Aug 2026 they stop normal trading at 3:15 (from 7 Dec: 3:30). All exits now use the 3:10 candle and never an auction price. The weekly backtest changes with it.
- "database is locked" came from a read followed by a write in one transaction while another thread saved. The agents' step now takes the write lock first (reproduced in a test).
- Sales made during the 3:31 report are announced, and the health check reads the day's errors, skipped checks and picks older than 8 days.

## Why the errors and why no profit (1 Dec 2026)
Asked for by Ayush. Three independent reviews (code, profit, published evidence) and one pre-set test.

Why errors kept coming (about 52 bugs counted from git, by hand):
- 15 records not safe against restarts or rewrites, 11 assumptions about Yahoo/NSE data never tested, 7 claims never verified, 6 market rules missed, the rest threads, the real laptop, secrets and UI.
- Several came from earlier fixes. The 29 Nov audit itself broke the day-trade paper test (9:30-9:35 signals thrown away; 4 on 30 Nov, put back) and shipped a split fix that could not see the first split.
- Changed now: a trade is only bought on the newest candle and never ended by a candle already seen; splits are found even if the day's price is late; suspended stocks keep their last price; wallet moves are locked; nightly checks that the fund's cash and dates add up; holdings that jump 12%+ are announced.
- Rule from now on: a replay with failures before every deploy, and no figure without a script that makes it.
- Known and open: bonuses other than 1:1 are only announced (no free ratio feed wired in); demergers look like splits; dividends are not credited; the backtest re-weights kept stocks for free while the fund does not (so "matches the backtest" was wrong); the Rs 50 filter uses prices adjusted by later splits; no holiday calendar for special sessions; no adjustment for splits in the practice wallet; unsent messages are kept in memory only.

Why no profit:
- Breakout Bot (254 trades, 85 days): +0.289% a trade before costs, 0.204% costs, +0.085% after (t 1.0). At double slippage -0.015%. All of it is the 9:30 candle; without it the edge is -0.014% before costs. 144 other settings: none reaches t 2.
- Quant Bot: needs +0.22% in a day to pay its costs; the average liquid stock made 0.00%.
- The fund: about +2.7%/yr over the Nifty (t 0.48) after realistic fills, unseen months, and behind the average eligible stock. An edge that size can't be proven by waiting (137 years); IC needs about 28 months. The Feb/May/Nov 2027 checkpoints can only catch a plain failure.
- The reported 11.6% was the fixed mix at closing prices; the fund trades the learning mix at the next open.

Four best-evidence strategies, rules fixed before any result (`python research/evidence_test.py`), 2018 to 20 Nov 2026, after charges, slippage and tax, pass = better return AND Sharpe than the Nifty in both halves: none passed.
- Low volatility 30: 9.8% vs 9.7%, Sharpe 0.76 vs 0.64, worst fall -28% vs -38% (t 0.04).
- Slow momentum 30: 11.8% vs 9.7%, Sharpe 0.62 vs 0.64, worst fall -44% (t 0.40). Lost the first half.
- Fixed mix 70/15/15 Nifty/gold/liquid: 11.5% vs 11.2%, Sharpe 1.06 vs 0.80, worst fall -25% vs -36% (t 0.10). Lower return in the first half.
- Dual momentum: 8.2% vs 10.5% (t -0.35).
- Yahoo's ETF split history was broken (a 99x day); it was repaired by rule, after the first run showed it. 186 bonuses under 40% in the stock data were adjusted with Yahoo's history before the first run. The liquid fund is assumed at 5.5%/yr.

## Every loss explained (3 Dec 2026)
- Asked for by Ayush: "on every loss find a pattern and keep it in memory". Each losing sale message now shows the conditions when it was bought and the agent's weakest of them (trades, win rate, average) from its whole record.
- A single loss does NOT create a rule: a condition is only skipped when learn() finds it losing in older AND newer trades (t <= -1.5, 8+ trades). Rules from single losses would remove most trades and fit noise.
- The laptop was off from 1 Dec 13:51 IST (abrupt, no shutdown logged; internet dropped from about 11:30) to 3 Dec 00:55. 2 Dec was missed; the 6 trades left open on 1 Dec are settled from 1 Dec's real candles at the next 3:31 report.

## Roadmap

| Phase | What | Status |
|---|---|---|
| 1 | Research engine: 9 alphas, IC/t-stat, walk-forward mix, charges, Deflated Sharpe (`python main.py quant`, menu Q) | done |
| 2 | Portfolio construction: 4 ways to build the portfolio, the best one chosen on the choosing years only | done |
| 3 | India-specific free data: NSE delivery % (from Nov 2019), 2 alphas, updated every evening | done |
| 4 | Survivorship-free history: 10 years of NSE files incl. 1,000+ delisted stocks, ETFs removed, split-adjusted (`python main.py history`, PC only) | done |
| 5 | Live paper fund: the bot rebalances a paper portfolio monthly; live vs backtest IC tracked to catch alpha decay | started 20 Nov 2026 |
| 6 | Pairs / stat-arb on sector pairs (needs shorting, so F&O paper only) | researched 22 Nov 2026: no edge, not built |
| 7 | Better quant fund: next-morning prices, weekly scorecard, sector-relative ranking tested | done 23 Nov 2026 (sector-relative not used: lost on the choosing years) |
| 8 | Insider-buying signal (NSE insider filings since 2019) | researched 23 Nov 2026: worked 2019-22, gone since; not used |

## One ₹10,000 pot a week (10 Dec 2026)
Ayush: "reset the fund, not the memory… from today all you have is 10,000 rupees… make a profit in a week."
- **All money = ₹10,000 a week for the two agents.** Breakout up to ₹3,300 a trade and ₹6,600 at once (3 a day);
  Quant up to ₹1,500 a trade and ₹3,000 at once (2 a day). Caps add up to ₹9,600, so even after the loss limit
  they never use more than the pot holds. Weeks run Thu–Wed from 10 Dec; each week starts a fresh ₹10,000.
- **Stop when ahead, stop when behind:** the week's closed trades up ₹150 → no new trades until next week
  (profit kept); down ₹300 → the same. With no real edge (none is proven yet: Breakout −₹309, Quant −₹30 since
  30 Nov) this makes a profitable week about 2 in 3, but a losing week loses ~₹300 instead of ~₹150:
  it raises the chance of a profit, not the average profit. No rule can promise a profit in a week.
- **Memory kept:** lessons, size cuts and avoid rules carry on unchanged.
- **The ₹10 lakh paper fund is paused** (`fund.enabled: false`). Its holdings, trades and daily values were copied
  to `fund_positions_archive_20261210`, `fund_trades_archive_20261210`, `fund_nav_archive_20261210` and its cash
  to app_state `fund_archive_20261210` (₹10,15,305, +1.5% vs Nifty +0.6% since 20 Nov), then cleared.
  Its rankings and IC checks (fund_scores, fund_ic, fund_plan) are kept for the 2027 checkpoints.
- Reports: the 3:31 board shows the week pot; Telegram says once when a week locks or stops.

## Fixing the agents' losses (10 Dec 2026)
Backtested Breakout variants on ~90 days of real 5-minute bars (276 trades). Net P&L after charges, split
older half / newer half (the app's own "pattern must hold in both" rule):
- Current 1% stop: **−₹671** (old −639, new −32) — the stop was cut short too often.
- **Stop 2%: +₹443 (old +26, new +416)** — positive in both halves. **Adopted.**
- Stop 1.5%: +₹251 but old half −79 (fails the both-halves rule).
- Skipping stocks already up >2% at entry: −₹1,691 — much WORSE. The earlier "it buys after the jump"
  guess was wrong: the strong movers are its better trades. Not adopted.
Changes made:
- Breakout stop widened from 1% to 2% of the opening range (target stays 2x risk).
- Tiny leftover-cash trades skipped: a trade below half the agent's per-trade size just pays charges.
- Quant left as-is (near break-even, −₹67 over 30 trades; its drag is charges, already cut by the smaller
  ₹1,500 x 2 size). It has no intraday edge to tune and its picks aren't in history to backtest.
Honest note: 276 trades over 3 months is thin. +₹1.7 a trade is a tiny edge and the older half was almost flat.
This improves the odds, it does not guarantee a profitable week.

## Breakout lets winners run; Yahoo reset (22 Dec 2026)

- **Bug:** 21-22 Dec were normal trading days but the bot read them as holidays. After the network cable dropped,
  yfinance kept a broken session for the life of the process, so every 5-minute check failed silently. Now a failed
  check resets Yahoo's session, and after 10:00 Telegram says "no live prices" instead of staying quiet.
- **Re-test on 100 days (27 Jul-18 Dec), Breakout Bot, after charges.** The 2x-risk target fell to -Rs 13 once the
  bad days of 10-18 Dec were in (it was +443 on 94 days): its edge was too thin to trust.

  | Exit | Net | 1st third | 2nd third | 3rd third | without best 3 trades |
  |---|---|---|---|---|---|
  | target 2x (old) | -13 | -152 | +395 | -257 | -387 |
  | target 3x | +789 | -72 | +861 | 0 | +230 |
  | trail 1% | -28 | -199 | +41 | +130 | -525 |
  | trail 2% | +1,471 | +194 | +782 | +495 | +809 |
  | **trail 2% + target 4x (adopted)** | **+1,895** | **+193** | **+1,201** | **+502** | **+1,154** |

  Up in 17 of 22 weeks under the weekly pot rules (old exit: 10 of 22).
- **Tried and dropped:** only buying when 50/55/60% of stocks are up (no better; 50% much worse), late-day momentum
  (-422 to -543), VWAP reclaim (-710). Weekly limits changed little, so they stay at -300 / +150.
- **Caveat:** about 15 variants were tried on the same 100 days, so the real result will be lower than +1,895. The
  pattern (tight exits lose, letting winners run wins) held across every neighbouring setting, which is why it was
  adopted. Quant Bot is unchanged: its picks can't be backtested.

## Why the agents lose, and what replaced them (29 Dec 2026)
Ayush: "fix these issues and make the agents profitable." Live since 10 Dec: -Rs 415 on 50 trades.

- **The 10 and 22 Dec backtests were wrong (my mistake).** They tested past days on every stock in the candle table,
  including ones that only joined the 100 most-traded list later, often because they had jumped. With the list known
  the evening before each day, 106 days (27 Jul-29 Dec): trailing exit **+1,858 becomes -106**, old 2x exit +422 becomes -383.
  Fixed in `intraday.liquid_by_day`, used by the agents' backtest and by the one that switches the day-trade alerts.
- **Breakout has no edge to tune:** all 2,720 first signals average -0.06% before charges (t -2.3).
- **The cause:** from 2016 to 2026 the average liquid stock falls 0.09-0.13% from open to close, and a round trip costs
  0.21%. 20 simple rules fixed before any result (`python research/intraday_10y.py`, 10 years, delisted stocks
  included, picked on 2016-21, checked on 2022-24 and 2025-26): 18 lose in the checking years, most by a lot.
- **Short-selling the biggest gap-ups** looked good (+0.26 / +0.17 / +0.13%), but not after a penalty for stocks locked
  at the upper circuit, which can't be bought back (+0.08 / -0.34 / 0.00%). Dropped.
- **Gap Bot (adopted, paper):** when the median stock opens 0.3%+ lower, buy the 3 that opened down the most. Net per
  trade with a 3% stop and stocks under Rs 3,200: +0.75% (123 days), +0.27% (77), +0.31% (53). Without a stop +1.03,
  +0.28, +0.08. The average stock on the same days: -0.13, -0.04, 0.00.
- **Not proven:** since 2022 about +0.25% a trade (t about 1.25), roughly half the days won. That is a few hundred
  rupees a year on Rs 9,600, with losing years (2022). In the real engine, 27 Jul-29 Dec: 10 days, 30 trades, -Rs 87.
  The test buys at the open; the bot buys at 9:35. Judge it after about 25 trading days of its own.
- **Breakout Bot and Quant Bot retired.** To bring one back, move it from RETIRED to AGENTS in `screener/agents.py`.

## Searching 2,816 day-trade rules (29 Dec 2026)
Ayush asked for one profitable day-trade strategy from 10 years of data. `python research/intraday_search.py`,
rules fixed before any result: 11 things known at the open x top/bottom x 3 or 5 stocks x long/short x 4 stops
x 8 market moods. Choose on 2016-21 (t >= 3), then 2022-24 (t >= 2), then 2025-26 (> 0).
- Luck alone makes the best of 2,816 tries reach about t 4.0. **None passed all three steps.** 5 passed the first.
- 80 were positive in all three periods; the top 14 are all one idea: buy the stocks that opened down the most on a
  morning the whole market opens lower. That is Gap Bot, which stays as it is.
- Market opening 0.5%+ lower instead of 0.3%: per trade better in every period, one losing year instead of three,
  but less money over 10 years on Rs 1 lakh (Rs 1,12,950 vs Rs 1,34,423; since 2022 Rs 39,985 vs Rs 46,704). The days in
  between still made a little, so the 0.3% line is kept.
- Buying at 9:30 instead of the 9:15 open, 10 gap-down days of 5-minute data: +0.36% vs +0.45% before costs on average,
  so the bot's later buy costs little. 10 days are too few to be sure.
- Everything else, including every short and every rule for normal days, loses after costs in the later years.

## Skipped price checks were too many open files, not the internet (2 Jan 2027)
- **Seen:** 28 Dec-1 Jan the agents skipped 12-22 price checks a day ("0 of 100 stocks"), news feeds failed too, and the
  skip lines were in systemd's journal but not in `bot.log`, so the health check said all fine.
- **Cause:** yfinance leaves files open after each download (measured on the laptop: about 200 per 100 stocks) until Python
  next cleans up. With several downloads at once the bot fits that pattern of hitting Linux's 1,024 limit: then no
  connection and no log line can be opened. The limit error itself was never logged, so this is inferred.
- **Fix:** every Yahoo download goes through `config.yahoo_download`, which cleans up straight after (stays flat at 136),
  and the limit is raised to 8,192. Confirm on the next trading day: the journal should show almost no skipped checks.
- **Results:** 1 Jan's three Gap Bot trades were settled on the real candles and no stop was touched, so they stand.
