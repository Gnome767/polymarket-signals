"""Watch your own Polymarket wallet: grade every trade and send a Telegram check for each new buy.

  python mywallet.py          check for new trades, send a Telegram check for each (the 5-minute laptop task)
  python mywallet.py --json   print the full wallet view as JSON (used by the app's My wallet page)
  python mywallet.py --list   print every trade with its grade

Each buy is compared with the bookmaker's margin-free chance the bot saved before that moment (snapshots.csv), and
flagged for the habits that lost money before: lottery tickets, adding to a losing bet, betting straight after a
loss, prices worse than the bookmaker, betting against most vetted wallets, unusually big stakes, and in-play bets
the bot has no reference price for. Read-only: it never trades.
"""
import csv, datetime as dt, json, os, statistics, sys

import bot

ADDR_FILE = os.path.join(bot.HERE, "my_wallet.txt")
SEEN = os.path.join(bot.HERE, "my_seen.json")
FEE = 0.05
ALERT_HOURS = 24  # trades older than this are never alerted (e.g. after the laptop was off for days)


ME_FILE = os.path.join(bot.HERE, "me.json")


def address():
    if os.environ.get("MY_WALLET"):  # GitHub Actions secret
        return os.environ["MY_WALLET"].strip().lower()
    try:
        with open(ADDR_FILE, encoding="utf-8") as f:
            return f.read().strip().lower()
    except OSError:
        return None


def fetch(addr):
    trades = bot.get(f"{bot.DATA_API}/trades?user={addr}&limit=500", tries=2)["data"]
    pos = {}
    for q in ("", "&status=CLOSED"):
        for p in bot.get(f"{bot.DATA_API}/positions?user={addr}&limit=200{q}", tries=2)["data"]:
            pos.setdefault((p["condition_id"], p["token_id"]), p)
    stats = bot.get(f"{bot.DATA_API}/user-stats?user={addr}", tries=2)["data"]
    try:
        curve = bot.get(f"{bot.DATA_API}/user-pnl?user={addr}&interval=1w&fidelity=1h", tries=1)["data"]["points"]
    except Exception:
        curve = []
    return sorted(trades, key=lambda t: t["timestamp"]), list(pos.values()), stats, curve


def snapshots():
    by = {}
    if os.path.exists(bot.SNAP):
        with open(bot.SNAP, encoding="utf-8") as f:
            for r in csv.DictReader(f):
                by.setdefault(r["condition_id"], []).append(r)
    for v in by.values():
        v.sort(key=lambda r: r["scan_utc"])
    return by


def grade(trades, snaps):
    """Adds 'check' to every BUY: reference price, edge, wallet counts, flags and a verdict."""
    buys_by_token, last_sell, stakes = {}, None, []
    for t in trades:
        when = dt.datetime.fromtimestamp(t["timestamp"], dt.timezone.utc)
        t["when"] = when.isoformat(timespec="minutes")
        stake = t["size"] * t["price"]
        if t["side"] == "SELL":
            prev = buys_by_token.get(t["token_id"], [])
            avg = sum(p * s for p, s in prev) / sum(s for _, s in prev) if prev else None
            last_sell = (when, avg is not None and t["price"] < avg * 0.7, t["title"])
            continue
        p, idx = t["price"], int(t.get("outcome_index") or 0)
        cost = p + FEE * p * (1 - p)
        flags, ref = [], None
        rows = [r for r in snaps.get(t["condition_id"], []) if r["scan_utc"][:16] <= t["when"][:16]]
        kick = snaps[t["condition_id"]][0]["kickoff_utc"] if t["condition_id"] in snaps else None
        if kick and t["when"] >= kick[:16]:
            flags.append("In-play bet: the bot's last pre-game price is out of date, so there is no fair reference.")
        elif rows:
            r = rows[-1]
            fair = float(r["fair_book_yes"]) if idx == 0 else 1 - float(r["fair_book_yes"])
            wf, wa = int(r["wallets_for_yes"] or 0), int(r["wallets_against_yes"] or 0)
            if idx == 1:
                wf, wa = wa, wf
            ref = {"fair": fair, "edge": fair - cost, "wallets_for": wf, "wallets_against": wa, "seen": r["scan_utc"]}
            if ref["edge"] <= -0.01:
                flags.append(f"Priced against you: {abs(ref['edge']) * 100:.1f} pts worse than the bookmaker after the fee.")
            if wa >= 3 and wa >= 2 * wf:
                flags.append(f"Most vetted wallets are on the other side ({wa} against, {wf} for).")
        if p < 0.05:
            flags.append(f"Lottery ticket: {p * 100:.0f}c means the market gives it about {p * 100:.0f}%.")
        prev = buys_by_token.get(t["token_id"], [])
        if prev:
            avg = sum(q * s for q, s in prev) / sum(s for _, s in prev)
            if p < avg * 0.85:
                flags.append(f"Adding to a losing bet: first bought at {avg * 100:.0f}c, now {p * 100:.0f}c.")
        if last_sell and last_sell[1] and when - last_sell[0] < dt.timedelta(minutes=30):
            flags.append("New bet within 30 minutes of selling at a loss.")
        if len(stakes) >= 4 and stake > 3 * statistics.median(stakes):
            flags.append(f"Big stake: ${stake:.2f} is over 3x your usual ${statistics.median(stakes):.2f}.")
        good = ref is not None and ref["edge"] > -0.01 and not flags  # within 1 pt of fair counts as fair
        bad = any(f.startswith(("Lottery", "Adding", "New bet")) for f in flags) or (ref is not None and ref["edge"] <= -0.03)
        t["check"] = {"stake": stake, "cost": cost, "ref": ref, "flags": flags,
                      "verdict": "good" if good else "bad" if bad else "caution" if flags else "unknown"}
        buys_by_token.setdefault(t["token_id"], []).append((p, t["size"]))
        stakes.append(stake)
    return trades


