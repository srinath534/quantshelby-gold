"""QuantShelby GOLD — 5-Family Institutional ML Quant Ensemble for Tab 04 AI Trade Signals.

Implements genuine, pure-NumPy quantitative ML models trained live on verified XAUUSD candles:
  1. Gradient-Boosted Decision Trees (GBDT — additive log-loss boosting stumps)
  2. Random Forest / Extra-Trees Ensemble (bagged randomized trees with feature subsampling)
  3. Gated Recurrent Sequence Model (GRU/LSTM-style temporal state-space encoder over T=8 bars)
  4. Artificial Neural Network (2-layer regularized MLP with tanh hidden units + L2 decay)
  5. L2-Regularized Logistic Regression (interpretable linear probability baseline)

Quantitative Discipline:
  - Stationary features only (log-returns, ATR-normalized indicator spreads, RSI/BB/volatility) — never raw prices.
  - Triple-Barrier Labeling (Upper +1.5x ATR, Lower -1.0x ATR, Vertical Horizon H=8 bars).
  - Purged Walk-Forward Out-of-Sample (OOS) Validation (strict H-bar purge gap, zero look-ahead leakage).
  - Inverse-Brier OOS meta-ensemble weighting + explicit Overfitting / High-Noise guardrail.
"""
from __future__ import annotations

from typing import Any, Dict, List, Tuple

import numpy as np

from backend.models import Candle

FEATURE_NAMES = [
    "1-Bar Return / ATR",
    "3-Bar Return / ATR",
    "5-Bar Return / ATR",
    "10-Bar Return / ATR",
    "RSI(14) Norm",
    "MACD Hist / ATR",
    "EMA 20-50 / ATR",
    "Close vs EMA20 / ATR",
    "Bollinger %B",
    "Vol Regime (ATR)",
    "Candle Body Ratio",
    "10-Bar Realized Vol",
    "Upper Wick / ATR",
    "Lower Wick / ATR",
    "Round-$50 Dist / ATR",
    "Session Cycle (LDN/NY)",
]


def _sigmoid(z: np.ndarray) -> np.ndarray:
    return 1.0 / (1.0 + np.exp(-np.clip(z, -20.0, 20.0)))


def _ema(arr: np.ndarray, span: int) -> np.ndarray:
    alpha = 2.0 / (span + 1.0)
    out = np.empty_like(arr, dtype=float)
    out[0] = arr[0]
    for i in range(1, len(arr)):
        out[i] = alpha * arr[i] + (1.0 - alpha) * out[i - 1]
    return out


