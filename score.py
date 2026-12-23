"""Grade every saved price snapshot once its market has resolved.

Picks are rare, so judging the strategy on picks alone would take months. Every hourly scan already saves the
Polymarket price and the bookmaker's (or goals model's) chance for every outcome in snapshots.csv. Once a game is
settled, this script checks whether the outcome happened and asks:

  - Who forecast better, Polymarket or the bookmaker? (Brier score, lower is better)
  - When Polymarket was cheaper than the bookmaker's chance after the fee, did buying YES make money?
  - Did outcomes backed by several vetted wallets win more often than their price implied?

Each market is counted once, at its last snapshot before kickoff (the most informed price). Only the YES side is
saved in the snapshots, so "NO on X" bets are not covered here. Results go to score.json for the app and digest.
"""
import csv, datetime as dt, json, os, re, sys

import bot

SNAP = bot.SNAP
CACHE = os.path.join(bot.HERE, "resolutions.json")
OUT = os.path.join(bot.HERE, "score.json")
FEE = 0.05          # Polymarket sports taker fee rate: fee = rate * p * (1 - p) per share
SETTLE_AFTER = 4    # hours after kickoff before asking whether a market has resolved
LONG = re.compile(r"exact score|win by|goals|over |under ", re.I)
BUCKETS = [(-1, -0.04, "under -4"), (-0.04, -0.02, "-4 to -2"), (-0.02, 0, "-2 to 0"), (0, 0.02, "0 to +2"),
           (0.02, 0.04, "+2 to +4"), (0.04, 1, "+4 and up")]


def cost(p):
    return p + FEE * p * (1 - p)


