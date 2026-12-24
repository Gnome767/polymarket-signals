"""Crypto wallet alerts: "Bitcoin up or down" markets, based only on what the wallets winning right now are doing.

How it works
  - Every finished market is replayed trade by trade, so each wallet's profit over the last 6 hours is known exactly.
  - A wallet is "winning now" if it traded enough of those markets and is at least $100 up over them.
  - In the live market, when 5+ of those wallets are net on one side, with at least twice as many as on the other,
    that is a signal. Every signal is logged as a paper bet; only a few a day go to Telegram.
  - The paper bet pays the price 30 seconds AFTER the signal, plus the fee, because that is what a person can get.

It cannot trade. Replaying a week of real trades (see README) this rule lost 2-3% on 5-minute markets and was
around break-even on 15-minute ones, so it is unproven: the messages carry its live record, and alerts pause themselves if that record turns clearly negative.

  python crypto_bot.py          run until stopped (the scheduled task does this)
  python crypto_bot.py --once   one pass, print what it sees, send nothing
  python crypto_bot.py --stats  the paper record
"""
import collections, csv, datetime as dt, json, math, os, socket, sqlite3, sys, time, traceback, urllib.parse

import bot, tg

LOCAL = os.path.join(os.path.expanduser("~"), ".polymarket-signals")  # outside OneDrive: written every few seconds
os.makedirs(LOCAL, exist_ok=True)
DB = os.path.join(LOCAL, "crypto.db")
SIGNALS = os.path.join(bot.HERE, "crypto_signals.csv")
LOG = os.path.join(LOCAL, "crypto.log")
FIELDS = ["utc", "slug", "series", "side", "wallets_for", "wallets_against", "price_seen", "price", "cost", "alerted",
          "result", "pnl_per_dollar"]
SERIES = {"5m": 300, "15m": 900}      # Polymarket slugs: btc-updown-5m-<start>, btc-updown-15m-<start>
WINDOW_H = 6            # "currently winning" = over this many hours
MIN_SHARE = 0.15        # wallet must have traded this share of the window's markets
MIN_PNL = 100           # and be up this many dollars over them
MIN_TRADED = 5          # markets where it moved less than this do not count
MIN_NET = 20            # dollars net on one side before a wallet counts as being on that side
K = 5                   # winning wallets needed on one side
RATIO = 2               # and this many times the number on the other side
FEE = 0.05
DELAY = 30              # seconds between signal and paper entry
PRICE = (0.05, 0.95)    # paper bets
ALERT_PRICE = (0.15, 0.80)
ALERT_MIN_LEFT = 90     # seconds left in the market
MAX_ALERTS = {"5m": 3, "15m": 5}  # per day; fewer for 5m, which did worse in the replay
REPLAY = {"5m": "about -2% to -3% per $1", "15m": "about break-even, too close to call"}  # 16-23 Dec 2026, 30-60 s delay
ALERT_GAP = 20 * 60
QUIET = (22, 8)         # local hours without messages
POLL = 8


# ------------------------------------------------------------ the rules (shared with the replay test)
def cost(p):
    return p + FEE * p * (1 - p)


def wallet_results(trades, up_won):
    """{wallet: (profit, dollars traded)} for a finished market. trades: (ts, wallet, +1 buy/-1 sell, outcome, size, price)."""
    out = {}
    for _, w, sign, o, size, price in trades:
        won = up_won if o == 0 else 1 - up_won
        a = out.setdefault(w, [0.0, 0.0])
        a[0] += sign * size * (won - price)
        a[1] += size * price
    return out


class Form:
    """Rolling profit of every wallet over the last `n` finished markets."""
    def __init__(self, n):
        self.n, self.markets, self.sum = n, collections.deque(), {}

    def add(self, results):
        kept = {w: pnl for w, (pnl, traded) in results.items() if traded >= MIN_TRADED}
        self.markets.append(kept)
        for w, pnl in kept.items():
            c = self.sum.setdefault(w, [0, 0.0])
            c[0] += 1
            c[1] += pnl
        if len(self.markets) > self.n:
            for w, pnl in self.markets.popleft().items():
                c = self.sum[w]
                c[0] -= 1
                c[1] -= pnl
                if not c[0]:
                    del self.sum[w]

    def winning(self, w):
        c = self.sum.get(w)
        return bool(c) and c[0] >= self.n * MIN_SHARE and c[1] >= MIN_PNL

    @property
    def ready(self):
        return len(self.markets) >= self.n


