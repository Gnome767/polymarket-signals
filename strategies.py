"""Strategy lab: many fixed rule sets paper-bet side by side, so the data shows what works.

Every hourly scan, each strategy looks at every priced market and places a flat paper bet (0.50, 2% of a 25 bankroll)
the first time a market meets its rule. Bets settle when Polymarket resolves the market. Nothing here sends a
Telegram message or places a real bet.

Rules for reading the results (this is where most strategy testing goes wrong):
  - The list is fixed in advance. Adding a variant after seeing results, or tweaking thresholds until one looks good,
    finds luck, not edge. Add new ideas as NEW strategies with a start date and judge them only from that date.
  - With ~10 strategies, one will look good by chance. Compare against the random control, demand roughly 200+
    settled bets, and check closing-line value (CLV), which shows edge much sooner than win/loss does.
"""
import csv, datetime as dt, hashlib, json, math, os

import bot, critic, score

LEDGER = os.path.join(bot.HERE, "strat_bets.csv")
OUT = os.path.join(bot.HERE, "strategies.json")
STAKE = 0.50
FIELDS = ["strategy", "logged_utc", "kickoff_utc", "match", "pick", "kind", "condition_id", "outcome_index", "price",
          "cost", "fair", "edge", "wallets_for", "wallets_against", "stake", "result", "pnl", "odds_utc"]
MAX_ODDS_AGE_H = 1.5   # a gap against older bookmaker odds is mostly the odds being out of date, so nobody bets it
CLOSE_WITHIN_H = 3     # the closing price must come from odds fetched this close to kickoff

# 23 Dec 2026: bets without odds_utc are from before the fair-price fix. They were often graded against the very odds
# that triggered them, so they stay in the ledger but are left out of every number below. The test restarted then.


def n_for(r):
    return len(r["for"])


def agree(r):
    n = len(r["for"]) + len(r["against"])
    return len(r["for"]) / n if n else 0


def money_for(r):
    return sum(v for _, v in r["for"])


def money_against(r):
    return sum(v for _, v in r["against"])


def control(r):
    """Deterministic 1-in-12 sample of markets: what betting with no information returns (should be about -fee)."""
    return int(hashlib.md5(f"{r['condition']}{r['idx']}".encode()).hexdigest(), 16) % 12 == 0


def steam(r):
    h = critic.history(r["condition"], r["idx"], dt.datetime.now(dt.timezone.utc))
    return len(h) >= 2 and h[-1][2] - h[0][2] >= 0.02 and h[-1][1] - h[0][1] < 0.01


# name: (kind, rule, description). kind 'main' = win/draw/win and US moneylines, 'long' = scores/spreads/totals.
STRATEGIES = {
    "live_v2": ("sent", lambda r: True,
                "The live rules: under Pinnacle and the other bookmakers, still there on fresh prices, critic passed."),
    "steam": ("main", lambda r: r["edge"] >= 0.01 and steam(r),
              "Bookmakers moved 2+ pts toward this side in 24 h and Polymarket has not followed."),
    "sharp_agree": ("main", lambda r: r["edge"] >= 0.01 and (r.get("edge2") or 0) >= 0.01,
                    "1+ pt under Pinnacle and 1+ pt under the other bookmakers."),
    "edge_1": ("main", lambda r: r["edge"] >= 0.01, "Price at least 1 pt under the bookmaker after fee, nothing else."),
    "edge_2": ("main", lambda r: r["edge"] >= 0.02, "Price at least 2 pts under the bookmaker after fee."),
    "follow_wallets": ("main", lambda r: n_for(r) >= 5 and agree(r) >= 0.65 and money_for(r) > money_against(r)
                       and r["edge"] >= -0.02, "Follow 5+ agreeing vetted wallets, even at a slightly worse price."),
    "whale_heavy": ("main", lambda r: n_for(r) >= 3 and money_for(r) >= 50_000 and money_for(r) > 3 * money_against(r)
                    and r["edge"] >= -0.03, "3+ wallets with $50k+ and 3x the money against."),
    "fade_wallets": ("main", lambda r: len(r["against"]) >= 5 and agree(r) <= 0.2 and r["edge"] >= -0.02,
                     "Bet against a 5+ wallet consensus (tests whether the crowd of wallets is wrong)."),
    "favourite_value": ("main", lambda r: r["fair"] >= 0.6 and r["edge"] >= 0,
                        "Strong favourites (60%+) priced at or under the bookmaker."),
    "underdog_value": ("main", lambda r: r["fair"] <= 0.3 and r["edge"] >= 0,
                       "Underdogs (30% or less) priced at or under the bookmaker."),
    "draw_value": ("main", lambda r: r["pick"] == "the draw" and r["edge"] >= 0, "Soccer draws at or under the bookmaker."),
    "random_control": ("main", control, "Random 1-in-12 markets, no rule. The benchmark every strategy must beat."),
    "longshot_model": ("long", lambda r: r["ratio"] >= 1.3 and r["fair"] >= 0.04,
                       "Goals model says 1.3x+ the price on scores, spreads and totals (live longshot rule)."),
    "longshot_loose": ("long", lambda r: r["ratio"] >= 1.15 and r["fair"] >= 0.04, "Same with a lower bar, 1.15x."),
    "longshot_control": ("long", control, "Random 1-in-12 longshot markets. Benchmark for the two above."),
}


