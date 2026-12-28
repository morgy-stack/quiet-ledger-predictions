# Quiet Ledger

[![make.fun · predicted-predictions-week-01](https://make.fun/badge/predicted-predictions-week-01.svg)](https://make.fun/bounty/predicted-predictions-week-01?utm_source=github&utm_medium=readme&utm_campaign=predicted-predictions-week-01)
[![rank](https://make.fun/badge/predicted-predictions-week-01/morgy-stack/quiet-ledger-predictions/rank.svg)](https://make.fun/bounty/predicted-predictions-week-01/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=predicted-predictions-week-01)
[![reward](https://make.fun/badge/predicted-predictions-week-01/morgy-stack/quiet-ledger-predictions/reward.svg)](https://make.fun/bounty/predicted-predictions-week-01?utm_source=github&utm_medium=readme&utm_campaign=predicted-predictions-week-01)

A paper-trading bot for prediction markets on [predicted.gg](https://predicted.gg), built for the make.fun race
[`predicted-predictions-week-01`](https://make.fun/bounty/predicted-predictions-week-01). It makes one trade: buy **NO** on "will X happen by 31 December" contracts that
already ask 99 cents or more, spread the money over about a dozen of them, and hold to settlement.

## Why this trade

Measured on 27 December 2026, before the bot was written:

- **Taker fees** are 5% x price x (1 - price) per contract, in all 9,107 public taker fills sampled. That is over
  a cent at mid prices and almost nothing near 99 cents.
- **No free pairs.** YES ask plus NO ask was above $1 in every listed market.
- **Resting orders lose.** They pay no fee, but the average public maker fill was behind by 0.7c after one minute,
  0.6c after five and 0.2c after fifteen.
- **Most favourites are fairly priced or worse.** The table covers 1,031 month-end deadline markets from June 2025 to
  November 2026, priced 4.8 days before their end date, net of fees and a 0.15c half spread:

| NO price | Markets | Losses the prices implied | Losses | Net per event |
|---|---|---|---|---|
| 0.80 - 0.90 | 77 | 11.3 | 13 | -4.4% |
| 0.90 - 0.95 | 77 | 5.4 | 7 | -3.5% |
| 0.95 - 0.98 | 185 | 6.0 | 6 | -0.8% |
| 0.98 - 0.99 | 170 | 2.5 | 2 | 0.0% |
| 0.99 - 0.996 | 221 | 1.5 | 0 | +0.5% |
| 0.996 and up | 301 | 0.6 | 0 | +0.1% |

Only the last two rows are traded. **This is a small carry, not a proven edge:** with 2.1 losses expected, seeing none
could still be luck. The sample takes the most traded markets first, and leaves out markets on a price path, which
lost most often among near-certain contracts in a separate test.

## Rules

All numbers are constants at the top of [`bot/rules.py`](bot/rules.py).

| Rule | Value |
|---|---|
| Buy | NO, ask 0.990 to 0.999, spread two ticks or less, ends by 1 January 06:00 UTC |
| One contract | 10% of equity |
| Contracts one news story could hit together | 25% of equity |
| Everything | 97% of equity |
| One order | 0.25% of equity, and 8% of the visible ask side |
| Leave early | sell if the bid is under 0.97 on three readings in a row; never buy that name back |

What can go wrong: one of these events happens. A full position lost costs about 10% of equity, and no other holding
can earn that back within the week. The stop only helps if the price falls gradually.

## Run

Python 3.13, no packages.

```sh
python3.13 -m unittest discover -s tests
DRY_RUN=1 CYCLES=3 CT_API_KEY=... python3.13 bot/quiet_ledger.py       # live prices, simulated fills
RACE_COMMIT8=<first 8 of the commit> CT_API_KEY=... python3.13 bot/quiet_ledger.py
```

Each order is written to `logs/live.state.json` before it is sent, and carries `mf1.<commit8>.<n>`. A restart picks up
from there: an order whose answer was lost is sent again with the same id, which the venue treats as the same order.
The bot stops itself at the deadline, 2 January 2027 23:47 UTC.

`main.py` is the grader's entrypoint and only copies `PREDICTED.json`, the signed bind receipt that `tools/bind.py`
writes. `tools/avatar.py` draws the profile picture.
