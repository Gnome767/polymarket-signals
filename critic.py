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
STAR_STATUSES = ("Out", "Doubtful", "Questionable", "Day-To-Day")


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
            if r["condition_id"] != condition:
                continue
            t = dt.datetime.fromisoformat(r["scan_utc"])
            p, fb = _f(r["poly_ask_yes"]), _f(r["fair_book_yes"])
            if t < cutoff or p is None or fb is None:
                continue
            # snapshots hold outcome 0; mirror for the other side (ask of side 1 is roughly 1 - ask of side 0)
            out.append((t, p if idx == 0 else 1 - p, fb if idx == 0 else 1 - fb))
    return sorted(out)


def lab_record(tier):
    """(settled, clv) for the lab strategy that copies the live rules."""
    try:
        lab = json.load(open(LAB, encoding="utf-8"))
    except (OSError, ValueError):
        return 0, None
    s = next((s for s in lab.get("strategies", []) if s["name"] == "live_rules"), None)
    return (s["settled"], s["clv"]) if s else (0, None)


def injuries(game, get):
    """Players listed Out/Doubtful/Questionable for a US game, from the ESPN summary. Empty for soccer."""
    if not game.get("twoway") or not game.get("id"):
        return []
    try:
        s = get(f"https://site.api.espn.com/apis/site/v2/sports/{game['league']}/summary?event={game['id']}")
    except Exception:
        return []
    out = []
    for t in s.get("injuries", []):
        team = t.get("team", {}).get("displayName", "")
        for i in t.get("injuries", []):
            if i.get("status") in STAR_STATUSES:
                out.append((team, i["athlete"]["displayName"], i["status"], i.get("date", "")[:16]))
    return out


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
        add("caution", f"Vetted wallets hold more on the other side (${money_against:,.0f} vs ${money_for:,.0f}).")
    elif r["against"]:
        add("note", f"{len(r['against'])} vetted wallets disagree (${money_against:,.0f}).")
    # 6. team news (US sports, from ESPN)
    if get:
        inj = injuries(g, get)
        if inj:
            listed = "; ".join(f"{p} ({t.split()[-1]}, {s})" for t, p, s, _ in inj[:6])
            add("note", f"Injury report: {listed}. Check the line was set after these.")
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
    """A short chain of reasoning for the Telegram message: claim, explanation, evidence against, record,
    what would prove it wrong, conclusion."""
    order = {"veto": 0, "caution": 1, "note": 2}
    found = sorted(result["findings"], key=lambda x: order[x[0]])
    against = [t for w, t in found if w in ("veto", "caution")]
    notes = [t for w, t in found if w == "note"]
    settled, clv = lab_record(None)
    lines = ["", "Thinking it through:",
             f"1. Claim: bookmakers say {r['fair'] * 100:.1f}%, Polymarket charges {r['cost'] * 100:.1f}%. "
             f"If the bookmakers are right, each $1 is worth about ${r['fair'] / r['cost']:.2f}.",
             f"2. Why is this money still here? {why_here(r)}",
             "3. Evidence against: " + (" ".join(against) if against else "nothing found in prices, liquidity or wallets.")]
    if notes:
        lines.append("   Also: " + " ".join(notes))
    lines.append(f"4. Track record: {settled} settled paper bets under these rules"
                 + (f", closing-line value {clv * 100:+.1f} pts." if clv is not None else ", so the rule is unproven."))
    lines.append("5. What would prove it wrong: Polymarket's price is the test. If it moves toward the bookmaker "
                 "before kickoff, the read was right whatever the score. If the bookmaker moves toward Polymarket "
                 "instead, the gap was the bookmaker lagging.")
    concl = {"send": f"No red flags. Paper stake {stake:.2f}.",
             "caution": f"Doubts above are real, so the stake is halved to {stake:.2f}.",
             "veto": "Not a bet."}[result["verdict"]]
    lines.append(f"6. Conclusion: {concl}")
    return lines


def record(r, result):
    g = r["game"]
    with open(LOG, "a", encoding="utf-8") as f:
        f.write(json.dumps({"utc": dt.datetime.now(dt.timezone.utc).isoformat(timespec="minutes"),
                            "match": f"{g['home']} v {g['away']}", "pick": r["pick"], "edge": round(r["edge"], 4),
                            "verdict": result["verdict"], "findings": result["findings"]}) + "\n")
