"""Chart and Telegram digest of where vetted wallets have their money. Reads latest.json from the last scan."""
import datetime as dt, json, os, urllib.error, urllib.request, uuid

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt

import bot, tg

PNG = os.path.join(bot.HERE, "digest.png")


def short(n, k=14):
    return n if len(n) <= k else n[:k - 1] + "…"


def build():
    data = json.load(open(bot.LATEST, encoding="utf-8"))
    rows = [r for r in data["rows"] if len(r["for"]) >= 2]
    rows.sort(key=lambda r: -sum(w["usd"] for w in r["for"]))
    top = rows[:8][::-1]

    # wallets across everything: total held, with record
    book = {}
    for r in data["rows"]:
        for w in r["for"]:
            b = book.setdefault(w["name"], {"usd": 0, "profit": w["profit"], "month": w["month"], "n": 0})
            b["usd"] += w["usd"]
            b["n"] += 1
    wallets = sorted(book.items(), key=lambda kv: -kv[1]["usd"])[:12][::-1]

    fig, (a, b) = plt.subplots(1, 2, figsize=(15, 7.5), gridspec_kw={"width_ratios": [1.25, 1]})
    fig.patch.set_facecolor("#0f1720")
    for ax in (a, b):
        ax.set_facecolor("#0f1720")
        for sp in ax.spines.values():
            sp.set_visible(False)
        ax.tick_params(colors="#c9d3dd")

    y = range(len(top))
    mf = [sum(w["usd"] for w in r["for"]) for r in top]
    ma = [sum(w["usd"] for w in r["against"]) for r in top]
    a.barh(y, mf, color="#2dd4a0", height=0.55, label="vetted money on this side")
    a.barh(y, [-x for x in ma], color="#f0627a", height=0.55, label="vetted money against")
    a.set_yticks(list(y))
    a.set_yticklabels([f"{r['pick']}\n{r['match']}" for r in top], fontsize=8.5, color="#e6edf3")
    for i, r in enumerate(top):
        a.text(max(mf[i], 1) + max(mf) * 0.01, i, f"{len(r['for'])} wallets · gap {r['edge'] * 100:+.1f}pt",
               va="center", fontsize=8.5, color="#c9d3dd")
    a.axvline(0, color="#51606f", lw=1)
    a.set_title("Where vetted wallets are betting (money held)", color="white", fontsize=13, loc="left")
    a.legend(loc="upper left", bbox_to_anchor=(0, -0.06), ncol=2, facecolor="#17212c", edgecolor="none", labelcolor="#c9d3dd", fontsize=8.5)
    a.xaxis.set_major_formatter(matplotlib.ticker.FuncFormatter(lambda v, _: f"\\${abs(v):,.0f}"))

    y2 = range(len(wallets))
    b.barh(y2, [v["usd"] for _, v in wallets], color="#6aa9ff", height=0.55)
    b.set_yticks(list(y2))
    b.set_yticklabels([short(n) for n, _ in wallets], fontsize=9, color="#e6edf3")
    top_usd = max(v["usd"] for _, v in wallets) if wallets else 1
    for i, (_, v) in enumerate(wallets):
        b.text(v["usd"] + top_usd * 0.01, i, f"profit \\${v['profit'] / 1000:,.0f}k · month \\${v['month'] / 1000:,.0f}k · {v['n']} bet{'s' if v['n'] != 1 else ''}",
               va="center", fontsize=8, color="#c9d3dd")
    b.set_xlim(0, top_usd * 2.1)
    b.xaxis.set_major_locator(matplotlib.ticker.MaxNLocator(4))
    b.set_title("Biggest vetted wallets in these games", color="white", fontsize=13, loc="left")
    b.xaxis.set_major_formatter(matplotlib.ticker.FuncFormatter(lambda v, _: f"\\${v:,.0f}"))

    fig.suptitle(f"{data['holders']} wallets hold these {data['games']} games, {data['vetted']} pass the record check"
                 f"   ·   scan {data['scanned_utc'][:16].replace('T', ' ')} UTC", color="#8fa1b3", fontsize=10, x=0.01, ha="left")
    fig.tight_layout(rect=(0, 0, 1, 0.96))
    fig.savefig(PNG, dpi=130, facecolor=fig.get_facecolor())
    plt.close(fig)

    lines = ["☀️ <b>Morning summary</b>", *verdict(data)]
    if top:
        lines += ["", "<b>Where good wallets have money</b> (info only, not a reason to buy)"]
        for r in top[::-1][:3]:
            lines.append(f"• {tg.esc(short(r['pick'], 40))}: {len(r['for'])} wallets, ${sum(w['usd'] for w in r['for']):,.0f}")
    return "\n".join(lines + other_section())


def verdict(data):
    """Whether any signal clears the bar. It describes the data and is not advice."""
    live = [r for r in data["rows"] if r["tier"]]
    live.sort(key=lambda r: (r["tier"] != "strong", -r["edge"]))
    if not live:
        return ["", tg.verdict("no", f"No good price in {data['games']} games").rstrip()]
    r = live[0]
    return ["", tg.verdict("risky", "Best price right now, but news not checked. Wait for the full alert"), tg.bold(r["pick"]), tg.esc(r["match"]),
            f"Price {r['price'] * 100:.0f}c, fair chance {r['fair'] * 100:.1f}%"]


def other_section():
    path = os.path.join(bot.HERE, "others.json")
    if not os.path.exists(path):
        return []
    rows = json.load(open(path, encoding="utf-8"))["rows"][:3]
    if not rows:
        return []
    return ["", "<b>Not sports</b> (info only, not a reason to buy)"] + [
        f"• {tg.esc(short(e['title'], 60))}: {tg.esc(e['outcome'])} at {e['price'] * 100:.0f}c, {e['n']} wallets" for e in rows]


def send_photo(caption):
    e = bot.env()
    token, chat = e.get("TELEGRAM_BOT_TOKEN"), e.get("TELEGRAM_CHAT_ID")
    if not token or not chat:
        print("Telegram not set up")
        return False
    boundary = uuid.uuid4().hex
    parts = []
    for k, v in (("chat_id", chat), ("caption", caption), ("parse_mode", "HTML")):
        parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode())
    parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="photo"; filename="digest.png"\r\n'
                 f"Content-Type: image/png\r\n\r\n".encode() + open(PNG, "rb").read() + b"\r\n")
    parts.append(f"--{boundary}--\r\n".encode())
    req = urllib.request.Request(f"https://api.telegram.org/bot{token}/sendPhoto", data=b"".join(parts),
                                 headers={"Content-Type": f"multipart/form-data; boundary={boundary}"})
    try:
        urllib.request.urlopen(req, timeout=60)
    except urllib.error.URLError as err:
        print("Telegram photo failed:", getattr(err, "code", err.reason))  # never print the URL: it holds the token
        return False
    return True


def run(send=True):
    import time, others
    if not os.path.exists(others.OUT) or time.time() - os.path.getmtime(others.OUT) > 6 * 3600:
        try:
            others.run()
        except Exception as e:
            print("other markets skipped:", type(e).__name__)
    text = build()
    print(tg.plain(text))
    if send:
        # one message: the chart with the summary under it (captions hold 1,024 characters); text alone if that fails
        ok = len(tg.plain(text)) <= 1000 and send_photo(text) or bot.send(text)
        print("sent to Telegram" if ok else "NOT sent to Telegram")
