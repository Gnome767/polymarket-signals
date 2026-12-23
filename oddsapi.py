"""Bookmaker odds from The Odds API (the-odds-api.com), replacing ESPN.

Why this source: its terms allow storing the data, analysing it and training models on it (they only forbid
reselling it as a raw feed). It carries Pinnacle in the "eu" region, the sharpest bookmaker, so fair prices come
from Pinnacle with its margin removed; if Pinnacle has no price, the median of the other books is used.

Cost control: /events is free; /odds costs (markets x regions) credits per call. Odds are cached per sport in
odds_cache.json and refreshed only for sports with games in the next 36 hours, at an interval worked out from the
credits left this month, so the free 500-credit plan lasts the month (refreshes are every few hours) and a paid
plan refreshes hourly. Every result carries the odds' age, which the critic checks.

Key: env ODDS_API_KEY, or odds_api_key.txt next to this file (git-ignored).
"""
import calendar, datetime as dt, json, os, statistics, urllib.error, urllib.parse, urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
CACHE = os.path.join(HERE, "odds_cache.json")
BASE = "https://api.the-odds-api.com/v4"
SPORTS = {  # ESPN-style league codes the bot already uses -> Odds API sport keys
    "eng.1": "soccer_epl", "esp.1": "soccer_spain_la_liga", "ger.1": "soccer_germany_bundesliga",
    "ita.1": "soccer_italy_serie_a", "fra.1": "soccer_france_ligue_one",
    "uefa.champions": "soccer_uefa_champs_league", "uefa.europa": "soccer_uefa_europa_league",
    "basketball/nba": "basketball_nba", "hockey/nhl": "icehockey_nhl", "football/nfl": "americanfootball_nfl",
}
REGION = "eu"
SHARP = "pinnacle"
HORIZON_H = 36          # refresh odds only for sports with a game starting within this many hours
CLOSING_MIN = 100       # an open bet's odds are refreshed again this many minutes before kickoff
RESERVE = 25            # credits kept back for manual checks (lines.py)


def key():
    k = os.environ.get("ODDS_API_KEY", "").strip()
    if not k and os.path.exists(os.path.join(HERE, "odds_api_key.txt")):
        k = open(os.path.join(HERE, "odds_api_key.txt"), encoding="utf-8").read().strip()
    return k


def enabled():
    return bool(key())


def _get(path, **params):
    params["apiKey"] = key()
    req = urllib.request.Request(f"{BASE}{path}?{urllib.parse.urlencode(params)}",
                                 headers={"User-Agent": "polymarket-signals"})
    with urllib.request.urlopen(req, timeout=30) as r:
        remaining = r.headers.get("x-requests-remaining")
        return json.loads(r.read()), (float(remaining) if remaining not in (None, "") else None)


def _load():
    try:
        return json.load(open(CACHE, encoding="utf-8"))
    except (OSError, ValueError):
        return {"remaining": None, "sports": {}}


def _save(c):
    with open(CACHE, "w", encoding="utf-8") as f:
        json.dump(c, f)


def _parse_time(s):
    return dt.datetime.fromisoformat(s.replace("Z", "+00:00"))


def interval_hours(remaining, active_cost, now):
    """Hours between refreshes so that the credits left last until the monthly reset."""
    if remaining is None:
        return 3.0
    days_left = calendar.monthrange(now.year, now.month)[1] - now.day + 1
    per_day = max(remaining - RESERVE, 0) / days_left
    if per_day <= 0 or active_cost <= 0:
        return 1e9 if per_day <= 0 else 1.0
    return min(max(24 * active_cost / per_day, 1.0), 24.0)


def markets_for(sport, remaining):
    # totals feed the soccer longshot model; they double the cost, so only when credits allow
    if sport.startswith("soccer") and remaining is not None and remaining > 3000:
        return "h2h,totals"
    return "h2h"