def read():
    if not os.path.exists(LEDGER):
        return []
    with open(LEDGER, encoding="utf-8") as f:
        return list(csv.DictReader(f))


def write(rows):
    with open(LEDGER, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=FIELDS)
        w.writeheader()
        w.writerows(rows)


def age_h(r, now):
    t = r["game"].get("odds_utc")
    return (now - dt.datetime.fromisoformat(t)).total_seconds() / 3600 if t else 0


def record(main_rows, long_rows, sent_rows=()):
    """Place each strategy's new paper bets from this scan's rows. Returns how many were added."""
    ledger = read()
    have = {(b["strategy"], b["condition_id"], str(b["outcome_index"])) for b in ledger}
    now = dt.datetime.now(dt.timezone.utc)
    added = 0
    pools = {k: [r for r in v if age_h(r, now) <= MAX_ODDS_AGE_H]
             for k, v in (("main", main_rows), ("long", long_rows), ("sent", sent_rows))}
    for name, (kind, rule, _) in STRATEGIES.items():
        for r in pools[kind]:
            g = r["game"]
            key = (name, r["condition"], str(r["idx"]))
            if key in have or g["kick"] <= now:
                continue
            try:
                ok = rule(r)
            except (KeyError, ZeroDivisionError):
                ok = False
            if not ok:
                continue
            have.add(key)
            added += 1
            ledger.append({"strategy": name, "logged_utc": now.isoformat(timespec="minutes"),
                           "kickoff_utc": g["kick"].isoformat(), "match": f"{g['home']} v {g['away']}", "pick": r["pick"],
                           "kind": kind, "condition_id": r["condition"], "outcome_index": r["idx"],
                           "price": f"{r['price']:.4f}", "cost": f"{r['cost']:.4f}", "fair": f"{r['fair']:.4f}",
                           "edge": f"{r['edge']:.4f}", "wallets_for": len(r["for"]), "wallets_against": len(r["against"]),
                           "stake": STAKE, "result": "", "pnl": "",
                           "odds_utc": (g.get("odds_utc") or now.isoformat())[:16]})
    write(ledger)
    print(f"Strategy lab: {added} new paper bets across {len(STRATEGIES)} strategies")
    return added


def settle():
    ledger = read()
    now = dt.datetime.now(dt.timezone.utc)
    due = {b["condition_id"] for b in ledger if not b["result"]
           and dt.datetime.fromisoformat(b["kickoff_utc"]) + dt.timedelta(hours=score.SETTLE_AFTER) < now}
    cache = score.load_cache()
    if due:
        cache = score.resolve(sorted(due), cache)
        with open(score.CACHE, "w", encoding="utf-8") as f:
            json.dump(cache, f)
    for b in ledger:
        res = cache.get(b["condition_id"])
        if b["result"] or not res:
            continue
        won = res["yes_won"] if str(b["outcome_index"]) == "0" else not res["yes_won"]
        b["result"] = "won" if won else "lost"
        b["pnl"] = f"{(float(b['stake']) / float(b['cost']) - float(b['stake'])) if won else -float(b['stake']):.4f}"
    write(ledger)
    return ledger


