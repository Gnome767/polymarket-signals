"""Calibration test: are Polymarket prices systematically wrong anywhere?

Takes resolved markets (last ~9 months, volume >= $5k) in each category, looks up the YES price 24 hours and 7 days
before the market closed (CLOB price history), and compares it with how often YES actually happened.
Timing is anchored to the market's SCHEDULED end date, never to when it actually closed: markets that resolve YES
often close early, right after the event, so measuring "24h before close" would pick the moment just before the
surprise and make YES look underpriced. Only one market per event is used (ladders of related markets in one event
are not independent).

If a price bucket wins clearly less often than its price says (for example 5c that happens 2% of the time), buying
the other side there has had positive expected value. Fees and the bid/ask spread are counted roughly (the history is
mid/last prices, so real returns are a bit worse than shown).

Writes calib.json and prints a table per category and horizon. Run in the cloud (workflow calib.yml).
"""
import concurrent.futures, datetime as dt, hashlib, json, math, os, sys, urllib.parse

import bot

CLOB = "https://clob.polymarket.com"
CATEGORIES = ["sports", "politics", "crypto", "geopolitics", "pop-culture", "business", "science", "tech", "economy"]
PER_CATEGORY = int(os.environ.get("CALIB_PER_CATEGORY", "1500"))
MONTHS = 9
MIN_VOLUME = 5000
BUCKETS = [0, .03, .07, .12, .2, .35, .5, .65, .8, .88, .93, .97, 1.0001]
HORIZONS = {"24h": 24, "7d": 168}


def resolved_markets(tag):
    now = dt.datetime.now(dt.timezone.utc)
    start = (now - dt.timedelta(days=30 * MONTHS)).strftime("%Y-%m-%dT00:00:00Z")
    end = now.strftime("%Y-%m-%dT00:00:00Z")
    out, cursor, seen = [], None, set()
    for _ in range(400):
        url = f"{bot.GAMMA}/events/keyset?closed=true&tag_slug={tag}&end_date_min={start}&end_date_max={end}&limit=100"
        if cursor:
            url += "&after_cursor=" + urllib.parse.quote(cursor)
        page = bot.get(url)
        for ev in page.get("events", []):
            for m in ev.get("markets", []):
                if m.get("conditionId") in seen:
                    continue
                try:
                    prices = [float(x) for x in json.loads(m.get("outcomePrices") or "[]")]
                    tokens = json.loads(m.get("clobTokenIds") or "[]")
                    outs = json.loads(m.get("outcomes") or "[]")
                except (TypeError, ValueError):
                    continue
                if len(prices) != 2 or len(tokens) != 2 or max(prices) < 0.99 or float(m.get("volumeNum") or 0) < MIN_VOLUME:
                    continue
                close = m.get("endDate")            # scheduled end, known in advance
                closed = m.get("closedTime") or close  # actual resolution time
                if not close:
                    continue
                seen.add(m["conditionId"])
                rate = (m.get("feeSchedule") or {}).get("rate", 0) if m.get("feesEnabled") else 0
                out.append({"q": m.get("question"), "token": tokens[0], "yes_won": prices[0] > 0.99, "close": close,
                            "closed": closed, "event": ev.get("id"),
                            "outcome0": outs[0] if outs else "Yes", "fee": rate, "volume": float(m.get("volumeNum") or 0)})
        cursor = page.get("next_cursor")
        if not cursor or len(out) >= PER_CATEGORY:
            break
    one = {}
    for m in out:  # one market per event, picked by a hash so the choice does not depend on price or outcome
        k = m["event"]
        if k not in one or hashlib.md5(m["token"].encode()).hexdigest() < hashlib.md5(one[k]["token"].encode()).hexdigest():
            one[k] = m
    return list(one.values())[:PER_CATEGORY]


def parse_time(s):
    s = s.replace(" ", "T").replace("Z", "+00:00")
    if s.endswith("+00"):
        s += ":00"
    return dt.datetime.fromisoformat(s)


def prices_before(m):
    """YES price at each horizon before close, from the CLOB price history (hourly)."""
    try:
        close, closed = parse_time(m["close"]), parse_time(m["closed"])
    except ValueError:
        return m, None
    t1 = int(close.timestamp())
    url = f"{CLOB}/prices-history?market={m['token']}&startTs={t1 - 8 * 86400}&endTs={t1}&fidelity=60"
    try:
        hist = bot.get(url, tries=2).get("history") or []
    except Exception:
        return m, None
    out = {}
    for name, h in HORIZONS.items():
        target = t1 - h * 3600
        if target >= closed.timestamp() - 3600:  # market had already resolved (or was about to): no fair snapshot
            continue
        pts = [p for p in hist if p["t"] <= target]
        if pts and target - pts[-1]["t"] <= 6 * 3600:
            out[name] = float(pts[-1]["p"])
    return m, out


def table(items, horizon):
    rows = []
    for lo, hi in zip(BUCKETS, BUCKETS[1:]):
        part = [(p, m) for m, p in items if lo <= p < hi]
        if len(part) < 20:
            continue
        n = len(part)
        avg_p = sum(p for p, _ in part) / n
        rate = sum(m["yes_won"] for _, m in part) / n
        se = math.sqrt(max(avg_p * (1 - avg_p), 1e-6) / n)
        # $1 on YES at p (plus fee) and $1 on NO at 1-p (plus fee); spread not included
        ret_yes = sum(((1 / (p + m["fee"] * p * (1 - p))) if m["yes_won"] else 0) - 1 for p, m in part) / n
        ret_no = sum(((1 / ((1 - p) + m["fee"] * p * (1 - p))) if not m["yes_won"] else 0) - 1 for p, m in part) / n
        rows.append({"bucket": f"{lo * 100:.0f}-{min(hi, 1) * 100:.0f}c", "n": n, "avg_price": avg_p, "yes_rate": rate,
                     "gap_pts": (rate - avg_p) * 100, "z": (rate - avg_p) / se, "ret_yes": ret_yes, "ret_no": ret_no})
    return rows


def main():
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    result = {"run_utc": dt.datetime.now(dt.timezone.utc).isoformat(timespec="minutes"), "months": MONTHS,
              "min_volume": MIN_VOLUME, "categories": {}}
    for tag in CATEGORIES:
        try:
            ms = resolved_markets(tag)
        except Exception as e:
            print(f"{tag}: market list failed ({type(e).__name__})")
            continue
        with concurrent.futures.ThreadPoolExecutor(8) as pool:
            got = [(m, p) for m, p in pool.map(prices_before, ms) if p]
        cat = {"markets": len(ms), "with_history": len(got)}
        for h in HORIZONS:
            cat[h] = table([(m, p[h]) for m, p in got if h in p], h)
        result["categories"][tag] = cat
        print(f"\n=== {tag}: {len(ms)} resolved markets, {len(got)} with price history")
        for h in HORIZONS:
            print(f"  {h} before close")
            for r in cat[h]:
                flag = "  <==" if abs(r["z"]) >= 3 else ""
                print(f"    {r['bucket']:>7} n={r['n']:5} price {r['avg_price'] * 100:5.1f}% happened {r['yes_rate'] * 100:5.1f}% "
                      f"gap {r['gap_pts']:+5.1f} pts z={r['z']:+5.1f}  $1 YES {r['ret_yes']:+6.1%}  $1 NO {r['ret_no']:+6.1%}{flag}")
    with open(os.path.join(bot.HERE, "calib.json"), "w", encoding="utf-8") as f:
        json.dump(result, f, indent=1)


if __name__ == "__main__":
    main()
