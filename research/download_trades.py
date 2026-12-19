"""Download Coinbase ETH-USD spot trades (with side) for the last N days.

Trade ids are sequential, so pages (`after=<id>` returns the 1000 trades below that id)
can be fetched in parallel. Saves a compact .npz: time (ns), price, size, side.
Coinbase Exchange's `side` is the MAKER side; we store the TAKER side
(+1 = aggressive buy, -1 = aggressive sell).
"""
import json, sys, time, threading, urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import numpy as np

PRODUCT = sys.argv[1] if len(sys.argv) > 1 else "ETH-USD"
DAYS = float(sys.argv[2]) if len(sys.argv) > 2 else 7
URL = f"https://api.exchange.coinbase.com/products/{PRODUCT}/trades?limit=1000"
lock = threading.Lock(); last = [0.0]

def get(url):
    for i in range(8):
        with lock:  # global rate limit ~8 req/s (public limit is 10)
            wait = last[0] + 0.125 - time.time()
            if wait > 0: time.sleep(wait)
            last[0] = time.time()
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "research"}), timeout=20) as r:
                return json.load(r)
        except Exception as e:
            time.sleep(1 + i)
    raise RuntimeError(url)

def ts(s):
    return datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()

newest = get(URL); top = newest[0]["trade_id"]
rate = (newest[0]["trade_id"] - newest[-1]["trade_id"]) / max(1, ts(newest[0]["time"]) - ts(newest[-1]["time"]))
need = int(rate * DAYS * 86400 * 1.6)
cutoff = ts(newest[0]["time"]) - DAYS * 86400
print(f"top id {top}, ~{rate:.2f} trades/s, fetching ~{need // 1000} pages", flush=True)

pages = {}
def fetch(after):
    return after, get(f"{URL}&after={after}")
afters = list(range(top + 1, top + 1 - need, -1000))
done = 0
with ThreadPoolExecutor(8) as ex:
    for after, data in ex.map(fetch, afters):
        pages[after] = data; done += 1
        if done % 100 == 0: print(f"  {done}/{len(afters)} pages", flush=True)
rows = {}
for data in pages.values():
    for t in data:
        rows[t["trade_id"]] = t
ids = sorted(rows)
T = np.array([ts(rows[i]["time"]) for i in ids])
keep = T >= cutoff
ids = [i for i, k in zip(ids, keep) if k]
out = dict(
    t=np.array([int(ts(rows[i]["time"]) * 1e9) for i in ids], dtype=np.int64),
    price=np.array([float(rows[i]["price"]) for i in ids]),
    size=np.array([float(rows[i]["size"]) for i in ids]),
    side=np.array([1 if rows[i]["side"] == "sell" else -1 for i in ids], dtype=np.int8),  # taker side
    id=np.array(ids, dtype=np.int64),
)
gaps = np.diff(out["id"]); print("missing ids:", int((gaps > 1).sum()))
np.savez_compressed(str(__import__("pathlib").Path(__file__).with_name(f"{PRODUCT}_{int(DAYS)}d.npz")), **out)
print(f"saved {len(ids):,} trades from {datetime.fromtimestamp(out['t'][0]/1e9, timezone.utc)} to {datetime.fromtimestamp(out['t'][-1]/1e9, timezone.utc)}")
