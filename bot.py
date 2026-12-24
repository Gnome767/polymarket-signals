"""Soccer signal bot: bookmaker price vs Polymarket price, plus what vetted wallets hold.

It only reads public data and sends messages. It cannot place orders.
Every pick is logged as a paper trade so the results can be checked.

  python bot.py              scan once, send new picks
  python bot.py --dry        scan once, print only, log nothing
  python bot.py --settle     score finished paper picks
  python bot.py --test       send a test Telegram message
"""
import concurrent.futures, csv, datetime as dt, gzip, json, os, sys, time, unicodedata, urllib.error, urllib.parse, urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import history  # noqa: E402
import longshots  # noqa: E402
import critic  # noqa: E402
import bankroll  # noqa: E402
import oddsapi  # noqa: E402
import analyst  # noqa: E402
import tg  # noqa: E402

CFG = {
    "days_ahead": 6,
    "min_edge": 0.02,           # bookmaker probability minus (price + fee)
    "strong_edge": 0.03,        # STRONG: this gap against Pinnacle...
    "strong_second": 0.02,      # ...and this one against the other bookmakers
    "min_second": 0.01,         # every pick: the other bookmakers must also call it cheap by this much
    "long_min_ratio": 1.30,        # longshots: modelled chance must beat the cost by 30%
    "long_min_fair": 0.04,
    "long_min_price": 0.04,
    "long_max_price": 0.30,
    "long_max_spread": 0.03,
    "min_position_usd": 250,    # ignore smaller holdings
    "max_spread": 0.04,
    "min_price": 0.15,
    "max_price": 0.85,
    "min_pnl_per_volume": 0.01,  # drops market makers and arbitrage bots
    "min_alltime_pnl": 10_000,
}
LEAGUES = {"uefa.champions": None, "uefa.europa": None, "eng.1": "E0", "esp.1": "SP1",
           "ger.1": "D1", "ita.1": "I1", "fra.1": "F1"}
US_SPORTS = {"basketball/nba": "nba", "hockey/nhl": "nhl", "football/nfl": "nfl"}  # ESPN path -> Polymarket tag
US_DAYS = 3
GAMMA = "https://gamma-api.polymarket.com"
DATA_API = "https://data-api.polymarket.com/v2"
LOG = os.path.join(HERE, "picks.csv")
LATEST = os.path.join(HERE, "latest.json")
SNAP = os.path.join(HERE, "snapshots.csv")
FIELDS = ["logged_utc", "kickoff_utc", "match", "pick", "condition_id", "outcome_index", "price", "cost",
          "fair", "edge", "tier", "wallets_for", "wallets_against", "stake", "result", "pnl_per_dollar", "odds_utc"]


def get(url, tries=5):
    req = urllib.request.Request(url, headers={"User-Agent": "stats-script", "Accept-Encoding": "gzip"})
    for i in range(tries):
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                body = r.read()
                if r.headers.get("Content-Encoding") == "gzip":
                    body = gzip.decompress(body)
                return json.loads(body)
        except (urllib.error.URLError, TimeoutError, ConnectionError):
            if i == tries - 1:
                raise
            time.sleep(4 * (i + 1))  # waits up to ~40 s in total; the home LTE link drops often


def live(url):
    """Polymarket caches replies per address, for minutes at a time; a changing dummy parameter gets the current one."""
    return f"{url}{'&' if '?' in url else '?'}_={time.time_ns()}"


# ---------------------------------------------------------------- fixtures and bookmaker prices
def implied(ml):
    ml = float(ml)
    return 100 / (ml + 100) if ml > 0 else -ml / (-ml + 100)


def fixtures():
    if oddsapi.enabled():  # The Odds API (Pinnacle); ESPN only until a key is set
        return oddsapi.fixtures(list(LEAGUES), closing=open_matches())
    now = dt.datetime.now(dt.timezone.utc)
    out = []
    for league in LEAGUES:
        for d in range(CFG["days_ahead"] + 1):
            day = (now + dt.timedelta(days=d)).strftime("%Y%m%d")
            board = get(f"https://site.api.espn.com/apis/site/v2/sports/soccer/{league}/scoreboard?dates={day}")
            for e in board.get("events", []):
                kick = dt.datetime.fromisoformat(e["date"].replace("Z", "+00:00"))
                if kick <= now:
                    continue
                sides = {c["homeAway"]: c["team"]["displayName"] for c in e["competitions"][0]["competitors"]}
                out.append({"league": league, "id": e["id"], "kick": kick,
                            "home": sides["home"], "away": sides["away"]})
    return out


