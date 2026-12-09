"""Non-sport (and any other) markets where several vetted wallets hold the same side.

There is no bookmaker price to check these against, so this is the weakest kind of signal:
it only says where proven wallets have put money.
"""
import datetime as dt, json, urllib.parse

import bot

OUT = bot.os.path.join(bot.HERE, "others.json")
SKIP = ("nba-", "nhl-", "nfl-", "mlb-", "cbb-", "cfb-", "epl-", "ucl-", "uel-", "bun-", "sea-", "fl1-", "lal-",
        "elc-", "ere-", "uef-", "col-", "atp-", "wta-")  # games are handled by the main scan


def run(pages=10):
    rows, cursor = [], None
    for _ in range(pages):
        q = f"{bot.DATA_API}/leaderboard?time_period=month&category=overall&sort_by=pnl&limit=100"
        if cursor:
            q += "&cursor=" + urllib.parse.quote(cursor)
        res = bot.get(q)
        rows += res["data"]
        cursor = res["pagination"].get("next_cursor")
        if not cursor:
            break
    names = {r["user_id"]: r.get("user_name") or r["user_id"][:8] for r in rows}
    wallets = bot.vet(names)
    print(f"{len(names)} wallets on the monthly overall leaderboard, {len(wallets)} pass the record check")

    def fetch(w):
        try:
            return w, bot.get(f"{bot.DATA_API}/positions?user={w}&status=OPEN&limit=100").get("data") or []
        except Exception:
            return w, []

    today = dt.date.today().isoformat()
    book = {}
    for w, data in bot.pooled(fetch, list(wallets)):
        for p in data:
            slug = p.get("event_slug") or ""
            if (p.get("current_value") or 0) < 500 or slug.startswith(SKIP) or (p.get("end_date") or "9999") < today:
                continue
            if not 0.05 <= (p.get("current_price") or 0) <= 0.95:
                continue
            key = (p["condition_id"], p["outcome"])
            e = book.setdefault(key, {"title": p["title"], "outcome": p["outcome"], "price": p["current_price"],
                                      "end": p.get("end_date"), "wallets": {}})
            e["wallets"][wallets[w]["name"]] = e["wallets"].get(wallets[w]["name"], 0) + p["current_value"]
    out = []
    for e in book.values():
        e["n"], e["usd"] = len(e["wallets"]), sum(e["wallets"].values())
        if e["n"] >= 3:
            e["wallets"] = sorted(e["wallets"].items(), key=lambda kv: -kv[1])[:4]
            out.append(e)
    out.sort(key=lambda e: (-e["n"], -e["usd"]))
    json.dump({"scanned_utc": dt.datetime.now(dt.timezone.utc).isoformat(timespec="minutes"), "vetted": len(wallets),
               "rows": out[:15]}, open(OUT, "w", encoding="utf-8"), indent=1)
    print(f"{len(out)} markets where 3+ vetted wallets hold the same side")
    return out


if __name__ == "__main__":
    bot.sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    for e in run()[:10]:
        print(f"{e['n']} wallets ${e['usd']:,.0f} {e['title'][:60]} -> {e['outcome']} at {e['price'] * 100:.0f}c (ends {e['end']})")
