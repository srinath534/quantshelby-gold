"""Institutional Technical Analysis Engine for XAUUSD.

Computes EMA/SMA stacks, RSI(14) + divergence detection, MACD(12,26,9) crossovers,
VWAP, Bollinger Bands(20,2), ATR(14), ADX(14), Fibonacci retracement/extension levels,
Support & Resistance clusters, and automated chart pattern recognition.
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional
import numpy as np
import pandas as pd

from backend.models import Candle, model_to_dict


def candles_to_df(candles: List[Candle]) -> pd.DataFrame:
    if not candles:
        return pd.DataFrame(columns=["time", "open", "high", "low", "close", "volume"])
    return pd.DataFrame([model_to_dict(c) for c in candles])


def _ema(series: pd.Series, span: int) -> pd.Series:
    return series.ewm(span=span, adjust=False).mean()


def _rsi(close: pd.Series, period: int = 14) -> pd.Series:
    delta = close.diff()
    gain = delta.clip(lower=0.0)
    loss = (-delta).clip(lower=0.0)
    avg_gain = gain.ewm(alpha=1.0 / period, adjust=False).mean()
    avg_loss = loss.ewm(alpha=1.0 / period, adjust=False).mean()
    rs = avg_gain / avg_loss.replace(0.0, np.nan)
    rsi = 100.0 - (100.0 / (1.0 + rs))
    return rsi.fillna(50.0)


def _atr(df: pd.DataFrame, period: int = 14) -> pd.Series:
    prev_close = df["close"].shift(1)
    tr = pd.concat(
        [
            df["high"] - df["low"],
            (df["high"] - prev_close).abs(),
            (df["low"] - prev_close).abs(),
        ],
        axis=1,
    ).max(axis=1)
    return tr.ewm(alpha=1.0 / period, adjust=False).mean()


def _adx(df: pd.DataFrame, period: int = 14) -> pd.Series:
    up_move = df["high"].diff()
    down_move = -df["low"].diff()
    plus_dm = np.where((up_move > down_move) & (up_move > 0), up_move, 0.0)
    minus_dm = np.where((down_move > up_move) & (down_move > 0), down_move, 0.0)
    atr = _atr(df, period).replace(0.0, np.nan)
    plus_di = 100.0 * pd.Series(plus_dm, index=df.index).ewm(alpha=1.0 / period, adjust=False).mean() / atr
    minus_di = 100.0 * pd.Series(minus_dm, index=df.index).ewm(alpha=1.0 / period, adjust=False).mean() / atr
    dx = (100.0 * (plus_di - minus_di).abs() / (plus_di + minus_di).replace(0.0, np.nan)).fillna(0.0)
    return dx.ewm(alpha=1.0 / period, adjust=False).mean().fillna(0.0)


def _vwap(df: pd.DataFrame) -> pd.Series:
    tp = (df["high"] + df["low"] + df["close"]) / 3.0
    vol = df["volume"].replace(0.0, np.nan)
    if vol.isna().all():
        # Rolling 24-bar typical price proxy when tick volume is unavailable
        return tp.rolling(window=min(24, max(len(df), 1)), min_periods=1).mean()
    vol_filled = vol.fillna(vol.median() if not np.isnan(vol.median()) else 1.0)
    return (tp * vol_filled).cumsum() / vol_filled.cumsum()


def _detect_rsi_divergences(df: pd.DataFrame, rsi: pd.Series, lookback: int = 80) -> List[Dict[str, Any]]:
    sub = df.tail(lookback).reset_index(drop=True)
    r = rsi.tail(lookback).reset_index(drop=True)
    n = len(sub)
    if n < 15:
        return []
    swing_lows = [i for i in range(2, n - 2) if sub["low"].iloc[i] <= sub["low"].iloc[i - 1] and sub["low"].iloc[i] <= sub["low"].iloc[i + 1] and sub["low"].iloc[i] <= sub["low"].iloc[i - 2] and sub["low"].iloc[i] <= sub["low"].iloc[i + 2]]
    swing_highs = [i for i in range(2, n - 2) if sub["high"].iloc[i] >= sub["high"].iloc[i - 1] and sub["high"].iloc[i] >= sub["high"].iloc[i + 1] and sub["high"].iloc[i] >= sub["high"].iloc[i - 2] and sub["high"].iloc[i] >= sub["high"].iloc[i + 2]]

    divs: List[Dict[str, Any]] = []
    if len(swing_lows) >= 2:
        i1, i2 = swing_lows[-2], swing_lows[-1]
        p1, p2 = float(sub["low"].iloc[i1]), float(sub["low"].iloc[i2])
        r1, r2 = float(r.iloc[i1]), float(r.iloc[i2])
        if p2 < p1 and r2 > r1 + 2.0:
            divs.append({
                "type": "Regular Bullish Divergence",
                "bias": "BULLISH",
                "price_swing": f"{p1:.2f} -> {p2:.2f} (Lower Low)",
                "rsi_swing": f"{r1:.1f} -> {r2:.1f} (Higher Low)",
                "time": int(sub["time"].iloc[i2]),
            })
        elif p2 > p1 and r2 < r1 - 2.0:
            divs.append({
                "type": "Hidden Bullish Divergence",
                "bias": "BULLISH",
                "price_swing": f"{p1:.2f} -> {p2:.2f} (Higher Low)",
                "rsi_swing": f"{r1:.1f} -> {r2:.1f} (Lower Low)",
                "time": int(sub["time"].iloc[i2]),
            })
    if len(swing_highs) >= 2:
        i1, i2 = swing_highs[-2], swing_highs[-1]
        p1, p2 = float(sub["high"].iloc[i1]), float(sub["high"].iloc[i2])
        r1, r2 = float(r.iloc[i1]), float(r.iloc[i2])
        if p2 > p1 and r2 < r1 - 2.0:
            divs.append({
                "type": "Regular Bearish Divergence",
                "bias": "BEARISH",
                "price_swing": f"{p1:.2f} -> {p2:.2f} (Higher High)",
                "rsi_swing": f"{r1:.1f} -> {r2:.1f} (Lower High)",
                "time": int(sub["time"].iloc[i2]),
            })
        elif p2 < p1 and r2 > r1 + 2.0:
            divs.append({
                "type": "Hidden Bearish Divergence",
                "bias": "BEARISH",
                "price_swing": f"{p1:.2f} -> {p2:.2f} (Lower High)",
                "rsi_swing": f"{r1:.1f} -> {r2:.1f} (Higher High)",
                "time": int(sub["time"].iloc[i2]),
            })
    return divs


def _detect_support_resistance(df: pd.DataFrame, atr_val: float) -> Dict[str, List[Dict[str, Any]]]:
    n = len(df)
    if n < 10:
        return {"supports": [], "resistances": []}
    last_close = float(df["close"].iloc[-1])
    pivots: List[float] = []
    for i in range(2, n - 2):
        if df["high"].iloc[i] >= max(df["high"].iloc[i - 2:i + 3]):
            pivots.append(float(df["high"].iloc[i]))
        if df["low"].iloc[i] <= min(df["low"].iloc[i - 2:i + 3]):
            pivots.append(float(df["low"].iloc[i]))

    tol = max(atr_val * 0.45, last_close * 0.0012)
    clusters: List[Dict[str, Any]] = []
    for lv in sorted(pivots):
        placed = False
        for c in clusters:
            if abs(lv - c["price"]) <= tol:
                c["touches"] += 1
                c["price"] = (c["price"] * (c["touches"] - 1) + lv) / c["touches"]
                placed = True
                break
        if not placed:
            clusters.append({"price": lv, "touches": 1})

    supports = sorted(
        [
            {"price": round(c["price"], 2), "touches": c["touches"], "distance_usd": round(last_close - c["price"], 2)}
            for c in clusters
            if c["price"] < last_close
        ],
        key=lambda x: x["distance_usd"],
    )[:5]
    resistances = sorted(
        [
            {"price": round(c["price"], 2), "touches": c["touches"], "distance_usd": round(c["price"] - last_close, 2)}
            for c in clusters
            if c["price"] > last_close
        ],
        key=lambda x: x["distance_usd"],
    )[:5]
    return {"supports": supports, "resistances": resistances}


def _detect_chart_patterns(df: pd.DataFrame, atr_val: float) -> List[Dict[str, Any]]:
    patterns: List[Dict[str, Any]] = []
    if len(df) < 25:
        return patterns
    last = df.iloc[-1]
    prev = df.iloc[-2]
    body_last = abs(last["close"] - last["open"])
    body_prev = abs(prev["close"] - prev["open"])

    # Candlestick patterns on latest completed/active bars
    if last["close"] > last["open"] and prev["close"] < prev["open"] and last["close"] >= prev["open"] and last["open"] <= prev["close"] and body_last > body_prev:
        patterns.append({"name": "Bullish Engulfing", "bias": "BULLISH", "confidence": 72, "detail": f"Close {last['close']:.2f} engulfed prior bearish body"})
    elif last["close"] < last["open"] and prev["close"] > prev["open"] and last["open"] >= prev["close"] and last["close"] <= prev["open"] and body_last > body_prev:
        patterns.append({"name": "Bearish Engulfing", "bias": "BEARISH", "confidence": 72, "detail": f"Close {last['close']:.2f} engulfed prior bullish body"})

    if last["high"] < prev["high"] and last["low"] > prev["low"]:
        patterns.append({"name": "Inside Bar Compression", "bias": "NEUTRAL", "confidence": 65, "detail": f"Range compressed within {prev['low']:.2f}–{prev['high']:.2f}"})

    # Structural patterns over last 50 bars
    win = df.tail(50).reset_index(drop=True)
    hi_idx = int(win["high"].idxmax())
    lo_idx = int(win["low"].idxmin())
    tol = max(atr_val * 0.5, float(last["close"]) * 0.0015)

    # Double Top / Double Bottom check
    left_highs = win["high"].iloc[: max(hi_idx - 4, 1)]
    right_highs = win["high"].iloc[min(hi_idx + 5, len(win)):]
    if len(right_highs) >= 3 and abs(float(right_highs.max()) - float(win["high"].iloc[hi_idx])) <= tol:
        patterns.append({"name": "Double Top Resistance", "bias": "BEARISH", "confidence": 68, "detail": f"Dual peak near {float(win['high'].iloc[hi_idx]):.2f}"})
    right_lows = win["low"].iloc[min(lo_idx + 5, len(win)):]
    if len(right_lows) >= 3 and abs(float(right_lows.min()) - float(win["low"].iloc[lo_idx])) <= tol:
        patterns.append({"name": "Double Bottom Support", "bias": "BULLISH", "confidence": 68, "detail": f"Dual trough near {float(win['low'].iloc[lo_idx]):.2f}"})

    # Ascending / Descending Triangle check (last 20 bars)
    w20 = df.tail(20)
    highs_slope = np.polyfit(np.arange(len(w20)), w20["high"].values, 1)[0]
    lows_slope = np.polyfit(np.arange(len(w20)), w20["low"].values, 1)[0]
    if abs(highs_slope) < atr_val * 0.06 and lows_slope > atr_val * 0.08:
        patterns.append({"name": "Ascending Triangle", "bias": "BULLISH", "confidence": 70, "detail": f"Flat resistance near {float(w20['high'].max()):.2f} with rising lows"})
    elif abs(lows_slope) < atr_val * 0.06 and highs_slope < -atr_val * 0.08:
        patterns.append({"name": "Descending Triangle", "bias": "BEARISH", "confidence": 70, "detail": f"Flat support near {float(w20['low'].min()):.2f} with lower highs"})

    if not patterns:
        patterns.append({"name": "No Dominant Classical Pattern", "bias": "NEUTRAL", "confidence": 50, "detail": "Price action is transitioning without a high-symmetry classical pattern."})
    return patterns


def compute_technical_analysis(candles: List[Candle]) -> Dict[str, Any]:
    """Return full indicator series (for Lightweight Charts) and structured technical summary."""
    df = candles_to_df(candles)
    if len(df) < 10:
        return {"available": False, "error": "Insufficient historical candles for technical analysis."}

    close = df["close"]
    ema9 = _ema(close, 9)
    ema20 = _ema(close, 20)
    ema50 = _ema(close, 50)
    ema200 = _ema(close, 200)
    sma20 = close.rolling(20, min_periods=1).mean()
    sma50 = close.rolling(50, min_periods=1).mean()
    sma200 = close.rolling(200, min_periods=1).mean()

    rsi14 = _rsi(close, 14)
    macd_line = _ema(close, 12) - _ema(close, 26)
    macd_sig = _ema(macd_line, 9)
    macd_hist = macd_line - macd_sig

    bb_mid = sma20
    bb_std = close.rolling(20, min_periods=1).std().fillna(0.0)
    bb_upper = bb_mid + 2.0 * bb_std
    bb_lower = bb_mid - 2.0 * bb_std
    bb_width_pct = ((bb_upper - bb_lower) / bb_mid.replace(0.0, np.nan) * 100.0).fillna(0.0)

    vwap = _vwap(df)
    atr14 = _atr(df, 14)
    adx14 = _adx(df, 14)

    last_close = float(close.iloc[-1])
    last_atr = float(atr14.iloc[-1])
    last_rsi = float(rsi14.iloc[-1])
    last_adx = float(adx14.iloc[-1])

    # ATR Percentile over available lookback
    atr_pctile = float((atr14 <= last_atr).mean() * 100.0)

    # MACD crossover status
    macd_cross = "NEUTRAL"
    if len(macd_line) >= 2:
        if macd_line.iloc[-2] <= macd_sig.iloc[-2] and macd_line.iloc[-1] > macd_sig.iloc[-1]:
            macd_cross = "BULLISH CROSSOVER"
        elif macd_line.iloc[-2] >= macd_sig.iloc[-2] and macd_line.iloc[-1] < macd_sig.iloc[-1]:
            macd_cross = "BEARISH CROSSOVER"
        elif macd_line.iloc[-1] > macd_sig.iloc[-1]:
            macd_cross = "BULLISH MOMENTUM"
        else:
            macd_cross = "BEARISH MOMENTUM"

    # Fibonacci levels from last 100 bars swing high/low
    fib_win = df.tail(min(100, len(df)))
    sh = float(fib_win["high"].max())
    sl = float(fib_win["low"].min())
    rng = max(sh - sl, 0.01)
    sh_idx = int(fib_win["high"].idxmax())
    sl_idx = int(fib_win["low"].idxmin())
    uptrend_fib = sh_idx > sl_idx
    fib_ratios = [0.0, 0.236, 0.382, 0.5, 0.618, 0.786, 1.0, 1.272, 1.618]
    fib_levels = []
    for r in fib_ratios:
        px = (sh - rng * r) if uptrend_fib else (sl + rng * r)
        fib_levels.append({
            "ratio": f"{r:.3f}",
            "label": f"Fib {r*100:.1f}%",
            "price": round(px, 2),
            "is_golden": r in (0.5, 0.618, 0.786),
        })

    ma_matrix = []
    for name, val in [
        ("EMA 9", float(ema9.iloc[-1])),
        ("EMA 20", float(ema20.iloc[-1])),
        ("SMA 20", float(sma20.iloc[-1])),
        ("EMA 50", float(ema50.iloc[-1])),
        ("SMA 50", float(sma50.iloc[-1])),
        ("EMA 200", float(ema200.iloc[-1])),
        ("SMA 200", float(sma200.iloc[-1])),
        ("VWAP", float(vwap.iloc[-1])),
    ]:
        signal = "BULLISH" if last_close > val else "BEARISH"
        ma_matrix.append({
            "name": name,
            "value": round(val, 2),
            "distance_usd": round(last_close - val, 2),
            "signal": signal,
        })

    bull_ma = sum(1 for m in ma_matrix if m["signal"] == "BULLISH")
    sr = _detect_support_resistance(df, last_atr)
    divs = _detect_rsi_divergences(df, rsi14)
    patterns = _detect_chart_patterns(df, last_atr)

    def _pack_line(ser: pd.Series) -> List[Dict[str, Any]]:
        return [
            {"time": int(t), "value": round(float(v), 3)}
            for t, v in zip(df["time"], ser)
            if not np.isnan(v)
        ]

    return {
        "available": True,
        "summary": {
            "close": round(last_close, 2),
            "rsi_14": round(last_rsi, 2),
            "rsi_zone": "OVERBOUGHT" if last_rsi >= 70 else ("OVERSOLD" if last_rsi <= 30 else "NEUTRAL"),
            "macd_line": round(float(macd_line.iloc[-1]), 3),
            "macd_signal": round(float(macd_sig.iloc[-1]), 3),
            "macd_hist": round(float(macd_hist.iloc[-1]), 3),
            "macd_status": macd_cross,
            "atr_14": round(last_atr, 2),
            "atr_pct": round((last_atr / last_close) * 100.0, 3),
            "atr_percentile": round(atr_pctile, 1),
            "adx_14": round(last_adx, 2),
            "trend_strength": "STRONG TREND" if last_adx >= 25 else ("MODERATE" if last_adx >= 18 else "RANGING / WEAK"),
            "bb_upper": round(float(bb_upper.iloc[-1]), 2),
            "bb_mid": round(float(bb_mid.iloc[-1]), 2),
            "bb_lower": round(float(bb_lower.iloc[-1]), 2),
            "bb_width_pct": round(float(bb_width_pct.iloc[-1]), 3),
            "vwap": round(float(vwap.iloc[-1]), 2),
            "ma_bullish_count": bull_ma,
            "ma_total_count": len(ma_matrix),
            "ema_alignment": (
                "BULLISH STACK (20 > 50 > 200)"
                if (ema20.iloc[-1] > ema50.iloc[-1] > ema200.iloc[-1])
                else (
                    "BEARISH STACK (20 < 50 < 200)"
                    if (ema20.iloc[-1] < ema50.iloc[-1] < ema200.iloc[-1])
                    else "MIXED / TRANSITION"
                )
            ),
        },
        "ma_matrix": ma_matrix,
        "rsi_divergences": divs,
        "fibonacci": {
            "swing_high": round(sh, 2),
            "swing_low": round(sl, 2),
            "direction": "UPTREND RETRACEMENT" if uptrend_fib else "DOWNTREND RETRACEMENT",
            "levels": fib_levels,
        },
        "support_resistance": sr,
        "patterns": patterns,
        "series": {
            "ema20": _pack_line(ema20),
            "ema50": _pack_line(ema50),
            "ema200": _pack_line(ema200),
            "vwap": _pack_line(vwap),
            "bb_upper": _pack_line(bb_upper),
            "bb_lower": _pack_line(bb_lower),
            "rsi": _pack_line(rsi14),
            "macd": _pack_line(macd_line),
            "macd_signal": _pack_line(macd_sig),
            "macd_hist": _pack_line(macd_hist),
        },
    }