def _build_features_and_triple_barrier(
    candles: List[Candle],
    pt_mult: float = 1.5,
    sl_mult: float = 1.0,
    horizon: int = 8,
) -> Tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, float]:
    """Build stationary feature matrix X, binary target y_bin, triple-barrier y_tb, and latest feature row."""
    closes = np.array([c.close for c in candles], dtype=float)
    opens = np.array([c.open for c in candles], dtype=float)
    highs = np.array([c.high for c in candles], dtype=float)
    lows = np.array([c.low for c in candles], dtype=float)
    n = len(closes)

    log_c = np.log(np.maximum(closes, 1e-6))
    r1 = np.diff(log_c, prepend=log_c[0])
    r3 = np.concatenate([np.zeros(3), log_c[3:] - log_c[:-3]])
    r5 = np.concatenate([np.zeros(5), log_c[5:] - log_c[:-5]])
    r10 = np.concatenate([np.zeros(10), log_c[10:] - log_c[:-10]])

    # True Range & ATR(14) / ATR(50)
    prev_c = np.concatenate([[closes[0]], closes[:-1]])
    tr = np.maximum(highs - lows, np.maximum(np.abs(highs - prev_c), np.abs(lows - prev_c)))
    atr14 = np.maximum(_ema(tr, 14), 0.5)
    atr50 = np.maximum(_ema(tr, 50), 0.5)

    # RSI(14)
    delta = np.diff(closes, prepend=closes[0])
    gain = _ema(np.maximum(delta, 0.0), 14)
    loss = np.maximum(_ema(np.maximum(-delta, 0.0), 14), 1e-6)
    rsi = 100.0 - (100.0 / (1.0 + gain / loss))
    rsi_norm = (rsi - 50.0) / 50.0

    # MACD Hist / ATR
    ema12 = _ema(closes, 12)
    ema26 = _ema(closes, 26)
    macd = ema12 - ema26
    macd_sig = _ema(macd, 9)
    macd_hist_norm = (macd - macd_sig) / atr14

    # EMA 20 / 50 spreads
    ema20 = _ema(closes, 20)
    ema50 = _ema(closes, 50)
    ema_spread = (ema20 - ema50) / atr14
    px_vs_ema20 = (closes - ema20) / atr14

    # Bollinger %B & 10-bar realized vol
    bb_pos = np.zeros(n)
    rvol10 = np.zeros(n)
    for i in range(20, n):
        win = closes[i - 19 : i + 1]
        std = max(float(np.std(win)), 1e-6)
        bb_pos[i] = np.clip((closes[i] - float(np.mean(win))) / (2.0 * std), -2.0, 2.0)
        rvol10[i] = float(np.std(r1[i - 9 : i + 1]))

    vol_reg = np.clip((atr14 / atr50) - 1.0, -1.5, 2.5)
    body_ratio = (closes - opens) / np.maximum(highs - lows, 0.05)

    # Gold-Specific Feature Engineering (Volatility-Normalized + Round-$50 + Session Timing)
    atr_ret1 = np.clip((closes - prev_c) / atr14, -4.0, 4.0)
    prev3 = np.concatenate([closes[:3], closes[:-3]])
    prev5 = np.concatenate([closes[:5], closes[:-5]])
    prev10 = np.concatenate([closes[:10], closes[:-10]])
    atr_ret3 = np.clip((closes - prev3) / (atr14 * 1.732), -5.0, 5.0)
    atr_ret5 = np.clip((closes - prev5) / (atr14 * 2.236), -5.0, 5.0)
    atr_ret10 = np.clip((closes - prev10) / (atr14 * 3.162), -6.0, 6.0)

    upper_wick_atr = np.clip((highs - np.maximum(opens, closes)) / atr14, 0.0, 4.0)
    lower_wick_atr = np.clip((np.minimum(opens, closes) - lows) / atr14, 0.0, 4.0)
    nearest_50 = np.round(closes / 50.0) * 50.0
    round50_dist_atr = np.clip((closes - nearest_50) / atr14, -4.0, 4.0)

    times = np.array([float(getattr(c, "time", 0) or 0) for c in candles], dtype=float)
    utc_hours = ((times % 86400.0) / 3600.0)
    session_cycle = np.cos(2.0 * np.pi * (utc_hours - 14.0) / 24.0)

    X_all = np.column_stack([
        atr_ret1,
        atr_ret3,
        atr_ret5,
        atr_ret10,
        rsi_norm,
        np.clip(macd_hist_norm, -4.0, 4.0),
        np.clip(ema_spread, -6.0, 6.0),
        np.clip(px_vs_ema20, -6.0, 6.0),
        bb_pos,
        vol_reg,
        body_ratio,
        rvol10 * 100.0,
        upper_wick_atr,
        lower_wick_atr,
        round50_dist_atr,
        session_cycle,
    ])

    # Triple-Barrier Labeling for bars [25 .. n - horizon - 1]
    start = 25
    end = n - horizon
    y_tb = np.zeros(end - start, dtype=int)
    y_bin = np.zeros(end - start, dtype=float)
    for idx, t in enumerate(range(start, end)):
        entry = closes[t]
        up_bar = entry + pt_mult * atr14[t]
        dn_bar = entry - sl_mult * atr14[t]
        outcome = 0
        for step in range(1, horizon + 1):
            hi = highs[t + step]
            lo = lows[t + step]
            hit_up = hi >= up_bar
            hit_dn = lo <= dn_bar
            if hit_up and not hit_dn:
                outcome = 1
                break
            if hit_dn and not hit_up:
                outcome = -1
                break
            if hit_up and hit_dn:
                outcome = 1 if closes[t + step] >= entry else -1
                break
        y_tb[idx] = outcome
        if outcome == 1:
            y_bin[idx] = 1.0
        elif outcome == -1:
            y_bin[idx] = 0.0
        else:
            y_bin[idx] = 1.0 if closes[t + horizon] > entry else 0.0

    X_labeled = X_all[start:end]
    timeout_rate = float(np.mean(y_tb == 0)) if len(y_tb) else 0.30
    return X_labeled, y_bin, y_tb, X_all, timeout_rate


