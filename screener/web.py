"""Read-only dashboard for the trading agents: http://<computer>:8050 (standard library only).

GET /             the trades page (screener/trades.html): when each agent bought and sold, on a time line
GET /api/trades   its data, as JSON (?day=YYYY-MM-DD for an earlier day)
GET /old          the older dashboard (screener/dashboard.html)
GET /api          the older dashboard's data
Nothing here can change data or place an order.
Visits through the internet tunnel (screener/tunnel.py) need the secret key from the Telegram link;
home Wi-Fi visits don't.
"""
import hmac
import json
import secrets
import math
import sqlite3
import time
import traceback
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from . import agents, fund
from .db import connect, get_state
from .intraday import IST

PAGE = Path(__file__).with_name("dashboard.html")
TRADES_PAGE = Path(__file__).with_name("trades.html")


def _clean(x):
    """NaN -> None so the JSON is valid."""
    if isinstance(x, float) and math.isnan(x):
        return None
    if isinstance(x, dict):
        return {k: _clean(v) for k, v in x.items()}
    if isinstance(x, list):
        return [_clean(v) for v in x]
    return x


def data(con, day: str | None = None, cfg: dict | None = None) -> dict:
    from .bot import market_is_open
    now = datetime.now(IST)
    days = [r[0] for r in con.execute("SELECT DISTINCT day FROM agent_trades WHERE mode='live' ORDER BY day DESC")]
    day = day if day in days else (days[0] if days else now.date().isoformat())
    q = json.loads(get_state(con, "quant_picks") or "null") or {"picks": [], "at": None}
    picks = set(q["picks"])
    cols = ["agent", "symbol", "qty", "entry", "entry_time", "exit", "exit_time", "reason", "pnl"]
    trades = [dict(zip(cols, r)) | {"quant": r[1] in picks} for r in con.execute(
        f"SELECT {', '.join(cols)} FROM agent_trades WHERE mode='live' AND day=? ORDER BY entry_time, agent", (day,))]
    daily = [dict(zip(("day", "agent", "pnl", "trades"), r)) for r in con.execute(
        "SELECT day, agent, SUM(pnl), COUNT(*) FROM agent_trades WHERE mode='live' AND pnl IS NOT NULL "
        "AND day >= ? GROUP BY day, agent ORDER BY day", (agents.RECORD_FROM,))]
    board = lambda mode, d=None: agents.leaderboard(con, mode, d).to_dict("records")
    return _clean({
        "now": now.isoformat(timespec="seconds"), "market_open": market_is_open(now) and now.weekday() < 5,
        "last_cycle": get_state(con, "agents_last_cycle"), "day": day, "days": days, "cap": sum(a.cap for a in agents.AGENTS),
        "record_from": agents.RECORD_FROM,
        "names": {a.key: a.name for a in agents.AGENTS + agents.RETIRED},
        "agents": [{"key": a.key, "name": a.name, "idea": a.idea, "tested": a.tested, "per_trade": a.per_trade,
                    "max_trades": a.max_trades, "cap": a.cap} for a in agents.AGENTS],
        "trades": trades, "daily": daily, "today": board("live", day), "all_time": board("live"),
        "backtest": board("backtest"), "quant": q, "fund": fund.summary(con, cfg) if cfg and cfg["fund"].get("enabled") else None,
        "lessons": json.loads(get_state(con, "agents_lessons") or "null"),
    })


