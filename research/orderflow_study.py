"""Does ETH-USD orderflow predict short-term moves well enough to beat perp costs?"""
import sys
import numpy as np, pandas as pd
from scipy.stats import spearmanr

f = sys.argv[1] if len(sys.argv) > 1 else str(__import__("pathlib").Path(__file__).with_name("ETH-USD_21d.npz"))
d = np.load(f)
tr = pd.DataFrame({"t": pd.to_datetime(d["t"], utc=True), "p": d["price"], "q": d["size"], "s": d["side"]})

# --- sanity check of the side convention: aggressive buys should lift price (tick rule)
tick = np.sign(np.diff(tr.p.values)); s = tr.s.values[1:]
m = tick != 0
print(f"trades {len(tr):,} | taker-side agrees with tick direction {np.mean(np.sign(s[m]) == tick[m]):.1%} (should be well above 50%)")

# --- 1-minute bars with orderflow
tr["usd"] = tr.p * tr.q
tr["buy"] = np.where(tr.s > 0, tr.q, 0.0); tr["sell"] = np.where(tr.s < 0, tr.q, 0.0)
big = tr.q > tr.q.quantile(0.99)
tr["bbuy"] = np.where(big & (tr.s > 0), tr.q, 0.0); tr["bsell"] = np.where(big & (tr.s < 0), tr.q, 0.0)
g = tr.set_index("t").resample("1min")
b = pd.DataFrame({
    "close": g.p.last(), "high": g.p.max(), "low": g.p.min(), "vol": g.q.sum(), "usd": g.usd.sum(),
    "buy": g.buy.sum(), "sell": g.sell.sum(), "bbuy": g.bbuy.sum(), "bsell": g.bsell.sum(), "n": g.p.count(),
})
b["close"] = b.close.ffill(); b[["high", "low"]] = b[["high", "low"]].fillna(b.close, axis=0)
b = b.fillna(0)
lc = np.log(b.close)
b["delta"] = b.buy - b.sell

F = pd.DataFrame(index=b.index)
for w in (1, 5, 15, 60):
    F[f"ret_{w}"] = lc.diff(w)
    F[f"delta_{w}"] = b.delta.rolling(w).sum() / b.vol.rolling(w).sum().replace(0, np.nan)
for w in (5, 15):
    F[f"bigdelta_{w}"] = (b.bbuy - b.bsell).rolling(w).sum() / b.vol.rolling(w).sum().replace(0, np.nan)
# delta z-score vs the last 4 hours
d15 = b.delta.rolling(15).sum(); F["delta15_z"] = (d15 - d15.rolling(240).mean()) / d15.rolling(240).std()
# absorption: heavy one-sided flow without the price following (flow z minus return z)
r15 = lc.diff(15); F["absorb_15"] = F.delta15_z - (r15 - r15.rolling(240).mean()) / r15.rolling(240).std()
F["vol_z"] = (b.vol - b.vol.rolling(240).mean()) / b.vol.rolling(240).std()
vwap60 = b.usd.rolling(60).sum() / b.vol.rolling(60).sum()
F["vwap_dev_60"] = np.log(b.close / vwap60)
F["range_60"] = (np.log(b.high) - np.log(b.low)).rolling(60).mean()
F["cvd_slope_60"] = b.delta.rolling(60).sum() / b.vol.rolling(60).sum()

H = (5, 15, 30, 60)
Y = pd.DataFrame({f"fwd_{h}": lc.shift(-h) - lc for h in H}, index=b.index)
D = pd.concat([F, Y], axis=1).dropna()
cut = int(len(D) * 0.7)
train, test = D.iloc[:cut], D.iloc[cut:]
print(f"bars {len(D):,} | train {train.index[0]:%b %d %H:%M} → {train.index[-1]:%b %d %H:%M} | test → {test.index[-1]:%b %d %H:%M} UTC")

COST = {"ETH": 0.30 / (0.1 * b.close.iloc[-1]) * 1e4 + 6.5,    # 1 ETH contract fees + $1 spread
        "BTC": 0.30 / (0.01 * b.close.iloc[-1]) * 1e4 + 4.3}  # 1 BTC contract fees + $20 spread
