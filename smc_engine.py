"""Institutional Smart Money Concepts (SMC) & Liquidity Engine for XAUUSD.

Detects:
  - Market Structure: Break of Structure (BOS) & Change of Character (CHoCH)
  - Order Blocks (Bullish & Bearish institutional displacement origins)
  - Fair Value Gaps (3-candle imbalances + mitigation tracking)
  - Liquidity Sweeps (Stop hunts above equal/prior highs & below equal/prior lows)
  - Dealing Range: Premium (>50%), Equilibrium (50%), Discount (<50%)
"""
from __future__ import annotations

from typing import Any, Dict, List
import numpy as np

from backend.models import Candle
from backend.technical_engine import candles_to_df


def compute_smc_analysis(candles: List[Candle]) -> Dict[str, Any]:
    df = candles_to_df(candles)
    n = len(df)
    if n < 20:
        return {"available": False, "error": "Insufficient candles for Smart Money analysis."}

    highs = df["high"].values
    lows = df["low"].values
    opens = df["open"].values
    closes = df["close"].values
    times = df["time"].values
    last_close = float(closes[-1])

    # ATR proxy for displacement threshold
    tr = np.maximum(highs[1:] - lows[1:], np.maximum(np.abs(highs[1:] - closes[:-1]), np.abs(lows[1:] - closes[:-1])))
    atr = float(np.mean(tr[-14:])) if len(tr) >= 14 else float(np.mean(tr))
    atr = max(atr, 0.5)

    # 1. Swing High / Swing Low fractals (left=3, right=3)
    swings: List[Dict[str, Any]] = []
    for i in range(3, n - 3):
        if highs[i] == np.max(highs[i - 3:i + 4]):
            swings.append({"idx": i, "time": int(times[i]), "type": "HIGH", "price": round(float(highs[i]), 2)})
        if lows[i] == np.min(lows[i - 3:i + 4]):
            swings.append({"idx": i, "time": int(times[i]), "type": "LOW", "price": round(float(lows[i]), 2)})

    # 2. BOS & CHoCH detection
    structure_events: List[Dict[str, Any]] = []
    last_sh = None
    last_sl = None
    trend_bias = "NEUTRAL"

    for i in range(6, n):
        # Update latest confirmed swing before bar i
        for sw in swings:
            if sw["idx"] == i - 3:
                if sw["type"] == "HIGH":
                    last_sh = sw
                else:
                    last_sl = sw

        if last_sh and closes[i] > last_sh["price"]:
            ev_type = "CHoCH" if trend_bias == "BEARISH" else "BOS"
            structure_events.append({
                "event": ev_type,
                "direction": "BULLISH",
                "level": last_sh["price"],
                "close": round(float(closes[i]), 2),
                "time": int(times[i]),
            })
            trend_bias = "BULLISH"
            last_sh = None
        elif last_sl and closes[i] < last_sl["price"]:
            ev_type = "CHoCH" if trend_bias == "BULLISH" else "BOS"
            structure_events.append({
                "event": ev_type,
                "direction": "BEARISH",
                "level": last_sl["price"],
                "close": round(float(closes[i]), 2),
                "time": int(times[i]),
            })
            trend_bias = "BEARISH"
            last_sl = None

    # 3. Fair Value Gaps (FVG) — 3-candle imbalance
    fvgs: List[Dict[str, Any]] = []
    for i in range(2, n):
        # Bullish FVG: Low[i] > High[i-2]
        if lows[i] > highs[i - 2] and (lows[i] - highs[i - 2]) >= atr * 0.20:
            gap_low = round(float(highs[i - 2]), 2)
            gap_high = round(float(lows[i]), 2)
            mitigated = bool(np.any(lows[i + 1:] <= gap_low)) if i + 1 < n else False
            fvgs.append({
                "direction": "BULLISH FVG",
                "zone_low": gap_low,
                "zone_high": gap_high,
                "size_usd": round(gap_high - gap_low, 2),
                "mitigated": mitigated,
                "status": "MITIGATED" if mitigated else "UNMITIGATED",
                "time": int(times[i]),
            })
        # Bearish FVG: High[i] < Low[i-2]
        elif highs[i] < lows[i - 2] and (lows[i - 2] - highs[i]) >= atr * 0.20:
            gap_low = round(float(highs[i]), 2)
            gap_high = round(float(lows[i - 2]), 2)
            mitigated = bool(np.any(highs[i + 1:] >= gap_high)) if i + 1 < n else False
            fvgs.append({
                "direction": "BEARISH FVG",
                "zone_low": gap_low,
                "zone_high": gap_high,
                "size_usd": round(gap_high - gap_low, 2),
                "mitigated": mitigated,
                "status": "MITIGATED" if mitigated else "UNMITIGATED",
                "time": int(times[i]),
            })

    # 4. Order Blocks — Last opposing candle before strong displacement (> 1.4 * ATR)
    order_blocks: List[Dict[str, Any]] = []
    for i in range(1, n - 1):
        disp = closes[i + 1] - opens[i + 1]
        if disp > atr * 1.35 and closes[i] < opens[i]:
            ob_low, ob_high = round(float(lows[i]), 2), round(float(highs[i]), 2)
            mitigated = bool(np.any(lows[i + 2:] <= ob_high)) if i + 2 < n else False
            order_blocks.append({
                "direction": "BULLISH OB",
                "zone_low": ob_low,
                "zone_high": ob_high,
                "displacement_usd": round(float(disp), 2),
                "status": "TESTED" if mitigated else "FRESH",
                "time": int(times[i]),
            })
        elif disp < -atr * 1.35 and closes[i] > opens[i]:
            ob_low, ob_high = round(float(lows[i]), 2), round(float(highs[i]), 2)
            mitigated = bool(np.any(highs[i + 2:] >= ob_low)) if i + 2 < n else False
            order_blocks.append({
                "direction": "BEARISH OB",
                "zone_low": ob_low,
                "zone_high": ob_high,
                "displacement_usd": round(abs(float(disp)), 2),
                "status": "TESTED" if mitigated else "FRESH",
                "time": int(times[i]),
            })

    # 5. Liquidity Sweeps (Stop Hunts: wick pierces prior 15-bar high/low, closes back inside)
    sweeps: List[Dict[str, Any]] = []
    for i in range(15, n):
        prior_hi = float(np.max(highs[i - 15:i]))
        prior_lo = float(np.min(lows[i - 15:i]))
        if highs[i] > prior_hi and closes[i] < prior_hi:
            sweeps.append({
                "type": "Buy-Side Liquidity Sweep (BSL)",
                "bias": "BEARISH REVERSAL RISK",
                "swept_level": round(prior_hi, 2),
                "wick_extreme": round(float(highs[i]), 2),
                "close": round(float(closes[i]), 2),
                "time": int(times[i]),
            })
        elif lows[i] < prior_lo and closes[i] > prior_lo:
            sweeps.append({
                "type": "Sell-Side Liquidity Sweep (SSL)",
                "bias": "BULLISH REVERSAL RISK",
                "swept_level": round(prior_lo, 2),
                "wick_extreme": round(float(lows[i]), 2),
                "close": round(float(closes[i]), 2),
                "time": int(times[i]),
            })

    # 6. Dealing Range: Premium / Equilibrium / Discount (last 80 bars)
    win_hi = round(float(np.max(highs[-80:])), 2)
    win_lo = round(float(np.min(lows[-80:])), 2)
    eq = round((win_hi + win_lo) / 2.0, 2)
    pct_in_range = round(((last_close - win_lo) / max(win_hi - win_lo, 0.01)) * 100.0, 1)
    if pct_in_range > 55.0:
        zone_label = "PREMIUM ZONE (Sell-Side Value)"
    elif pct_in_range < 45.0:
        zone_label = "DISCOUNT ZONE (Buy-Side Value)"
    else:
        zone_label = "EQUILIBRIUM (Fair Value)"

    return {
        "available": True,
        "structure_bias": trend_bias,
        "dealing_range": {
            "range_high": win_hi,
            "equilibrium": eq,
            "range_low": win_lo,
            "current_price": round(last_close, 2),
            "position_pct": pct_in_range,
            "zone": zone_label,
            "ote_bullish_zone": [round(win_hi - (win_hi - win_lo) * 0.786, 2), round(win_hi - (win_hi - win_lo) * 0.618, 2)],
            "ote_bearish_zone": [round(win_lo + (win_hi - win_lo) * 0.618, 2), round(win_lo + (win_hi - win_lo) * 0.786, 2)],
        },
        "structure_events": structure_events[-10:][::-1],
        "order_blocks": order_blocks[-8:][::-1],
        "fair_value_gaps": [f for f in fvgs if not f["mitigated"]][-8:][::-1] or fvgs[-6:][::-1],
        "liquidity_sweeps": sweeps[-8:][::-1],
    }
