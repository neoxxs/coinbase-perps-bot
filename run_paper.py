"""
Paper trading: live Coinbase prices, simulated fills, fake $100. No keys, no real money.
Run:  python run_paper.py        (Ctrl+C to stop)
"""

import sys
from decimal import Decimal

from nautilus_trader.adapters.coinbase import COINBASE
from nautilus_trader.adapters.coinbase import CoinbaseDataClientConfig
from nautilus_trader.adapters.coinbase import CoinbaseDataClientFactory
from nautilus_trader.adapters.sandbox import SandboxExecutionClientConfig
from nautilus_trader.adapters.sandbox import SandboxExecutionClientFactory
from nautilus_trader.common import Environment
from nautilus_trader.config import LoggerConfig
from nautilus_trader.execution import FixedFeeModel
from nautilus_trader.live import LiveNode
from nautilus_trader.model import AccountId
from nautilus_trader.model import AccountType
from nautilus_trader.model import BarType
from nautilus_trader.model import Currency
from nautilus_trader.model import InstrumentId
from nautilus_trader.model import Money
from nautilus_trader.model import OmsType
from nautilus_trader.model import TraderId
from nautilus_trader.model import Venue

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
    node = (
        LiveNode.builder("PAPER-PERPS", TraderId.from_str("PAPER-001"), Environment.SANDBOX)
        .with_reconciliation(reconciliation=False)
        # Coinbase replays recent trades on connect; the paper matcher warns about each
        # one it has already seen. Harmless, so hide those warnings.
        .with_logging(LoggerConfig(component_levels={"nautilus_execution::matching_engine::book": "ERROR"}))
        .add_data_client(None, CoinbaseDataClientFactory(), CoinbaseDataClientConfig())
        .add_simulated_exec_client(
            COINBASE,
            SandboxExecutionClientFactory(),
            SandboxExecutionClientConfig(
                venue=Venue.from_str(COINBASE),
                starting_balances=[Money(s.PAPER_STARTING_USD, Currency.from_str("USD"))],
                account_id=AccountId.from_str("COINBASE-PAPER"),
                base_currency=Currency.from_str("USD"),
                account_type=AccountType.MARGIN,
                oms_type=OmsType.NETTING,
                default_leverage=s.LEVERAGE,
                # Coinbase US perps charge a $0.15 minimum per contract per trade
                fee_model=FixedFeeModel(Money(s.FEE_PER_SIDE_USD, Currency.from_str("USD"))),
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
                force_test_trade="--test-trade" in sys.argv,
                mode="PAPER",
            ),
        ),
    )
    node.run()


if __name__ == "__main__":
    main()
