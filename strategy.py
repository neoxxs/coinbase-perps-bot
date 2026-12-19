"""
EMA-cross strategy for Coinbase US perps, with built-in risk rules.

Modes are set in settings.py. Defaults below; every rule can be switched off.
Entry:  fast EMA crosses slow EMA on 5-minute bars (optionally only with the trend EMA).
Stop:   entry -/+ (ATR x atr_stop_mult), sent as a stop-limit (Coinbase has no stop-market).
Target: take_profit_r x the stop distance.
Manage: stop moves to breakeven once price reaches 1R. No trailing.
Limits: max losses per day, max dollar loss per day, lockout after every loss,
        one position at a time.
"""

from __future__ import annotations

import csv
import json
import time
import urllib.request
from collections import deque
from datetime import datetime
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from nautilus_trader.common import LogColor
from nautilus_trader.config import StrategyConfig
from nautilus_trader.indicators import AverageTrueRange
from nautilus_trader.indicators import ExponentialMovingAverage
from nautilus_trader.model import Bar
from nautilus_trader.model import BarType
from nautilus_trader.model import InstrumentId
from nautilus_trader.model import OrderSide
from nautilus_trader.model import Quantity
from nautilus_trader.model import TimeInForce
from nautilus_trader.trading import Strategy

import dashboard
from orderflow import FlowTracker

ET = ZoneInfo("America/New_York")
TRADES_CSV = Path(__file__).with_name("trades.csv")


class EmaCrossRiskConfig(StrategyConfig):
    def __init__(
        self,
        *,
        instrument_id: InstrumentId,
        bar_type: BarType,
        contracts: Decimal = Decimal(1),
        fast_ema: int = 9,
        slow_ema: int = 21,
        trend_ema: int = 50,
        atr_period: int = 14,
        atr_stop_mult: float | None = 1.5,
        take_profit_r: float | None = 2.0,
        use_trend_filter: bool = True,
        use_daily_limits: bool = True,
        always_in_market: bool = False,
        scalp: bool = False,
        fee_per_side_usd: float = 0.15,
        scalp_stop_atr: float = 1.5,
        scalp_target_atr: float = 2.0,
        scalp_min_target_fees: float = 2.0,
        scalp_max_hold_minutes: float = 10.0,
        scalp_enter_with_trend: bool = False,
        replay: bool = False,
        flow: bool = False,
        flow_product: str = "ETH-USD",
        flow_window_min: int = 240,
        flow_long_above: float = 0.161,
        flow_short_below: float = -0.127,
        flow_hold_min: float = 240.0,
        flow_stop_pct: float = 5.0,
        stop_limit_slippage_pct: float = 0.5,
        max_losses_per_day: int = 2,
        max_daily_loss_usd: float = 5.0,
        lockout_minutes_after_loss: int = 60,
        warmup_hours: int = 12,
        force_test_trade: bool = False,
        mode: str = "PAPER",
        show_dashboard: bool = True,
        **_kwargs: Any,
    ) -> None:
        super().__init__()
        self.instrument_id = instrument_id
        self.bar_type = bar_type
        self.contracts = contracts
        self.fast_ema = fast_ema
        self.slow_ema = slow_ema
        self.trend_ema = trend_ema
        self.atr_period = atr_period
        self.atr_stop_mult = atr_stop_mult
        self.take_profit_r = take_profit_r
        self.use_trend_filter = use_trend_filter
        self.use_daily_limits = use_daily_limits
        self.always_in_market = always_in_market
        self.scalp = scalp
        self.fee_per_side_usd = fee_per_side_usd
        self.scalp_stop_atr = scalp_stop_atr
        self.scalp_target_atr = scalp_target_atr
        self.scalp_min_target_fees = scalp_min_target_fees
        self.scalp_max_hold_minutes = scalp_max_hold_minutes
        self.scalp_enter_with_trend = scalp_enter_with_trend
        self.replay = replay
        self.flow = flow
        self.flow_product = flow_product
        self.flow_window_min = flow_window_min
        self.flow_long_above = flow_long_above
        self.flow_short_below = flow_short_below
        self.flow_hold_min = flow_hold_min
        self.flow_stop_pct = flow_stop_pct
        self.stop_limit_slippage_pct = stop_limit_slippage_pct
        self.max_losses_per_day = max_losses_per_day
        self.max_daily_loss_usd = max_daily_loss_usd
        self.lockout_minutes_after_loss = lockout_minutes_after_loss
        self.warmup_hours = warmup_hours
        self.force_test_trade = force_test_trade
        self.mode = mode
        self.show_dashboard = show_dashboard