def us_fixtures():
    if oddsapi.enabled():
        return oddsapi.fixtures(list(US_SPORTS), closing=open_matches())
    now = dt.datetime.now(dt.timezone.utc)
    out = []
    for path in US_SPORTS:
        for d in range(US_DAYS + 1):
            day = (now + dt.timedelta(days=d)).strftime("%Y%m%d")
            try:
                board = get(f"https://site.api.espn.com/apis/site/v2/sports/{path}/scoreboard?dates={day}")
            except (urllib.error.URLError, TimeoutError, ConnectionError):
                continue
            for e in board.get("events", []):
                kick = dt.datetime.fromisoformat(e["date"].replace("Z", "+00:00"))
                comp = (e.get("competitions") or [None])[0]
                if kick <= now or not comp:
                    continue
                sides_ = {c["homeAway"]: c["team"]["displayName"] for c in comp["competitors"]}
                out.append({"league": path, "id": e["id"], "kick": kick, "home": sides_["home"], "away": sides_["away"]})
    return out


def open_matches():
    """Games with an unsettled pick; their odds get one more refresh just before kickoff."""
    return {r["match"] for r in read_log() if not r["result"]}


def us_book(fx):
    """Moneyline win probabilities (home, away) with the margin removed."""
    if "odds" in fx:
        got = oddsapi.us_book(fx)
        return got[0] if got else None
    s = get(f"https://site.api.espn.com/apis/site/v2/sports/{fx['league']}/summary?event={fx['id']}")
    try:
        o = s["pickcenter"][0]
        h, a = implied(o["homeTeamOdds"]["moneyLine"]), implied(o["awayTeamOdds"]["moneyLine"])
    except (KeyError, IndexError, TypeError, ValueError):
        return None
    return [h / (h + a), a / (h + a)]


def us_events(tag):
    now = dt.datetime.now(dt.timezone.utc)
    start = now.strftime("%Y-%m-%dT00:00:00Z")
    end = (now + dt.timedelta(days=US_DAYS + 2)).strftime("%Y-%m-%dT00:00:00Z")
    res = get(f"{GAMMA}/events/keyset?closed=false&tag_slug={tag}&end_date_min={start}&end_date_max={end}&limit=100")
    return [e for e in res["events"] if e["slug"][-10:-6].isdigit() and " vs. " in e["title"]]


def us_game(fx, events):
    """Pair an ESPN game with its Polymarket moneyline market; order of outcomes can differ from home/away."""
    for e in events:
        day = dt.date.fromisoformat(e["slug"][-10:])
        if not 0 <= (fx["kick"].date() - day).days <= 1:  # Polymarket dates by US local day
            continue
        ml = [m for m in e.get("markets", []) if m.get("sportsMarketType") == "moneyline"]
        if len(ml) != 1:
            continue
        outs = json.loads(ml[0]["outcomes"]) if isinstance(ml[0]["outcomes"], str) else ml[0]["outcomes"]
        if len(outs) != 2:
            continue
        home_ix = [i for i, o in enumerate(outs) if tokens(o) & tokens(fx["home"])]
        away_ix = [i for i, o in enumerate(outs) if tokens(o) & tokens(fx["away"])]
        if len(home_ix) == 1 and len(away_ix) == 1 and home_ix != away_ix:
            book = us_book(fx)
            if book:
                pick = lambda p: [p[0] if i == home_ix[0] else p[1] for i in (0, 1)] if p else None
                return {**fx, "twoway": True, "home_ix": home_ix[0], "markets": [ml[0]], "outs": outs,
                        "book": pick(book), "book2": pick(second(fx)), "event": e["slug"]}
    return None


def second(fx):
    """Second opinion on a game: the other bookmakers' median, in the order home(, draw), away."""
    if "odds" not in fx:
        return None
    e = fx["odds"]
    mid = [] if fx["league"] in US_SPORTS else ["Draw"]
    return oddsapi.second(e, [e["home_team"], *mid, e["away_team"]])


def book_probs(fx):
    if "odds" in fx:
        got = oddsapi.book_probs(fx)
        return (got[0], got[1]) if got else None
    s = get(f"https://site.api.espn.com/apis/site/v2/sports/soccer/{fx['league']}/summary?event={fx['id']}")
    try:
        o = s["pickcenter"][0]
        p = [implied(o["homeTeamOdds"]["moneyLine"]), implied(o["drawOdds"]["moneyLine"]),
             implied(o["awayTeamOdds"]["moneyLine"])]
    except (KeyError, IndexError, TypeError, ValueError):
        return None
    probs = [x / sum(p) for x in p]
    try:
        over, under = implied(o["overOdds"]), implied(o["underOdds"])
        return probs, (float(o["overUnder"]), over / (over + under))
    except (KeyError, TypeError, ValueError):
        return probs, None


