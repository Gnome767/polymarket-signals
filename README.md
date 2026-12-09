# Polymarket soccer signal bot (paper mode)

Reads public data and sends picks to Telegram. It cannot place orders.

## When it sends a pick
1. Bookmaker odds (DraftKings via ESPN, margin removed) are at least 2 points above the
   Polymarket price including the taker fee, and
2. at least 5 vetted wallets hold $250+ net on that side, they are 65% or more of the vetted
   wallets in that market, more money is for than against, and no one wallet is over half of it.

Vetted wallet: every wallet holding a position in a match is checked on its whole public record
(all categories): $10k+ all-time profit, profit of at least 1% of dollar volume, and profitable
over the last month. Results are cached in `wallets.json` for 20 hours.

Two further pick types are sent as well:
- **Price gap only:** a gap of 4+ points against the bookmaker, no wallets needed.
- **Longshots** (`longshots.py`): exact score, win-by-2+/3+ margin and over 3.5/4.5 goals, priced from a
  goals model fitted to the bookmaker's win/draw/win and over/under prices. Needs a modelled chance at
  least 1.3x what you pay, at least 4% chance, and a price of 4c to 30c. One per game, paper-logged.
  No accumulators or combos: each extra leg adds a fee and a margin.

Every scan also appends all prices to `snapshots.csv`, so accuracy can be measured later.

One pick per match. Win/draw/win markets only. The thresholds are starting guesses and are
untested. They are in `CFG` at the top of `bot.py`.

## Telegram setup
1. In Telegram, open @BotFather, send `/newbot`, and copy the token.
2. Send your new bot any message.
3. Open `https://api.telegram.org/bot<TOKEN>/getUpdates` and copy the number under `chat` > `id`.
4. Copy `.env.example` to `.env` and fill both values in.
5. `python bot.py --test`

## Use
- `python bot.py --dry`     look without sending or logging
- `python bot.py`           send new picks and log them to `picks.csv`
- `python bot.py --settle`  score finished picks
- The Windows task `PolymarketSignals` runs `run.py` hourly; output is in `run.log`.
  Remove it with `Unregister-ScheduledTask PolymarketSignals`.
- A pick is only logged once Telegram has accepted the message.

## Judging it
Compare wins with the expected wins that `--settle` prints. Do not read anything into fewer
than about 100 finished picks, and even then a small profit can be luck.

## Limits
- Wallet history is not proof of skill: leaderboards show survivors, and a wallet may be
  hedging a position held elsewhere.
- The bookmaker price comes from one book and can be older than the Polymarket price.
- The match database in `data/` does not update itself. It only affects the background notes.
- Postponed matches whose Polymarket link keeps the old date are missed.
- No injury or lineup news.