def _fetch(c, sport, now, log, note=""):
    """Fetch one sport's odds into the cache (costs credits). True if it worked."""
    mk = markets_for(sport, c["remaining"])
    try:
        data, remaining = _get(f"/sports/{sport}/odds", regions=REGION, markets=mk, oddsFormat="decimal")
    except urllib.error.HTTPError as e:
        log(f"  odds api {sport}: HTTP {e.code}")  # 401 bad key, 429 / quota
        return False
    except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
        log(f"  odds api {sport} failed: {type(e).__name__}")
        return False
    c["sports"][sport] = {"fetched": now.isoformat(timespec="seconds"), "events": data}
    if remaining is not None:
        c["remaining"] = remaining
    log(f"  odds api: {sport} refreshed ({mk}), {c['remaining']} credits left{note}")
    return True


def recheck(league, event_id, max_age_min=10, now=None, log=print):
    """(event, fetched_utc) with odds at most max_age_min old, or (None, None). Run before any pick is sent:
    most gaps seen on older odds are the bookmaker price being out of date."""
    now = now or dt.datetime.now(dt.timezone.utc)
    sport, c = SPORTS.get(league), _MEMO.get("c") or _load()
    entry = c["sports"].get(sport)
    if not entry or (now - _parse_time(entry["fetched"])).total_seconds() > max_age_min * 60:
        if c["remaining"] is not None and c["remaining"] <= 5:
            return None, None
        if not _fetch(c, sport, now, log, ", fresh check before a pick"):
            return None, None
        _save(c)
        entry = c["sports"][sport]
    return next(((e, entry["fetched"]) for e in entry["events"] if e["id"] == event_id), (None, None))


def refresh(leagues, now=None, log=print, closing=()):
    """Update the cache for the given league codes where due. Returns the cache.
    closing: "home v away" names we have a bet on; their odds are refreshed again shortly before kickoff, because
    the last price before the game is what the bet is graded against."""
    now = now or dt.datetime.now(dt.timezone.utc)
    c = _load()
    active = {}
    for lg in leagues:
        sport = SPORTS.get(lg)
        if not sport:
            continue
        try:
            events, _ = _get(f"/sports/{sport}/events")  # free
        except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
            log(f"  odds api events {sport} failed: {e}")
            continue
        soon = [e for e in events if 0 < (_parse_time(e["commence_time"]) - now).total_seconds() < HORIZON_H * 3600]
        if soon:
            active[sport] = len(markets_for(sport, c["remaining"]).split(","))
    gap = interval_hours(c["remaining"], sum(active.values()), now)
    for sport in active:
        entry = c["sports"].get(sport)
        age_h = (now - _parse_time(entry["fetched"])).total_seconds() / 3600 if entry else 1e9
        last_look = age_h > 0.5 and (c["remaining"] is None or c["remaining"] > 5) and any(
            f"{e['home_team']} v {e['away_team']}" in closing
            and 0 < (_parse_time(e["commence_time"]) - now).total_seconds() < CLOSING_MIN * 60
            for e in (entry or {}).get("events", []))
        if age_h >= gap or last_look:
            _fetch(c, sport, now, log, ", closing price for an open bet" if last_look else f", next in ~{gap:.1f} h")
    # forget games that have started
    for sport, entry in c["sports"].items():
        entry["events"] = [e for e in entry["events"] if _parse_time(e["commence_time"]) > now - dt.timedelta(hours=6)]
    _save(c)
    return c


def _devig(prices):
    """Remove the margin with the power method: raise each implied chance to the power that makes them sum to 1.
    Dividing by the sum (the old way) spreads the margin evenly, but bookmakers load it on outsiders. On 43,121
    soccer matches (Pinnacle closing odds, 2019-2026) the old way had favourites 2-3 points too low and outsiders
    0.7 too high, which showed up here as fake value on outsiders. The power method was within ~1 point."""
    inv = [1 / p for p in prices]
    if sum(inv) <= 1:
        return [x / sum(inv) for x in inv]
    lo, hi = 1.0, 5.0
    for _ in range(50):
        k = (lo + hi) / 2
        lo, hi = (k, hi) if sum(x ** k for x in inv) > 1 else (lo, k)
    p = [x ** hi for x in inv]
    return [x / sum(p) for x in p]


