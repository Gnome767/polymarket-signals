"""Entry point for the hourly Windows task: scan, settle, and write everything to run.log."""
import contextlib, datetime as dt, os, traceback

HERE = os.path.dirname(os.path.abspath(__file__))
LOG = os.path.join(HERE, "run.log")

# keep the log from growing without limit
if os.path.exists(LOG) and os.path.getsize(LOG) > 1_000_000:
    os.replace(LOG, LOG + ".old")

with open(LOG, "a", encoding="utf-8") as f, contextlib.redirect_stdout(f), contextlib.redirect_stderr(f):
    print(f"\n=== {dt.datetime.now():%Y-%m-%d %H:%M}")
    try:
        import bot
        bot.scan()
        bot.settle()
        try:
            import score
            score.run()
            import strategies
            strategies.run()
        except (OSError, TimeoutError) as e:
            print("Scoring skipped (network):", e)
    except (OSError, TimeoutError) as e:  # URLError is an OSError: network was down, try again next hour
        print("Network problem, skipping this run:", e)
    except Exception:
        traceback.print_exc()
        raise SystemExit(1)
