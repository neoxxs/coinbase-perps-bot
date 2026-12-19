# Coinbase Perps Bot

A systematic trading bot for the Coinbase US **ETH perpetual future**, built on [NautilusTrader](https://nautilustrader.io). It runs in **paper mode** (live prices, simulated fills) while the strategy is evaluated.

**Highlights**
- Event-driven strategy: EMA crossover entries with a 50-EMA trend filter
- Risk management: 1.5x ATR stop-loss, 2R take-profit, breakeven stop at 1R, daily loss and trade caps, cooldown after losses, isolated margin
- Backtester that replays real Coinbase candles with fees and exports results to a browser replay
- Live dashboard (localhost) showing signals, positions and P&L, plus a CSV trade log
- `research/` folder with order-flow studies on Coinbase trade data

*Educational project. Not investment advice.*

---

## Setup guide

Trades the Coinbase US **ETH Perp** (1 contract = 0.1 ETH) automatically on 5-minute bars.

- **Entry:** EMA 9 crosses EMA 21, in the direction of EMA 50
- **Stop:** 1.5 x ATR(14), sent as a stop-limit order
- **Target:** 2R. The stop moves to breakeven at 1R
- **Limits:** 2 losses or a $5 loss and it's done for the day (ET), a 60-minute lockout after any loss, one position at a time

All of these are set in `settings.py`.

## 1. Install (once)

Needs Python 3.13. Install uv first: `curl -LsSf https://astral.sh/uv/install.sh | sh` (Mac/Linux).

```bash
cd coinbase-perps-bot
uv venv --python 3.13
source .venv/bin/activate          # Windows: .venv\Scripts\activate
uv pip install "nautilus_trader==2.0.0rc11"
```

The version is pinned on purpose: Coinbase support only exists in the 2.x release candidates.

## 2. Paper trade first (no keys, no money)

```bash
python run_paper.py --test-trade
```

`--test-trade` opens one fake long on the first bar after warm-up. Use it to check that the stop and
target get placed and the position closes cleanly. After that, run `python run_paper.py` and leave it
going for a week or more. Ctrl+C stops it.

## Dashboard and backtest replay

The dashboard opens at http://localhost:8050 whenever the bot runs. Click the LIVE / REPLAY
button in the top-right corner to switch views.

To replay a backtest on real Coinbase history (no keys needed):

```bash
python backtest.py            # last 14 days with your settings.py
python backtest.py --days 30  # more history
```

It downloads the candles, runs your exact strategy and settings with the $0.15/side fees, saves
`replay.json`, and opens the replay in your browser. Results are simulated at candle prices, so
live trading usually does somewhat worse.

## 3. Go live

1. **Coinbase app:** turn on futures/perps trading for your account, then move $100 into your
   futures/perps balance.
2. **API key:** go to portal.cdp.coinbase.com/projects/api-keys, then **Secret API Keys**, then
   **Create API key**. Set permissions to **View + Trade** (never Transfer). Under Advanced Settings,
   choose **ECDSA**. Save the key name and the private key before you close the window. You can't
   see the private key again.
3. **Give the keys to the bot.** Type these in your own terminal. Don't paste them into a chat or a
   file you share:
   ```bash
   export COINBASE_API_KEY="organizations/.../apiKeys/..."
   export COINBASE_API_SECRET="$(cat ~/Downloads/cdp_api_key.pem)"
   ```
4. Run `python run_live.py` and type `LIVE` to confirm.

## Notes

- Coinbase doesn't support reduce-only orders. When a trade closes, the bot cancels the leftover
  stop or target. If the bot crashes mid-trade, check the Coinbase app for orders still open.
- Live positions use **isolated** margin, so a single trade can only lose the margin posted for it.
- The bot only trades while your computer is on and the script is running.
- Coinbase streams 5-minute bars only, so the strategy is built around them.