# ---------------------------------------------------------------- Polymarket markets
STOP = {"fc", "cf", "ac", "as", "sc", "afc", "club", "de", "rc", "sv", "tsg", "fk", "sk", "ss", "ssc", "the", "1899", "1"}


def tokens(name):
    flat = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode().lower()
    flat = flat.replace("munich", "munchen")
    return {t for t in "".join(c if c.isalnum() else " " for c in flat).split() if t not in STOP and len(t) > 2}


def pm_events():
    now = dt.datetime.now(dt.timezone.utc)
    start = now.strftime("%Y-%m-%dT00:00:00Z")
    end = (now + dt.timedelta(days=CFG["days_ahead"] + 2)).strftime("%Y-%m-%dT00:00:00Z")
    out, cursor = [], None
    for _ in range(200):
        url = (f"{GAMMA}/events/keyset?closed=false&tag_slug=soccer&end_date_min={start}"
               f"&end_date_max={end}&limit=100")
        if cursor:
            url += "&after_cursor=" + urllib.parse.quote(cursor)
        page = get(url)
        out += page["events"]
        cursor = page.get("next_cursor")
        if not cursor:
            break
    # main match events end with the date; side markets have a suffix
    return [e for e in out if " vs. " in e.get("title", "") and e["slug"][-10:-6].isdigit()]


def match_event(fx, events):
    day = fx["kick"].strftime("%Y-%m-%d")
    for e in events:
        if not e["slug"].endswith(day):
            continue
        home, away = e["title"].split(" vs. ", 1)
        if tokens(fx["home"]) & tokens(home) and tokens(fx["away"]) & tokens(away):
            return e
    return None


def sides(event):
    """Return the home, draw and away markets in that order."""
    home_name = event["title"].split(" vs. ", 1)[0]
    ms = event.get("markets", [])
    draw = [m for m in ms if "draw" in m["question"].lower()]
    wins = [m for m in ms if m["question"].lower().startswith("will ") and " win " in m["question"]]
    home = [m for m in wins if home_name in m["question"]]
    away = [m for m in wins if m not in home]
    if len(draw) == 1 and len(home) == 1 and len(away) == 1:
        return [home[0], draw[0], away[0]]
    return None


# ---------------------------------------------------------------- wallets
def pooled(fn, items, workers=6):
    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
        return list(pool.map(fn, items))


def all_holders(markets):
    """Every wallet holding a position in these markets: {condition: {wallet: [yes_usd, no_usd]}}."""
    def fetch(market):
        cond, cursor, rows = market["conditionId"], None, []
        # a holding under this many shares can never reach min_position_usd
        base = (f"{DATA_API}/holders?condition={cond}&limit=100&include_pnl=true"
                f"&min_balance={CFG['min_position_usd']}")
        while True:
            res = get(base + ("&cursor=" + urllib.parse.quote(cursor) if cursor else ""))
            for outcome in res["data"] or []:
                rows += outcome["holders"]
            cursor = res["pagination"].get("next_cursor")
            if not cursor:
                return cond, rows

    held, names = {}, {}
    for cond, rows in pooled(fetch, markets):
        for h in rows:
            idx = h.get("outcome_index")
            if idx in (0, 1):
                w = h["proxy_wallet"]
                usd = held.setdefault(cond, {}).setdefault(w, [0.0, 0.0])
                usd[idx] += h["current_value"]  # fail loudly if the API stops sending it
                names[w] = h.get("name") or h.get("pseudonym") or w[:8]
    return held, names


def vet(names):
    """Check the full public record of each holder. Returns only the wallets that pass."""
    cache = os.path.join(HERE, "wallets.json")
    known = {}
    if os.path.exists(cache):
        known = json.load(open(cache, encoding="utf-8"))
    fresh = time.time() - 20 * 3600
    todo = [w for w in names if known.get(w, {}).get("checked", 0) < fresh]

    def check(w):
        rec = {"checked": time.time(), "ok": False}
        try:
            stats = (get(f"{DATA_API}/user-stats?user={w}").get("data") or {}).get("all_time_pnl") or {}
            pnl, volume = stats.get("economic_pnl") or 0, stats.get("volume_usdc") or 0
            if pnl >= CFG["min_alltime_pnl"] and volume and pnl / volume >= CFG["min_pnl_per_volume"]:
                points = get(f"{DATA_API}/user-pnl?user={w}&interval=1m&fidelity=1d")["data"]["points"]
                month = points[-1]["economic_pnl"] - points[0]["economic_pnl"] if points else 0
                rec.update(ok=month > 0, pnl=pnl, month=month)
        except (urllib.error.URLError, TimeoutError, ConnectionError, KeyError, TypeError):
            return w, None  # try again next run
        return w, rec

    failed = 0
    for w, rec in pooled(check, todo):
        if rec is None:
            failed += 1
        else:
            known[w] = rec
    if failed:
        print(f"  {failed} wallets could not be checked")
    json.dump(known, open(cache, "w", encoding="utf-8"))
    return {w: {**known[w], "name": names[w]} for w in names if known.get(w, {}).get("ok")}


