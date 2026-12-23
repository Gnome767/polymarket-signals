# Polymarket signal bots (paper mode)

Two bots, one Telegram chat. Both only read public data and send messages; neither can place orders.

## Sports bot (`bot.py`, cloud, about every 40-60 minutes)
Soccer, NBA, NHL and NFL win markets. A pick is sent only if all of this holds:
1. Polymarket's price plus fee is 2+ points under Pinnacle's fair chance and 1+ under the median of the other
   bookmakers (STRONG: 3+ and 2+). Fair chance = odds from The Odds API with the margin removed by the power method.
2. The gap is still there after fetching the odds and the Polymarket price again, seconds before sending.
3. The critic (`critic.py`) finds no veto: gap too big to be real, kickoff too close, thin market.
4. The news analyst (`analyst.py`) finds no important news against it. It needs the GitHub secret
   `CLAUDE_CODE_OAUTH_TOKEN` (from `claude setup-token`); without it the message says the news was not checked.
5. The paper stake is above zero.

Longshots (`longshots.py`) need over/under odds, which the free odds plan does not cover, so they rarely appear.
Vetted wallets are shown as background only: over 73 paper bets, following them lost 7%.

### Grading
The first real evidence is closing-line value: was the price paid better than the bookmaker's last price before kickoff?
A bet is only graded against odds fetched after it was made and within 3 hours of kickoff. Scoring restarted on
23 Dec 2026, because before that many bets were graded against the same odds that triggered them. Compare `live_v2` with
`random_control` in the strategy lab after about 100 graded bets.

## Crypto wallet bot (`crypto_bot.py`, laptop, continuous)
Bitcoin up/down markets, 5 and 15 minutes. It works out every wallet's profit over the last 6 hours, and signals when 5+
wallets that are winning now are on one side with at least twice as many as on the other. Every signal is a paper bet at
the price 30 seconds later; at most 8 a day are sent (5 for 15m, 3 for 5m; 08:00-22:00, 20 minutes apart). Alerts pause themselves if the
record is clearly negative after 200 bets. `python crypto_bot.py --stats` prints the record.

Replay of 16-23 Dec 2026, paying the price 30-60 seconds later: 5-minute markets -1.8% to -3.1% per $1 (about 1,800 bets),
15-minute markets -0.9% to +3.6% (about 430 bets), neither distinguishable from luck. It is unproven, so treat alerts as information only.

It runs on the laptop because a 5-minute market needs a check every few seconds, which GitHub's scheduler cannot do.
Windows task `PolymarketCrypto`; stop it with `Unregister-ScheduledTask PolymarketCrypto`.

## Telegram setup
1. In Telegram, open @BotFather, send `/newbot`, and copy the token.
2. Send your new bot any message.
3. Open `https://api.telegram.org/bot<TOKEN>/getUpdates` and copy the number under `chat` > `id`.
4. Copy `.env.example` to `.env` and fill both values in.
5. `python bot.py --test`

## Use
- `python bot.py --dry`     look without sending or logging
- `python test_bot.py` and `python test_crypto.py`  offline checks, run before pushing
- `python sync.py`          copy the cloud state here; `--run` starts a cloud scan first
- Turn the sports bot off with the repo variable `BOT_ENABLED=false`.

## Limits
- Wallet history is not proof of skill: a wallet may be hedging, making markets or just lucky.
- The match database in `data/` only affects the background notes.
- Postponed matches whose Polymarket link keeps the old date are missed.