def message(t):
    c = t["check"]
    head = {"good": "Looks fine", "caution": "Caution", "bad": "Warning", "unknown": "No reference price"}[c["verdict"]]
    lines = [f"TRADE CHECK: {head}",
             f"You bought {t['outcome']} on {t['title']}",
             f"${c['stake']:.2f} at {t['price'] * 100:.1f}c ({c['cost'] * 100:.1f}c with fee)"]
    if c["ref"]:
        r = c["ref"]
        lines.append(f"Bookmaker chance before your bet: {r['fair'] * 100:.1f}% -> edge {r['edge'] * 100:+.1f} pts. "
                     f"Vetted wallets: {r['wallets_for']} for, {r['wallets_against']} against.")
    elif not any(f.startswith("In-play") for f in c["flags"]):
        lines.append("The bot does not track this market, so there is no independent price to compare.")
    lines += ["- " + f for f in c["flags"]]
    if c["verdict"] == "good":
        lines.append("Fair or better price and no warning signs. It can still lose; a good price is what matters.")
    return "\n".join(lines)


def check(send=True):
    addr = address()
    if not addr:
        print("No wallet set: put your address in my_wallet.txt")
        return
    trades, *_ = fetch(addr)
    trades = grade(trades, snapshots())
    try:
        with open(SEEN, encoding="utf-8") as f:
            seen = set(json.load(f))
    except (OSError, ValueError):
        seen = None
    keys = [t["transaction_hash"] + t["token_id"] for t in trades]
    if seen is None:  # first run: remember history, alert nothing old
        seen = set(keys)
    cutoff = dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=ALERT_HOURS)
    sent = 0
    for t, k in zip(trades, keys):
        if k in seen:
            continue
        if t["side"] == "BUY" and dt.datetime.fromtimestamp(t["timestamp"], dt.timezone.utc) > cutoff:
            text = message(t)
            if send and not bot.send(text):
                continue  # retry next run
            print(text + "\n")
            sent += 1
        seen.add(k)
    with open(SEEN, "w", encoding="utf-8") as f:
        json.dump(sorted(seen), f)
    print(f"{len(trades)} trades, {sent} new checks sent")


def view():
    addr = address()
    trades, positions, stats, curve = fetch(addr)
    trades = grade(trades, snapshots())
    a = stats.get("all_time_pnl", {})
    open_ = [p for p in positions if p["status"] not in ("CLOSED",) and p.get("current_size", 0) > 0.01]
    return {"address": addr, "updated_utc": dt.datetime.now(dt.timezone.utc).isoformat(timespec="minutes"),
            "stats": {"trades": stats.get("trades"), "pnl": a.get("economic_pnl"), "fees": a.get("fees"),
                      "biggest_win": stats.get("biggest_win"), "unrealized": a.get("unrealized_pnl")},
            "open": [{"title": p["title"], "outcome": p.get("outcome"), "size": p["current_size"], "avg": p["avg_price"],
                      "price": p["current_price"], "value": p["current_value"], "cost": p["total_cost_usdc"],
                      "pnl": p["total_pnl"], "status": p["status"], "end": p.get("end_date")} for p in open_],
            "closed": [{"title": p["title"], "outcome": p.get("outcome"), "pnl": p["total_pnl"], "status": p["status"]}
                       for p in positions if p not in open_],
            "trades": [{k: t.get(k) for k in ("when", "side", "title", "outcome", "price", "size", "check")}
                       for t in reversed(trades)],
            "curve": [{"t": dt.datetime.fromtimestamp(p["timestamp"], dt.timezone.utc).isoformat(timespec="minutes"),
                       "v": p.get("economic_pnl", 0)} for p in curve]}


if __name__ == "__main__":
    if len(sys.argv) == 1:  # the 5-minute task (pythonw has no console): log to a file, keep it small
        log = os.path.join(bot.HERE, "mywallet.log")
        if os.path.exists(log) and os.path.getsize(log) > 300_000:
            os.replace(log, log + ".old")
        sys.stdout = sys.stderr = open(log, "a", encoding="utf-8")
        print(f"=== {dt.datetime.now():%Y-%m-%d %H:%M}")
    else:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    try:
        if "--save" in sys.argv:  # cloud: save the view for the laptop app, then send any new trade checks
            v = view()
            v["source"] = "cloud"
            with open(ME_FILE, "w", encoding="utf-8") as f:
                json.dump(v, f, default=str)
            print(f"Saved wallet view: {len(v['trades'])} trades, {len(v['open'])} open positions")
            check()
        elif "--json" in sys.argv:
            print(json.dumps(view(), default=str))
        elif "--list" in sys.argv:
            for t in grade(fetch(address())[0], snapshots()):
                if t["side"] == "BUY":
                    print(t["when"][:16], t["check"]["verdict"].upper(), "|", message(t).split("\n", 1)[1].replace("\n", " | "), "\n")
        else:
            check()
    except (OSError, TimeoutError) as e:
        if "--json" in sys.argv:
            print(json.dumps({"error": "Polymarket is not reachable from this connection right now (it blocks it at times). Try again in a few minutes."}))
        else:
            print("Polymarket not reachable, will try again next run:", e)
