"""Spreads and totals: Polymarket ladder vs the bookmaker line (Pinnacle via The Odds API), for NBA and NHL.

For each game, find the Polymarket market at exactly the bookmaker's spread and total line, remove the bookmaker
margin from its two prices, and compare with what it costs to buy each side on Polymarket now (best ask + fee).
Player props are listed with their spread and liquidity only: there is no free bookmaker reference price for them,
so no edge can be measured.

Usage: python lines.py [YYYYMMDD]
"""
import datetime as dt, json, re, sys, urllib.parse

import bot
import oddsapi

LEAGUES = {"basketball/nba": "nba", "hockey/nhl": "nhl"}
FEE = 0.05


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


def book_lines(event):
    """Pinnacle (else first book) spreads and totals: {('total', point): {'Over': p, 'Under': p},
    ('spread', fav_full_name, point): {fav: p, dog: p}} with the margin removed."""
    books = sorted(event.get("bookmakers", []), key=lambda b: b["key"] != oddsapi.SHARP)
    out = {}
    for b in books:
        for m in b.get("markets", []):
            if m["key"] == "totals":
                by = {}
                for o in m["outcomes"]:
                    by.setdefault(o["point"], {})[o["name"]] = o["price"]
                for pt, d in by.items():
                    if {"Over", "Under"} <= d.keys():
                        po, pu = oddsapi._devig([d["Over"], d["Under"]])
                        out.setdefault(("total", float(pt)), {"Over": po, "Under": pu, "book": b["key"]})
            elif m["key"] == "spreads" and len(m["outcomes"]) == 2:
                fav = min(m["outcomes"], key=lambda o: o["point"])
                dog = max(m["outcomes"], key=lambda o: o["point"])
                pf, pd = oddsapi._devig([fav["price"], dog["price"]])
                out.setdefault(("spread", fav["name"], abs(float(fav["point"]))),
                               {fav["name"]: pf, dog["name"]: pd, "book": b["key"]})
    return out


def scan(day):
    """Spreads/totals from The Odds API (2 credits per league) against the Polymarket ladder."""
    rows, props = [], []
    for path, tag in LEAGUES.items():
        events = pm_events(tag, day)
        data, left = oddsapi._get(f"/sports/{oddsapi.SPORTS[path]}/odds", regions=oddsapi.REGION,
                                  markets="spreads,totals", oddsFormat="decimal")
        print(f"{tag}: {len(data)} games with odds, {left} credits left")
        for ev in data:
            home, away = ev["home_team"], ev["away_team"]
            pe = next((e for e in events if " vs. " in e["title"]
                       and all(bot.tokens(n) & bot.tokens(e["title"]) for n in (home, away))), None)
            if not pe:
                continue
            game = f"{away} @ {home}"
            ms = pe.get("markets", [])
            for k, fair_p in book_lines(ev).items():
                if k[0] == "total":
                    line = k[1]
                    m = next((m for m in ms if re.search(rf"O/U {line:g}$", m["question"]) and ":" in m["question"]
                              and m["question"].split(":")[0].strip() == pe["title"].strip()), None)
                    sd = m and sides(m)
                    if sd:
                        outs, asks, spr, liq = sd
                        for name, a in zip(outs, asks):
                            f = fair_p["Over"] if name.lower().startswith("over") else fair_p["Under"]
                            rows.append((game, f"{name} {line:g}", a, f, f - cost(a), spr, liq))
                else:
                    _, fav, line = k
                    for m in ms:
                        q = m["question"]
                        if not q.startswith("Spread: ") or not q.endswith(f"(-{line:g})"):
                            continue
                        short = q[len("Spread: "):q.rindex(" (")]
                        if short not in fav:
                            continue
                        sd = sides(m)
                        if not sd:
                            break
                        outs, asks, spr, liq = sd
                        dog = next(n for n in fair_p if n not in (fav, "book"))
                        for name, a in zip(outs, asks):
                            f = fair_p[fav] if name in fav else fair_p[dog]
                            label = f"{name} {'-' if name in fav else '+'}{line:g}"
                            rows.append((game, label, a, f, f - cost(a), spr, liq))
                        break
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
