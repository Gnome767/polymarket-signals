"""Checks for the crypto wallet alerts. No network. Run: python test_crypto.py"""
import datetime as dt, json, os, tempfile, time

import bot, crypto_bot as cb

T = tempfile.mkdtemp()
for n in ("DB", "SIGNALS", "LOG"):
    setattr(cb, n, os.path.join(T, os.path.basename(getattr(cb, n))))
fails = 0


def check(name, got, want):
    global fails
    ok = got == want
    fails += not ok
    print(("ok   " if ok else "FAIL ") + name + ("" if ok else f": got {got!r}, want {want!r}"))


# profit of a wallet in one market
r = cb.wallet_results([(1, "a", 1, 0, 100, .4), (2, "a", -1, 0, 50, .6), (3, "b", 1, 1, 100, .6)], 1.0)
check("bought 100 at 40c, sold 50 at 60c, held 50 to the win", round(r["a"][0], 6), 40.0)
check("loser loses the stake", round(r["b"][0], 6), -60.0)

raw = {"timestamp": 5, "proxy_wallet": "a", "side": "BUY", "outcome_index": 0, "size": 1, "price": .5}
check("trades without a valid side are dropped", len(cb.clean([raw, {**raw, "outcome_index": 999}, {**raw, "outcome_index": None}])), 1)

# form: rolls off, needs profit and activity
f = cb.Form(20)
for i in range(20):
    f.add({"steady": (10, 50), "lucky": (500, 50) if i == 0 else (0, 0), "loser": (-10, 50)})
check("steady winner counts; one-hit and losing wallets do not", [f.winning(w) for w in ("steady", "lucky", "loser", "new")], [True, False, False, False])
for _ in range(15):
    f.add({})
check("old wins roll off", f.winning("steady"), False)

# signal
f = cb.Form(1)
f.add({f"w{i}": (200, 50) for i in range(9)})
buy = lambda ts, w, o=0, z=100: (ts, w, 1, o, z, .5)
check("four winners are not enough", cb.find_signal([buy(100 + i, f"w{i}") for i in range(4)], f, 100, 370), None)
check("five are", cb.find_signal([buy(100 + i, f"w{i}") for i in range(5)], f, 100, 370), (104, 0, 5, 0))
check("strangers do not count", cb.find_signal([buy(100 + i, f"x{i}") for i in range(9)], f, 100, 370), None)
check("split winners: nothing", cb.find_signal([buy(100 + i, f"w{i}", i % 2) for i in range(9)], f, 100, 370), None)
check("too late in the market: nothing", cb.find_signal([buy(371 + i, f"w{i}") for i in range(5)], f, 100, 370), None)
check("small positions do not count", cb.find_signal([buy(100 + i, f"w{i}", 0, 10) for i in range(5)], f, 100, 370), None)

# when a message may go out
noon = dt.datetime.now().replace(hour=12, minute=0, second=0, microsecond=0).timestamp()
row = lambda ago, ret="", al="1": {"utc": dt.datetime.fromtimestamp(noon - ago, dt.timezone.utc).isoformat(), "series": "5m", "alerted": al, "pnl_per_dollar": ret}
check("normal case: yes", cb.may_alert([], noon, 200, .5, "5m"), True)
check("at night: no", cb.may_alert([], noon + 11 * 3600, 200, .5, "5m"), False)
check("too little time left: no", cb.may_alert([], noon, 60, .5, "5m"), False)
check("price too high: no", cb.may_alert([], noon, 200, .9, "5m"), False)
check("one was sent 5 minutes ago: no", cb.may_alert([row(300)], noon, 200, .5, "5m"), False)
check("daily limit reached: no", cb.may_alert([row(3600 + i) for i in range(3)], noon, 200, .5, "5m"), False)
lose = [row(9e5, "-1", "") for _ in range(150)] + [row(9e5, "0.8", "") for _ in range(60)]
check("clearly losing record: alerts pause", (cb.paused(lose), cb.may_alert(lose, noon, 200, .5, "5m")), (True, False))
check("short bad run: no pause yet", cb.paused(lose[:100]), False)

flat = [row(9e5, "1", "") for _ in range(50)] + [row(9e5, "-1", "") for _ in range(50)]
as15 = lambda rs: [{**r, "series": "15m"} for r in rs]
check("verdicts follow the record", [cb.call("5m", [])[0], cb.call("15m", [])[0], cb.call("15m", as15(flat))[0], cb.call("15m", as15(lose))[0],
      cb.call("15m", as15([row(9e5, "1", "")] * 150 + [row(9e5, "-1", "")] * 60))[0]], ["no", "risky", "risky", "no", "buy"])
check("5m limit reached: 15m may still send", cb.may_alert([row(3600 + i) for i in range(3)], noon, 200, .5, "15m"), True)
check("every request gets a new address, so no frozen copies", bot.live("http://x?a=1") != bot.live("http://x?a=1"), True)

# a whole cycle against a fake Polymarket: signal, alert, entry at the later price, settlement
start = int(time.time()) // 300 * 300
while time.time() - start > 200:
    time.sleep(5)
    start = int(time.time()) // 300 * 300
slug = f"btc-updown-5m-{start}"
m = {"conditionId": "0xc", "clobTokenIds": '["t0","t1"]', "outcomePrices": '["1","0"]'}
prices, sent = iter([.50, .56]), []
cb.SERIES = {"5m": 300}
cb.K = 5
cb.market = lambda s, closed=False: m
cb.trades = lambda c, pages=15: [buy(int(time.time()), f"w{i}") for i in range(5)]
cb.ask = lambda m, side: next(prices)
cb.DELAY = 0
cb.QUIET = (24, 0)
bot.send = lambda t, url=None: sent.append(t) or True
run = cb.Runner()
f.missing = 0
run.form = {"5m": f}
run.look(int(time.time()))
run.look(int(time.time()))
check("one alert per market", (len(sent), "Bitcoin UP" in sent[0]), (1, True))
pending = [w["row"] for w in run.wait if "row" in w]
check("an alert sent seconds ago already blocks the next one", cb.may_alert(pending, time.time() + 28, 200, .5, "15m"), False)
run.enter()
r = cb.read()
check("paper bet pays the later price", (len(r), r[0]["price_seen"], r[0]["price"]), (1, "0.5", "0.56"))
run.settle(start + 200)
check("not settled before the end", cb.read()[0]["result"], "")
run.settle(start + 400)
check("settled after it", (cb.read()[0]["result"], round(float(cb.read()[0]["pnl_per_dollar"]), 2)), ("won", 0.75))

print("failures:", fails)
raise SystemExit(fails > 0)
