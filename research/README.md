# Orderflow research

1. `python research/download_trades.py ETH-USD 21`  downloads 21 days of Coinbase ETH-USD trades (~15 min)
2. `python research/flow_study.py`                  longer holds, walk-forward (the study behind FLOW mode)
3. `python research/orderflow_study.py`             short horizons, 18 orderflow features

Needs: `uv pip install pandas scipy` (inside the bot's .venv).
