"""How messages look on Telegram: small HTML helpers and the two senders. Every word that comes from outside
(team names, news, market titles) goes through esc()."""
import datetime as dt, html, json, re, zoneinfo

HOME_TZ = zoneinfo.ZoneInfo("Europe/Vienna")


def esc(s):
    return html.escape(str(s), quote=False)


def bold(s):
    return f"<b>{esc(s)}</b>"


def details(title, lines):
    """A grey box that shows its first lines and opens on a tap."""
    return f"<blockquote expandable><b>{esc(title)}</b>\n" + "\n".join(esc(x) for x in lines if x) + "</blockquote>"


def plain(text):
    return html.unescape(re.sub(r"<[^>]+>", "", text))


LEVELS = {"buy": "✅ <b>BUY</b>", "paper": "✅ <b>BUY, ON PAPER ONLY</b>", "risky": "⚠️ <b>RISKY</b>", "no": "⛔ <b>DON'T BUY</b>"}


def verdict(level, why):
    """The top of every alert: what to do with it, and why in one line. 'buy' without 'on paper only' is reserved
    for rules whose own record has shown an edge."""
    return f"{LEVELS[level]}\n{esc(why)}\n"


def when(t, now=None):
    """'today 21:30' / 'tomorrow 02:10' / 'Sun 27 Dec 18:00', Vienna time."""
    t = t.astimezone(HOME_TZ)
    days = (t.date() - (now or dt.datetime.now(dt.timezone.utc)).astimezone(HOME_TZ).date()).days
    day = {0: "today", 1: "tomorrow"}.get(days) or f"{t:%a} {t.day} {t:%b}"
    return f"{day} {t:%H:%M}"


def button(url, label="Open on Polymarket"):
    return json.dumps({"inline_keyboard": [[{"text": label, "url": url}]]})


def event_url(slug):
    return f"https://polymarket.com/event/{slug}" if slug else None