def hours(a, b):
    f = lambda s: dt.datetime.fromisoformat(s[:16]).replace(tzinfo=None)
    return (f(b) - f(a)).total_seconds() / 3600


def closing_fair():
    """{condition: (odds_utc, YES chance)} from the last snapshot whose odds were fetched close to kickoff."""
    out = {}
    if not os.path.exists(score.SNAP):
        return out
    now = dt.datetime.now(dt.timezone.utc)
    with open(score.SNAP, encoding="utf-8") as f:
        for r in csv.DictReader(f):
            if r["scan_utc"] < r["kickoff_utc"][:16] and dt.datetime.fromisoformat(r["kickoff_utc"]) < now:
                if not r.get("odds_utc") or not 0 <= hours(r["odds_utc"], r["kickoff_utc"]) <= CLOSE_WITHIN_H:
                    continue
                if r["condition_id"] not in out or r["scan_utc"] > out[r["condition_id"]][0]:
                    out[r["condition_id"]] = (r["scan_utc"], r["odds_utc"], float(r["fair_book_yes"]))
    return {c: v[1:] for c, v in out.items()}


def report(ledger=None):
    ledger = ledger if ledger is not None else read()
    closes = closing_fair()
    out = {"updated_utc": dt.datetime.now(dt.timezone.utc).isoformat(timespec="minutes"), "stake": STAKE, "strategies": []}
    for name, (kind, _, desc) in STRATEGIES.items():
        bets = [b for b in ledger if b["strategy"] == name and b.get("odds_utc")]
        done = sorted((b for b in bets if b["result"]), key=lambda b: b["kickoff_utc"])
        rets = [float(b["pnl"]) / float(b["stake"]) for b in done]
        clvs = []
        for b in bets:
            c = closes.get(b["condition_id"])
            if c is not None and c[0] > b["odds_utc"]:  # only odds fetched after the bet can grade it
                fair_close = c[1] if str(b["outcome_index"]) == "0" else 1 - c[1]
                clvs.append(fair_close - float(b["cost"]))
        n = len(rets)
        mean = sum(rets) / n if n else None
        sd = math.sqrt(sum((x - mean) ** 2 for x in rets) / (n - 1)) if n > 1 else None
        curve, run = [], 0.0
        for b in done:
            run += float(b["pnl"])
            curve.append({"t": b["kickoff_utc"], "v": round(run, 3)})
        out["strategies"].append({
            "name": name, "kind": kind, "desc": desc, "bets": len(bets), "open": len(bets) - n, "settled": n,
            "won": sum(b["result"] == "won" for b in done), "implied": sum(float(b["price"]) for b in done),
            "pnl": sum(float(b["pnl"]) for b in done), "ret": mean,
            "t": (mean / (sd / math.sqrt(n))) if sd else None,
            "clv": (sum(clvs) / len(clvs)) if clvs else None, "clv_n": len(clvs),
            "avg_edge": (sum(float(b["edge"]) for b in bets) / len(bets)) if bets else None,
            "curve": curve})
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(out, f, indent=1)
    print("Strategy lab (flat 0.50 stakes):")
    for s in out["strategies"]:
        ret = f"{s['ret']:+.1%}" if s["ret"] is not None else "   -  "
        clv = f"{s['clv'] * 100:+.2f}" if s["clv"] is not None else "  -  "
        print(f"  {s['name']:17} {s['bets']:5} bets, {s['settled']:4} settled, {s['won']:3} won, return {ret}, "
              f"P/L {s['pnl']:+7.2f}, CLV {clv} pts ({s['clv_n']})")
    return out


def run():
    report(settle())


if __name__ == "__main__":
    run()
