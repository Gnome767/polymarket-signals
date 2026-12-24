"""Checks for the rules that decide whether a message is sent and how a bet is graded. No network. Run: python test_bot.py"""
import csv, datetime as dt, json, os, tempfile, urllib.error, urllib.parse, urllib.request

import analyst, bankroll, bot, critic, digest, mywallet, oddsapi, score, strategies, tg

T = tempfile.mkdtemp()
for mod, names in ((bot, ("LOG", "SNAP", "LATEST")), (critic, ("SNAP", "LAB", "LOG")), (score, ("SNAP", "CACHE", "OUT")),
                   (strategies, ("LEDGER", "OUT")), (oddsapi, ("CACHE",))):
    for n in names:
        setattr(mod, n, os.path.join(T, os.path.basename(getattr(mod, n))))
NOW = dt.datetime.now(dt.timezone.utc)
iso = lambda h: (NOW + dt.timedelta(hours=h)).isoformat(timespec="seconds")
fails = 0


def check(name, got, want):
    global fails
    ok = got == want
    fails += not ok
    print(("ok   " if ok else "FAIL ") + name + ("" if ok else f": got {got!r}, want {want!r}"))


def event(home, away, start_h, pin, others, n=5, key="g1"):
    m = lambda p: [{"key": "h2h", "outcomes": [{"name": home, "price": p[0]}, {"name": away, "price": p[1]}]}]
    return {"id": key, "commence_time": iso(start_h), "home_team": home, "away_team": away,
            "bookmakers": [{"key": "pinnacle", "markets": m(pin)}] + [{"key": f"b{i}", "markets": m(others)} for i in range(n)]}


# fair prices
p = oddsapi._devig([1.25, 4.0])
check("margin removed, sums to 1", round(sum(p), 9), 1.0)
check("the favourite gets more than an even split of the margin gives", p[0] > 0.8 / 1.05, True)
check("no margin: plain normalisation", oddsapi._devig([2.0, 2.0]), [0.5, 0.5])
check("second opinion needs 4+ books", oddsapi.second(event("A", "B", 5, (2, 2), (1.9, 1.9), n=3), ["A", "B"]), None)

# a pick is priced again on fresh odds
def world(fresh_pin, others=(1.55, 2.6), ask=0.55):
    calls = []
    oddsapi._MEMO.clear()
    old = {"remaining": 100, "sports": {"basketball_nba": {"fetched": iso(-5), "events": [event("Boston Celtics", "Utah Jazz", 5, (1.55, 2.6), others)]}}}
    json.dump(old, open(oddsapi.CACHE, "w"))
    def fake(path, **k):
        calls.append(path)
        return [event("Boston Celtics", "Utah Jazz", 5, fresh_pin, others)], 99.0
    oddsapi._get = fake
    market = {"conditionId": "0x1", "bestBid": ask - 0.01, "bestAsk": ask, "feesEnabled": False}
    bot.get = lambda url, tries=5: [market]
    e = old["sports"]["basketball_nba"]["events"][0]
    fx = {"league": "basketball/nba", "id": "g1", "kick": NOW + dt.timedelta(hours=5), "home": "Boston Celtics", "away": "Utah Jazz",
          "odds": e, "odds_utc": iso(-5)}
    g = {**fx, "twoway": True, "home_ix": 1, "markets": [market], "outs": ["Jazz", "Celtics"],
         "book": bot.us_book(fx)[::-1], "book2": bot.second(fx)[::-1]}
    return g, calls

g, calls = world((1.55, 2.6), ask=0.42)          # Celtics are outcome 1, priced 1 - 0.41 = 0.59
rows = bot.candidates([g], {})
row = next(r for r in rows if r["idx"] == 1)
check("home side mapped to the right outcome", (row["pick"], row["fair"] > 0.6), ("Celtics to win", True))
check("strong when both opinions agree", bot.tier(row), "strong")
again = bot.confirm(row, {})
check("gap still there on fresh odds: kept, one odds call", (again["pick"], len(calls)), ("Celtics to win", 1))
check("the kept pick carries the fresh odds time", again["game"]["odds_utc"] > g["odds_utc"], True)
g, calls = world((1.75, 2.2), ask=0.42)
row = next(r for r in bot.candidates([g], {}) if r["idx"] == 1)
check("gap gone on fresh odds: dropped", (bot.is_pick(row), bot.confirm(row, {})), (True, None))
check("other bookmakers disagree: no pick", bot.tier({"edge": 0.05, "edge2": -0.01}), None)
check("no second opinion: at most moderate", bot.tier({"edge": 0.05, "edge2": None}), "moderate")

