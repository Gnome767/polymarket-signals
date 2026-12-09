"""Background notes from the football-data.co.uk match database in data/.

The team model is shown for context only. In a walk-forward test on 7,998 matches it scored
worse than bookmaker odds, so it never decides a pick.
"""
import csv, datetime as dt, math, os, unicodedata

try:
    import numpy as np
except ImportError:
    np = None

DATA = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")
SEASONS = ["2425", "2526", "2627"]
ALIASES = {  # ESPN name -> football-data name
    "Manchester City": "Man City", "Manchester United": "Man United", "Nottingham Forest": "Nott'm Forest",
    "Wolverhampton Wanderers": "Wolves", "AFC Bournemouth": "Bournemouth", "Brighton & Hove Albion": "Brighton",
    "Internazionale": "Inter", "AC Milan": "Milan", "AS Roma": "Roma", "Atlético Madrid": "Ath Madrid",
    "Athletic Club": "Ath Bilbao", "Real Sociedad": "Sociedad", "Rayo Vallecano": "Vallecano",
    "Espanyol": "Espanol", "Real Betis": "Betis", "Celta Vigo": "Celta", "Deportivo": "La Coruna",
    "Racing Santander": "Santander", "Borussia Dortmund": "Dortmund", "Borussia Mönchengladbach": "M'gladbach",
    "Eintracht Frankfurt": "Ein Frankfurt", "Bayer Leverkusen": "Leverkusen", "FC Cologne": "FC Koln",
    "Paris Saint-Germain": "Paris SG", "Stade Rennais": "Rennes", "AS Monaco": "Monaco",
}


def flat(s):
    return unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode().lower()


def resolve(name, teams):
    if ALIASES.get(name) in teams:
        return ALIASES[name]
    if name in teams:
        return name
    hits = [t for t in teams if len(t) > 3 and (flat(t) in flat(name) or flat(name) in flat(t))]
    return hits[0] if len(hits) == 1 else None


def load(league):
    rows = []
    for s in SEASONS:
        path = os.path.join(DATA, f"{s}_{league}.csv")
        if not os.path.exists(path):
            continue
        for r in csv.DictReader(open(path, encoding="utf-8-sig", errors="replace")):
            if not r.get("FTHG"):
                continue
            d = r["Date"]
            r["_day"] = dt.datetime.strptime(d, "%d/%m/%Y" if len(d) == 10 else "%d/%m/%y").date().toordinal()
            r["_season"] = s
            rows.append(r)
    return sorted(rows, key=lambda r: r["_day"])


def model(rows, home, away):
    """Time-weighted attack/defence Poisson (half-life 240 days, 40% shots on target)."""
    teams = sorted({r["HomeTeam"] for r in rows} | {r["AwayTeam"] for r in rows})
    ix = {t: i for i, t in enumerate(teams)}
    # a few matches have no shot counts; leave them out of the fit
    rows = [r for r in rows if r.get("HST") and r.get("AST")]
    n, today = len(teams), dt.date.today().toordinal()
    h = np.array([ix[r["HomeTeam"]] for r in rows])
    a = np.array([ix[r["AwayTeam"]] for r in rows])
    w = np.array([0.5 ** ((today - r["_day"]) / 240) for r in rows])
    goals = lambda k: np.array([float(r[k]) for r in rows])
    hg, ag, hs, as_ = goals("FTHG"), goals("FTAG"), goals("HST"), goals("AST")
    conv = (hg.sum() + ag.sum()) / (hs.sum() + as_.sum())
    yh, ya = 0.6 * hg + 0.4 * conv * hs, 0.6 * ag + 0.4 * conv * as_
    mh, ma = (w * yh).sum() / w.sum(), (w * ya).sum() / w.sum()
    att, dfn = np.ones(n), np.ones(n)
    bc = lambda i, v: np.bincount(i, v, n)
    k = 3.0 * (mh + ma) / 2
    for _ in range(15):
        att = (bc(h, w * yh) + bc(a, w * ya) + k) / (bc(h, w * mh * dfn[a]) + bc(a, w * ma * dfn[h]) + k)
        dfn = (bc(a, w * yh) + bc(h, w * ya) + k) / (bc(a, w * mh * att[h]) + bc(h, w * ma * att[a]) + k)
    lh, la = mh * att[ix[home]] * dfn[ix[away]], ma * att[ix[away]] * dfn[ix[home]]
    pm = lambda g, l: math.exp(-l) * l ** g / math.factorial(g)
    p = [0.0, 0.0, 0.0]
    for i in range(11):
        for j in range(11):
            p[0 if i > j else 1 if i == j else 2] += pm(i, lh) * pm(j, la)
    return [x / sum(p) for x in p]


def form(rows, team):
    out = ""
    for r in [r for r in rows if r["_season"] == SEASONS[-1] and team in (r["HomeTeam"], r["AwayTeam"])][-5:]:
        won = (r["FTR"] == "H") == (r["HomeTeam"] == team)
        out += "D" if r["FTR"] == "D" else "W" if won else "L"
    return out


def notes(league, home, away):
    if not league:
        return ["- No domestic-league database for this competition; the pick rests on prices and wallets."]
    rows = load(league)
    teams = {r["HomeTeam"] for r in rows} | {r["AwayTeam"] for r in rows}
    h, a = resolve(home, teams), resolve(away, teams)
    if not h or not a:
        return ["- Teams not found in the match database."]
    last = dt.date.fromordinal(rows[-1]["_day"])
    out = [f"- Last 5 league games: {home} {form(rows, h)}, {away} {form(rows, a)} (data to {last:%d %b})"]
    if np is not None:
        p = model(rows, h, a)
        out.append(f"- Team model, context only: {p[0] * 100:.0f} / {p[1] * 100:.0f} / {p[2] * 100:.0f} (home/draw/away)")
    return out
