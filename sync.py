"""Copy the bot's state from GitHub (the 'state' branch the cloud run writes) into this folder.

  python sync.py           copy the latest cloud state here
  python sync.py --run     start a cloud scan now, wait for it, then copy
  python sync.py --digest  same, and send the digest to Telegram
"""
import os, subprocess, sys, time

HERE = os.path.dirname(os.path.abspath(__file__))
FILES = ["picks.csv", "snapshots.csv", "latest.json", "others.json", "wallets.json", "resolutions.json", "score.json", "critic.log", "odds_cache.json.enc",
         "digest.png", "run.log", "digest.log", "strat_bets.csv", "strategies.json", "me.json.enc"]
NO_WINDOW = 0x08000000 if os.name == "nt" else 0


def git(*args, **kw):
    return subprocess.run(["git", *args], cwd=HERE, capture_output=True, creationflags=NO_WINDOW, **kw)


def pull():
    r = git("fetch", "-q", "origin", "state")
    if r.returncode:
        print("Could not reach GitHub:", r.stderr.decode(errors="replace").strip())
        return False
    n = 0
    for f in FILES:
        blob = git("show", f"FETCH_HEAD:{f}")
        if blob.returncode == 0:
            tmp = os.path.join(HERE, f + ".tmp")
            with open(tmp, "wb") as fh:
                fh.write(blob.stdout)
            os.replace(tmp, os.path.join(HERE, f))
            n += 1
    try:
        import crypt
        crypt.dec("me.json")  # your wallet view, decrypted with me_key.txt
        crypt.dec("odds_cache.json")  # bookmaker odds (The Odds API terms: no public redistribution)
    except Exception as e:
        print("Could not decrypt the wallet view:", type(e).__name__)
    when = git("log", "-1", "--format=%cd", "--date=local", "FETCH_HEAD").stdout.decode().strip()
    print(f"Synced {n} files from the cloud run of {when}")
    return True


def cloud_run(digest=False, wallet=False):
    args = ["gh", "workflow", "run", "scan.yml"] + (["-f", "digest=true"] if digest else []) + (["-f", "wallet_only=true"] if wallet else [])
    r = subprocess.run(args, cwd=HERE, capture_output=True, text=True, creationflags=NO_WINDOW)
    if r.returncode:
        print("Could not start the cloud run:", r.stderr.strip())
        return
    print("Cloud run started. Waiting for it to finish (usually 3-8 minutes)...")
    time.sleep(8)
    rid = subprocess.run(["gh", "run", "list", "--workflow", "scan.yml", "--limit", "1", "--json", "databaseId",
                          "-q", ".[0].databaseId"], cwd=HERE, capture_output=True, text=True,
                         creationflags=NO_WINDOW).stdout.strip()
    while True:
        st = subprocess.run(["gh", "run", "view", rid, "--json", "status,conclusion", "-q", ".status + \" \" + .conclusion"],
                            cwd=HERE, capture_output=True, text=True, creationflags=NO_WINDOW).stdout.strip()
        if st.startswith("completed"):
            print("Cloud run finished:", st.split(" ", 1)[1] or "unknown")
            break
        print("  still running...", flush=True)
        time.sleep(20)


def stale(minutes=90):
    """True if the cloud has not run for a while (GitHub's scheduler can be late or skip runs)."""
    out = subprocess.run(["gh", "run", "list", "--workflow", "scan.yml", "--limit", "1", "--json", "createdAt",
                          "-q", ".[0].createdAt"], cwd=HERE, capture_output=True, text=True, creationflags=NO_WINDOW).stdout.strip()
    if not out:
        return False
    import datetime as dt
    last = dt.datetime.fromisoformat(out.replace("Z", "+00:00"))
    return dt.datetime.now(dt.timezone.utc) - last > dt.timedelta(minutes=minutes)


if __name__ == "__main__":
    if "--wallet" in sys.argv:
        cloud_run(wallet=True)
    elif "--run" in sys.argv or "--digest" in sys.argv:
        cloud_run(digest="--digest" in sys.argv)
    elif stale():
        print("No cloud run for 90+ minutes: starting one as a backup.")
        cloud_run()
    pull()
