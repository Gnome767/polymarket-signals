"""Refresh the current season's football-data.co.uk files (results, shots, bookmaker odds) in data/.

Source: football-data.co.uk, a long-running public archive. Run daily; the files grow as matches are played.
"""
import datetime as dt, os, urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(HERE, "data")
LEAGUES = ["E0", "SP1", "D1", "I1", "F1", "N1", "P1"]


def season(today=None):
    today = today or dt.date.today()
    y = today.year if today.month >= 7 else today.year - 1
    return f"{y % 100:02d}{(y + 1) % 100:02d}"


def run():
    s, updated = season(), 0
    for lg in LEAGUES:
        url = f"https://football-data.co.uk/mmz4281/{s}/{lg}.csv"
        path = os.path.join(DATA, f"{s}_{lg}.csv")
        try:
            raw = urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"}), timeout=60).read()
        except OSError as e:
            print(f"  {lg} skipped: {e}")
            continue
        if not raw.startswith(b"Div,") or (os.path.exists(path) and len(raw) < os.path.getsize(path)):
            continue  # not a data file, or older than what we have
        if not os.path.exists(path) or open(path, "rb").read() != raw:
            open(path, "wb").write(raw)
            updated += 1
    print(f"Data refresh {s}: {updated} of {len(LEAGUES)} files updated")


if __name__ == "__main__":
    run()