def load_cache():
    try:
        with open(CACHE, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def resolve(ids, cache):
    """Ask Polymarket which markets have resolved. Fills cache[condition_id] = {'yes_won': bool} once final."""
    todo = [c for c in ids if c not in cache]
    for i in range(0, len(todo), 20):
        chunk = todo[i:i + 20]
        q = "&".join(f"condition_ids={c}" for c in chunk)
        for m in bot.get(f"{bot.GAMMA}/markets?closed=true&limit=50&{q}") or []:
            try:
                prices = [float(x) for x in json.loads(m["outcomePrices"])]
            except (KeyError, TypeError, ValueError):
                continue
            if max(prices) >= 0.99:
                cache[m["conditionId"]] = {"yes_won": prices[0] > 0.99,
                                           "checked": dt.datetime.now(dt.timezone.utc).isoformat(timespec="minutes")}
    return cache


def last_before_kickoff(rows):
    best = {}
    for r in rows:
        if r["scan_utc"] < r["kickoff_utc"][:16]:  # both ISO, same UTC offset form
            c = r["condition_id"]
            if c not in best or r["scan_utc"] > best[c]["scan_utc"]:
                best[c] = r
    return best


def summarise(items):
    """items: list of dicts with price, fair, won, wallets. Returns the evidence tables."""
    out = {"n": len(items)}
    if not items:
        return out
    out["brier_poly"] = sum((x["price"] - x["won"]) ** 2 for x in items) / len(items)
    out["brier_book"] = sum((x["fair"] - x["won"]) ** 2 for x in items) / len(items)
    rows = []
    for lo, hi, label in BUCKETS:
        part = [x for x in items if lo <= x["fair"] - cost(x["price"]) < hi]
        if part:
            rows.append({"gap": label, "n": len(part), "won": sum(x["won"] for x in part),
                         "expected_poly": sum(x["price"] for x in part), "expected_book": sum(x["fair"] for x in part),
                         "ret": sum((1 / cost(x["price"]) if x["won"] else 0) - 1 for x in part) / len(part)})
    out["by_gap"] = rows
    w = [x for x in items if x["wallets"] >= 3]
    if w:
        out["wallets3"] = {"n": len(w), "won": sum(x["won"] for x in w), "expected": sum(x["price"] for x in w),
                           "ret": sum((1 / cost(x["price"]) if x["won"] else 0) - 1 for x in w) / len(w)}
    return out


def clv(rows, now):
    """Closing-line value. For every snapshot taken before the last pre-kickoff scan, compare what you would have paid
    (Polymarket price plus fee) with the bookmaker's chance at the close. Positive on average = the price was beating
    the closing line, the standard early sign of a real edge. Needs no result, only that kickoff has passed."""
    by = {}
    for r in rows:
        if (r.get("odds_utc") and r["scan_utc"] < r["kickoff_utc"][:16]
                and dt.datetime.fromisoformat(r["kickoff_utc"]) < now):  # older rows cannot be graded fairly
            by.setdefault(r["condition_id"], []).append(r)
    out = {}
    for kind in ("main", "longshot"):
        buckets = {label: {"gap": label, "n": 0, "markets": set(), "clv": 0.0, "move": 0.0} for _, _, label in BUCKETS}
        for c, snaps in by.items():
            if (kind == "longshot") != bool(LONG.search(snaps[0]["outcome"])):
                continue
            snaps.sort(key=lambda r: r["scan_utc"])
            close = float(snaps[-1]["fair_book_yes"])
            for r in snaps[:-1]:
                if r["odds_utc"] >= snaps[-1]["odds_utc"]:
                    continue  # same odds as the close: that would compare a price with itself
                price, fair = float(r["poly_ask_yes"]), float(r["fair_book_yes"])
                gap = fair - cost(price)
                b = next(b for lo, hi, label in BUCKETS if lo <= gap < hi for b in [buckets[label]])
                b["n"] += 1
                b["markets"].add(c)
                b["clv"] += close - cost(price)
                b["move"] += close - fair
        out[kind] = [{"gap": b["gap"], "n": b["n"], "markets": len(b["markets"]), "clv": b["clv"] / b["n"],
                      "book_move": b["move"] / b["n"]} for b in buckets.values() if b["n"]]
    closes = {c: sorted(v, key=lambda r: r["scan_utc"])[-1] for c, v in by.items()}
    picks = []
    for p in bot.read_log():
        r = closes.get(p["condition_id"])
        if r and p.get("tier") != "longshot" and p.get("odds_utc") and r["odds_utc"] > p["odds_utc"]:
            fair_close = float(r["fair_book_yes"]) if p["outcome_index"] in ("0", 0) else 1 - float(r["fair_book_yes"])
            picks.append({"match": p["match"], "pick": p["pick"], "tier": p.get("tier"),
                          "clv": fair_close - float(p["cost"])})
    out["picks"] = picks
    return out


def run(check=True):
    if not os.path.exists(SNAP):
        print("No snapshots yet.")
        return {}
    with open(SNAP, encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    last = last_before_kickoff(rows)
    now = dt.datetime.now(dt.timezone.utc)
    due = [c for c, r in last.items()
           if dt.datetime.fromisoformat(r["kickoff_utc"]) + dt.timedelta(hours=SETTLE_AFTER) < now]
    cache = load_cache()
    if check and due:
        cache = resolve(due, cache)
        with open(CACHE, "w", encoding="utf-8") as f:
            json.dump(cache, f)
    groups = {"main": [], "longshot": []}
    for c, r in last.items():
        if c not in cache:
            continue
        groups["longshot" if LONG.search(r["outcome"]) else "main"].append(
            {"price": float(r["poly_ask_yes"]), "fair": float(r["fair_book_yes"]), "won": cache[c]["yes_won"],
             "wallets": int(r["wallets_for_yes"] or 0)})
    out = {"updated_utc": now.isoformat(timespec="minutes"), "markets_seen": len(last), "waiting": len(due) - sum(c in cache for c in due),
           "not_started": len(last) - len(due), "main": summarise(groups["main"]), "longshot": summarise(groups["longshot"]),
           "clv": clv(rows, now)}
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(out, f, indent=1)
    report(out)
    return out


def report(out):
    print(f"Snapshot scoring: {out['markets_seen']} markets seen, {out['main']['n'] + out['longshot']['n']} graded, "
          f"{out['waiting']} waiting to resolve, {out['not_started']} not played yet")
    for name in ("main", "longshot"):
        s = out[name]
        if not s["n"]:
            continue
        print(f"  {name}: {s['n']} graded. Brier Polymarket {s['brier_poly']:.4f} vs bookmaker/model {s['brier_book']:.4f} (lower wins)")
        for b in s["by_gap"]:
            print(f"    gap {b['gap']:>10}: {b['n']:4} markets, {b['won']:3} won (Polymarket implied {b['expected_poly']:.1f}, "
                  f"book {b['expected_book']:.1f}), return per $1 {b['ret']:+.1%}")
        if "wallets3" in s:
            w = s["wallets3"]
            print(f"    3+ vetted wallets: {w['n']} markets, {w['won']} won (implied {w['expected']:.1f}), return per $1 {w['ret']:+.1%}")
    for name in ("main", "longshot"):
        for b in out["clv"][name]:
            print(f"  CLV {name} gap {b['gap']:>10}: {b['n']:5} snapshots on {b['markets']:4} markets, "
                  f"avg CLV {b['clv'] * 100:+.2f} pts, bookmaker chance changed {b['book_move'] * 100:+.2f} pts by kickoff")
    if out["clv"]["picks"]:
        avg = sum(p["clv"] for p in out["clv"]["picks"]) / len(out["clv"]["picks"])
        print(f"  CLV on {len(out['clv']['picks'])} logged picks: {avg * 100:+.2f} pts on average")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    run()