# last look before kickoff
def closing(names, start, age):
    calls = []
    json.dump({"remaining": 30, "sports": {"basketball_nba": {"fetched": iso(-age), "events": [event("A", "B", start, (2, 2), (2, 2))]}}}, open(oddsapi.CACHE, "w"))
    def fake(path, **k):
        if not path.endswith("/events"):
            calls.append(path)
        return [event("A", "B", start, (2, 2), (2, 2))], 20.0
    oddsapi._get = fake
    oddsapi.refresh(["basketball/nba"], NOW, lambda *_: None, names)
    return len(calls)
check("open bet starting in an hour: odds refreshed", closing({"A v B"}, 1, 0.8), 1)
check("no bet on it: waits for its turn", closing(set(), 1, 0.8), 0)
check("bet, but kickoff is far off: waits", closing({"A v B"}, 5, 0.8), 0)

# old snapshot files get the new column, and grading never uses the bet's own odds
with open(bot.SNAP, "w", encoding="utf-8") as f:
    f.write("scan_utc,kickoff_utc,match,outcome,condition_id,poly_ask_yes,fair_book_yes,wallets_for_yes,wallets_against_yes\n"
            f"{iso(-9)[:16]}+00:00,{iso(-6)},A v B,A to win,0xold,0.5,0.6,0,0\n")
bot.snapshot([])
snap = list(csv.DictReader(open(bot.SNAP, encoding="utf-8")))
check("old rows kept, new column empty", (len(snap), snap[0]["odds_utc"]), (1, ""))
kick = iso(-6)
with open(bot.SNAP, "a", newline="", encoding="utf-8") as f:
    w = csv.writer(f)
    for c, scan, odds, fair in (("0xsame", -8, -9, .6), ("0xsame", -7, -9, .6), ("0xnew", -8, -9, .6), ("0xnew", -7, -7.1, .52), ("0xfar", -8, -14, .6), ("0xfar", -7, -13, .52)):
        w.writerow([iso(scan)[:16] + "+00:00", kick, "A v B", "A to win", c, .5, fair, 0, 0, iso(odds)[:16]])
base = {"strategy": "edge_1", "logged_utc": iso(-8), "kickoff_utc": kick, "match": "A v B", "outcome_index": 0, "price": .5, "cost": .5,
        "fair": .6, "edge": .1, "stake": .5, "result": "won", "pnl": .5}
rep = strategies.report([{**base, "condition_id": "0xsame", "odds_utc": iso(-9)[:16]}, {**base, "condition_id": "0xnew", "odds_utc": iso(-9)[:16]},
                         {**base, "condition_id": "0xfar", "odds_utc": iso(-14)[:16]}, {**base, "condition_id": "0xold"}])
s = next(x for x in rep["strategies"] if x["name"] == "edge_1")
check("graded only on newer odds near kickoff; old-rule bets left out", (s["bets"], s["clv_n"], round(s["clv"], 3)), (3, 1, 0.02))

# lab: stale odds are not bet, sent picks are recorded separately
strategies.record([{**row, "game": {**row["game"], "odds_utc": iso(-3)}}], [], [])
check("no lab bets on 3-hour-old odds", len(strategies.read()), 0)
strategies.record([], [], [again])
check("sent picks go to live_v2", [b["strategy"] for b in strategies.read()], ["live_v2"])

# critic memory, analyst replies, stakes
critic.record(again, {"verdict": "veto", "findings": []})
check("a game judged just now is not judged again", (critic.seen_lately("Boston Celtics v Utah Jazz"), critic.seen_lately("X v Y")), (True, False))
check("analyst reply parsed", analyst.parse('ok {"verdict":"caution","text":"Star  out"}'), {"verdict": "caution", "text": "Star out"})
try:
    analyst.parse('{"verdict":"double the stake","text":"x"}'); bad = False