cost_bps = COST["BTC" if "BTC" in f else "ETH"]
print(f"round-trip cost on the ETH perp ≈ {cost_bps:.1f} bps ({cost_bps/100:.2f}%)\n")

rows = []
for c in F.columns:
    for h in H:
        ic_tr = spearmanr(train[c], train[f"fwd_{h}"]).statistic
        ic_te = spearmanr(test[c], test[f"fwd_{h}"]).statistic
        # trade the train-sign of the signal, top vs bottom decile on TEST, non-overlapping spacing ignored here
        sgn = np.sign(ic_tr) or 1
        q = test[c].rank(pct=True)
        long = test.loc[q >= 0.9, f"fwd_{h}"].mean() * 1e4
        short = test.loc[q <= 0.1, f"fwd_{h}"].mean() * 1e4
        edge = sgn * (long - short) / 2          # avg per-trade move if we trade both tails
        rows.append((c, h, ic_tr, ic_te, edge))
R = pd.DataFrame(rows, columns=["feature", "h", "IC_train", "IC_test", "edge_bps"])
R["same_sign"] = np.sign(R.IC_train) == np.sign(R.IC_test)
R["beats_cost"] = R.edge_bps > cost_bps
pd.set_option("display.width", 200); pd.set_option("display.max_rows", 200)
best = R[R.same_sign].assign(a=R.IC_test.abs()).sort_values("a", ascending=False).drop(columns="a")
print("Top signals that kept their sign out of sample (IC = rank correlation with the forward move):")
print(best.head(18).to_string(index=False, float_format=lambda v: f"{v:+.3f}" if abs(v) < 1 else f"{v:+.1f}"))
print(f"\nsignals whose decile edge beats the {cost_bps:.0f} bps cost on unseen data: {int((R.beats_cost & R.same_sign).sum())} of {len(R)}")

# --- combined model: ridge on all features, fit on train, judged on test
from numpy.linalg import solve
for h in H:
    X = train[F.columns].values; mu, sd = X.mean(0), X.std(0) + 1e-12
    Xs = (X - mu) / sd; y = train[f"fwd_{h}"].values
    w = solve(Xs.T @ Xs + 50 * np.eye(Xs.shape[1]), Xs.T @ y)
    pred = ((test[F.columns].values - mu) / sd) @ w
    yt = test[f"fwd_{h}"].values
    ic = spearmanr(pred, yt).statistic
    thr = np.quantile(np.abs(pred), 0.9)
    sel = np.abs(pred) >= thr
    edge = np.mean(np.sign(pred[sel]) * yt[sel]) * 1e4
    hit = np.mean(np.sign(pred[sel]) == np.sign(yt[sel]))
    print(f"combined model {h:>2}m: test IC {ic:+.3f} | strongest 10% of predictions: avg move {edge:+.1f} bps, direction right {hit:.0%} | cost {cost_bps:.0f} bps")

# --- realistic simulation: extreme 15m flow -> trade in its direction, fixed hold, no overlap, full costs
print("\nSimulation on the unseen test days (thresholds chosen from train data only):")
sig = D["delta_15"]
for hold in (15, 30, 60):
    for pctl in (0.90, 0.95, 0.98):
        hi = train.delta_15.quantile(pctl); lo = train.delta_15.quantile(1 - pctl)
        idx = test.index; i = 0; pnl = []
        fwd = test[f"fwd_{hold}"] if f"fwd_{hold}" in test else None
        v = test.delta_15.values; y = test[f"fwd_{hold}"].values
        while i < len(v):
            if v[i] >= hi or v[i] <= lo:
                pnl.append(np.sign(v[i]) * y[i] * 1e4 - cost_bps); i += hold
            else:
                i += 1
        pnl = np.array(pnl)
        if len(pnl):
            print(f"  hold {hold:>2}m, top {100*(1-pctl):>2.0f}% flow: {len(pnl):>3} trades | avg {pnl.mean():+6.1f} bps net | win {np.mean(pnl>0):.0%} | total {pnl.sum():+7.0f} bps")
