"""Polymarket Signals desktop app. A small local server plus ui.html, shown in an Edge app window.

It reads the bot's files and runs its scripts; it never trades. Built into PolymarketSignals.exe with
build_exe.bat. The exe must sit in the bot folder (next to bot.py).
"""
import csv, datetime as dt, json, os, shutil, socket, subprocess, sys, threading, time, urllib.parse, webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

FALLBACK = r"C:\Users\danie_adjoknf\OneDrive - St. Gilgen International School\Documents\Claude\polymarket-signals"
FROZEN = getattr(sys, "frozen", False)
BASE = os.path.dirname(sys.executable if FROZEN else os.path.abspath(__file__))
if not os.path.exists(os.path.join(BASE, "bot.py")):
    BASE = FALLBACK
UI = os.path.join(getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__))), "ui.html")
PORT = 8765
START = 25.0
NO_WINDOW = 0x08000000
P = lambda name: os.path.join(BASE, name)  # noqa: E731

ACTIONS = {"scan": ["sync.py", "--run"], "digest": ["sync.py", "--digest"], "sync": ["sync.py"],
           "wallet": ["sync.py", "--wallet"]}
job = {"busy": False, "label": "", "text": "", "code": None}
last_ping = [time.time()]
_cache = {}


# ------------------------------------------------------------------ data
def cached(name, loader):
    """Re-read a file only when it changes."""
    try:
        m = os.path.getmtime(P(name))
    except OSError:
        return None
    hit = _cache.get(name)
    if hit and hit[0] == m:
        return hit[1]
    try:
        val = loader(P(name))
    except (OSError, ValueError):
        return None
    _cache[name] = (m, val)
    return val