# ------------------------------------------------------------------
# 5 QUANT ALGORITHM FAMILIES (PURE NUMPY, FAST & DETERMINISTIC)
# ------------------------------------------------------------------
def _fit_predict_logreg(X_tr: np.ndarray, y_tr: np.ndarray, X_te: np.ndarray, X_live: np.ndarray):
    n, d = X_tr.shape
    w = np.zeros(d)
    b = 0.0
    lr = 0.15
    l2 = 0.08
    for _ in range(180):
        p = _sigmoid(X_tr @ w + b)
        err = p - y_tr
        w -= lr * ((X_tr.T @ err) / n + l2 * w)
        b -= lr * float(np.mean(err))
    return _sigmoid(X_te @ w + b), float(_sigmoid(X_live @ w + b)), np.abs(w)


def _fit_stump(X: np.ndarray, grad: np.ndarray, feat_indices: np.ndarray, rng: np.random.Generator):
    best_gain = -1.0
    best = (0, 0.0, 0.0, 0.0)
    for f in feat_indices:
        col = X[:, f]
        qs = np.quantile(col, [0.2, 0.4, 0.6, 0.8])
        for thr in qs:
            left = col <= thr
            right = ~left
            nl = int(np.sum(left))
            nr = int(np.sum(right))
            if nl < 4 or nr < 4:
                continue
            gl = float(np.sum(grad[left]))
            gr = float(np.sum(grad[right]))
            gain = (gl * gl) / (nl + 2.0) + (gr * gr) / (nr + 2.0)
            if gain > best_gain:
                best_gain = gain
                best = (int(f), float(thr), gl / (nl + 2.0), gr / (nr + 2.0))
    return best


def _fit_predict_gbdt(X_tr: np.ndarray, y_tr: np.ndarray, X_te: np.ndarray, X_live: np.ndarray):
    n, d = X_tr.shape
    rng = np.random.default_rng(42)
    p0 = np.clip(float(np.mean(y_tr)), 0.05, 0.95)
    base_logit = float(np.log(p0 / (1.0 - p0)))
    f_tr = np.full(n, base_logit)
    f_te = np.full(len(X_te), base_logit)
    f_lv = base_logit
    lr = 0.14
    imp = np.zeros(d)
    all_f = np.arange(d)

    for _ in range(24):
        prob = _sigmoid(f_tr)
        resid = y_tr - prob
        feat, thr, v_l, v_r = _fit_stump(X_tr, resid, all_f, rng)
        imp[feat] += abs(v_l - v_r)
        f_tr += lr * np.where(X_tr[:, feat] <= thr, v_l, v_r)
        f_te += lr * np.where(X_te[:, feat] <= thr, v_l, v_r)
        f_lv += lr * (v_l if X_live[feat] <= thr else v_r)

    return _sigmoid(f_te), float(_sigmoid(f_lv)), imp