except ValueError:
    bad = True
check("analyst cannot invent a verdict", bad, True)
os.environ.pop("CLAUDE_CODE_OAUTH_TOKEN", None)
check("no token: says news was not checked", analyst.check(again)["text"].startswith("NOT checked"), True)
import html.parser


def balanced(text):
    """Telegram rejects unclosed tags and raw < or &."""
    stack, ok = [], []
    p = html.parser.HTMLParser(convert_charrefs=False)
    p.handle_starttag = lambda t, a: stack.append(t)
    p.handle_endtag = lambda t: ok.append(bool(stack) and stack.pop() == t)
    p.feed(text)
    return all(ok) and not stack and "&" not in tg.plain(text).replace("A&M", "")


rev = {"verdict": "caution", "findings": [("caution", "Odds fell <5% today."), ("note", "Small note.")]}
odd = {**again, "game": {**again["game"], "home": "Texas A&M", "away": "<b>Utah"}}
m = bot.message(odd, {}, 0.25, {"verdict": "caution", "text": "Star <out>"}, rev)
check("pick message: clean tags, odd names survive", (balanced(m), "Texas A&M v <b>Utah" in tg.plain(m), "Star <out>" in tg.plain(m)), (True, True, True))
check("no news check is said out loud", "News not checked" in bot.message(again, {}, 0.5), True)
long = {**odd, "ratio": 1.4}
ok_news, quiet = {"verdict": "send", "text": "Nothing."}, {"verdict": "send", "findings": []}
check("strong and clean, unproven: paper only", bot.call(again, ok_news, quiet)[0], "paper")
check("any doubt makes it risky", [bot.call(again, analyst.NONE, quiet)[0], bot.call(again, ok_news, rev)[0], bot.call({**again, "edge2": .015}, ok_news, quiet)[0],
      bot.call(again, {"verdict": "caution", "text": ""}, quiet)[0]], ["risky"] * 4)
real_record = critic.lab_record
critic.lab_record = lambda _: (150, .01)
check("plain BUY only after a good record", bot.call(again, ok_news, quiet)[0], "buy")
critic.lab_record = lambda _: (150, -.01)
check("bad record: no plain BUY", bot.call(again, ok_news, quiet)[0], "paper")
critic.lab_record = real_record
check("longshot message is clean", balanced(bot.long_message(long, 0.1, rev)), True)
t = {"outcome": "A&M", "title": "X <v> Y", "price": .4, "check": {"stake": 2, "cost": .41, "ref": None, "flags": ["Lottery <5c"], "verdict": "bad"}}
check("trade check is clean", balanced(mywallet.message(t)) and "X <v> Y" in tg.plain(mywallet.message(t)), True)
row3 = {"match": "A&M v B", "pick": "A&M to win", "price": .4, "cost": .41, "fair": .45, "edge": .04, "tier": "strong"}
check("digest lines are clean", balanced("\n".join(digest.verdict({"games": 1, "rows": [row3]}))), True)
noon = dt.datetime(2026, 12, 23, 11, tzinfo=dt.timezone.utc)
check("times are Vienna times", [tg.when(noon + dt.timedelta(hours=h), noon) for h in (1, 14, 96)], ["today 13:00", "tomorrow 02:00", "Sun 27 Dec 12:00"])
posts = []
class Bad(urllib.error.HTTPError):
    def __init__(self): super().__init__("", 400, "bad", {}, None)
def fake_open(url, data=None, timeout=0):
    posts.append(dict(urllib.parse.parse_qsl(data.decode())))
    if "parse_mode" in posts[-1]:
        raise Bad()
bot.env = lambda: {"TELEGRAM_BOT_TOKEN": "t", "TELEGRAM_CHAT_ID": "c"}
real, urllib.request.urlopen = urllib.request.urlopen, fake_open
check("formatting rejected: same words go out plain", (bot.send("<b>a</b> &amp; b", "http://x"), posts[-1]["text"], len(posts)), (True, "a & b", 2))
urllib.request.urlopen = real
check("stakes exist for the new levels", bankroll.stake("strong", .65, .58, []) > 0, True)

print("failures:", fails)
raise SystemExit(fails > 0)
