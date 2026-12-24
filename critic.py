"""Critic: tries to knock down every pick before it is sent.

Each check asks one question a sceptical trader would ask ("why is this money still on the table?") and answers
it from data we hold. Findings have a weight:
  veto      the pick is not sent (logged to critic.log so vetoes can be audited later)
  caution   the pick is sent with half the stake and the reason at the top of the message
  note      shown under "Reasons this could be wrong", no change to the stake

The critic only removes or shrinks bets; it never creates one. Thresholds are fixed up front, like the lab's
strategies: do not tune them after looking at results.
"""
import csv, datetime as dt, json, os

HERE = os.path.dirname(os.path.abspath(__file__))
SNAP = os.path.join(HERE, "snapshots.csv")
LAB = os.path.join(HERE, "strategies.json")
LOG = os.path.join(HERE, "critic.log")

TOO_GOOD = 0.10          # a gap this big on a liquid win market is far more often a data error than a gift
MIN_MINUTES = 15         # closer to kickoff than this, the bookmaker line may already be stale or the game started
BOOK_MOVE = 0.02         # bookmaker moved this much toward the other side since the first snapshot
PM_MOVE = 0.03           # Polymarket moved this much away from our side while the bookmaker stayed put
STEADY_BOOK = 0.01
MIN_LIQUIDITY = 2000     # dollars resting in the book
LAB_MIN_SETTLED = 30
ODDS_STALE_H = 6         # bookmaker odds older than this may miss team news