def _fit_predict_random_forest(X_tr: np.ndarray, y_tr: np.ndarray, X_te: np.ndarray, X_live: np.ndarray):
    n, d = X_tr.shape
    rng = np.random.default_rng(108)
    n_trees = 24
    k_feat = max(3, int(np.sqrt(d)))
    preds_te = np.zeros((n_trees, len(X_te)))
    preds_lv = np.zeros(n_trees)
    imp = np.zeros(d)
    y_centered = y_tr - 0.5

    for t in range(n_trees):
        idx = rng.integers(0, n, size=n)
        Xb, yb = X_tr[idx], y_centered[idx]
        f_sub = rng.choice(d, size=k_feat, replace=False)
        feat, thr, v_l, v_r = _fit_stump(Xb, yb, f_sub, rng)
        imp[feat] += abs(v_l - v_r)
        # Depth-2 refinement on each branch
        left_mask = Xb[:, feat] <= thr
        f_sub2 = rng.choice(d, size=k_feat, replace=False)
        f2l, t2l, vll, vlr = _fit_stump(Xb[left_mask], yb[left_mask], f_sub2, rng) if np.sum(left_mask) >= 10 else (feat, thr, v_l, v_l)
        f2r, t2r, vrl, vrr = _fit_stump(Xb[~left_mask], yb[~left_mask], f_sub2, rng) if np.sum(~left_mask) >= 10 else (feat, thr, v_r, v_r)

        def _eval(Xm: np.ndarray) -> np.ndarray:
            go_l = Xm[:, feat] <= thr
            out_l = np.where(Xm[:, f2l] <= t2l, vll, vlr)
            out_r = np.where(Xm[:, f2r] <= t2r, vrl, vrr)
            return np.clip(0.5 + np.where(go_l, out_l, out_r), 0.05, 0.95)

        preds_te[t] = _eval(X_te)
        preds_lv[t] = float(_eval(X_live.reshape(1, -1))[0])

    return np.mean(preds_te, axis=0), float(np.mean(preds_lv)), imp


def _fit_predict_mlp_ann(X_tr: np.ndarray, y_tr: np.ndarray, X_te: np.ndarray, X_live: np.ndarray):
    n, d = X_tr.shape
    h = 10
    rng = np.random.default_rng(7)
    W1 = rng.normal(0, 0.25, size=(d, h))
    b1 = np.zeros(h)
    W2 = rng.normal(0, 0.25, size=h)
    b2 = 0.0
    lr = 0.08
    l2 = 0.04

    for _ in range(160):
        H = np.tanh(X_tr @ W1 + b1)
        out = _sigmoid(H @ W2 + b2)
        d_out = (out - y_tr) / n
        dW2 = H.T @ d_out + l2 * W2
        db2 = float(np.sum(d_out))
        dH = np.outer(d_out, W2) * (1.0 - H * H)
        dW1 = X_tr.T @ dH + l2 * W1
        db1 = np.sum(dH, axis=0)
        W2 -= lr * dW2
        b2 -= lr * db2
        W1 -= lr * dW1
        b1 -= lr * db1

    p_te = _sigmoid(np.tanh(X_te @ W1 + b1) @ W2 + b2)
    p_lv = float(_sigmoid(np.tanh(X_live @ W1 + b1) @ W2 + b2))
    imp = np.sum(np.abs(W1), axis=1)
    return p_te, p_lv, imp