def find_signal(trades, form, start, last):
    """First moment the winning wallets line up: (ts, side, wallets for, wallets against) or None."""
    net = {}
    for ts, w, sign, o, size, price in trades:
        if ts > last:
            return None
        if not form.winning(w):
            continue
        net.setdefault(w, [0.0, 0.0])[o] += sign * size * price
        if ts < start:
            continue
        up = sum(v[0] - v[1] >= MIN_NET for v in net.values())
        down = sum(v[1] - v[0] >= MIN_NET for v in net.values())
        for side, a, b in ((0, up, down), (1, down, up)):
            if a >= K and a >= RATIO * b:
                return ts, side, a, b
    return None


# ------------------------------------------------------------ Polymarket
def market(slug, closed=False):
    got = bot.get(bot.live(f"{bot.GAMMA}/markets?slug={slug}" + ("&closed=true" if closed else "")), tries=2)
    return got[0] if got else None


def clean(raw):
    """Sorted trade tuples. Now and then a trade arrives without a valid side (seen live on 23 Dec 2026): dropped."""
    rows = [(t["timestamp"], t["proxy_wallet"], 1 if t["side"] == "BUY" else -1, t["outcome_index"], t["size"], t["price"])
            for t in raw if t.get("outcome_index") in (0, 1)]
    return sorted(rows, key=lambda x: x[0])


def trades(condition, pages=15):
    out, cursor = [], None
    for _ in range(pages):
        res = bot.get(bot.live(f"{bot.DATA_API}/trades?condition={condition}&limit=500"
                               + ("&cursor=" + urllib.parse.quote(cursor) if cursor else "")), tries=2)
        out += res["data"] or []
        cursor = (res.get("pagination") or {}).get("next_cursor")
        if not cursor:
            break
    return clean(out)


def ask(m, side):
    """Cheapest price someone is selling this side for right now."""
    token = json.loads(m["clobTokenIds"])[side]
    asks = bot.get(bot.live(f"https://clob.polymarket.com/book?token_id={token}"), tries=1).get("asks") or []
    return min((float(a["price"]) for a in asks), default=None)


# ------------------------------------------------------------ storage
def db():
    c = sqlite3.connect(DB)
    c.execute("create table if not exists done(slug primary key, up)")
    c.execute("create table if not exists res(slug, w, pnl, traded)")
    c.execute("create index if not exists res_slug on res(slug)")
    return c


def learn(c, slug):
    """Store a finished market's wallet results. False if it has not resolved yet."""
    m = market(slug, closed=True)
    if not m:
        return False
    up = float(json.loads(m["outcomePrices"])[0])
    if up not in (0.0, 1.0):
        return False
    res = wallet_results(trades(m["conditionId"]), up)
    with c:
        c.execute("insert or replace into done values(?,?)", (slug, up))
        c.execute("delete from res where slug=?", (slug,))
        c.executemany("insert into res values(?,?,?,?)", [(slug, w, *v) for w, v in res.items()])
    return True