def read_json(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def read_csv(path):
    with open(path, encoding="utf-8") as f:
        return list(csv.DictReader(f))


def python_exe():
    return shutil.which("python") or shutil.which("py") or "python"


def next_run(task):
    try:
        out = subprocess.run(["schtasks", "/query", "/tn", task, "/fo", "list"], capture_output=True, text=True,
                             creationflags=NO_WINDOW, timeout=10).stdout
    except (OSError, subprocess.TimeoutExpired):
        return None
    for line in out.splitlines():
        if line.lower().startswith("next run time"):
            return line.split(":", 1)[1].strip()
    return None


_settings = {}


def settings():
    if not _settings:
        code = ("import json,bot,bankroll;print(json.dumps({'scan':bot.CFG,'kelly':bankroll.KELLY,"
                "'max_bet':bankroll.MAX_BET,'max_open':bankroll.MAX_OPEN,'min_stake':bankroll.MIN_STAKE}))")
        try:
            out = subprocess.run([python_exe(), "-c", code], cwd=BASE, capture_output=True, text=True, timeout=90,
                                 creationflags=NO_WINDOW).stdout
            _settings.update(json.loads(out.strip().splitlines()[-1]))
        except Exception:
            return {}
    return _settings


def state():
    latest = cached("latest.json", read_json) or {"rows": []}
    picks = cached("picks.csv", read_csv) or []
    others = cached("others.json", read_json) or {"rows": []}

    bal, open_, curve, done = START, 0.0, [{"t": "Start", "v": START}], []
    for r in sorted(picks, key=lambda r: r["kickoff_utc"]):
        s = float(r.get("stake") or 0)
        if r.get("result"):
            done.append(r)
        if not s:
            continue
        if r.get("result"):
            bal += s * float(r.get("pnl_per_dollar") or 0)
            curve.append({"t": r["kickoff_utc"], "v": round(bal, 4)})
        else:
            open_ += s
    curve.append({"t": dt.datetime.now(dt.timezone.utc).isoformat(timespec="minutes"), "v": round(bal, 4)})
    bets = []
    for r in picks:
        s = float(r.get("stake") or 0)
        pl = s * float(r["pnl_per_dollar"]) if r.get("result") and r.get("pnl_per_dollar") else None
        bets.append({"logged": r["logged_utc"], "kick": r["kickoff_utc"], "match": r["match"], "pick": r["pick"],
                     "tier": r.get("tier") or "", "price": float(r["price"]), "fair": float(r["fair"]),
                     "edge": float(r["edge"]), "stake": s, "result": r.get("result") or "", "pl": pl})
    tiers = []
    for name in ("wallets", "price", "longshot"):
        part = [r for r in done if r.get("tier") == name]
        tiers.append({"tier": name, "n": len(part), "won": sum(r["result"] == "won" for r in part),
                      "expected": sum(float(r["cost"]) for r in part),
                      "ret": (sum(float(r["pnl_per_dollar"]) for r in part) / len(part)) if part else None})

    signals, wallets = [], {}
    for r in latest["rows"]:
        uf, ua = sum(w["usd"] for w in r["for"]), sum(w["usd"] for w in r["against"])
        signals.append({**r, "usd_for": uf, "usd_against": ua})
        for side, lst in (("for", r["for"]), ("against", r["against"])):
            for w in lst:
                e = wallets.setdefault(w["name"], {"name": w["name"], "usd": 0, "profit": w["profit"],
                                                   "month": w["month"], "bets": []})
                e["usd"] += w["usd"]
                e["bets"].append({"match": r["match"], "pick": r["pick"], "usd": w["usd"], "side": side})
    live = sorted((r for r in signals if r.get("tier")), key=lambda r: (r["tier"] != "wallets", -r["edge"]))
    if live:
        r = live[0]
        verdict = {"level": "strong" if r["tier"] == "wallets" else "moderate", "pick": r["pick"], "match": r["match"],
                   "text": f"Price {r['price'] * 100:.0f}¢ against a bookmaker chance of {r['fair'] * 100:.1f}%. "
                           f"{len(r['for'])} vetted wallets on it."}
    else:
        near = sorted((r for r in signals if len(r["for"]) >= 3), key=lambda r: -r["edge"])
        verdict = {"level": "none", "pick": None, "match": None,
                   "text": (f"Closest: {near[0]['pick']} ({near[0]['match']}), {len(near[0]['for'])} wallets, edge "
                            f"{near[0]['edge'] * 100:+.1f} pts.") if near else "No wallet activity in the last scan."}
    try:
        with open(P("run.log"), encoding="utf-8", errors="replace") as f:
            log = f.read()[-15000:]
    except OSError:
        log = ""
    snaps = cached("snapshots.csv", read_csv) or []
    matches = {}
    for s in snaps:
        matches[s["match"]] = matches.get(s["match"], 0) + 1
    return {"scanned": latest.get("scanned_utc"), "games": latest.get("games", 0), "holders": latest.get("holders", 0),
            "vetted": latest.get("vetted", 0),
            "bank": {"start": START, "balance": bal, "open": open_, "curve": curve, "settled": len(done),
                     "won": sum(r["result"] == "won" for r in done), "waiting": sum(1 for r in picks if not r.get("result"))},
            "verdict": verdict, "signals": signals, "bets": bets, "tiers": tiers,
            "wallets": sorted(wallets.values(), key=lambda w: -w["usd"]), "others": others,
            "score": cached("score.json", read_json), "lab": cached("strategies.json", read_json),
            "matches": sorted(matches, key=lambda m: -matches[m]), "log": log,
            "job": {k: job[k] for k in ("busy", "label", "code")}}


def history(match):
    out = {}
    for s in cached("snapshots.csv", read_csv) or []:
        if s["match"] == match:
            out.setdefault(s["outcome"], []).append({"t": s["scan_utc"], "poly": float(s["poly_ask_yes"]),
                                                     "book": float(s["fair_book_yes"]),
                                                     "wf": int(s["wallets_for_yes"] or 0),
                                                     "wa": int(s["wallets_against_yes"] or 0)})
    return out


_me = {"t": 0, "data": None}


def me(force=False):
    """Live view of the user's own wallet, straight from Polymarket (cached for 60 seconds)."""
    if force or time.time() - _me["t"] > 60 or _me["data"] is None:
        try:
            out = subprocess.run([python_exe(), "mywallet.py", "--json"], cwd=BASE, capture_output=True, text=True,
                                 encoding="utf-8", timeout=120, creationflags=NO_WINDOW).stdout
            data = json.loads(out.strip().splitlines()[-1])
        except Exception as e:
            data = {"error": f"Could not read the wallet: {type(e).__name__}"}
        if "error" in data:  # this connection is blocked: fall back to the copy the cloud run saved
            cloud = cached("me.json", read_json)
            if cloud:
                data = {**cloud, "source": "cloud", "stale": data["error"]}
        _me["data"] = data
        _me["t"] = time.time()
    return _me["data"]


def run_action(name):
    if job["busy"] or name not in ACTIONS:
        return False
    job.update(busy=True, label=name, text="", code=None)

    def work():
        try:
            p = subprocess.Popen([python_exe(), "-u", *ACTIONS[name]], cwd=BASE, stdout=subprocess.PIPE,
                                 stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace",
                                 creationflags=NO_WINDOW)
            for line in p.stdout:
                job["text"] += line
            job["code"] = p.wait()
        except OSError as e:
            job["text"] += f"Could not start Python: {e}\n"
            job["code"] = -1
        job["busy"] = False

    threading.Thread(target=work, daemon=True).start()
    return True


# ------------------------------------------------------------------ server
class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def send(self, body, ctype="application/json", code=200):
        data = body if isinstance(body, bytes) else json.dumps(body, default=str).encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        last_ping[0] = time.time()
        u = urllib.parse.urlparse(self.path)
        q = urllib.parse.parse_qs(u.query)
        if u.path == "/":
            with open(UI, "rb") as f:
                self.send(f.read(), "text/html; charset=utf-8")
        elif u.path == "/api/state":
            self.send(state())
        elif u.path == "/api/history":
            self.send(history(q.get("match", [""])[0]))
        elif u.path == "/api/settings":
            self.send({"settings": settings(), "sync": next_run("PolymarketSync")})
        elif u.path == "/api/me":
            self.send(me(force="force" in q))
        elif u.path == "/api/job":
            self.send(job)
        elif u.path == "/api/ping":
            self.send({"ok": True})
        elif u.path == "/api/folder":
            os.startfile(BASE)
            self.send({"ok": True})
        else:
            self.send({"error": "not found"}, code=404)

    def do_POST(self):
        last_ping[0] = time.time()
        u = urllib.parse.urlparse(self.path)
        if u.path == "/api/run":
            name = urllib.parse.parse_qs(u.query).get("a", [""])[0]
            self.send({"started": run_action(name)})
        else:
            self.send({"error": "not found"}, code=404)


def open_window(url):
    for edge in (r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
                 r"C:\Program Files\Microsoft\Edge\Application\msedge.exe"):
        if os.path.exists(edge):
            profile = os.path.join(os.environ.get("LOCALAPPDATA", BASE), "PolymarketSignals", "window")
            subprocess.Popen([edge, f"--app={url}", "--window-size=1400,900", f"--user-data-dir={profile}",
                              "--no-first-run", "--disable-background-timer-throttling"])
            return
    webbrowser.open(url)


def main():
    url = f"http://127.0.0.1:{PORT}/"
    try:
        srv = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    except OSError:  # already running: just open another window onto it
        open_window(url)
        return
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    if "--no-window" not in sys.argv:
        open_window(url)
    while True:  # stop when the window has been closed for a while (the page pings every few seconds)
        time.sleep(5)
        if time.time() - last_ping[0] > 150 and not job["busy"] and "--no-window" not in sys.argv:
            srv.shutdown()
            return


if __name__ == "__main__":
    main()