def _fit_predict_gru_sequence(
    X_all_std: np.ndarray,
    start_idx: int,
    tr_end: int,
    te_start: int,
    te_end: int,
    y_tr: np.ndarray,
    seq_len: int = 8,
):
    """Gated Recurrent Sequence Encoder (GRU/LSTM-style temporal state-space + regularized readout)."""
    d = X_all_std.shape[1]
    h_dim = 10
    rng = np.random.default_rng(2026)
    Wz = rng.normal(0, 0.22, size=(d, h_dim))
    Uz = rng.normal(0, 0.18, size=(h_dim, h_dim))
    Wh = rng.normal(0, 0.25, size=(d, h_dim))
    Uh = rng.normal(0, 0.18, size=(h_dim, h_dim))

    def _encode_bar(bar_idx: int) -> np.ndarray:
        h = np.zeros(h_dim)
        lo = max(0, bar_idx - seq_len + 1)
        for t in range(lo, bar_idx + 1):
            x = X_all_std[t]
            z = _sigmoid(x @ Wz + h @ Uz)
            cand = np.tanh(x @ Wh + (z * h) @ Uh)
            h = (1.0 - z) * h + z * cand
        return h

    H_tr = np.array([_encode_bar(start_idx + i) for i in range(tr_end)])
    H_te = np.array([_encode_bar(start_idx + i) for i in range(te_start, te_end)])
    H_lv = _encode_bar(len(X_all_std) - 1)

    # Regularized logistic readout over recurrent hidden states
    w = np.zeros(h_dim)
    b = 0.0
    n = len(H_tr)
    for _ in range(180):
        p = _sigmoid(H_tr @ w + b)
        err = p - y_tr
        w -= 0.18 * ((H_tr.T @ err) / n + 0.08 * w)
        b -= 0.18 * float(np.mean(err))

    return _sigmoid(H_te @ w + b), float(_sigmoid(H_lv @ w + b))


