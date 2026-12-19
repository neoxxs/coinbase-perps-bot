"""
LIVE trading with real money on Coinbase US perps.
Needs COINBASE_API_KEY and COINBASE_API_SECRET set in your terminal (see README).
Run:  python run_live.py        (Ctrl+C stops the bot, cancels orders and closes the position)
"""

import os
import sys

from nautilus_trader.adapters.coinbase import COINBASE
from nautilus_trader.adapters.coinbase import CoinbaseDataClientConfig
from nautilus_trader.adapters.coinbase import CoinbaseDataClientFactory
from nautilus_trader.adapters.coinbase import CoinbaseExecutionClientConfig
from nautilus_trader.adapters.coinbase import CoinbaseExecutionClientFactory
from nautilus_trader.adapters.coinbase import CoinbaseMarginType
from nautilus_trader.common import Environment
from nautilus_trader.config import LiveExecutionEngineConfig
from nautilus_trader.live import LiveNode
from nautilus_trader.model import AccountId
from nautilus_trader.model import AccountType
from nautilus_trader.model import BarType
from nautilus_trader.model import InstrumentId
from nautilus_trader.model import TraderId

import settings as s
from strategy import EmaCrossRisk
from strategy import EmaCrossRiskConfig

INSTRUMENT_ID = InstrumentId.from_str(f"{s.PRODUCT_ID}.{COINBASE}")
SCALP = s.STYLE.upper() == "SCALP"
FLOW = s.STYLE.upper() == "FLOW"
BAR_TYPE = BarType.from_str(
    f"{INSTRUMENT_ID}-1-MINUTE-LAST-INTERNAL" if (SCALP or FLOW) else f"{INSTRUMENT_ID}-5-MINUTE-LAST-EXTERNAL"
)


def main() -> None:
    if not (os.getenv("COINBASE_API_KEY") and os.getenv("COINBASE_API_SECRET")):
        sys.exit("Set COINBASE_API_KEY and COINBASE_API_SECRET first (see README).")
    limits = (f"max {s.MAX_LOSSES_PER_DAY} losses or ${s.MAX_DAILY_LOSS_USD} per day"
              if s.USE_DAILY_LIMITS else "NO daily loss limit")
    mode = ("FLOW: 4h orderflow, 4h holds" if s.STYLE.upper() == "FLOW"
            else "SCALP: 1-min candles, quick exits" if s.STYLE.upper() == "SCALP"
            else "always in the market" if s.ALWAYS_IN_MARKET else "signal entries only")
    print(f"LIVE: {s.CONTRACTS} x {s.PRODUCT_ID}, {s.LEVERAGE}x isolated, {mode}, {limits}.")
    if input("Type LIVE to trade real money: ").strip() != "LIVE":
        sys.exit("Cancelled.")

    node = (
        LiveNode.builder("LIVE-PERPS", TraderId.from_str("LIVE-001"), Environment.LIVE)
        .with_exec_engine_config(
            LiveExecutionEngineConfig(reconciliation_instrument_ids=[str(INSTRUMENT_ID)]),
        )
        .with_reconciliation(reconciliation=True)
        .add_data_client(None, CoinbaseDataClientFactory(), CoinbaseDataClientConfig())
        .add_exec_client(
            None,
            CoinbaseExecutionClientFactory(),
            CoinbaseExecutionClientConfig(
                account_id=AccountId.from_str("COINBASE-001"),
                account_type=AccountType.MARGIN,
                default_leverage=s.LEVERAGE,
                default_margin_type=CoinbaseMarginType.ISOLATED,
            ),
        )
        .build()
    )
    node.add_strategy(
        EmaCrossRisk(
            EmaCrossRiskConfig(
                instrument_id=INSTRUMENT_ID,
                bar_type=BAR_TYPE,
                contracts=s.CONTRACTS,
                fast_ema=s.SCALP_FAST_EMA if SCALP else s.FAST_EMA,
                slow_ema=s.SCALP_SLOW_EMA if SCALP else s.SLOW_EMA,
                trend_ema=s.TREND_EMA,
                atr_stop_mult=s.ATR_STOP_MULT,
                take_profit_r=s.TAKE_PROFIT_R,
                use_trend_filter=False if (SCALP or FLOW) else s.USE_TREND_FILTER,
                use_daily_limits=s.USE_DAILY_LIMITS,
                always_in_market=False if (SCALP or FLOW) else s.ALWAYS_IN_MARKET,
                scalp=SCALP,
                fee_per_side_usd=s.FEE_PER_SIDE_USD,
                scalp_stop_atr=s.SCALP_STOP_ATR,
                scalp_target_atr=s.SCALP_TARGET_ATR,
                scalp_min_target_fees=s.SCALP_MIN_TARGET_FEES,
                scalp_max_hold_minutes=s.SCALP_MAX_HOLD_MINUTES,
                scalp_enter_with_trend=s.SCALP_ENTER_WITH_TREND,
                flow=FLOW,
                flow_product=s.FLOW_PRODUCT,
                flow_window_min=s.FLOW_WINDOW_MIN,
                flow_long_above=s.FLOW_LONG_ABOVE,
                flow_short_below=s.FLOW_SHORT_BELOW,
                flow_hold_min=s.FLOW_HOLD_MIN,
                flow_stop_pct=s.FLOW_STOP_PCT,
                warmup_hours=3 if SCALP else 12,
                max_losses_per_day=s.MAX_LOSSES_PER_DAY,
                max_daily_loss_usd=s.MAX_DAILY_LOSS_USD,
                lockout_minutes_after_loss=s.LOCKOUT_MINUTES_AFTER_LOSS,
                mode="LIVE",
            ),
        ),
    )
    node.run()


if __name__ == "__main__":
    main()
