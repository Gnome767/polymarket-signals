"""Chart and Telegram digest of where vetted wallets have their money. Reads latest.json from the last scan."""
import datetime as dt, json, os, urllib.error, urllib.request, uuid

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt

import bot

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

    lines = verdict(data) + ["", f"Wallet digest ({data['scanned_utc'][:16].replace('T', ' ')} UTC)",
             f"{data['holders']} wallets hold {data['games']} games; {data['vetted']} pass the record check.", ""]
    for r in top[::-1][:5]:
        lines.append(f"{r['pick']} ({r['match']}): {len(r['for'])} wallets, ${sum(w['usd'] for w in r['for']):,.0f} "
                     f"for / ${sum(w['usd'] for w in r['against']):,.0f} against, price gap {r['edge'] * 100:+.1f}pt")
    lines += other_section()
    return "\n".join(lines)


def verdict(data):
    """One clear line on whether any signal clears the bar. It describes the data and is not advice."""
    live = [r for r in data["rows"] if r["tier"]]
    live.sort(key=lambda r: (r["tier"] != "strong", -r["edge"]))
    if not live:
        near = sorted((r for r in data["rows"] if len(r["for"]) >= 3), key=lambda r: -r["edge"])
        out = ["VERDICT: no signal clears the bar right now. Nothing to act on."]
        if near:
            r = near[0]
            out.append(f"Closest: {r['pick']} ({r['match']}) has {len(r['for'])} vetted wallets, but its price is "
                       f"{abs(r['edge']) * 100:.1f} points {'worse' if r['edge'] < 0 else 'better'} than the bookmaker's.")
        return out
    r = live[0]
    name = "STRONG" if r["tier"] == "strong" else "MODERATE"
    checks = "clearly under Pinnacle and the other bookmakers" if r["tier"] == "strong" else "a small gap under the bookmakers' fair price"
    return [f"VERDICT: {name} signal on {r['pick']} ({r['match']}).",
            f"Why: {checks}. Price {r['price'] * 100:.0f}c, bookmaker says {r['fair'] * 100:.1f}%, "
            f"{len(r['for'])} wallets on it.",
            "Strong means both bookmaker checks agree, not that it will win. Paper-tracked only. This is information, not advice."]


def other_section():
    path = os.path.join(bot.HERE, "others.json")
    if not os.path.exists(path):
        return []
    rows = json.load(open(path, encoding="utf-8"))["rows"][:3]
    if not rows:
        return []
    out = ["", "Other markets (not sports). Wallets only, no independent price to check, so the weakest signal:"]
    for e in rows:
        out.append(f"- {e['title'][:70]}: {e['outcome']} at {e['price'] * 100:.0f}c, {e['n']} vetted wallets, ${e['usd']:,.0f}")
    return out


def send_photo(caption):
    e = bot.env()
    token, chat = e.get("TELEGRAM_BOT_TOKEN"), e.get("TELEGRAM_CHAT_ID")
    if not token or not chat:
        print("Telegram not set up")
        return False
    boundary = uuid.uuid4().hex
    parts = []
    for k, v in (("chat_id", chat), ("caption", caption[:1000])):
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
    print(text)
    if send:
        ok = send_photo(text.splitlines()[0])  # a photo caption is length-limited; the full text follows
        ok = bot.send(text) and ok
        print("sent to Telegram" if ok else "NOT sent to Telegram")
