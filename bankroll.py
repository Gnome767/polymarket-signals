"""Paper bankroll. Starts at 25 units, every logged pick gets a stake, settled picks move the balance.

Stake = fractional Kelly: f = (p - c) / (1 - c), with p the bookmaker's margin-free chance and c the cost per
1 of payout including the fee. Kelly maximises long-run growth; full Kelly is too aggressive when p is itself an
estimate, so the fraction below is applied, plus caps per bet, per day and in total.
"""
import datetime as dt

START = 25.0
KELLY = {"strong": 0.25, "moderate": 0.15, "longshot": 0.05}  # share of full Kelly per tier; weaker evidence, smaller share
MAX_BET = 0.08       # of the current balance
MAX_OPEN = 0.30      # of the current balance, all unsettled bets together
MIN_STAKE = 0.25     # smaller than this is not worth placing


def state(log):
    """(balance, open_stake) from picks.csv rows. Rows without a stake (logged before this existed) are ignored."""
    bal, open_ = START, 0.0
    for r in log:
        s = float(r.get("stake") or 0)
        if not s:
            continue
        if r["result"]:
            bal += s * float(r["pnl_per_dollar"])
        else:
            open_ += s
    return bal, open_


def stake(tier, fair, cost, log):
    """Units to stake on a new pick (0 if there is no edge or no room left)."""
    bal, open_ = state(log)
    if cost >= 1 or fair <= cost:
        return 0.0
    kelly = (fair - cost) / (1 - cost)
    s = bal * min(KELLY.get(tier, 0.05) * kelly, MAX_BET)
    s = min(s, MAX_OPEN * bal - open_)
    return round(s, 2) if s >= MIN_STAKE else 0.0


def summary(log):
    bal, open_ = state(log)
    done = [r for r in log if r.get("stake") and r["result"]]
    wins = sum(r["result"] == "won" for r in done)
    staked = sum(float(r["stake"]) for r in done)
    return (f"Paper bankroll: {bal:.2f} (start {START:.0f}, {bal - START:+.2f}), {open_:.2f} in open bets. "
            f"{len(done)} settled ({wins} won), {staked:.2f} staked in total.")