def _f(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def history(condition, idx, now, hours=24):
    """Our side's (poly price, bookmaker fair) over the last `hours`, oldest first."""
    if not os.path.exists(SNAP):
        return []
    out = []
    cutoff = now - dt.timedelta(hours=hours)
    with open(SNAP, encoding="utf-8") as f:
        for r in csv.DictReader(f):
            if r["condition_id"] != condition or not r.get("odds_utc"):
                continue  # rows without odds_utc used the old margin formula, so they are not comparable
            t = dt.datetime.fromisoformat(r["scan_utc"])
            p, fb = _f(r["poly_ask_yes"]), _f(r["fair_book_yes"])
            if t < cutoff or p is None or fb is None:
                continue
            # snapshots hold outcome 0; mirror for the other side (ask of side 1 is roughly 1 - ask of side 0)
            out.append((t, p if idx == 0 else 1 - p, fb if idx == 0 else 1 - fb))
    return sorted(out)


def lab_record(tier):
    """(settled, clv) for the picks sent under the current rules."""
    try:
        lab = json.load(open(LAB, encoding="utf-8"))
    except (OSError, ValueError):
        return 0, None
    s = next((s for s in lab.get("strategies", []) if s["name"] == "live_v2"), None)
    return (s["settled"], s["clv"]) if s else (0, None)


def review(r, get=None, now=None):
    """Return {'verdict': 'send'|'caution'|'veto', 'findings': [(weight, text)]} for one pick row."""
    now = now or dt.datetime.now(dt.timezone.utc)
    g, found = r["game"], []

    def add(weight, text):
        found.append((weight, text))

    # 1. too good to be true
    if r["edge"] >= TOO_GOOD:
        add("veto", f"Gap of {r['edge'] * 100:.1f} points is too big to be real on a main market: most likely a "
                    "mismatched market, a stale bookmaker line or news the bookmaker has not priced yet.")
    # 2. timing
    mins = (g["kick"] - now).total_seconds() / 60
    if mins < MIN_MINUTES:
        add("veto", f"Starts in {mins:.0f} minutes: lineups and late news may not be in the bookmaker line yet.")
    # 3. line movement: who moved, and which way
    h = history(r["condition"], r["idx"], now)
    if len(h) >= 2:
        (_, p0, b0), (_, p1, b1) = h[0], h[-1]
        if b0 - b1 >= BOOK_MOVE:
            add("caution", f"Bookmakers have moved against this side since {h[0][0]:%a %H:%M} "
                           f"({b0 * 100:.1f}% -> {b1 * 100:.1f}%). Money is coming in on the other side.")
        if p1 - p0 <= -PM_MOVE and abs(b1 - b0) < STEADY_BOOK:
            add("caution", f"Polymarket dropped {abs(p1 - p0) * 100:.1f}c on this side while the bookmaker stayed put. "
                           "Polymarket traders sometimes react to news first; the gap may be the bookmaker lagging.")
        if b1 - b0 >= BOOK_MOVE:
            add("note", f"Bookmakers moved toward this side ({b0 * 100:.1f}% -> {b1 * 100:.1f}%); the gap comes "
                        "from Polymarket not following yet.")
    # 4. can the price actually be had
    m = g["markets"][r["k"] or 0] if g.get("markets") else {}
    liq = _f(m.get("liquidityNum"))
    if liq is not None and liq < MIN_LIQUIDITY:
        add("caution", f"Only ${liq:,.0f} resting in this market: the quoted price may not fill, or moves when you buy.")
    # 5. the other side's money
    money_for = sum(v for _, v in r["for"])
    money_against = sum(v for _, v in r["against"])
    if money_against > money_for and money_against >= 1000:
        add("note", f"Vetted wallets hold more on the other side (${money_against:,.0f} vs ${money_for:,.0f}).")
    elif r["against"]:
        add("note", f"{len(r['against'])} vetted wallets disagree (${money_against:,.0f}).")
    # 6. how old is the bookmaker price
    if g.get("odds_utc"):
        age = (now - dt.datetime.fromisoformat(g["odds_utc"])).total_seconds() / 3600
        if age > ODDS_STALE_H:
            add("caution", f"The bookmaker odds are {age:.0f} hours old: team news since then is not in them.")
        elif age > 2:
            add("note", f"Bookmaker odds are {age:.0f} hours old.")
    # 7. does the rule have a record yet
    settled, clv = lab_record(None)
    if settled >= LAB_MIN_SETTLED and clv is not None and clv < 0:
        add("caution", f"The live rules have negative closing-line value over {settled} settled paper bets.")
    # 8. variance
    if r["fair"] < 0.3:
        add("note", f"Even if the price is right, this loses about {100 - r['fair'] * 100:.0f} times in 100.")

    weights = {w for w, _ in found}
    verdict = "veto" if "veto" in weights else "caution" if "caution" in weights else "send"
    return {"verdict": verdict, "findings": found}


def why_here(r, now=None):
    """The most likely explanation for the gap, from who moved: the question 'why is this money still here?'."""
    h = history(r["condition"], r["idx"], now or dt.datetime.now(dt.timezone.utc))
    if len(h) < 2:
        return ("No price history yet, so it is unclear who is out of date: Polymarket lagging the bookmakers, "
                "or the bookmakers lagging news that Polymarket already has.")
    (_, p0, b0), (_, p1, b1) = h[0], h[-1]
    if b1 - b0 >= STEADY_BOOK and abs(p1 - p0) < STEADY_BOOK:
        return ("Bookmakers moved toward this side and Polymarket has not followed. That is the good case: "
                "Polymarket is slow, and the gap should close before kickoff.")
    if p1 - p0 <= -STEADY_BOOK and abs(b1 - b0) < STEADY_BOOK:
        return ("Polymarket moved away from this side while bookmakers stayed put. That is the bad case: "
                "Polymarket traders may know something (team news) that the bookmaker line does not show yet.")
    if abs(p1 - p0) < STEADY_BOOK and abs(b1 - b0) < STEADY_BOOK:
        return ("Neither price has moved. The gap is a standing difference of opinion between the two markets; "
                "the bookmaker is usually the sharper one, but not always.")
    return "Both prices moved; no clear sign of which market is behind."


def block(r, result, stake):
    """The reasoning for the fold-out part of a message: value, why the gap exists, doubts, record."""
    doubts = [t for w, t in result["findings"] if w in ("veto", "caution")]
    notes = [t for w, t in result["findings"] if w == "note"]
    settled, clv = lab_record(None)
    lines = [f"Value: if the fair chance is right, each $1 is worth about ${r['fair'] / r['cost']:.2f}.",
             f"Why the gap exists: {why_here(r)}",
             "Doubts: " + (" ".join(doubts) if doubts else "none found in prices, liquidity or wallets.")]
    if notes:
        lines.append("Also: " + " ".join(notes))
    lines.append(f"Record: {settled} finished paper bets under these rules"
                 + (f", {clv * 100:+.1f} points against the last price before kickoff." if clv is not None else ", so unproven."))
    return lines


def seen_lately(match, hours=4):
    try:
        with open(LOG, encoding="utf-8") as f:
            rows = [json.loads(x) for x in f.readlines()[-300:] if x.strip()]
    except (OSError, ValueError):
        return False
    since = dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=hours)
    return any(x["match"] == match and dt.datetime.fromisoformat(x["utc"]) > since for x in rows)


def record(r, result):
    g = r["game"]
    with open(LOG, "a", encoding="utf-8") as f:
        f.write(json.dumps({"utc": dt.datetime.now(dt.timezone.utc).isoformat(timespec="minutes"),
                            "match": f"{g['home']} v {g['away']}", "pick": r["pick"], "edge": round(r["edge"], 4),
                            "verdict": result["verdict"], "findings": result["findings"]}) + "\n")
