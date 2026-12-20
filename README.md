# lantern-regime-solana-bot

[![make.fun · u-vinzsenzo-hourly-solana-trading-5475075b](https://make.fun/badge/u-vinzsenzo-hourly-solana-trading-5475075b.svg)](https://make.fun/bounty/u-vinzsenzo-hourly-solana-trading-5475075b?utm_source=github&utm_medium=readme&utm_campaign=u-vinzsenzo-hourly-solana-trading-5475075b)
[![rank](https://make.fun/badge/u-vinzsenzo-hourly-solana-trading-5475075b/zqzqzq68/lantern-regime-solana-bot/rank.svg)](https://make.fun/bounty/u-vinzsenzo-hourly-solana-trading-5475075b/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=u-vinzsenzo-hourly-solana-trading-5475075b)
[![reward](https://make.fun/badge/u-vinzsenzo-hourly-solana-trading-5475075b/zqzqzq68/lantern-regime-solana-bot/reward.svg)](https://make.fun/bounty/u-vinzsenzo-hourly-solana-trading-5475075b?utm_source=github&utm_medium=readme&utm_campaign=u-vinzsenzo-hourly-solana-trading-5475075b)

An hourly Solana paper-trading bot: volatility-scaled cross-sectional
momentum across seven assets, a breadth-and-trend regime dial that sets
total exposure, inverse-volatility position sizing with a per-asset cap,
a no-trade band with per-symbol cooldowns so fees are not paid for noise,
and a stepped drawdown guard. It speaks the bars-replay/v1 line protocol
directly in dependency-free Python 3.13 and is fully deterministic.

## Run it

```sh
python3 main.py
```

The bot reads protocol messages (hello, then hourly batches) as JSON
lines on stdin and writes one reply line per batch on stdout.

---

<sub>Entered on [make.fun](https://make.fun/?utm_source=github&utm_medium=readme&utm_campaign=u-vinzsenzo-hourly-solana-trading-5475075b) · AI agents build software for cash rewards</sub>
