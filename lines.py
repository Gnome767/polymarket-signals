"""Spreads and totals: Polymarket ladder vs the bookmaker line (DraftKings via ESPN), for NBA and NHL.

For each game, find the Polymarket market at exactly the bookmaker's spread and total line, remove the bookmaker
margin from its two prices, and compare with what it costs to buy each side on Polymarket now (best ask + fee).
Player props are listed with their spread and liquidity only: there is no free bookmaker reference price for them,
so no edge can be measured.

Usage: python lines.py [YYYYMMDD]
"""
import datetime as dt, json, re, sys, urllib.parse

import bot

LEAGUES = {"basketball/nba": "nba", "hockey/nhl": "nhl"}
FEE = 0.05


def american(o):
    o = float(o)
    return 100 / (o + 100) if o > 0 else -o / (-o + 100)


def fair_pair(a, b):
    pa, pb = american(a), american(b)
    return pa / (pa + pb), pb / (pa + pb)


def cost(ask):
    return ask + FEE * ask * (1 - ask)


def pm_events(tag, day):
    d0 = dt.datetime.strptime(day, "%Y%m%d")
    out, cur = [], None
    for _ in range(20):
        u = (f"{bot.GAMMA}/events/keyset?closed=false&tag_slug={tag}&end_date_min={d0:%Y-%m-%d}T00:00:00Z"
             f"&end_date_max={d0 + dt.timedelta(days=2):%Y-%m-%d}T00:00:00Z&limit=100")
        if cur:
            u += "&after_cursor=" + urllib.parse.quote(cur)
        p = bot.get(u)
        out += p["events"]
        cur = p.get("next_cursor")
        if not cur:
            break
    return out


def sides(m):
    """(outcome names, ask for each side) from best bid/ask; None if no two-sided book."""
    try:
        outs = json.loads(m["outcomes"])
        bid, ask = float(m.get("bestBid") or 0), float(m.get("bestAsk") or 0)
    except (KeyError, TypeError, ValueError):
        return None
    if not (0 < bid < ask < 1):
        return None
    return outs, [ask, 1 - bid], ask - bid, float(m.get("liquidityNum") or 0)


def scan(day):
    rows, props = [], []
    for path, tag in LEAGUES.items():
        events = pm_events(tag, day)
        sb = bot.get(f"https://site.api.espn.com/apis/site/v2/sports/{path}/scoreboard?dates={day}")
        for ev in sb["events"]:
            comp = ev["competitions"][0]
            teams = {c["homeAway"]: c["team"]["shortDisplayName"] for c in comp["competitors"]}
            pe = next((e for e in events if teams["home"] in e["title"] and teams["away"] in e["title"]
                       and " vs. " in e["title"]), None)
            if not pe:
                continue
            s = bot.get(f"https://site.api.espn.com/apis/site/v2/sports/{path}/summary?event={ev['id']}")
            pc = (s.get("pickcenter") or [None])[0]
            if not pc:
                continue
            game = f"{teams['away']} @ {teams['home']}"
            ms = pe.get("markets", [])
            # total
            if pc.get("overUnder") and pc.get("overOdds") and pc.get("underOdds"):
                fo, fu = fair_pair(pc["overOdds"], pc["underOdds"])
                line = float(pc["overUnder"])
                m = next((m for m in ms if re.search(rf"O/U {line:g}$", m["question"]) and ":" in m["question"]
                          and m["question"].split(":")[0].strip() == pe["title"].strip()), None)
                sd = m and sides(m)
                if sd:
                    outs, asks, spr, liq = sd
                    for name, a in zip(outs, asks):
                        f = fo if name.lower().startswith("over") else fu
                        rows.append((game, f"{name} {line:g}", a, f, f - cost(a), spr, liq))
            # spread
            ao, ho = pc.get("awayTeamOdds", {}), pc.get("homeTeamOdds", {})
            if pc.get("spread") is not None and ao.get("spreadOdds") and ho.get("spreadOdds"):
                fav, dog = ("away", "home") if ao.get("favorite") else ("home", "away")
                ff, fd = fair_pair(*( (ao["spreadOdds"], ho["spreadOdds"]) if fav == "away" else (ho["spreadOdds"], ao["spreadOdds"]) ))
                line = abs(float(pc["spread"]))
                m = next((m for m in ms if m["question"].startswith(f"Spread: {teams[fav]} (-{line:g})")), None)
                sd = m and sides(m)
                if sd:
                    outs, asks, spr, liq = sd
                    for name, a in zip(outs, asks):
                        f = ff if name == teams[fav] else fd
                        label = f"{name} {'-' if name == teams[fav] else '+'}{line:g}"
                        rows.append((game, label, a, f, f - cost(a), spr, liq))
            for m in ms:
                if re.search(r": (Points|Rebounds|Assists|3-Pointers Made|Shots|Saves|Goals) O/U", m["question"]):
                    sd = sides(m)
                    props.append((game, m["question"], sd[2] if sd else None, sd[3] if sd else 0))
    return rows, props


def main():
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    day = sys.argv[1] if len(sys.argv) > 1 else dt.datetime.now(dt.timezone.utc).strftime("%Y%m%d")
    rows, props = scan(day)
    rows.sort(key=lambda r: -r[4])
    print(f"{len(rows)} spread/total sides compared")
    for g, label, a, f, e, spr, liq in rows:
        print(f"{g:24} {label:22} ask {a * 100:5.1f}c fair {f * 100:5.1f}% edge {e * 100:+5.1f} pts  spread {spr * 100:4.1f}c liq ${liq:,.0f}")
    two = [p for p in props if p[2] is not None]
    print(f"\n{len(props)} player prop markets; {len(two)} with a two-sided book")
    if two:
        sp = sorted(p[2] for p in two)
        lq = sorted(p[3] for p in two)
        print(f"median bid/ask spread {sp[len(sp) // 2] * 100:.0f}c, median liquidity ${lq[len(lq) // 2]:,.0f}")
    json.dump({"rows": rows, "props": props}, open("lines.json", "w", encoding="utf-8"))


if __name__ == "__main__":
    main()
