"""One-time Telegram setup: paste the bot token, it finds your chat ID, saves .env and sends a test.

The token is typed hidden and never printed. Run it from your own terminal:
    python setup_telegram.py
"""
import getpass, json, os, urllib.parse, urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))


def call(token, method, data=None):
    body = urllib.parse.urlencode(data).encode() if data else None
    with urllib.request.urlopen(f"https://api.telegram.org/bot{token}/{method}", data=body, timeout=30) as r:
        return json.load(r)


token = getpass.getpass("Paste the bot token from BotFather (it stays hidden): ").strip()
try:
    me = call(token, "getMe")["result"]
except Exception:
    raise SystemExit("Telegram did not accept that token. Copy it again from BotFather and retry.")
print(f"Found your bot: @{me['username']}")

chats = {}
for u in call(token, "getUpdates")["result"]:
    msg = u.get("message") or {}
    if msg.get("chat", {}).get("type") == "private":
        chats[msg["chat"]["id"]] = msg["chat"].get("first_name", "")
if not chats:
    raise SystemExit(f"No messages yet. Open Telegram, send any message to @{me['username']}, then run this again.")
chat_id, name = list(chats.items())[-1]
print(f"Sending to the private chat with {name or 'you'}.")

with open(os.path.join(HERE, ".env"), "w", encoding="utf-8") as f:
    f.write(f"TELEGRAM_BOT_TOKEN={token}\nTELEGRAM_CHAT_ID={chat_id}\n")
call(token, "sendMessage", {"chat_id": chat_id, "text": "Signal bot connected. Picks will appear here."})
print("Done. Check Telegram for the test message. The hourly task will use it from the next run.")