def trades(con, day: str | None = None) -> dict:
    """The trades page: every live trade of one day with its buy and sell times, and that day's 5-minute closes of the
    stocks traded (stored after the close; during the day the page shows the trades without the price line)."""
    from .bot import market_is_open
    now = datetime.now(IST)
    days = [r[0] for r in con.execute("SELECT DISTINCT day FROM agent_trades WHERE mode='live' AND day >= ? "
                                      "ORDER BY day DESC", (agents.RECORD_FROM,))]
    day = day if day in days else (days[0] if days else now.date().isoformat())
    cols = ["agent", "symbol", "qty", "entry", "entry_time", "exit", "exit_time", "reason", "pnl", "stop", "target",
            "context"]
    rows = [dict(zip(cols, r)) for r in con.execute(
        f"SELECT {', '.join(cols)} FROM agent_trades WHERE mode='live' AND day=? ORDER BY entry_time, agent", (day,))]
    for t in rows:
        t["context"] = json.loads(t["context"] or "null")
    bars: dict = {}
    syms = sorted({t["symbol"] for t in rows})
    try:
        for s, hm, close in con.execute(
                f"SELECT symbol, substr(ts, 12, 5), close FROM intraday_bars WHERE symbol IN ({', '.join('?' * len(syms))}) "
                "AND ts >= ? AND ts < ? ORDER BY ts", (*syms, day, day + "~")):
            bars.setdefault(s, []).append([hm, close])
    except sqlite3.OperationalError:
        pass  # no price table yet: the trades still show
    return _clean({
        "now": now.isoformat(timespec="seconds"), "market_open": market_is_open(now) and now.weekday() < 5,
        "last_cycle": get_state(con, "agents_last_cycle"), "day": day, "days": days,
        "agents": [{"key": a.key, "name": a.name, "idea": a.idea, "active": a in agents.AGENTS}
                   for a in agents.AGENTS + agents.RETIRED],
        "trades": rows, "bars": bars,
    })


def key(con) -> str:
    """The dashboard's secret key, made once and kept in the database."""
    from .db import set_state
    k = get_state(con, "dashboard_key")
    if not k:
        k = secrets.token_urlsafe(18)
        set_state(con, "dashboard_key", k)
    return k


def allowed(headers, query: dict, want: str) -> tuple[bool, bool]:
    """(allowed, set_cookie). Cloudflare adds Cf-Connecting-Ip to every visit from the internet; home visits have none."""
    if not headers.get("Cf-Connecting-Ip"):
        return True, False
    given = query.get("k", [None])[0]
    if given and hmac.compare_digest(given, want):
        return True, True
    for part in (headers.get("Cookie") or "").split(";"):
        name, _, value = part.strip().partition("=")
        if name == "k" and hmac.compare_digest(value, want):
            return True, False
    return False, False


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        u = urlparse(self.path)
        ok, self.set_cookie = allowed(self.headers, parse_qs(u.query), self.server.key)
        if not ok:
            self.send_error(403, "Open the dashboard from the link the bot sent on Telegram (/dashboard)")
            return
        if u.path in ("/api", "/api/trades"):
            day = parse_qs(u.query).get("day", [None])[0]
            try:
                body = self.server.answer(day, u.path)
            except Exception as e:
                from .bot import log
                log(f"Dashboard: {type(e).__name__}: {e}\n{traceback.format_exc()}")
                self.send_error(503, "Couldn't read the data, the page retries in 30 seconds")
                return
            self._send(body, "application/json")
        elif u.path in ("/", "/index.html"):
            self._send(TRADES_PAGE.read_bytes(), "text/html; charset=utf-8")
        elif u.path == "/old":
            self._send(PAGE.read_bytes(), "text/html; charset=utf-8")
        else:
            self.send_error(404)

    def _send(self, body: bytes, ctype: str):
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", "no-store")
        if self.set_cookie:  # remember the key so the page's own /api calls (and reloads) work
            self.send_header("Set-Cookie", f"k={self.server.key}; Max-Age=31536000; Path=/; HttpOnly; Secure; SameSite=Lax")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass  # the visitor closed the page before the answer arrived

    def log_message(self, *a):  # quiet: the bot's log is for trading events
        pass


def serve(cfg: dict, host: str = "127.0.0.1", port: int = 8050) -> None:
    con = connect(cfg["data"]["db_path"])
    agents.ensure(con)
    fund.ensure(con)
    ThreadingHTTPServer.daemon_threads = True
    srv = ThreadingHTTPServer((host, port), Handler)
    srv.key = key(con)
    con.close()
    recent: dict = {}

    def answer(day, path="/api"):
        """A page's data as JSON, read-only; asked again within 10 seconds (several tabs), the same answer is sent."""
        k = (path, day)
        hit = recent.get(k)  # one read: another visit may clear the cache between a check and a lookup
        if hit and time.time() - hit[0] < 10:
            return hit[1]
        c = sqlite3.connect(Path(cfg["data"]["db_path"]).as_uri() + "?mode=ro", uri=True, timeout=20)
        try:
            body = json.dumps(trades(c, day) if path == "/api/trades" else data(c, day, cfg)).encode()
        finally:
            c.close()
        if len(recent) > 50:
            recent.clear()
        recent[k] = (time.time(), body)
        return body
    srv.answer = answer
    srv.serve_forever()
