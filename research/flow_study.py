"""Longer holds on ETH: does orderflow clear the ~26 bps perp cost at 1-4 hour horizons?
Walk-forward: for each fold, choose direction + threshold on everything before it, test on the fold."""
import sys
import numpy as np, pandas as pd
from scipy.stats import spearmanr

f = sys.argv[1] if len(sys.argv) > 1 else str(__import__("pathlib").Path(__file__).with_name("ETH-USD_21d.npz"))
d = np.load(f)
tr = pd.DataFrame({"t": pd.to_datetime(d["t"], utc=True), "p": d["price"], "q": d["size"], "s": d["side"]})
tr["usd"] = tr.p * tr.q
tr["buy"] = np.where(tr.s > 0, tr.q, 0.0); tr["sell"] = np.where(tr.s < 0, tr.q, 0.0)
g = tr.set_index("t").resample("1min")
b = pd.DataFrame({"close": g.p.last(), "vol": g.q.sum(), "buy": g.buy.sum(), "sell": g.sell.sum(), "usd": g.usd.sum()})
b["close"] = b.close.ffill(); b = b.fillna(0)
lc = np.log(b.close); delta = b.buy - b.sell
print(f"{f.split('/')[-1]}: {len(tr):,} trades, {b.index[0]:%b %d} → {b.index[-1]:%b %d} ({(b.index[-1]-b.index[0]).days} days)")

cost = 0.30 / (0.1 * b.close.iloc[-1]) * 1e4 + 1.0 / b.close.iloc[-1] * 1e4
print(f"ETH perp round-trip cost ≈ {cost:.1f} bps\n")

F = {}
for w in (15, 60, 240):
    F[f"flow_{w}m"] = delta.rolling(w).sum() / b.vol.rolling(w).sum().replace(0, np.nan)
vw = b.usd.rolling(240).sum() / b.vol.rolling(240).sum()
F["vwap_dev_4h"] = np.log(b.close / vw)
F["ret_4h"] = lc.diff(240)
F = pd.DataFrame(F)
H = (60, 120, 240)
Y = pd.DataFrame({h: lc.shift(-h) - lc for h in H})
D = pd.concat([F, Y], axis=1).dropna()

print("Rank correlation with the forward move, by week (stable sign = real effect):")
weeks = [w for _, w in D.groupby(pd.Grouper(freq="7D")) if len(w) > 1000]
for c in F.columns:
    for h in (60, 240):
        ics = [spearmanr(w[c], w[h]).statistic for w in weeks]
        print(f"  {c:12s} → {h:>3}m: " + "  ".join(f"{v:+.3f}" for v in ics))

print("\nWalk-forward trading (4 folds; direction and threshold set only from earlier data):")
n = len(D); folds = [(int(n * k / 6), int(n * (k + 1) / 6)) for k in range(2, 6)]
results = []
for c in F.columns:
    for h in H:
        for pctl in (0.90, 0.95):
            allp = []
            for a, z in folds:
                past, fut = D.iloc[:a], D.iloc[a:z]
                sgn = np.sign(spearmanr(past[c], past[h]).statistic) or 1
                hi, lo = past[c].quantile(pctl), past[c].quantile(1 - pctl)
                v, y = fut[c].values, fut[h].values; i = 0
                while i < len(v):
                    if v[i] >= hi or v[i] <= lo:
                        allp.append(sgn * np.sign(v[i] - past[c].median()) * y[i] * 1e4 - cost); i += h
                    else:
                        i += 1
            p = np.array(allp)
            if len(p) >= 8:
                t = p.mean() / (p.std(ddof=1) / np.sqrt(len(p)))
                results.append((c, h, f"top {100*(1-pctl):.0f}%", len(p), p.mean(), np.mean(p > 0), p.sum(), t))
R = pd.DataFrame(results, columns=["signal", "hold_m", "filter", "trades", "avg_net_bps", "win", "total_bps", "t_stat"])
pd.set_option("display.width", 200)
print(R.sort_values("avg_net_bps", ascending=False).to_string(index=False, float_format=lambda v: f"{v:+.2f}"))
print(f"\n{len(R)} variations tested. With this many, expect one or two to look good by luck;"
      " a real edge needs a t-stat above ~3 and consistent weekly correlations.")