class EmaCrossRisk(Strategy):
    def __init__(self, config: EmaCrossRiskConfig) -> None:
        super().__init__(config)
        self.cfg = config
        self.fast = ExponentialMovingAverage(config.fast_ema)
        self.slow = ExponentialMovingAverage(config.slow_ema)
        self.trend = ExponentialMovingAverage(config.trend_ema)
        self.atr = AverageTrueRange(config.atr_period)
        self.instrument: Any = None
        self.qty: Quantity | None = None
        self.prev_diff: float | None = None
        self.forming: Bar | None = None     # live candle still being updated
        self.last_done_ts = 0               # newest completed bar fed to indicators
        # Trade state
        self.side: OrderSide | None = None
        self.entry_px: float | None = None
        self.risk_dist: float | None = None
        self.stop_order: Any = None
        self.tp_order: Any = None
        self.moved_to_be = False
        self.pending_entry = False
        self.pending_reverse: OrderSide | None = None  # side to enter once flat
        self.exit_order: Any = None
        self.entry_time: datetime | None = None
        self.exit_reason: str | None = None
        self.entry_signal: dict | None = None
        self.last_exit_kind: str | None = None
        # Pipeline stage activity (unix seconds), shown as lights on the dashboard
        self.stage_ts: dict[str, float] = {}
        self.flow_tracker = FlowTracker(config.flow_product, config.flow_window_min) if config.flow else None
        self.flow_now: float | None = None
        # Daily risk state
        self.day: str | None = None
        self.losses_today = 0
        self.pnl_today = 0.0
        self.locked_until: datetime | None = None
        # Session stats
        self.trades = self.wins = 0
        self.pnl_total = 0.0
        # Dashboard state
        self.last_px: float | None = None
        self.stop_px: float | None = None
        self.tp_px: float | None = None
        self.start_balance: float | None = None
        self.started = datetime.now(tz=ZoneInfo("UTC")).isoformat()
        self.events: deque = deque(maxlen=40)
        self.closed: list[dict] = []
        self.equity: list[dict] = []

    # ---------------------------------------------------------------- lifecycle
    def on_start(self) -> None:
        instrument = self.cache.instrument(self.cfg.instrument_id)
        if instrument is None:
            self.log.info(f"Requesting {self.cfg.instrument_id} from Coinbase...")
            self.request_instrument(self.cfg.instrument_id)
            return
        self._setup(instrument)

    def on_instrument(self, instrument: Any) -> None:
        if instrument.id == self.cfg.instrument_id and self.instrument is None:
            self._setup(instrument)

    def _setup(self, instrument: Any) -> None:
        self.instrument = instrument
        self.qty = Quantity.from_decimal_dp(self.cfg.contracts, self.instrument.size_precision)
        self.log.info(
            f"Trading {self.cfg.instrument_id} qty={self.qty} "
            f"multiplier={getattr(self.instrument, 'multiplier', '?')}",
            LogColor.GREEN,
        )
        if self.cfg.show_dashboard:
            url = dashboard.start()
            self.log.info(f"Dashboard: {url or 'port 8050 busy, not started'}", LogColor.GREEN)
        self._event(f"Started in {self.cfg.mode} mode, warming up indicators", "info")
        if self.flow_tracker is not None:
            self.log.info(f"Loading the last {self.cfg.flow_window_min} min of {self.cfg.flow_product} orderflow...")
            self.flow_tracker.update()
            self.flow_now = self.flow_tracker.flow()
            self.log.info(f"Orderflow ready: {self.flow_now:+.3f} over {self.flow_tracker.coverage_min():.0f} min"
                          if self.flow_now is not None else "Orderflow not available yet; will retry each minute",
                          LogColor.GREEN)
        if self.cfg.replay or not self._warmup_from_coinbase():
            start = self._now() - timedelta(hours=self.cfg.warmup_hours)
            hist_type = BarType.from_str(str(self.cfg.bar_type).replace("-INTERNAL", "-EXTERNAL"))
            self.request_bars(hist_type, start=start)
        self.subscribe_bars(self.cfg.bar_type)  # INTERNAL = built by Nautilus from every trade

    def on_stop(self) -> None:
        self.cancel_all_orders(self.cfg.instrument_id)
        self.close_all_positions(self.cfg.instrument_id, time_in_force=TimeInForce.IOC)
        self.unsubscribe_bars(self.cfg.bar_type)

    def on_historical_data(self, data: Any) -> None:
        for b in (data if isinstance(data, (list, tuple)) else [data]):
            if isinstance(b, Bar):
                self._complete(b, live=False)

    def _warmup_from_coinbase(self) -> bool:
        """Load the last ~300 finished candles from Coinbase's public API so the
        indicators are ready right away. Returns False if that didn't work."""
        one_min = "-1-MINUTE-" in str(self.cfg.bar_type)
        step = 60 if one_min else 300
        gran = "ONE_MINUTE" if one_min else "FIVE_MINUTE"
        end = int(time.time()) // step * step          # start of the forming candle
        start = end - 300 * step
        url = (f"https://api.coinbase.com/api/v3/brokerage/market/products/"
               f"{self.cfg.instrument_id.symbol}/candles?start={start}&end={end}&granularity={gran}")
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "perps-bot"})
            with urllib.request.urlopen(req, timeout=10) as r:
                candles = json.load(r).get("candles", [])
        except Exception as e:
            self.log.warning(f"Warm-up download failed ({e}); falling back to Nautilus history")
            return False
        candles = sorted((c for c in candles if int(c["start"]) + step <= end), key=lambda c: int(c["start"]))
        if len(candles) < 60:
            return False
        for c in candles:
            hi, lo, cl = float(c["high"]), float(c["low"]), float(c["close"])
            self.fast.update_raw(cl)
            self.slow.update_raw(cl)
            self.trend.update_raw(cl)
            self.atr.update_raw(hi, lo, cl)
        self.prev_diff = self.fast.value - self.slow.value
        self.last_px = float(candles[-1]["close"])
        self.last_done_ts = (int(candles[-1]["start"]) + step) * 1_000_000_000 - 1
        self.log.info(f"Warmed up on {len(candles)} Coinbase candles; ready to trade", LogColor.GREEN)
        self._event(f"Warmed up on {len(candles)} candles, watching for signals", "info")
        return True

    # ---------------------------------------------------------------- signals
    def on_bar(self, bar: Bar) -> None:
        """
        Coinbase re-sends the still-forming 5-minute candle every few seconds.
        Only a candle whose bucket has closed (a newer one has started) counts.
        """
        self._stage("listener")
        if self.cfg.replay:  # backtest: each bar is a finished historical candle
            self.last_px = bar.close.as_double()
            if self._in_position():
                self._manage(bar)
            self._complete(bar, live=True)
            return
        if str(bar.bar_type).endswith("-INTERNAL"):
            # Built locally from trades: each one arrives once, already closed.
            # Coinbase replays recent trades on connect, so bars more than 2 minutes
            # old only warm up the indicators; they never trigger a trade.
            if self.clock.timestamp_ns() - bar.ts_event > 120_000_000_000:
                self._complete(bar, live=False)
                return
            self.last_px = bar.close.as_double()
            if self._in_position():
                self._manage(bar)
            self._complete(bar, live=True)
            self._publish()
            return
        if self.cfg.scalp or self.cfg.flow:  # EXTERNAL bars here are only warm-up history
            self._complete(bar, live=False)
            return
        old = self.clock.timestamp_ns() - bar.ts_event > 600_000_000_000
        if not old:
            self.last_px = bar.close.as_double()
            self._publish()
        if old:  # warm-up history: already complete
            self._complete(bar, live=False)
            return
        if self._in_position():
            self._manage(bar)  # breakeven check can use the forming candle
        if self.forming is None or bar.ts_event == self.forming.ts_event:
            self.forming = bar
            return
        if bar.ts_event > self.forming.ts_event:
            done, self.forming = self.forming, bar
            self._complete(done, live=True)
        else:  # a late, already-closed candle (e.g. from the warm-up request)
            self._complete(bar, live=False)

    def _complete(self, bar: Bar, live: bool) -> None:
        if bar.ts_event <= self.last_done_ts:
            return
        self.last_done_ts = bar.ts_event
        for ind in (self.fast, self.slow, self.trend, self.atr):
            ind.handle_bar(bar)
        if not (self.fast.initialized and self.slow.initialized
                and self.trend.initialized and self.atr.initialized):
            return
        if not live:
            self.prev_diff = self.fast.value - self.slow.value
            return
        self._roll_day()
        close = bar.close.as_double()
        self._status(close)
        diff = self.fast.value - self.slow.value
        prev, self.prev_diff = self.prev_diff, diff

        if self.cfg.flow:
            self._flow_step(close)
            return

        side = self._signal(prev, diff, close)

        if (self.cfg.scalp and self._in_position() and self.entry_time is not None
                and self.exit_order is None
                and self._now() - self.entry_time >= timedelta(minutes=self.cfg.scalp_max_hold_minutes)):
            self._flatten("time limit")
            return

        if self._in_position():
            # Always-in-market: an opposite crossover closes this trade and flips.
            if (self.cfg.always_in_market and side is not None and side != self.side
                    and self.exit_order is None):
                self._reverse(side, close)
            return
        if not self._can_trade():
            return
        rejoin = self.cfg.always_in_market or (self.cfg.scalp and self.cfg.scalp_enter_with_trend)
        if side is None and rejoin and not self.cfg.force_test_trade:
            # Flat with no fresh crossover: trade the way the EMAs already point.
            side = OrderSide.BUY if diff > 0 else OrderSide.SELL
        if self.cfg.force_test_trade:
            side = OrderSide.BUY
            self.cfg.force_test_trade = False
            self.log.warning("TEST TRADE: forcing a long entry to check order handling")
        if side is not None:
            self._enter(side, close)

    def _flow_step(self, close: float) -> None:
        """Orderflow mode: extreme 4-hour taker flow -> trade with it, hold 4 hours."""
        self.flow_tracker.update()
        self.flow_now = self.flow_tracker.flow()
        if self._in_position():
            if (self.entry_time is not None and self.exit_order is None
                    and self._now() - self.entry_time >= timedelta(minutes=self.cfg.flow_hold_min)):
                self._flatten("time limit")
            return
        if self.flow_now is None or not self._can_trade():
            return
        side = None
        if self.flow_now >= self.cfg.flow_long_above:
            side = OrderSide.BUY
        elif self.flow_now <= self.cfg.flow_short_below:
            side = OrderSide.SELL
        if self.cfg.force_test_trade:
            side, self.cfg.force_test_trade = OrderSide.BUY, False
        if side is not None:
            self._enter(side, close)

    def _signal(self, prev: float | None, diff: float, close: float) -> OrderSide | None:
        if prev is None:
            return None
        trend_ok_long = not self.cfg.use_trend_filter or close > self.trend.value
        trend_ok_short = not self.cfg.use_trend_filter or close < self.trend.value
        if prev <= 0 < diff and trend_ok_long:
            return OrderSide.BUY
        if prev >= 0 > diff and trend_ok_short:
            return OrderSide.SELL
        return None

    def _enter(self, side: OrderSide, close: float) -> None:
        self.side = side
        self.pending_entry = True
        for st in ("signal", "filter", "sizer", "executor"):
            self._stage(st)
        self.entry_signal = self._signal_snapshot(close)
        self._event(f"Entry signal: {'LONG' if side == OrderSide.BUY else 'SHORT'} at ~{close:.2f}", "entry")
        self.log.info(f"ENTRY signal {side.name} close={close:.2f} atr={self.atr.value:.2f}",
                      LogColor.CYAN)
        order = self.order_factory.market(
            self.cfg.instrument_id, side, self.qty, time_in_force=TimeInForce.IOC,
        )
        self.submit_order(order)

    def _flatten(self, reason: str) -> None:
        """Exit at market (used for the scalp time limit)."""
        self.exit_reason = reason
        self.cancel_all_orders(self.cfg.instrument_id)
        self._event(f"Exiting at market: {reason}", "info")
        self.log.info(f"EXIT ({reason})", LogColor.CYAN)
        self.exit_order = self.order_factory.market(
            self.cfg.instrument_id, self._exit_side(), self.qty, time_in_force=TimeInForce.IOC,
        )
        self.submit_order(self.exit_order)

    def _fee_move(self) -> float:
        """Price move needed to pay one round trip of fees on our size."""
        mult = float(str(getattr(self.instrument, "multiplier", 1)))
        return 2 * self.cfg.fee_per_side_usd / (float(self.qty.as_double()) * mult)

    def _reverse(self, new_side: OrderSide, close: float) -> None:
        """Close the open trade at market; on_position_closed then opens the other way."""
        self.pending_reverse = new_side
        self.cancel_all_orders(self.cfg.instrument_id)
        self._event(f"Opposite crossover: closing to flip {'LONG' if new_side == OrderSide.BUY else 'SHORT'}", "info")
        self.log.info(f"REVERSE to {new_side.name} at ~{close:.2f}", LogColor.CYAN)
        self.exit_order = self.order_factory.market(
            self.cfg.instrument_id, self._exit_side(), self.qty, time_in_force=TimeInForce.IOC,
        )
        self.submit_order(self.exit_order)

    def _manage(self, bar: Bar) -> None:
        """Move the stop to breakeven once price has gone 1R in our favour."""
        if self.cfg.flow:
            return  # orderflow mode: the 5% stop is a disaster stop only
        if self.moved_to_be or self.entry_px is None or self.risk_dist is None:
            return
        if self.side == OrderSide.BUY:
            hit = bar.high.as_double() >= self.entry_px + self.risk_dist
        else:
            hit = bar.low.as_double() <= self.entry_px - self.risk_dist
        if not hit:
            return
        self.moved_to_be = True
        old = self.stop_order
        self.stop_order = self._submit_stop(self.entry_px)  # Coinbase can't edit futures orders
        if old is not None:
            self.cancel_order(old.client_order_id)
        self.stop_px = self.entry_px
        self._event(f"Stop moved to breakeven ({self.entry_px:.2f})", "be")
        self.log.info(f"Stop moved to breakeven {self.entry_px:.2f}", LogColor.YELLOW)

    # ---------------------------------------------------------------- order events
    def on_order_filled(self, event: Any) -> None:
        oid = event.client_order_id
        if self.stop_order is not None and oid == self.stop_order.client_order_id:
            self.last_exit_kind = "breakeven" if self.moved_to_be else "stop"
        elif self.tp_order is not None and oid == self.tp_order.client_order_id:
            self.last_exit_kind = "target"
        elif self.exit_order is not None and oid == self.exit_order.client_order_id:
            self.last_exit_kind = self.exit_reason or "flip"
        if self._is_exit(oid):
            self._stage("exit")
        if self.pending_entry and not self._is_exit(oid):
            self.pending_entry = False
            self.entry_px = float(event.last_px.as_double())
            sign = 1 if self.side == OrderSide.BUY else -1
            stop_px = tp_px = None
            self.entry_time = self._now()
            if self.cfg.flow:
                self.risk_dist = self.entry_px * self.cfg.flow_stop_pct / 100
                stop_px = self.entry_px - sign * self.risk_dist
                self.stop_order = self._submit_stop(stop_px)
            elif self.cfg.scalp:
                fee = self._fee_move()
                self.risk_dist = max(self.atr.value * self.cfg.scalp_stop_atr, fee)
                tgt = max(self.atr.value * self.cfg.scalp_target_atr, fee * self.cfg.scalp_min_target_fees)
                stop_px = self.entry_px - sign * self.risk_dist
                tp_px = self.entry_px + sign * tgt
                self.stop_order = self._submit_stop(stop_px)
                self.tp_order = self.order_factory.limit(
                    self.cfg.instrument_id, self._exit_side(), self.qty,
                    self._px(tp_px), time_in_force=TimeInForce.GTC,
                )
                self.submit_order(self.tp_order)
            elif self.cfg.atr_stop_mult:
                self.risk_dist = self.atr.value * self.cfg.atr_stop_mult
                stop_px = self.entry_px - sign * self.risk_dist
                self.stop_order = self._submit_stop(stop_px)
            if not self.cfg.scalp and not self.cfg.flow and self.cfg.take_profit_r and self.risk_dist:
                tp_px = self.entry_px + sign * self.risk_dist * self.cfg.take_profit_r
                self.tp_order = self.order_factory.limit(
                    self.cfg.instrument_id, self._exit_side(), self.qty,
                    self._px(tp_px), time_in_force=TimeInForce.GTC,
                )
                self.submit_order(self.tp_order)
            # show the prices actually sent (rounded to the $0.50 tick)
            if stop_px is not None:
                stop_px = self._px(stop_px).as_double()
            if tp_px is not None:
                tp_px = self._px(tp_px).as_double()
            self.stop_px, self.tp_px = stop_px, tp_px
            stop_txt = f"{stop_px:.2f}" if stop_px else "none"
            tp_txt = (f"{tp_px:.2f}" if tp_px else
                      f"none (exit after {self.cfg.flow_hold_min:.0f} min)" if self.cfg.flow
                      else "none (exit on opposite signal)")
            self._event(f"Filled {'LONG' if sign > 0 else 'SHORT'} @ {self.entry_px:.2f}, "
                        f"stop {stop_txt}, target {tp_txt}", "fill")
            self.log.info(
                f"FILLED {self.side.name} @ {self.entry_px:.2f} | stop {stop_txt} | "
                f"target {tp_txt}", LogColor.GREEN,
            )

    def on_order_rejected(self, event: Any) -> None:
        self.log.error(f"Order rejected: {event}")
        if self.exit_order is not None and event.client_order_id == self.exit_order.client_order_id:
            self.exit_order = None  # flip failed; try again on the next signal
            self.pending_reverse = None
        if self.pending_entry:
            self.pending_entry = False
            self.side = None

    def on_position_closed(self, event: Any) -> None:
        # Coinbase has no reduce-only orders, so cancel the leftover exit order
        # before it can open a new position.
        self.cancel_all_orders(self.cfg.instrument_id)
        pnl = self._event_pnl(event)
        self.pnl_today += pnl
        self.pnl_total += pnl
        self.trades += 1
        self.wins += pnl > 0
        self._log_trade(event, pnl)
        exit_px = getattr(event, "avg_px_close", None)
        sign = 1 if self.side == OrderSide.BUY else -1
        xp = float(exit_px) if exit_px is not None else None
        now = self._now()
        self.closed.append({
            "time": now.astimezone(ET).strftime("%b %d %H:%M"),
            "opened": self.entry_time.isoformat() if self.entry_time else None,
            "closed": now.isoformat(),
            "hold_min": round((now - self.entry_time).total_seconds() / 60, 1) if self.entry_time else None,
            "side": "LONG" if sign > 0 else "SHORT",
            "entry": self.entry_px, "exit": xp,
            "move_pct": round(sign * (xp / self.entry_px - 1) * 100, 3) if xp and self.entry_px else None,
            "pnl": round(pnl, 2), "reason": self.last_exit_kind or "exit",
            "signal": self.entry_signal,
        })
        self.last_exit_kind = None
        bal = self._balance()
        if bal is not None:
            self.equity.append({"t": self._now().isoformat(), "balance": round(bal, 2)})
        self._event(f"Closed {'win' if pnl > 0 else 'loss'} {pnl:+.2f}", "win" if pnl > 0 else "loss")
        if pnl < 0:
            self.losses_today += 1
            if self.cfg.use_daily_limits:
                self.locked_until = self._now() + timedelta(minutes=self.cfg.lockout_minutes_after_loss)
        self.log.info(
            f"CLOSED pnl={pnl:+.2f} | today {self.pnl_today:+.2f} | "
            f"losses today {self.losses_today}", LogColor.MAGENTA,
        )
        flip_to = self.pending_reverse
        self._reset_trade()
        if flip_to is not None and self.last_px is not None:
            self._enter(flip_to, self.last_px)

    # ---------------------------------------------------------------- helpers
    def _submit_stop(self, trigger: float) -> Any:
        slip = trigger * self.cfg.stop_limit_slippage_pct / 100
        limit = trigger - slip if self._exit_side() == OrderSide.SELL else trigger + slip
        order = self.order_factory.stop_limit(
            self.cfg.instrument_id, self._exit_side(), self.qty,
            price=self._px(limit),
            trigger_price=self._px(trigger),
            time_in_force=TimeInForce.GTC,
        )
        self.submit_order(order)
        return order

    def _balance(self) -> float | None:
        try:
            acct = self.portfolio.account(venue=self.cfg.instrument_id.venue)
            totals = acct.balances_total()
            vals = totals.values() if isinstance(totals, dict) else totals
            return sum(float(v.as_double()) for v in vals)
        except Exception:
            return None

    def _event(self, text: str, kind: str) -> None:
        self.events.appendleft({
            "time": self._now().astimezone(ET).strftime("%b %d %H:%M:%S"), "text": text, "kind": kind,
        })
        self._publish()

    def _publish(self) -> None:
        if not self.cfg.show_dashboard:
            return
        try:
            dashboard.publish(self._snapshot())
        except Exception as e:  # never let the dashboard stop the bot
            self.log.warning(f"Dashboard update failed: {e}")

    def _snapshot(self) -> dict:
        bal = self._balance()
        if bal is not None and self.start_balance is None:
            self.start_balance = bal
            self.equity.append({"t": self._now().isoformat(), "balance": round(bal, 2)})
        pos = None
        if self._in_position() and self.entry_px is not None and self.last_px is not None:
            sign = 1 if self.side == OrderSide.BUY else -1
            mult = float(str(getattr(self.instrument, "multiplier", 1)))
            pos = {
                "side": "LONG" if sign > 0 else "SHORT", "entry": self.entry_px,
                "stop": self.stop_px, "target": self.tp_px, "breakeven": self.moved_to_be,
                "held_min": round((self._now() - self.entry_time).total_seconds() / 60, 1)
                if self.entry_time else None,
                "max_hold_min": (self.cfg.flow_hold_min if self.cfg.flow
                                 else self.cfg.scalp_max_hold_minutes if self.cfg.scalp else None),
                "unrealized": round((self.last_px - self.entry_px) * sign
                                    * float(self.qty.as_double()) * mult, 2),
            }
        warm = all(i.initialized for i in (self.fast, self.slow, self.trend, self.atr))
        if not warm:
            state = "Warming up"
        elif pos:
            state = "In a trade"
        elif not self.cfg.use_daily_limits:
            state = "Waiting to re-enter" if self.cfg.always_in_market else "Watching for a signal"
        elif self.losses_today >= self.cfg.max_losses_per_day:
            state = "Done for today (max losses)"
        elif self.pnl_today <= -self.cfg.max_daily_loss_usd:
            state = "Done for today (loss limit)"
        elif self.locked_until and self._now() < self.locked_until:
            state = f"Locked out until {self.locked_until.astimezone(ET).strftime('%H:%M')} ET"
        else:
            state = "Watching for a signal"
        if self.cfg.flow and warm and not pos and state.startswith(("Watching", "Waiting")):
            state = (f"Watching orderflow {self.flow_now:+.3f} (long ≥ {self.cfg.flow_long_above:+.3f}, "
                     f"short ≤ {self.cfg.flow_short_below:+.3f})" if self.flow_now is not None
                     else "Waiting for orderflow data")
        losses = sum(1 for t in self.closed if t["pnl"] < 0)
        return {
            "mode": self.cfg.mode,
            "style": "FLOW" if self.cfg.flow else "SCALP" if self.cfg.scalp else "SWING",
            "flow_now": round(self.flow_now, 4) if self.flow_now is not None else None,
            "flow_long_above": self.cfg.flow_long_above if self.cfg.flow else None,
            "flow_short_below": self.cfg.flow_short_below if self.cfg.flow else None,
            "stages": {k: v for k, v in self.stage_ts.items()},
            "now": self._now().timestamp(),
            "signal_now": self._signal_snapshot(self.last_px) if warm and self.last_px else None,
            "contracts": float(self.qty.as_double()) if self.qty else None,
            "fee_per_side": self.cfg.fee_per_side_usd, "symbol": str(self.cfg.instrument_id.symbol),
            "price": self.last_px, "balance": bal, "start_balance": self.start_balance,
            "state": state, "position": pos,
            "today_pnl": round(self.pnl_today, 2), "session_pnl": round(self.pnl_total, 2),
            "losses_today": self.losses_today,
            "max_losses": self.cfg.max_losses_per_day if self.cfg.use_daily_limits else None,
            "max_daily_loss": self.cfg.max_daily_loss_usd if self.cfg.use_daily_limits else None,
            "trades": self.trades, "wins": self.wins, "losses": losses,
            "trend": None if not warm else ("UP" if (self.last_px or 0) > self.trend.value else "DOWN"),
            "ema_fast": round(self.fast.value, 2) if warm else None,
            "ema_slow": round(self.slow.value, 2) if warm else None,
            "atr": round(self.atr.value, 2) if warm else None,
            "closed": self.closed[-50:][::-1], "equity": self.equity[-500:],
            "events": list(self.events), "started": self.started,
            "updated": self._now().isoformat(),
        }

    def _status(self, close: float) -> None:
        bal = self._balance()
        bal_txt = f"${bal:,.2f}" if bal is not None else "n/a"
        if self._in_position() and self.entry_px is not None:
            sign = 1 if self.side == OrderSide.BUY else -1
            mult = float(str(getattr(self.instrument, "multiplier", 1)))
            unreal = (close - self.entry_px) * sign * float(self.qty.as_double()) * mult
            pos = f"{'LONG' if sign > 0 else 'SHORT'} @ {self.entry_px:.2f} ({unreal:+.2f})"
        else:
            pos = "flat"
        win = f"{100 * self.wins / self.trades:.0f}%" if self.trades else "-"
        self.log.info(
            f"STATUS | balance {bal_txt} | ETH {close:.2f} | position {pos} | "
            f"today {self.pnl_today:+.2f} | session {self.pnl_total:+.2f} | "
            f"trades {self.trades} (win {win})"
            + (f" | flow 4h {self.flow_now:+.3f}" if self.cfg.flow and self.flow_now is not None else ""),
            LogColor.BLUE,
        )

    def _log_trade(self, event: Any, pnl: float) -> None:
        try:
            new = not TRADES_CSV.exists()
            with TRADES_CSV.open("a", newline="") as f:
                w = csv.writer(f)
                if new:
                    w.writerow(["closed_et", "side", "entry", "exit", "pnl_usd", "balance_usd"])
                exit_px = getattr(event, "avg_px_close", None)
                bal = self._balance()
                w.writerow([
                    self._now().astimezone(ET).strftime("%Y-%m-%d %H:%M"),
                    "LONG" if self.side == OrderSide.BUY else "SHORT",
                    f"{self.entry_px:.2f}" if self.entry_px else "",
                    f"{float(exit_px):.2f}" if exit_px is not None else "",
                    f"{pnl:.2f}", f"{bal:.2f}" if bal is not None else "",
                ])
        except Exception as e:  # never let logging stop the bot
            self.log.warning(f"Could not write trades.csv: {e}")

    def _px(self, value: float) -> Any:
        """Round to the contract's price step (0.50 on the ETH perp)."""
        inc = self.instrument.price_increment.as_double()
        return self.instrument.make_price(round(value / inc) * inc)

    def _stage(self, name: str) -> None:
        self.stage_ts[name] = self._now().timestamp()

    def _signal_snapshot(self, close: float) -> dict:
        """The indicator readings behind an entry (shown in the mindstream)."""
        mom = 0.0
        if self.trend.initialized and self.trend.value:
            mom = (close / self.trend.value - 1) * 100
        return {
            "ema_fast": round(self.fast.value, 2), "ema_slow": round(self.slow.value, 2),
            "atr": round(self.atr.value, 2), "trend": "UP" if close > self.trend.value else "DOWN",
            "mom_pct": round(mom, 3), "hour": self._now().astimezone(ET).hour,
            "flow": round(self.flow_now, 4) if self.flow_now is not None else None,
        }

    def _can_trade(self) -> bool:
        if self.pending_entry or self.cache.orders_open(instrument_id=self.cfg.instrument_id):
            return False
        if not self.cfg.use_daily_limits:
            return True
        if self.losses_today >= self.cfg.max_losses_per_day:
            return False
        if self.pnl_today <= -self.cfg.max_daily_loss_usd:
            return False
        if self.locked_until and self._now() < self.locked_until:
            return False
        return True

    def _roll_day(self) -> None:
        today = self._now().astimezone(ET).date().isoformat()
        if today != self.day:
            self.day, self.losses_today, self.pnl_today = today, 0, 0.0

    def _in_position(self) -> bool:
        return not self.portfolio.is_net_flat(self.cfg.instrument_id)

    def _exit_side(self) -> OrderSide:
        return OrderSide.SELL if self.side == OrderSide.BUY else OrderSide.BUY

    def _is_exit(self, oid: Any) -> bool:
        return any(o is not None and o.client_order_id == oid
                   for o in (self.stop_order, self.tp_order, self.exit_order))

    def _reset_trade(self) -> None:
        self.side = self.entry_px = self.risk_dist = None
        self.stop_px = self.tp_px = None
        self.stop_order = self.tp_order = None
        self.moved_to_be = self.pending_entry = False
        self.pending_reverse = self.exit_order = None
        self.entry_time = self.exit_reason = None
        self.entry_signal = None

    def _now(self) -> datetime:
        return datetime.fromtimestamp(self.clock.timestamp_ns() / 1e9, tz=ZoneInfo("UTC"))

    @staticmethod
    def _event_pnl(event: Any) -> float:
        pnl = getattr(event, "realized_pnl", None)
        if pnl is None:
            return 0.0
        return float(pnl.as_double()) if hasattr(pnl, "as_double") else float(pnl)
