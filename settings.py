"""Edit these to change what the bot trades and how much it can lose."""

from decimal import Decimal

# ETH Perp on Coinbase US (1 contract = 0.1 ETH). BTC Perp is "BIP-20DEC30-CDE" (0.01 BTC).
PRODUCT_ID = "ETP-20DEC30-CDE"
CONTRACTS = Decimal(1)

# STYLE = "FLOW":  orderflow. Trades with extreme 4-hour aggressive buying/selling on
#                  Coinbase ETH-USD spot, holds 4 hours. (Best result in the research; still unproven.)
# STYLE = "SCALP": 1-minute candles built from every trade, quick in-and-out trades.
# STYLE = "SWING": Coinbase's 5-minute candles, holds until the opposite crossover.
STYLE = "FLOW"

# --- Orderflow settings (used when STYLE = "FLOW"); thresholds = top/bottom 10% of
#     4-hour flow over Nov 28 - Dec 19, 2026
FLOW_PRODUCT = "ETH-USD"       # spot market whose orderflow we read (much busier than the perp)
FLOW_WINDOW_MIN = 240          # look-back for net taker flow
FLOW_LONG_ABOVE = 0.161        # go long when (buy - sell) / volume is at least this
FLOW_SHORT_BELOW = -0.127      # go short when it is at most this
FLOW_HOLD_MIN = 240            # exit at market after 4 hours
FLOW_STOP_PCT = 5.0            # disaster stop, % from entry

# --- Scalp settings (used when STYLE = "SCALP")
SCALP_FAST_EMA = 5
SCALP_SLOW_EMA = 13
SCALP_STOP_ATR = 1.5          # stop = 1.5 x 1-minute ATR (never tighter than the fees)
SCALP_TARGET_ATR = 2.0        # target = 2 x 1-minute ATR ...
SCALP_MIN_TARGET_FEES = 2.0   # ... but always at least 2x the round-trip fees
SCALP_MAX_HOLD_MINUTES = 10   # exit at market if neither stop nor target hit by then
SCALP_ENTER_WITH_TREND = True # when flat, enter the way the EMAs point (don't wait for a cross)
FEE_PER_SIDE_USD = 0.15       # Coinbase US perps: $0.15 minimum per contract per side

# --- Swing settings (used when STYLE = "SWING")
FAST_EMA = 9
SLOW_EMA = 21
TREND_EMA = 50

# Swing mode: always in a trade. Every 9/21 EMA crossover closes the current trade
# and flips to the other side. No profit target. (Ignored in scalp mode.)
ALWAYS_IN_MARKET = True
USE_TREND_FILTER = False   # True = only trade crossovers in the 50 EMA's direction
TAKE_PROFIT_R = None       # e.g. 2.0 for a 2R target; None = exit on the opposite signal
ATR_STOP_MULT = 3.0        # safety stop at 3 x ATR(14); None = no stop at all

# Daily limits (only used when USE_DAILY_LIMITS = True)
USE_DAILY_LIMITS = False
MAX_LOSSES_PER_DAY = 2
MAX_DAILY_LOSS_USD = 5.0
LOCKOUT_MINUTES_AFTER_LOSS = 60

# Live only
LEVERAGE = Decimal(3)    # Coinbase max is ~10x on ETH; 1 contract needs ~$16 margin

# Paper only
PAPER_STARTING_USD = 100
