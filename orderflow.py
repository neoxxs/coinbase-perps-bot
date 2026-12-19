"""
Live orderflow from Coinbase's ETH-USD spot market (public, no keys).

Tracks every trade's TAKER side over a rolling window and reports
    flow = (aggressive buy volume - aggressive sell volume) / total volume
Coinbase Exchange reports the MAKER side of each trade, so taker = the opposite.
"""

from __future__ import annotations

import json
import time
import urllib.request
from collections import deque
from datetime import datetime

API = "https://api.exchange.coinbase.com/products/{product}/trades?limit=1000"


def _ts(s: str) -> float:
    return datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()


class FlowTracker:
    def __init__(self, product: str = "ETH-USD", window_min: int = 240) -> None:
        self.url = API.format(product=product)
        self.window = window_min * 60
        self.trades: deque = deque()      # (time, signed size, size)
        self.last_id = 0
        self.buy = self.sell = 0.0
        self.ok = False
        self.updated = 0.0

    def _get(self, url: str) -> list:
        req = urllib.request.Request(url, headers={"User-Agent": "perps-bot"})
        for attempt in range(5):  # Coinbase sometimes answers 429/500; back off and retry
            try:
                with urllib.request.urlopen(req, timeout=10) as r:
                    return json.load(r)
            except Exception:
                if attempt == 4:
                    raise
                time.sleep(0.5 * (attempt + 1))
        return []

    def update(self) -> bool:
        """Pull new trades since the last call (back-fills the whole window the first time)."""
        try:
            page = self._get(self.url)
            new = []
            cutoff = time.time() - self.window
            for _ in range(400):  # ~400k trades max per call
                if not page:
                    break
                fresh = [t for t in page if t["trade_id"] > self.last_id]
                new.extend(fresh)
                oldest = page[-1]
                if len(fresh) < len(page) or _ts(oldest["time"]) < cutoff:
                    break
                time.sleep(0.13)  # public rate limit
                page = self._get(f"{self.url}&after={oldest['trade_id']}")
        except Exception:
            self.ok = bool(self.trades)
            return False
        for t in sorted(new, key=lambda x: x["trade_id"]):
            ts = _ts(t["time"])
            if ts < cutoff:
                continue
            q = float(t["size"])
            taker_buy = t["side"] == "sell"
            self.trades.append((ts, q if taker_buy else -q, q))
            if taker_buy:
                self.buy += q
            else:
                self.sell += q
            self.last_id = max(self.last_id, t["trade_id"])
        while self.trades and self.trades[0][0] < cutoff:
            _, sq, q = self.trades.popleft()
            if sq > 0:
                self.buy -= q
            else:
                self.sell -= q
        self.ok = bool(self.trades)
        self.updated = time.time()
        return True

    def flow(self) -> float | None:
        vol = self.buy + self.sell
        if not self.ok or vol <= 0:
            return None
        return (self.buy - self.sell) / vol

    def coverage_min(self) -> float:
        return (self.trades[-1][0] - self.trades[0][0]) / 60 if len(self.trades) > 1 else 0.0
