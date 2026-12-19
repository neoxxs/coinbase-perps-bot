"""
Backtest the bot on real Coinbase history, then watch it replay on the dashboard.

    python backtest.py              (last 14 days, settings from settings.py)
    python backtest.py --days 30    (more history)
    python backtest.py --no-open    (just save replay.json, don't open the browser)

Uses Coinbase's public candle history: no API keys needed. Results are simulated:
fills are assumed at candle prices, so real trading will usually do somewhat worse.
"""

from __future__ import annotations

import argparse
import csv
import json
import sys
import time
import urllib.request
from datetime import datetime
from datetime import timezone
from decimal import Decimal
from pathlib import Path

from nautilus_trader.backtest import BacktestEngine
from nautilus_trader.config import BacktestEngineConfig
from nautilus_trader.execution import FixedFeeModel
from nautilus_trader.model import AccountType
from nautilus_trader.model import Bar
from nautilus_trader.model import BarType
from nautilus_trader.model import CryptoPerpetual
from nautilus_trader.model import Currency
from nautilus_trader.model import InstrumentId
from nautilus_trader.model import Money
from nautilus_trader.model import OmsType
from nautilus_trader.model import Price
from nautilus_trader.model import Quantity
from nautilus_trader.model import Symbol
from nautilus_trader.model import TraderId
from nautilus_trader.model import Venue

import settings as s
from strategy import EmaCrossRisk
from strategy import EmaCrossRiskConfig

HERE = Path(__file__).parent
API = "https://api.coinbase.com/api/v3/brokerage/market/products"
MAX_CANDLES = 300  # Coinbase allows up to 350 per request


def get_json(url: str) -> dict:
    req = urllib.request.Request(url, headers={"User-Agent": "perps-bot-backtest"})
    for attempt in range(4):
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                return json.load(r)
        except Exception:
            if attempt == 3:
                raise
            time.sleep(1.5 * (attempt + 1))
    return {}


def download_candles(product: str, days: int, step_s: int, granularity: str) -> list[dict]:
    cache = HERE / "data" / f"{product}_{granularity}_{days}d.csv"
    cache.parent.mkdir(exist_ok=True)
    if cache.exists() and time.time() - cache.stat().st_mtime < 3600:
        with cache.open() as f:
            rows = list(csv.DictReader(f))
        print(f"Using cached history ({len(rows):,} candles from {cache.name})")
        return rows
    end = int(time.time()) // step_s * step_s
    start = end - days * 86400
    rows: dict[int, dict] = {}
    t = start
    chunks = (end - start) // (MAX_CANDLES * step_s) + 1
    n = 0
    while t < end:
        t2 = min(t + MAX_CANDLES * step_s, end)
        data = get_json(f"{API}/{product}/candles?start={t}&end={t2}&granularity={granularity}")
        for c in data.get("candles", []):
            rows[int(c["start"])] = c
        n += 1
        print(f"\rDownloading {product} history: {n}/{chunks} ", end="", flush=True)
        t = t2
        time.sleep(0.12)  # stay well under Coinbase's public rate limit
    print()
    out = [rows[k] for k in sorted(rows)]
    with cache.open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["start", "open", "high", "low", "close", "volume"])
        w.writeheader()
        for r in out:
            w.writerow({k: r[k] for k in w.fieldnames})
    return out