def lean(held, idx):
    """Wallets net on outcome `idx` and net against it, with their dollars."""
    yes, no = [], []
    for w, usd in held.items():
        net = usd[idx] - usd[1 - idx]
        if net >= CFG["min_position_usd"]:
            yes.append((w, net))
        elif -net >= CFG["min_position_usd"]:
            no.append((w, -net))
    return sorted(yes, key=lambda x: -x[1]), sorted(no, key=lambda x: -x[1])


# ---------------------------------------------------------------- scoring
def candidates(games, held):
    rows = []
    for g in games:
        if g.get("twoway"):
            rows += two_way_rows(g, held)
            continue
        for k, market in enumerate(g["markets"]):
            bid, ask = market.get("bestBid"), market.get("bestAsk")
            if bid is None or ask is None or ask - bid > CFG["max_spread"]:
                continue
            rate = (market.get("feeSchedule") or {}).get("rate", 0.05) if market.get("feesEnabled") else 0
            label = [f"{g['home']} to win", "the draw", f"{g['away']} to win"][k]
            for idx in (0, 1):  # 0 = Yes, 1 = No
                price = ask if idx == 0 else 1 - bid
                if not CFG["min_price"] <= price <= CFG["max_price"]:
                    continue
                fair = g["book"][k] if idx == 0 else 1 - g["book"][k]
                cost = price + rate * price * (1 - price)
                yes, no = lean(held.get(market["conditionId"], {}), idx)
                b2 = g.get("book2")
                rows.append({"game": g, "k": k, "idx": idx, "price": price, "cost": cost, "fair": fair,
                             "edge2": (b2[k] if idx == 0 else 1 - b2[k]) - cost if b2 else None,
                             "edge": fair - cost, "for": yes, "against": no, "condition": market["conditionId"],
                             "pick": label if idx == 0 else "NO on " + label})
    return rows


def longshot_rows(g):
    """Exact-score, margin and big-total markets for one game, priced from the fitted goals model."""
    if not g.get("ou"):
        return []
    lh, la, err, grid = longshots.fit(g["book"], *g["ou"])
    if err > 0.002:
        return []  # the bookmaker's own prices do not fit a goals model well enough to trust
    found = {}
    for suffix in ("", "-more-markets", "-exact-score"):
        try:
            for ev in get(f"{GAMMA}/events?slug={g['slug']}{suffix}"):
                for m in ev.get("markets", []):
                    found[m["conditionId"]] = m
        except (urllib.error.URLError, TimeoutError, ConnectionError):
            continue
    rows = []
    for m in found.values():
        what = longshots.parse(m["question"], *g["names"])
        bid, ask = m.get("bestBid"), m.get("bestAsk")
        if not what or bid is None or ask is None or ask - bid > CFG["long_max_spread"]:
            continue
        if not CFG["long_min_price"] <= ask <= CFG["long_max_price"]:
            continue
        rate = (m.get("feeSchedule") or {}).get("rate", 0.05) if m.get("feesEnabled") else 0
        cost, fair = ask + rate * ask * (1 - ask), float(what[1](grid))
        rows.append({"game": g, "k": None, "idx": 0, "price": ask, "cost": cost, "fair": fair, "edge": fair - cost,
                     "ratio": fair / cost, "for": [], "against": [], "condition": m["conditionId"], "pick": what[0]})
    return rows


def long_pick(rows):
    ok = [r for r in rows if r["ratio"] >= CFG["long_min_ratio"] and r["fair"] >= CFG["long_min_fair"]]
    return max(ok, key=lambda r: r["ratio"], default=None)


def long_message(r, stake=0.0, review=None):
    g = r["game"]
    return "\n".join([
        tg.verdict("risky", f"Longshot: loses about {100 - r['fair'] * 100:.0f} times in 100"),
        f"🎯 {tg.bold(r['pick'])}",
        f"{tg.esc(g['home'])} v {tg.esc(g['away'])}",
        f"🕒 {tg.when(g['kick'])}",
        "",
        f"Price: <b>{r['price'] * 100:.0f}c</b> ({r['cost'] * 100:.1f}c with fee)",
        f"Model's chance: <b>{r['fair'] * 100:.1f}%</b>",
        f"Pays: <b>{1 / r['cost']:.1f}x</b>",
        f"Paper stake: <b>{stake:.2f}</b>",
        "",
        "⚠️ News not checked. Look up injuries and line-ups first.",
        *caution_line(review),
        "",
        tg.details("Details", [
            "The chance comes from a goals model fitted to the bookmaker's prices, which is rougher than a real "
            "bookmaker price.",
            *(critic.block(r, review, stake) if review else [])]),
        ])