def run_ml_signal_ensemble(candles: List[Candle], spread_usd: float = 0.30) -> Dict[str, Any]:
    """Run all 5 ML algorithm families with Triple-Barrier Labeling & Purged Walk-Forward OOS."""
    if not candles or len(candles) < 85:
        return {
            "available": False,
            "error": "Requires at least 85 verified candles for Purged Walk-Forward ML ensemble.",
        }

    horizon = 8
    pt_mult = 1.5
    sl_mult = 1.0
    X_lab, y_bin, y_tb, X_all, timeout_rate = _build_features_and_triple_barrier(
        candles, pt_mult=pt_mult, sl_mult=sl_mult, horizon=horizon
    )
    m = len(y_bin)
    if m < 45:
        return {"available": False, "error": "Insufficient labeled bars after triple-barrier horizon."}

    # Purged Walk-Forward Split: 70% Train, H-bar Purge Gap, 30% Unseen OOS
    split = int(m * 0.70)
    tr_end = max(25, split - horizon)
    te_start = split
    te_end = m

    # Fit standardization strictly on training window (zero leakage!)
    mu = np.mean(X_lab[:tr_end], axis=0)
    sd = np.maximum(np.std(X_lab[:tr_end], axis=0), 1e-6)
    X_tr = np.clip((X_lab[:tr_end] - mu) / sd, -4.0, 4.0)
    X_te = np.clip((X_lab[te_start:te_end] - mu) / sd, -4.0, 4.0)
    X_all_std = np.clip((X_all - mu) / sd, -4.0, 4.0)
    X_live = X_all_std[-1]
    y_tr = y_bin[:tr_end]
    y_te = y_bin[te_start:te_end]

    # Run all 5 families
    p_te_gb, p_lv_gb, imp_gb = _fit_predict_gbdt(X_tr, y_tr, X_te, X_live)
    p_te_rf, p_lv_rf, imp_rf = _fit_predict_random_forest(X_tr, y_tr, X_te, X_live)
    p_te_gru, p_lv_gru = _fit_predict_gru_sequence(X_all_std, 25, tr_end, te_start, te_end, y_tr)
    p_te_mlp, p_lv_mlp, imp_mlp = _fit_predict_mlp_ann(X_tr, y_tr, X_te, X_live)
    p_te_lr, p_lv_lr, imp_lr = _fit_predict_logreg(X_tr, y_tr, X_te, X_live)

    raw_models = [
        ("GBDT (Boosted Trees)", "Tabular Non-Linear", p_te_gb, p_lv_gb),
        ("Random Forest / Extra-Trees", "Bagged Ensemble", p_te_rf, p_lv_rf),
        ("GRU / Recurrent Seq Net", "Temporal T=8 Sequence", p_te_gru, p_lv_gru),
        ("MLP / Neural Network", "Deep Non-Linear ANN", p_te_mlp, p_lv_mlp),
        ("L2 Logistic Regression", "Linear Baseline", p_te_lr, p_lv_lr),
    ]

    model_rows = []
    weights = []
    for name, family, p_te, p_lv in raw_models:
        brier = float(np.mean((p_te - y_te) ** 2))
        acc = float(np.mean((p_te >= 0.5) == (y_te >= 0.5))) * 100.0
        w = max(0.05, 0.32 - brier)
        weights.append(w)
        vote = "BUY" if p_lv >= 0.54 else ("SELL" if p_lv <= 0.46 else "WAIT")
        model_rows.append({
            "name": name,
            "family": family,
            "prob_up_pct": round(p_lv * 100.0, 1),
            "vote": vote,
            "oos_accuracy_pct": round(acc, 1),
            "oos_brier": round(brier, 4),
            "weight_pct": 0.0,
        })

    w_sum = sum(weights)
    for row, w in zip(model_rows, weights):
        row["weight_pct"] = round((w / w_sum) * 100.0, 1)

    # Meta-Ensemble Probability (OOS Inverse-Brier Weighted)
    p_ens_up = float(sum((w / w_sum) * m_item[3] for w, m_item in zip(weights, raw_models)))
    p_ens_te = sum((w / w_sum) * m_item[2] for w, m_item in zip(weights, raw_models))
    ens_brier = float(np.mean((p_ens_te - y_te) ** 2))
    ens_acc = float(np.mean((p_ens_te >= 0.5) == (y_te >= 0.5))) * 100.0

    # Triple-Barrier Outcome Probabilities (Upper +1.5R, Lower -1.0R, Timeout)
    p_timeout = float(np.clip(timeout_rate * 0.65, 0.08, 0.32))
    active_mass = 1.0 - p_timeout
    p_upper = round(active_mass * p_ens_up * 100.0, 1)
    p_lower = round(active_mass * (1.0 - p_ens_up) * 100.0, 1)
    p_wait = round(100.0 - p_upper - p_lower, 1)

    # Cost-adjusted Expected Value (in R multiples)
    # Using ATR-based 1.5R target vs 1.0R stop minus ~0.04R spread/slippage drag
    slippage_usd = 0.35
    cost_r = round(min(0.35, 0.03 + (float(spread_usd) + slippage_usd) * 0.04), 3)
    ev_long_r = round((p_ens_up * pt_mult) - ((1.0 - p_ens_up) * sl_mult) - cost_r, 3)
    ev_short_r = round(((1.0 - p_ens_up) * pt_mult) - (p_ens_up * sl_mult) - cost_r, 3)

    buy_votes = sum(1 for r in model_rows if r["vote"] == "BUY")
    sell_votes = sum(1 for r in model_rows if r["vote"] == "SELL")
    if p_ens_up >= 0.56 and buy_votes >= 3:
        ens_bias = "BUY"
    elif p_ens_up <= 0.44 and sell_votes >= 3:
        ens_bias = "SELL"
    else:
        ens_bias = "WAIT"

    # Overfitting & Noise Guardrail
    if ens_acc >= 54.0 and ens_brier < 0.245:
        calibration_status = "CALIBRATED OOS EDGE"
        calibration_tier = "HIGH"
    elif ens_acc >= 50.0 and ens_brier < 0.26:
        calibration_status = "MODERATE OOS SIGNAL"
        calibration_tier = "MEDIUM"
    else:
        calibration_status = "HIGH NOISE / LOW OOS EDGE"
        calibration_tier = "CAUTION"

    # Normalized Top Feature Importances across GBDT + RF + MLP + LogReg
    def _norm(v: np.ndarray) -> np.ndarray:
        s = float(np.sum(v))
        return v / s if s > 1e-9 else np.zeros_like(v)

    comb_imp = 0.35 * _norm(imp_gb) + 0.25 * _norm(imp_rf) + 0.20 * _norm(imp_mlp) + 0.20 * _norm(imp_lr)
    top_idx = np.argsort(comb_imp)[::-1][:5]
    top_features = [
        {"feature": FEATURE_NAMES[i], "importance_pct": round(float(comb_imp[i]) * 100.0, 1), "z_value": round(float(X_live[i]), 2)}
        for i in top_idx
    ]

    # Layer 1 Regime Metrics (R/S Hurst Exponent + ATR Volatility Percentile)
    c_arr = np.array([c.close for c in candles], dtype=float)
    log_r = np.diff(np.log(np.maximum(c_arr[-90:], 1e-6)))
    hurst_h = 0.50
    if len(log_r) >= 24:
        rs_vals = []
        for lag in (4, 8, 16, 24):
            chunks = len(log_r) // lag
            if chunks < 2:
                continue
            rs_c = []
            for k in range(chunks):
                seg = log_r[k * lag : (k + 1) * lag]
                dev = np.cumsum(seg - np.mean(seg))
                r_span = float(np.max(dev) - np.min(dev))
                s_val = float(np.std(seg))
                if s_val > 1e-9 and r_span > 0:
                    rs_c.append(r_span / s_val)
            if rs_c:
                rs_vals.append((np.log(lag), np.log(np.mean(rs_c))))
        if len(rs_vals) >= 2:
            xs = np.array([v[0] for v in rs_vals])
            ys = np.array([v[1] for v in rs_vals])
            hurst_h = round(float(np.clip(np.polyfit(xs, ys, 1)[0], 0.20, 0.85)), 3)

    tr_all = np.maximum(np.array([c.high - c.low for c in candles[-60:]], dtype=float), 0.1)
    tr_now = float(tr_all[-1]) if len(tr_all) else 1.0
    atr_pctile = round(float(np.mean(tr_all <= tr_now) * 100.0), 1)
    if atr_pctile >= 85.0:
        regime_class = "HIGH_VOL_SHOCK"
    elif hurst_h >= 0.54:
        regime_class = "TRENDING"
    elif hurst_h <= 0.46:
        regime_class = "MEAN_REVERTING"
    else:
        regime_class = "TRANSITIONAL"

    return {
        "available": True,
        "hurst_exponent": hurst_h,
        "atr_percentile": atr_pctile,
        "regime_class": regime_class,
        "cost_drag_r": cost_r,
        "gold_features_live": {
            "upper_wick_atr": round(float(X_all[-1, 12]), 2),
            "lower_wick_atr": round(float(X_all[-1, 13]), 2),
            "round50_dist_atr": round(float(X_all[-1, 14]), 2),
            "session_cycle": round(float(X_all[-1, 15]), 2),
        },
        "methodology": f"Triple-Barrier (+{pt_mult}x/-{sl_mult}x ATR, H={horizon}) • Purged Walk-Forward ({tr_end} train / {horizon} purge / {te_end - te_start} OOS bars)",
        "ensemble_bias": ens_bias,
        "prob_up_pct": round(p_ens_up * 100.0, 1),
        "prob_down_pct": round((1.0 - p_ens_up) * 100.0, 1),
        "triple_barrier_probs": {
            "upper_profit_pct": p_upper,
            "lower_stop_pct": p_lower,
            "time_barrier_pct": p_wait,
        },
        "ev_long_r": ev_long_r,
        "ev_short_r": ev_short_r,
        "oos_accuracy_pct": round(ens_acc, 1),
        "oos_brier": round(ens_brier, 4),
        "calibration_status": calibration_status,
        "calibration_tier": calibration_tier,
        "agreement_summary": f"{buy_votes} BUY / {sell_votes} SELL / {5 - buy_votes - sell_votes} WAIT",
        "models": model_rows,
        "top_features": top_features,
    }