def fair(event, names):
    """Margin-free probabilities for outcome `names` (h2h), from Pinnacle or the median of the books."""
    books = []
    for b in event.get("bookmakers", []):
        m = next((m for m in b.get("markets", []) if m["key"] == "h2h"), None)
        if not m:
            continue
        price = {o["name"]: o["price"] for o in m["outcomes"]}
        if all(n in price for n in names) and len(price) == len(names):
            books.append((b["key"], _devig([price[n] for n in names]), m.get("last_update") or b.get("last_update")))
    if not books:
        return None, None, None
    sharp = next((x for x in books if x[0] == SHARP), None)
    if sharp:
        return sharp[1], "Pinnacle", sharp[2]
    med = [statistics.median(x[1][i] for x in books) for i in range(len(names))]
    return [p / sum(med) for p in med], f"median of {len(books)} books", max(x[2] or "" for x in books) or None


def second(event, names, min_books=4):
    """Margin-free median of every bookmaker except Pinnacle: an independent second opinion, or None."""
    probs = []
    for b in event.get("bookmakers", []):
        m = next((m for m in b.get("markets", []) if m["key"] == "h2h"), None)
        price = {o["name"]: o["price"] for o in m["outcomes"]} if m and b["key"] != SHARP else {}
        if len(price) == len(names) and all(n in price for n in names) and min(price.values()) > 1:
            probs.append(_devig([price[n] for n in names]))
    if len(probs) < min_books:
        return None
    med = [statistics.median(p[i] for p in probs) for i in range(len(names))]
    return [p / sum(med) for p in med]


def total(event):
    """(line, P(over)) for the totals line closest to even money, Pinnacle first."""
    cands = []
    for b in event.get("bookmakers", []):
        m = next((m for m in b.get("markets", []) if m["key"] == "totals"), None)
        if not m:
            continue
        by_line = {}
        for o in m["outcomes"]:
            by_line.setdefault(o.get("point"), {})[o["name"]] = o["price"]
        for line, d in by_line.items():
            if "Over" in d and "Under" in d and line is not None:
                p_over = _devig([d["Over"], d["Under"]])[0]
                cands.append((b["key"] != SHARP, abs(p_over - 0.5), float(line), p_over))
    if not cands:
        return None
    best = min(cands)
    return best[2], best[3]


_MEMO = {}


def fixtures(leagues, now=None, log=print, closing=()):
    """Upcoming games with odds, shaped like the bot's ESPN fixtures plus 'odds' (the raw event) and 'odds_utc'.
    One refresh per process covers every sport, so the refresh interval is planned on the full cost."""
    now = now or dt.datetime.now(dt.timezone.utc)
    if "c" not in _MEMO:
        _MEMO["c"] = refresh(list(SPORTS), now, log, closing)
    c = _MEMO["c"]
    out = []
    for lg in leagues:
        entry = c["sports"].get(SPORTS.get(lg, ""), {})
        for e in entry.get("events", []):
            kick = _parse_time(e["commence_time"])
            if kick <= now:
                continue
            out.append({"league": lg, "id": e["id"], "kick": kick, "home": e["home_team"], "away": e["away_team"],
                        "odds": e, "odds_utc": entry["fetched"]})
    return out


def book_probs(fx):
    """Soccer: ([home, draw, away], (line, p_over) or None, source, last_update) — same first two items as ESPN."""
    e = fx["odds"]
    probs, src, upd = fair(e, [e["home_team"], "Draw", e["away_team"]])
    if not probs:
        return None
    return probs, total(e), src, upd


def us_book(fx):
    """Two-way: [home, away] margin-free."""
    e = fx["odds"]
    probs, src, upd = fair(e, [e["home_team"], e["away_team"]])
    return (probs, src, upd) if probs else None


def credits():
    return _load().get("remaining")