def tier(r):
    """'strong' or 'moderate' by how far under BOTH bookmaker opinions the price is, None = no pick.
    Wallets no longer count: over 73 paper bets, following them lost 7% and did not beat the closing price."""
    e2 = r.get("edge2")
    if r["edge"] < CFG["min_edge"] or (e2 is not None and e2 < CFG["min_second"]):
        return None
    if r["edge"] >= CFG["strong_edge"] and e2 is not None and e2 >= CFG["strong_second"]:
        return "strong"
    return "moderate"


def confirm(r, held):
    """The same bet priced again with bookmaker odds and a Polymarket quote from this minute, or None if the gap
    is gone (then nothing is sent)."""
    g = r["game"]
    if "odds" not in g:
        return r  # the ESPN fallback is fetched live already
    event, fetched = oddsapi.recheck(g["league"], g["id"])
    if not event:
        return None
    fx = {**g, "odds": event, "odds_utc": fetched}
    try:
        markets = [get(live(f"{GAMMA}/markets?condition_ids={m['conditionId']}"))[0] for m in g["markets"]]
    except (urllib.error.URLError, TimeoutError, ConnectionError, IndexError, KeyError):
        return None
    if g.get("twoway"):
        book, b2, h = us_book(fx), second(fx), g["home_ix"]
        turn = lambda p: ([p[0], p[1]] if h == 0 else [p[1], p[0]]) if p else None
        book, b2 = turn(book), turn(b2)
    else:
        found = book_probs(fx)
        book, b2 = found[0] if found else None, second(fx)
    if not book:
        return None
    again = candidates([{**fx, "markets": markets, "book": book, "book2": b2}], held)
    return next((x for x in again if x["condition"] == r["condition"] and x["idx"] == r["idx"] and is_pick(x)), None)


def two_way_rows(g, held):
    market = g["markets"][0]
    bid, ask = market.get("bestBid"), market.get("bestAsk")
    if bid is None or ask is None or ask - bid > CFG["max_spread"]:
        return []
    rate = (market.get("feeSchedule") or {}).get("rate", 0.05) if market.get("feesEnabled") else 0
    rows = []
    for idx in (0, 1):  # outcome 0's price is the quoted one; outcome 1 is its mirror
        price = ask if idx == 0 else 1 - bid
        if not CFG["min_price"] <= price <= CFG["max_price"]:
            continue
        cost = price + rate * price * (1 - price)
        yes, no = lean(held.get(market["conditionId"], {}), idx)
        rows.append({"game": g, "k": None, "idx": idx, "price": price, "cost": cost, "fair": g["book"][idx],
                     "edge": g["book"][idx] - cost, "edge2": g["book2"][idx] - cost if g.get("book2") else None, "for": yes, "against": no, "condition": market["conditionId"],
                     "pick": f"{g['outs'][idx]} to win"})
    return rows


def is_pick(r):
    return tier(r) is not None


PROVEN_BETS = 100  # finished bets, beating the last price before kickoff, before a pick may say plain BUY


def call(r, news, review):
    """(level, reason) for a sports pick. Bets that should not be bought are never sent, so the choice is buy or risky."""
    risks = []
    if tier(r) != "strong":
        risks.append("only a small price gap")
    if news is analyst.NONE:
        risks.append("news not checked")
    elif news["verdict"] == "caution":
        risks.append("worrying team news")
    if (review or {}).get("findings") and any(w == "caution" for w, _ in review["findings"]):
        risks.append("the price data raises a doubt")
    if risks:
        return "risky", ", ".join(risks).capitalize()
    settled, clv = critic.lab_record(None)
    if settled >= PROVEN_BETS and clv is not None and clv > 0:
        return "buy", "Clearly too cheap, news looks fine"
    return "paper", f"Passes every check, but the bot is unproven ({settled} finished bets)"


def caution_line(review):
    """The first real doubt, in the open part of the message; the rest is in the details."""
    doubts = [t for w, t in (review or {}).get("findings", []) if w == "caution"]
    return [f"⚠️ {tg.esc(doubts[0])}"] if doubts else []


