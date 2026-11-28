"""Dashboard from anywhere (free): a Cloudflare quick tunnel, no account, no router change.

Runs only if the `cloudflared` program is installed (in stock-app/bin/ or on the PATH); otherwise the
dashboard stays home-Wi-Fi only. The tunnel's web address changes each time it starts, so the bot
sends the new link (with the dashboard's secret key) to Telegram.
shortcut: quick tunnels have no uptime promise; a free named tunnel or Tailscale is the upgrade if it gets flaky.
"""
import re
import shutil
import subprocess
import threading
import time

import requests

from .config import ROOT

URL = re.compile(r"https://[a-z0-9-]+\.trycloudflare\.com")


def program() -> str | None:
    local = ROOT / "bin" / "cloudflared"
    return str(local) if local.exists() else shutil.which("cloudflared")


def watch(p, url: str, log, every: int = 300, tries: int = 3) -> None:
    """Ends the tunnel program once its public address stopped answering `tries` times in a row while the internet
    works, so run() opens a new one. Without this a dead tunnel stays dead until the next restart.
    Any answer below 500 is fine: without the key the dashboard itself answers 403."""
    failed = 0
    while p.poll() is None:
        time.sleep(every)
        try:
            requests.get("https://www.cloudflare.com/cdn-cgi/trace", timeout=20)
        except requests.RequestException:
            continue  # the internet is down: not the tunnel's fault
        try:
            ok = requests.get(url, timeout=30).status_code < 500
        except requests.RequestException:
            ok = False
        failed = 0 if ok else failed + 1
        if failed >= tries:
            log("Dashboard tunnel stopped answering; opening a new one")
            p.terminate()
            return


def run(port: int, on_url, log) -> None:
    """Keeps a tunnel to 127.0.0.1:port open forever (run in a thread); on_url(url) each time it (re)starts."""
    exe = program()
    if not exe:
        log("Dashboard: home Wi-Fi only (install cloudflared to reach it from anywhere, see README)")
        return
    while True:
        p = subprocess.Popen([exe, "tunnel", "--no-autoupdate", "--url", f"http://127.0.0.1:{port}"],
                             stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
        sent = False
        for line in p.stderr:  # cloudflared prints its address on stderr
            m = URL.search(line)
            if m and not sent:
                sent = True
                try:
                    on_url(m.group(0))
                except Exception as e:  # the pipe must keep being read, or the tunnel program stalls
                    log(f"Dashboard link not saved: {type(e).__name__}: {e}")
                threading.Thread(target=watch, args=(p, m.group(0), log), daemon=True).start()
        p.wait()
        log(f"Dashboard tunnel stopped (code {p.returncode}); restarting in 60 s")
        time.sleep(60)
