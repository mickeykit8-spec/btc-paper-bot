# BTC Paper Bot

Tests 3 strategies on **virtual money** using **live Binance BTC prices**, for 7 days, free on GitHub.

- **Trend-following:** holds BTC while EMA20 > EMA50 on 1h candles; exits on cross-down or 3% stop-loss
- **Grid:** 10 slots, buys every 0.75% below the start price, each sells 0.75% above its buy; no new buys in a downtrend
- **DCA:** buys 1/7 of the pot every 24h; waits in cash during a downtrend
- **Buy & hold:** benchmark. If the bots can't beat this, they're not worth running.

Each pot starts at ฿10,000 (virtual). Every fill includes a 0.1% fee and 0.05% slippage.
No API key, no exchange account, no real orders.

## Setup (about 5 minutes)

1. On GitHub, create a new **public** repository, e.g. `btc-paper-bot`
   (GitHub Pages and unlimited Actions minutes are free on public repos).
2. Upload everything in this folder, **including the hidden `.github` folder**.
   Easiest way: drag the folder contents onto the repo page, or use GitHub Desktop.
3. **Settings → Actions → General → Workflow permissions** → select **Read and write permissions** → Save.
4. **Actions** tab → enable workflows if asked → **Paper trading bot** → **Run workflow**.
   This first run starts the 7-day clock and creates `data/state.json`.
5. **Settings → Pages** → Source: *Deploy from a branch* → `main` / root → Save.
6. Open `https://<your-username>.github.io/btc-paper-bot/` to watch it.

After that it runs by itself every ~15 minutes and stops after 7 days.

## Change settings

Edit `config.json` (pot size, fees, EMA lengths, grid spacing, DCA count, test length).
To start a fresh test, delete `data/state.json` and run the workflow again.

## Notes

- GitHub can delay scheduled runs by 5–15 minutes at busy times. The grid catches up on
  every 1-minute price it missed, so delays don't skip trades.
- If Binance doesn't answer, the run changes nothing and retries next time; errors show on the dashboard.
- The page is public (virtual money only) and marked `noindex`.
- One week is a small sample. Treat the result as "the code works and here's how each
  strategy behaved this week", not proof any of them makes money.
