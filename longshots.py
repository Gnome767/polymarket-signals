"""Higher-payout bets (exact score, winning margin, big totals) priced from a goals model
that is fitted to the bookmaker's own win/draw/win and over/under prices.

The fitted model only restates what the bookmaker believes, spread over scorelines. Its
exact-score numbers are rougher than its win/draw/win numbers, so only large gaps are used and
every pick is paper-logged for later checking.
"""
import math, re
import numpy as np

K = np.arange(11)
FACT = np.array([math.factorial(int(k)) for k in K], float)
I, J = np.meshgrid(K, K, indexing="ij")
RHO = -0.06  # Dixon-Coles low-score correction, the value used in the backtest


def joint(lh, la):
    """Scoreline probabilities for arrays of home and away goal rates -> shape (len(lh), len(la), 11, 11)."""
    ph = np.exp(-lh)[:, None] * lh[:, None] ** K / FACT
    pa = np.exp(-la)[:, None] * la[:, None] ** K / FACT
    g = ph[:, None, :, None] * pa[None, :, None, :]
    h, a = lh[:, None], la[None, :]
    g[..., 0, 0] *= 1 - h * a * RHO
    g[..., 0, 1] *= 1 + h * RHO
    g[..., 1, 0] *= 1 + a * RHO
    g[..., 1, 1] *= 1 - RHO
    return g / g.sum(axis=(2, 3), keepdims=True)


def fit(p1x2, line, p_over):
    """Find the goal rates whose win/draw/win and over/under probabilities match the bookmaker's."""
    lo, hi, step = np.array([0.2, 0.2]), np.array([4.0, 4.0]), 0.1
    best = None
    for _ in range(3):
        lh = np.arange(lo[0], hi[0] + 1e-9, step)
        la = np.arange(lo[1], hi[1] + 1e-9, step)
        g = joint(lh, la)
        home = (g * (I > J)).sum(axis=(2, 3))
        draw = (g * (I == J)).sum(axis=(2, 3))
        away = (g * (I < J)).sum(axis=(2, 3))
        over = (g * (I + J > line)).sum(axis=(2, 3))
        err = (home - p1x2[0]) ** 2 + (draw - p1x2[1]) ** 2 + (away - p1x2[2]) ** 2 + (over - p_over) ** 2
        a, b = np.unravel_index(err.argmin(), err.shape)
        best = (lh[a], la[b], float(err[a, b]))
        lo, hi, step = np.array([best[0] - step, best[1] - step]), np.array([best[0] + step, best[1] + step]), step / 5
        lo = np.maximum(lo, 0.05)
    return best[0], best[1], best[2], joint(np.array([best[0]]), np.array([best[1]]))[0, 0]


def parse(question, home_name, away_name):
    """Turn a Polymarket question into a function of the scoreline grid, or None if it is not one we price."""
    exact = re.search(r"Exact Score: .*? (\d+) - (\d+) ", question)
    if exact:
        i, j = int(exact.group(1)), int(exact.group(2))
        return f"exact score {i}-{j}", lambda g: g[i, j]
    spread = re.match(r"Spread: (.+?) \(-(\d+(?:\.\d+)?)\)$", question)
    if spread:
        need = math.floor(float(spread.group(2))) + 1  # winning by 2+ for a -1.5 spread
        name = spread.group(1)
        is_home = any(t in name.lower() for t in home_name.lower().split() if len(t) > 3)
        is_away = any(t in name.lower() for t in away_name.lower().split() if len(t) > 3)
        if is_home == is_away:
            return None  # cannot tell which side it is
        mask = (I - J >= need) if is_home else (J - I >= need)
        return f"{name} to win by {need}+ goals", lambda g: (g * mask).sum()
    total = re.search(r": O/U (\d+(?:\.\d+)?)$", question)
    if total and float(total.group(1)) >= 3.5:
        line = float(total.group(1))
        return f"over {line} total goals", lambda g: (g * (I + J > line)).sum()
    return None