def message(r, wallets, stake=0.0, news=None, review=None):
    g = r["game"]
    news = news or analyst.NONE
    if news is analyst.NONE:
        news_line = "⚠️ News not checked. Look up injuries and line-ups first."
    else:
        news_line = f"{'⚠️' if news['verdict'] == 'caution' else '📰'} {tg.esc(news['text'])}"
    more = [f"Bookmakers: Pinnacle's fair chance is {r['fair'] * 100:.1f}%"
            + (f", the others say {(r['edge2'] + r['cost']) * 100:.1f}%." if r.get("edge2") is not None else ".")]
    if g.get("odds_utc"):
        more.append(f"Odds from {tg.when(dt.datetime.fromisoformat(g['odds_utc']))}.")
    more.append(f"Good wallets: {len(r['for'])} on this side (${sum(v for _, v in r['for']):,.0f}), "
                f"{len(r['against'])} against (${sum(v for _, v in r['against']):,.0f}).")
    if not g.get("twoway"):
        more += [x.removeprefix("- ") for x in history.notes(LEAGUES.get(g["league"]), g["home"], g["away"])]
    if review:
        more += critic.block(r, review, stake)
    half = " (halved)" if (review or {}).get("verdict") == "caution" else ""
    return "\n".join([
        tg.verdict(*call(r, news, review)),
        tg.bold(r["pick"]),
        f"{tg.esc(g['home'])} v {tg.esc(g['away'])}",
        f"🕒 {tg.when(g['kick'])}",
        "",
        f"Price: <b>{r['price'] * 100:.0f}c</b> ({r['cost'] * 100:.1f}c with fee)",
        f"Fair chance: <b>{r['fair'] * 100:.1f}%</b>",
        f"Skip above: <b>{(r['fair'] - CFG['min_edge']) * 100:.1f}c</b> with fee",
        f"Paper stake: <b>{stake:.2f}</b>{half}",
        "",
        news_line,
        *caution_line(review),
        "",
        tg.details("Details", more)])


# ---------------------------------------------------------------- Telegram and log
def env():
    path = os.path.join(HERE, ".env")
    vals = {}
    if os.path.exists(path):
        for line in open(path, encoding="utf-8-sig"):
            if "=" in line and not line.startswith("#"):
                k, v = line.split("=", 1)
                vals[k.strip()] = v.strip()
    for k in ("TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID"):  # GitHub Actions passes these as secrets
        if not vals.get(k) and os.environ.get(k):
            vals[k] = os.environ[k]
    return vals


def send(text, url=None):
    """text is Telegram HTML (see tg.py). If Telegram rejects the formatting, the same words go out plain."""
    e = env()
    token, chat = e.get("TELEGRAM_BOT_TOKEN"), e.get("TELEGRAM_CHAT_ID")
    if not token or not chat:
        print("[Telegram not set up, printing instead]\n" + tg.plain(text) + "\n")
        return False
    form = {"chat_id": chat, "link_preview_options": '{"is_disabled": true}'}
    if url:
        form["reply_markup"] = tg.button(url)
    for body in ({"text": text, "parse_mode": "HTML"}, {"text": tg.plain(text)}):
        try:
            data = urllib.parse.urlencode({**form, **body}).encode()
            urllib.request.urlopen(f"https://api.telegram.org/bot{token}/sendMessage", data=data, timeout=30)
            return True
        except urllib.error.URLError as err:
            # never print the URL, it contains the token
            print("Telegram send failed:", getattr(err, "code", err.reason))
            if getattr(err, "code", None) != 400:
                return False
    return False


def read_log():
    if not os.path.exists(LOG):
        return []
    return list(csv.DictReader(open(LOG, encoding="utf-8")))


def write_log(rows):
    with open(LOG, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=FIELDS)
        w.writeheader()
        w.writerows(rows)


def fresh(g, hours=1.0):
    """Gaps against older bookmaker odds are not shown as signals."""
    t = g.get("odds_utc")
    return not t or (dt.datetime.now(dt.timezone.utc) - dt.datetime.fromisoformat(t)).total_seconds() < hours * 3600


def save_latest(rows, wallets, n_games, n_holders):
    """What the bot saw on this scan, for the chart and digest."""
    def people(lst):
        return [{"name": wallets[w]["name"], "usd": usd, "profit": wallets[w]["pnl"], "month": wallets[w]["month"]}
                for w, usd in lst]
    out = {"scanned_utc": dt.datetime.now(dt.timezone.utc).isoformat(timespec="minutes"),
           "games": n_games, "holders": n_holders, "vetted": len(wallets), "rows": []}
    for r in rows:
        if r["for"] or r["against"]:
            g = r["game"]
            out["rows"].append({"match": f"{g['home']} v {g['away']}", "kick": g["kick"].isoformat(),
                                "pick": r["pick"], "price": r["price"], "cost": r["cost"], "fair": r["fair"],
                                "edge": r["edge"], "tier": tier(r) if fresh(g) else None, "for": people(r["for"]),
                                "against": people(r["against"])})
    json.dump(out, open(LATEST, "w", encoding="utf-8"), indent=1)


