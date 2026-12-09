"""Daily 08:00 job: fresh scan, then the chart and verdict to Telegram. Output goes to digest.log."""
import contextlib, datetime as dt, os, traceback

HERE = os.path.dirname(os.path.abspath(__file__))
LOG = os.path.join(HERE, "digest.log")

if os.path.exists(LOG) and os.path.getsize(LOG) > 500_000:
    os.replace(LOG, LOG + ".old")

with open(LOG, "a", encoding="utf-8") as f, contextlib.redirect_stdout(f), contextlib.redirect_stderr(f):
    print(f"\n=== {dt.datetime.now():%Y-%m-%d %H:%M}")
    try:
        import bot, digest, refresh_data
        refresh_data.run()
        bot.scan()      # refreshes latest.json and sends any new picks
        digest.run()
    except (OSError, TimeoutError) as e:
        print("Network problem, skipping this digest:", e)
    except Exception:
        traceback.print_exc()
        raise SystemExit(1)