def window(series, now):
    """Slugs of the finished markets in the form window, oldest first."""
    step = SERIES[series]
    start = now // step * step
    return [f"btc-updown-{series}-{start - step * i}" for i in range(WINDOW_H * 3600 // step + 1, 1, -1)]


def build_form(c, series, now):
    want = window(series, now)
    form = Form(len(want))
    have = {r[0] for r in c.execute("select slug from done")}
    for slug in want:
        if slug in have:
            form.add({w: (p, t) for w, p, t in c.execute("select w,pnl,traded from res where slug=?", (slug,))})
    return form, [s for s in want if s not in have]


def read():
    if not os.path.exists(SIGNALS):
        return []
    with open(SIGNALS, encoding="utf-8") as f:
        return list(csv.DictReader(f))


def write(rows):
    tmp = SIGNALS + ".tmp"
    with open(tmp, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=FIELDS)
        w.writeheader()
        w.writerows(rows)
    os.replace(tmp, SIGNALS)


def record(rows):
    """(settled, won, average return per $1, standard error) of the paper bets."""
    r = [float(x["pnl_per_dollar"]) for x in rows if x["pnl_per_dollar"]]
    if not r:
        return 0, 0, 0.0, 0.0
    mean = sum(r) / len(r)
    se = math.sqrt(sum((x - mean) ** 2 for x in r) / max(len(r) - 1, 1) / len(r))
    return len(r), sum(x > 0 for x in r), mean, se


def of(rows, series):
    return [r for r in rows if r["series"] == series]


def paused(rows):
    n, _, mean, se = record(rows)
    return n >= 200 and mean + se < 0


def record_line(rows):
    n, won, mean, _ = record(rows)
    if n < 30:
        return f"Record so far: {n} paper bets, too few to say anything."
    return f"Record so far: {n} paper bets, {won} won, {mean * 100:+.1f}% per $1 after fees."


def may_alert(rows, now, left, price, series):
    t = dt.datetime.fromtimestamp(now)
    if t.hour >= QUIET[0] or t.hour < QUIET[1] or left < ALERT_MIN_LEFT:
        return False
    if price is None or not ALERT_PRICE[0] <= price <= ALERT_PRICE[1] or paused(of(rows, series)):
        return False
    when = lambda rs: [dt.datetime.fromisoformat(r["utc"]).timestamp() for r in rs if r["alerted"] == "1"]
    sent = when(rows)
    today = sum(dt.datetime.fromtimestamp(s).date() == t.date() for s in when(of(rows, series)))
    return today < MAX_ALERTS[series] and (not sent or now - max(sent) >= ALERT_GAP)


def call(series, rows):
    """(level, reason) from this market length's own record; the replay decides until there is one."""
    n, _, mean, se = record(of(rows, series))
    if n >= 200 and mean - 2 * se > 0:
        return "buy", f"This rule has made {mean * 100:+.0f}% per $1 over {n} bets"
    if n >= 30 and mean + se < 0:
        return "no", f"This rule is losing: {mean * 100:+.0f}% per $1 over {n} bets"
    if series == "5m":
        return "no", "This rule lost money on past 5 min markets"
    return "risky", "No proven edge, close to a coin flip after fees"


def message(series, start, side, n_for, n_against, price, left, rows):
    end = dt.datetime.fromtimestamp(start + SERIES[series])
    c = cost(price) * 100
    n, won, mean, _ = record(of(rows, series))
    so_far = f"{n} bets, {mean * 100:+.0f}% per $1" if n >= 30 else f"only {n} bets so far"
    return "\n".join([
        tg.verdict(*call(series, rows)),
        f"{'⬆️' if side == 0 else '⬇️'} <b>Bitcoin {'UP' if side == 0 else 'DOWN'}</b> · {series[:-1]} min",
        f"🕒 Ends {end:%H:%M} ({left // 60}:{left % 60:02d} left)",
        "",
        f"Price: <b>{price * 100:.0f}c</b> ({c:.0f}c with fee)",
        f"Winning wallets: <b>{n_for}</b> for, <b>{n_against}</b> against",
        f"Paper record: <b>{so_far}</b>",
        "",
        tg.details("Details", [
            f"It has to win {c:.0f} times in 100 just to break even.",
            f"On a week of past {series} markets this rule made {REPLAY[series]} after fees."])])


# ------------------------------------------------------------ the loop
class Runner:
    def __init__(self, dry=False):
        self.c, self.dry, self.form, self.markets, self.wait, self.retry = db(), dry, {}, {}, [], {}

    def catch_up(self, now, budget=20):
        """Learn finished markets that are still missing, newest first, and rebuild the form tables."""
        for s in SERIES:
            form, missing = build_form(self.c, s, now)
            for slug in reversed(missing):
                if budget <= 0:
                    break
                if self.retry.get(slug, 0) > now:
                    continue
                budget -= 1
                if not learn(self.c, slug):
                    self.retry[slug] = now + 45
            form, missing = build_form(self.c, s, now)
            form.missing = len(missing)
            self.form[s] = form
        old = now - 3 * WINDOW_H * 3600
        with self.c:
            for (slug,) in self.c.execute("select slug from done").fetchall():
                if int(slug.rsplit("-", 1)[1]) < old:
                    self.c.execute("delete from done where slug=?", (slug,))
                    self.c.execute("delete from res where slug=?", (slug,))

    def look(self, now):
        rows = read()
        taken = {r["slug"] for r in rows} | {w["slug"] for w in self.wait}
        for s, step in SERIES.items():
            start = now // step * step
            slug, left = f"btc-updown-{s}-{start}", start + step - now
            # up to 3 recent markets may still be resolving; with more missing, the form is not trustworthy
            if slug in taken or self.form[s].missing > 3 or left < 30:
                continue
            m = self.markets.get(slug) or market(slug)
            if not m:
                continue
            self.markets = {**{k: v for k, v in self.markets.items() if int(k.rsplit("-", 1)[1]) > now - 1800}, slug: m}
            found = find_signal(trades(m["conditionId"]), self.form[s], start, start + step - 30)
            if self.dry:
                print(f"{slug}: {sum(map(self.form[s].winning, self.form[s].sum))} winning wallets, signal {found}")
                continue
            if not found or now - found[0] > 60:
                if found:  # seen too late (start-up, network gap): not a price anyone could have had
                    self.wait.append({"slug": slug, "skip": True, "due": now + step})
                continue
            _, side, a, b = found
            price = ask(m, side)
            left = start + step - int(time.time())
            pending = [w["row"] for w in self.wait if "row" in w]  # sent, but not in the file for another 30 s
            alert = may_alert(rows + pending, now, left, price, s) and bot.send(
                message(s, start, side, a, b, price, left, rows), tg.event_url(slug))
            self.wait.append({"slug": slug, "skip": price is None, "due": time.time() + DELAY, "m": m, "side": side, "row": {
                "utc": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"), "slug": slug, "series": s,
                "side": "Up" if side == 0 else "Down", "wallets_for": a, "wallets_against": b, "price_seen": price,
                "alerted": "1" if alert else "", "result": "", "pnl_per_dollar": ""}})

    def enter(self):
        """Paper entries whose 30 seconds are over: take the price available now."""
        for w in [w for w in self.wait if w["due"] <= time.time()]:
            self.wait.remove(w)
            if w["skip"]:
                continue
            p = ask(w["m"], w["side"])
            if p is None or not PRICE[0] <= p <= PRICE[1]:
                w["row"].update(price="", cost="", result="no price")
            else:
                w["row"].update(price=p, cost=f"{cost(p):.4f}")
            write(read() + [w["row"]])
            print(f"{w['row']['utc']} {w['row']['slug']} {w['row']['side']} {w['row']['wallets_for']}v{w['row']['wallets_against']}"
                  f" seen {w['row']['price_seen']} paid {p} {'ALERT' if w['row']['alerted'] else ''}", flush=True)

    def settle(self, now):
        rows, changed = read(), False
        for r in rows:
            if r["result"] or int(r["slug"].rsplit("-", 1)[1]) + SERIES[r["series"]] + 60 > now:
                continue
            got = self.c.execute("select up from done where slug=?", (r["slug"],)).fetchone()
            if not got:
                m = market(r["slug"], closed=True)
                got = [float(json.loads(m["outcomePrices"])[0])] if m else None
            if not got or got[0] not in (0.0, 1.0):
                continue
            won = (got[0] == 1.0) == (r["side"] == "Up")
            r["result"] = "won" if won else "lost"
            r["pnl_per_dollar"] = f"{(1 / float(r['cost']) if won else 0) - 1:.4f}"
            changed = True
        if changed:
            write(rows)
            for s in SERIES:
                mark = f"{LOG}.paused-{s}"
                if paused(of(rows, s)) and not os.path.exists(mark):
                    open(mark, "w").close()
                    bot.send(f"⏸ <b>Bitcoin {s[:-1]} min alerts paused</b>\nThis rule is clearly losing after fees. "
                             "It keeps tracking on paper.\n\n" + tg.esc(record_line(of(rows, s))))

    def run(self):
        next_learn = 0
        while True:
            try:
                now = int(time.time())
                if now >= next_learn:
                    self.catch_up(now)
                    self.settle(now)
                    next_learn = now + (30 if all(f.missing <= 3 for f in self.form.values()) else 0)
                self.enter()
                self.look(int(time.time()))
                time.sleep(POLL)
            except Exception as e:  # one odd reply or a network gap must not stop the bot; the log says where it was
                at = traceback.extract_tb(e.__traceback__)[-1]
                print(f"{dt.datetime.now():%m-%d %H:%M:%S} {type(e).__name__} in {at.name}, trying again in 30 s", flush=True)
                time.sleep(30)


if __name__ == "__main__":
    if "--stats" in sys.argv:
        for s in SERIES:
            print(s, record_line(of(read(), s)))
    elif "--once" in sys.argv:
        r = Runner(dry=True)
        r.catch_up(int(time.time()), budget=200)
        r.look(int(time.time()))
    else:
        lock = socket.socket()
        try:
            lock.bind(("127.0.0.1", 47615))  # only one copy at a time
        except OSError:
            raise SystemExit("already running")
        if os.path.exists(LOG) and os.path.getsize(LOG) > 1_000_000:
            os.replace(LOG, LOG + ".old")
        sys.stdout = sys.stderr = open(LOG, "a", encoding="utf-8", buffering=1)
        print(f"started {dt.datetime.now():%Y-%m-%d %H:%M}")
        Runner().run()