def make_instrument(product: str) -> CryptoPerpetual:
    info = get_json(f"{API}/{product}")
    fut = info.get("future_product_details", {})
    tick = Decimal(info.get("quote_increment") or info.get("price_increment") or "0.5")
    mult = Decimal(str(fut.get("contract_size") or "0.1"))
    root = (fut.get("contract_root_unit") or "ETH").upper()
    price_prec = max(0, -tick.normalize().as_tuple().exponent)
    iid = InstrumentId.from_str(f"{product}.COINBASE")
    return CryptoPerpetual(
        iid, Symbol(product), Currency.from_str(root), Currency.from_str("USD"),
        Currency.from_str("USD"), False, price_prec, 0,
        Price.from_str(f"{tick:.{price_prec}f}"), Quantity.from_str("1"), 0, 0,
        multiplier=Quantity.from_str(str(mult)),
        margin_init=Decimal("0.1"), margin_maint=Decimal("0.05"),
    )


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=14)
    ap.add_argument("--no-open", action="store_true")
    args = ap.parse_args()

    if s.STYLE.upper() == "FLOW":
        sys.exit("FLOW mode needs trade-by-trade orderflow history, which this candle backtest doesn't have.\n"
                 "Its research results are in research/ (run: python research/flow_study.py).\n"
                 "Set STYLE to SCALP or SWING in settings.py to backtest those.")
    scalp = s.STYLE.upper() == "SCALP"
    step_s, gran = (60, "ONE_MINUTE") if scalp else (300, "FIVE_MINUTE")
    print(f"Backtest: {s.PRODUCT_ID}, {s.STYLE} style, last {args.days} days, ${s.PAPER_STARTING_USD} start")

    candles = download_candles(s.PRODUCT_ID, args.days, step_s, gran)
    if len(candles) < 100:
        sys.exit("Not enough history came back from Coinbase. Try again in a minute.")
    inst = make_instrument(s.PRODUCT_ID)
    bar_type = BarType.from_str(f"{inst.id}-{step_s // 60}-MINUTE-LAST-EXTERNAL")
    prec = inst.price_precision

    def px(v: str) -> Price:
        return Price(round(float(v), prec), prec)

    bars = []
    for c in candles:
        ts = (int(c["start"]) + step_s) * 1_000_000_000  # stamp at candle close: no peeking
        bars.append(Bar(bar_type, px(c["open"]), px(c["high"]), px(c["low"]), px(c["close"]),
                        Quantity(max(float(c["volume"]), 1.0), 0), ts, ts))

    engine = BacktestEngine(BacktestEngineConfig(
        trader_id=TraderId.from_str("BACKTEST-001"),
        bypass_logging=True,
    ))
    engine.add_venue(
        venue=Venue.from_str("COINBASE"), oms_type=OmsType.NETTING, account_type=AccountType.MARGIN,
        base_currency=Currency.from_str("USD"),
        starting_balances=[Money(s.PAPER_STARTING_USD, Currency.from_str("USD"))],
        default_leverage=s.LEVERAGE,
        fee_model=FixedFeeModel(Money(s.FEE_PER_SIDE_USD, Currency.from_str("USD"))),
    )
    engine.add_instrument(inst)
    engine.add_data(bars)
    strat = EmaCrossRisk(EmaCrossRiskConfig(
        instrument_id=inst.id, bar_type=bar_type, contracts=s.CONTRACTS,
        fast_ema=s.SCALP_FAST_EMA if scalp else s.FAST_EMA,
        slow_ema=s.SCALP_SLOW_EMA if scalp else s.SLOW_EMA,
        trend_ema=s.TREND_EMA,
        atr_stop_mult=s.ATR_STOP_MULT, take_profit_r=s.TAKE_PROFIT_R,
        use_trend_filter=False if scalp else s.USE_TREND_FILTER,
        use_daily_limits=s.USE_DAILY_LIMITS,
        always_in_market=False if scalp else s.ALWAYS_IN_MARKET,
        max_losses_per_day=s.MAX_LOSSES_PER_DAY, max_daily_loss_usd=s.MAX_DAILY_LOSS_USD,
        lockout_minutes_after_loss=s.LOCKOUT_MINUTES_AFTER_LOSS,
        scalp=scalp, fee_per_side_usd=s.FEE_PER_SIDE_USD,
        scalp_stop_atr=s.SCALP_STOP_ATR, scalp_target_atr=s.SCALP_TARGET_ATR,
        scalp_min_target_fees=s.SCALP_MIN_TARGET_FEES,
        scalp_max_hold_minutes=s.SCALP_MAX_HOLD_MINUTES,
        scalp_enter_with_trend=s.SCALP_ENTER_WITH_TREND,
        replay=True, show_dashboard=False, mode="BACKTEST",
    ))
    engine.add_strategy(strat)
    print(f"Running {len(bars):,} candles through the strategy...")
    engine.run()

    trades = strat.closed
    bal = float(s.PAPER_STARTING_USD)
    equity = [{"t": datetime.fromtimestamp(int(candles[0]["start"]), timezone.utc).isoformat(), "balance": bal}]
    for t in trades:
        bal += t["pnl"]
        equity.append({"t": t["closed"], "balance": round(bal, 2)})
    first = datetime.fromtimestamp(int(candles[0]["start"]), timezone.utc)
    last = datetime.fromtimestamp(int(candles[-1]["start"]), timezone.utc)
    replay = {
        "meta": {
            "product": s.PRODUCT_ID, "style": s.STYLE.upper(), "days": args.days,
            "start": first.isoformat(), "end": last.isoformat(),
            "contracts": float(s.CONTRACTS), "fee_per_side": s.FEE_PER_SIDE_USD,
            "start_balance": float(s.PAPER_STARTING_USD), "candles": len(bars),
            "generated": datetime.now(timezone.utc).isoformat(),
            "first_price": float(candles[0]["close"]), "last_price": float(candles[-1]["close"]),
        },
        "trades": trades, "equity": equity,
    }
    out = HERE / "replay.json"
    out.write_text(json.dumps(replay))

    n = len(trades)
    wins = sum(1 for t in trades if t["pnl"] > 0)
    net = sum(t["pnl"] for t in trades)
    print(f"\n{n} trades | {wins} wins ({100 * wins / n:.0f}%) | net ${net:+.2f} after fees "
          f"| final balance ${bal:.2f}" if n else "\nNo trades in this period.")
    print(f"Saved {out.name}")

    if args.no_open:
        return
    import dashboard  # noqa: PLC0415
    for port in (8050, 8051, 8052):
        dashboard.PORT = port
        url = dashboard.start(open_browser=False)
        if url:
            break
    else:
        sys.exit("Couldn't start the dashboard (ports 8050-8052 busy).")
    import webbrowser  # noqa: PLC0415
    webbrowser.open(f"{url}/?replay")
    print(f"Replay open at {url}/?replay  (Ctrl+C to quit)")
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