def snapshot(rows):
    """Keep every market's prices on every scan, so accuracy can be measured later on far more games."""
    if os.path.exists(SNAP):  # files from before 23 Dec 2026 have no odds_utc column
        with open(SNAP, encoding="utf-8") as f:
            head = f.readline().rstrip("\n")
            rest = f.read() if not head.endswith("odds_utc") else None
        if rest is not None:
            with open(SNAP, "w", encoding="utf-8", newline="") as f:
                f.write(head + ",odds_utc\n" + "".join(x + ",\n" for x in rest.splitlines() if x))
    new = not os.path.exists(SNAP)
    now = dt.datetime.now(dt.timezone.utc).isoformat(timespec="minutes")
    with open(SNAP, "a", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        if new:
            w.writerow(["scan_utc", "kickoff_utc", "match", "outcome", "condition_id", "poly_ask_yes", "fair_book_yes",
                        "wallets_for_yes", "wallets_against_yes", "odds_utc"])
        for r in rows:
            if r["idx"] == 0:
                g = r["game"]
                w.writerow([now, g["kick"].isoformat(), f"{g['home']} v {g['away']}", r["pick"], r["condition"],
                            f"{r['price']:.3f}", f"{r['fair']:.4f}", len(r["for"]), len(r["against"]),
                            (g.get("odds_utc") or now)[:16]])


def settle():
    rows = read_log()
    for r in rows:
        if r["result"]:
            continue
        found = get(f"{GAMMA}/markets?closed=true&condition_ids={r['condition_id']}")
        if not found:
            continue
        prices = [float(x) for x in json.loads(found[0]["outcomePrices"])]
        if max(prices) < 0.99:
            continue
        won = prices[int(r["outcome_index"])] > 0.99
        r["result"] = "won" if won else "lost"
        r["pnl_per_dollar"] = f"{(1 / float(r['cost']) - 1) if won else -1:.3f}"
    write_log(rows)
    done = [r for r in rows if r["result"]]
    print(bankroll.summary(rows))
    if not done:
        print(f"{len(rows)} picks logged, none finished yet.")
        return
    for name in ("strong", "moderate", "wallets", "price", "longshot"):  # wallets/price: rules before 23 Dec 2026
        part = [r for r in done if r.get("tier", "wallets") == name]
        if part:
            profit = sum(float(r["pnl_per_dollar"]) for r in part)
            wins = sum(r["result"] == "won" for r in part)
            print(f"{name} picks: {len(part)} finished, {wins} won; expected wins at the prices paid "
                  f"{sum(float(r['cost']) for r in part):.1f}; $1 stakes {profit:+.2f} ({100 * profit / len(part):+.1f}% per pick)")


def scan(dry=False):
    events = pm_events()
    games = []
    for fx in fixtures():
        ev = match_event(fx, events)
        if not ev:
            continue
        markets, found = sides(ev), book_probs(fx)
        if markets and found:
            games.append({**fx, "markets": markets, "book": found[0], "book2": second(fx), "ou": found[1], "slug": ev["slug"],
                          "names": ev["title"].split(" vs. ", 1)})
    try:
        by_tag = {tag: us_events(tag) for tag in US_SPORTS.values()}
        for fx in us_fixtures():
            g = us_game(fx, by_tag[US_SPORTS[fx["league"]]])
            if g:
                games.append(g)
    except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
        print("  US sports skipped:", e)
    everyone, names = all_holders([m for g in games for m in g["markets"]])
    wallets = vet(names)
    held = {c: {w: usd for w, usd in h.items() if w in wallets} for c, h in everyone.items()}
    held = {c: h for c, h in held.items() if h}
    rows = candidates(games, held)
    print(f"{len(games)} games matched, {len(names)} wallets holding them, {len(wallets)} pass the record check, "
          f"{len(held)} markets with their money")

    save_latest(rows, wallets, len(games), len(names))
    snapshot(rows)
    picks = {}
    # strongest first; one pick per game
    for r in sorted(filter(is_pick, rows), key=lambda r: (tier(r) != "strong", -r["edge"])):
        picks.setdefault(r["game"]["id"], r)
    log = read_log()
    seen = {(x["match"], x["kickoff_utc"]) for x in log if x.get("tier") != "longshot"}
    seen_long = {(x["match"], x["kickoff_utc"], "longshot") for x in log if x.get("tier") == "longshot"}
    new = []
    for r in picks.values():
        g = r["game"]
        key = (f"{g['home']} v {g['away']}", g["kick"].isoformat())
        if key not in seen:
            new.append((r, key))
    print(f"{len(picks)} picks pass the rules, {len(new)} new")
    confirmed = []
    for stale, key in new:
        if critic.seen_lately(key[0]):
            continue  # judged and not sent in the last hours; asking again would only burn odds credits
        r = confirm(stale, held)
        if r is None:
            print(f"  {key[0]}: {stale['pick']} had a gap of {stale['edge'] * 100:.1f}, gone on fresh prices")
            continue
        review = critic.review(r, get)
        critic.record(r, review)
        if review["verdict"] == "veto":
            print(f"  critic vetoed {key[0]}: {r['pick']}")
            continue
        confirmed.append(r)
        st = bankroll.stake(tier(r), r['fair'], r['cost'], log)
        if st <= 0:
            print(f"  {key[0]}: {r['pick']} passes, but the stake rounds to zero, so no message")
            continue
        news = analyst.check(r) if not dry else analyst.NONE
        if news["verdict"] == "veto":
            print(f"  analyst vetoed {key[0]}: {r['pick']} ({news['text'][:150]})")
            continue
        if "caution" in (review["verdict"], news["verdict"]):
            review["verdict"] = "caution"
            st = round(st / 2, 2)
        text = message(r, wallets, st, news, review)
        if dry:
            print("\n" + tg.plain(text))
            continue
        if not send(text, tg.event_url(g.get("slug") or g.get("event"))):
            continue  # not logged, so it is tried again on the next run
        log.append({"logged_utc": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
                    "kickoff_utc": key[1], "match": key[0], "pick": r["pick"], "condition_id": r["condition"],
                    "outcome_index": r["idx"], "price": f"{r['price']:.3f}", "cost": f"{r['cost']:.4f}",
                    "fair": f"{r['fair']:.4f}", "edge": f"{r['edge']:.4f}", "tier": tier(r), "wallets_for": len(r["for"]),
                    "wallets_against": len(r["against"]), "stake": st, "result": "", "pnl_per_dollar": "",
                    "odds_utc": r["game"].get("odds_utc", "")[:16]})
    long_rows = []
    for g in games:
        try:
            lr = longshot_rows(g)
        except Exception as e:  # one odd market must not stop the scan
            print(f"  longshot scan failed for {g['home']} v {g['away']}: {type(e).__name__}")
            continue
        long_rows += lr
        best = long_pick(lr)
        key = (f"{g['home']} v {g['away']}", g["kick"].isoformat(), "longshot")
        review = critic.review(best, get) if best and key not in seen_long else None
        if review:
            critic.record(best, review)
        if review and review["verdict"] != "veto":
            st = bankroll.stake('longshot', best['fair'], best['cost'], log)
            if st <= 0:
                continue
            if review["verdict"] == "caution":
                st = round(st / 2, 2)
            text = long_message(best, st, review)
            if dry:
                print("\n" + tg.plain(text))
            elif send(text, tg.event_url(g.get("slug"))):
                log.append({"logged_utc": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
                            "kickoff_utc": key[1], "match": key[0], "pick": best["pick"],
                            "condition_id": best["condition"], "outcome_index": 0, "price": f"{best['price']:.3f}",
                            "cost": f"{best['cost']:.4f}", "fair": f"{best['fair']:.4f}", "edge": f"{best['edge']:.4f}",
                            "tier": "longshot", "wallets_for": 0, "wallets_against": 0, "stake": st, "result": "", "pnl_per_dollar": ""})
    print(f"{len(long_rows)} longshot markets priced, {sum(bool(long_pick([r])) for r in long_rows)} pass the rules")
    if not dry:
        snapshot(long_rows)
        write_log(log)
        import strategies  # here, not at the top: strategies imports bot
        strategies.record(rows, long_rows, confirmed)

    print("\nClosest to passing (information only):")
    near = [r for r in rows if r["for"] and not is_pick(r)]
    for r in sorted(near, key=lambda r: (-len(r["for"]), -r["edge"]))[:10]:
        g = r["game"]
        print(f"  {g['home']} v {g['away']}: {r['pick']} | edge {r['edge'] * 100:+.1f} | "
              f"wallets {len(r['for'])} for / {len(r['against'])} against")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if "--test" in sys.argv:
        print("sent" if send("✅ <b>Test message</b>\nYour signal bot can reach you.") else "not sent")
    elif "--digest" in sys.argv:
        import digest
        digest.run(send="--nosend" not in sys.argv)
    elif "--settle" in sys.argv:
        settle()
    else:
        scan(dry="--dry" in sys.argv)
