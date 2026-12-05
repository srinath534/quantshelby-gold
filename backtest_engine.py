"""Institutional XAUUSD Strategy Lab & Historical Backtesting Engine.

Features:
  - 5 XAUUSD strategies: EMA+ADX Trend, SMC OB/FVG Pullback, RSI Mean-Reversion,
    VWAP Breakout, Bollinger Squeeze
  - Realistic transaction costs: Spread ($), Slippage ($), Commission ($/lot)
  - Strict In-Sample (IS) vs Out-of-Sample (OOS) validation split
  - Institutional metrics: Win Rate, Profit Factor, Expectancy ($/trade),
    Max Drawdown %, Sharpe Ratio, Avg R:R, Equity Curve, Drawdown Curve, Trade Ledger
  - Multi-strategy benchmark comparison on the exact same historical candle dataset
"""
from __future__ import annotations

import math
from typing import Any, Dict, List

import numpy as np
import pandas as pd

from backend.models import BacktestRequest, Candle, model_update
from backend.technical_engine import _adx, _atr, _ema, _rsi, _vwap, candles_to_df

OZ_PER_LOT = 100.0


def _compute_metrics(trades: List[Dict[str, Any]], initial_capital: float) -> Dict[str, Any]:
    if not trades:
        return {
            "total_trades": 0,
            "win_rate_pct": 0.0,
            "profit_factor": 0.0,
            "expectancy_usd": 0.0,
            "net_pnl_usd": 0.0,
            "return_pct": 0.0,
            "max_drawdown_pct": 0.0,
            "sharpe_ratio": 0.0,
            "avg_rr": 0.0,
        }
    pnls = np.array([t["net_pnl"] for t in trades], dtype=float)
    wins = pnls[pnls > 0]
    losses = pnls[pnls <= 0]
    win_rate = (len(wins) / len(pnls)) * 100.0
    gross_profit = float(wins.sum()) if len(wins) else 0.0
    gross_loss = abs(float(losses.sum())) if len(losses) else 0.0
    pf = (gross_profit / gross_loss) if gross_loss > 0 else (99.0 if gross_profit > 0 else 0.0)
    expectancy = float(pnls.mean())
    net_pnl = float(pnls.sum())

    eq = initial_capital + np.cumsum(pnls)
    peak = np.maximum.accumulate(np.insert(eq, 0, initial_capital))[1:]
    dd = ((peak - eq) / np.maximum(peak, 1.0)) * 100.0
    max_dd = float(dd.max()) if len(dd) else 0.0

    rets = pnls / initial_capital
    sharpe = float((rets.mean() / rets.std()) * math.sqrt(min(len(rets), 252))) if len(rets) > 1 and rets.std() > 0 else 0.0
    avg_win = float(wins.mean()) if len(wins) else 0.0
    avg_loss = abs(float(losses.mean())) if len(losses) else 1.0
    avg_rr = avg_win / avg_loss if avg_loss > 0 else 0.0

    return {
        "total_trades": len(trades),
        "win_rate_pct": round(win_rate, 2),
        "profit_factor": round(min(pf, 99.0), 2),
        "expectancy_usd": round(expectancy, 2),
        "net_pnl_usd": round(net_pnl, 2),
        "return_pct": round((net_pnl / initial_capital) * 100.0, 2),
        "max_drawdown_pct": round(max_dd, 2),
        "sharpe_ratio": round(sharpe, 2),
        "avg_rr": round(avg_rr, 2),
    }


def _generate_signals(df: pd.DataFrame, req: BacktestRequest) -> np.ndarray:
    """Return array of +1 (BUY), -1 (SELL), 0 (HOLD) evaluated strictly on closed bar i (no lookahead)."""
    n = len(df)
    sig = np.zeros(n, dtype=int)
    close = df["close"]
    ema_f = _ema(close, req.fast_ema)
    ema_s = _ema(close, req.slow_ema)
    rsi = _rsi(close, 14)
    adx = _adx(df, 14)
    vwap = _vwap(df)
    atr = _atr(df, 14)

    bb_mid = close.rolling(20, min_periods=1).mean()
    bb_std = close.rolling(20, min_periods=1).std().fillna(0.0)
    bb_up = bb_mid + 2.0 * bb_std
    bb_lo = bb_mid - 2.0 * bb_std
    bb_width = (bb_up - bb_lo) / bb_mid.replace(0.0, np.nan)

    for i in range(max(req.slow_ema, 25), n - 1):
        if req.strategy == "ema_adx_trend":
            if ema_f.iloc[i - 1] <= ema_s.iloc[i - 1] and ema_f.iloc[i] > ema_s.iloc[i] and adx.iloc[i] >= 18:
                sig[i] = 1
            elif ema_f.iloc[i - 1] >= ema_s.iloc[i - 1] and ema_f.iloc[i] < ema_s.iloc[i] and adx.iloc[i] >= 18:
                sig[i] = -1

        elif req.strategy == "smc_ob_fvg":
            # Bullish FVG / displacement pullback into discount
            bull_fvg = df["low"].iloc[i - 1] > df["high"].iloc[i - 3]
            bear_fvg = df["high"].iloc[i - 1] < df["low"].iloc[i - 3]
            if bull_fvg and close.iloc[i] > ema_s.iloc[i] and df["low"].iloc[i] <= df["low"].iloc[i - 1]:
                sig[i] = 1
            elif bear_fvg and close.iloc[i] < ema_s.iloc[i] and df["high"].iloc[i] >= df["high"].iloc[i - 1]:
                sig[i] = -1

        elif req.strategy == "rsi_divergence_reversion":
            if rsi.iloc[i - 1] < 32 and rsi.iloc[i] > rsi.iloc[i - 1] and close.iloc[i] > df["open"].iloc[i]:
                sig[i] = 1
            elif rsi.iloc[i - 1] > 68 and rsi.iloc[i] < rsi.iloc[i - 1] and close.iloc[i] < df["open"].iloc[i]:
                sig[i] = -1

        elif req.strategy == "vwap_breakout":
            prev_hi = float(df["high"].iloc[i - 10:i].max())
            prev_lo = float(df["low"].iloc[i - 10:i].min())
            if close.iloc[i] > prev_hi and close.iloc[i] > vwap.iloc[i] and atr.iloc[i] > 0:
                sig[i] = 1
            elif close.iloc[i] < prev_lo and close.iloc[i] < vwap.iloc[i] and atr.iloc[i] > 0:
                sig[i] = -1

        elif req.strategy == "bollinger_squeeze":
            w_med = float(bb_width.iloc[max(0, i - 25):i].median() or 0.01)
            if bb_width.iloc[i - 1] < w_med * 0.85:
                if close.iloc[i] > bb_up.iloc[i]:
                    sig[i] = 1
                elif close.iloc[i] < bb_lo.iloc[i]:
                    sig[i] = -1

    return sig


def run_backtest(candles: List[Candle], req: BacktestRequest) -> Dict[str, Any]:
    df = candles_to_df(candles)
    if len(df) < 60:
        return {"available": False, "error": "At least 60 historical candles are required for IS/OOS backtesting."}

    atr = _atr(df, 14).values
    signals = _generate_signals(df, req)
    split_idx = int(len(df) * (1.0 - req.oos_split))

    equity = req.initial_capital
    peak_eq = equity
    equity_curve: List[Dict[str, Any]] = []
    drawdown_curve: List[Dict[str, Any]] = []
    trades: List[Dict[str, Any]] = []

    i = 0
    n = len(df)
    total_cost_px = req.spread_usd + (2.0 * req.slippage_usd)

    while i < n - 2:
        t_sec = int(df["time"].iloc[i])
        peak_eq = max(peak_eq, equity)
        dd_pct = ((peak_eq - equity) / max(peak_eq, 1.0)) * 100.0
        equity_curve.append({"time": t_sec, "value": round(equity, 2)})
        drawdown_curve.append({"time": t_sec, "value": round(-dd_pct, 2)})

        s = int(signals[i])
        if s == 0 or atr[i] <= 0:
            i += 1
            continue

        # Execute on next bar open to prevent lookahead bias
        entry_bar = i + 1
        raw_entry = float(df["open"].iloc[entry_bar])
        entry_px = raw_entry + (req.spread_usd / 2.0 + req.slippage_usd) * s
        sl_dist = max(float(atr[i]) * req.atr_sl_mult, 1.5)
        tp_dist = max(float(atr[i]) * req.atr_tp_mult, 2.5)
        sl_px = entry_px - sl_dist * s
        tp_px = entry_px + tp_dist * s

        risk_usd = equity * (req.risk_per_trade_pct / 100.0)
        ounces = max(1.0, risk_usd / sl_dist)
        lots = ounces / OZ_PER_LOT
        commission = lots * req.commission_per_lot

        exit_px = float(df["close"].iloc[-1])
        exit_bar = n - 1
        exit_reason = "END_OF_DATA"

        for j in range(entry_bar, min(entry_bar + 48, n)):
            hi = float(df["high"].iloc[j])
            lo = float(df["low"].iloc[j])
            if s == 1:
                if lo <= sl_px:
                    exit_px = sl_px - req.slippage_usd
                    exit_bar = j
                    exit_reason = "STOP_LOSS"
                    break
                if hi >= tp_px:
                    exit_px = tp_px - req.slippage_usd
                    exit_bar = j
                    exit_reason = "TAKE_PROFIT"
                    break
            else:
                if hi >= sl_px:
                    exit_px = sl_px + req.slippage_usd
                    exit_bar = j
                    exit_reason = "STOP_LOSS"
                    break
                if lo <= tp_px:
                    exit_px = tp_px + req.slippage_usd
                    exit_bar = j
                    exit_reason = "TAKE_PROFIT"
                    break
        else:
            exit_bar = min(entry_bar + 48, n - 1)
            exit_px = float(df["close"].iloc[exit_bar])
            exit_reason = "TIME_EXIT"

        gross_pnl = (exit_px - entry_px) * s * ounces
        net_pnl = gross_pnl - commission
        for k in range(entry_bar, exit_bar + 1):
            tk = int(df["time"].iloc[k])
            eq_k = equity + (net_pnl if k == exit_bar else 0.0)
            peak_eq = max(peak_eq, eq_k)
            dd_k = ((peak_eq - eq_k) / max(peak_eq, 1.0)) * 100.0
            equity_curve.append({"time": tk, "value": round(eq_k, 2)})
            drawdown_curve.append({"time": tk, "value": round(-dd_k, 2)})
        equity += net_pnl
        trades.append({
            "segment": "OOS" if entry_bar >= split_idx else "IS",
            "side": "BUY" if s == 1 else "SELL",
            "entry_time": int(df["time"].iloc[entry_bar]),
            "exit_time": int(df["time"].iloc[exit_bar]),
            "entry_price": round(entry_px, 2),
            "exit_price": round(exit_px, 2),
            "lots": round(lots, 2),
            "gross_pnl": round(gross_pnl, 2),
            "costs_usd": round(commission + total_cost_px * ounces, 2),
            "net_pnl": round(net_pnl, 2),
            "exit_reason": exit_reason,
        })
        i = exit_bar + 1

    is_trades = [t for t in trades if t["segment"] == "IS"]
    oos_trades = [t for t in trades if t["segment"] == "OOS"]

    return {
        "available": True,
        "strategy": req.strategy,
        "timeframe": req.timeframe,
        "bars_tested": len(df),
        "split_bar_index": split_idx,
        "costs_applied": {
            "spread_usd": req.spread_usd,
            "slippage_usd": req.slippage_usd,
            "commission_per_lot": req.commission_per_lot,
        },
        "overall": _compute_metrics(trades, req.initial_capital),
        "in_sample": _compute_metrics(is_trades, req.initial_capital),
        "out_of_sample": _compute_metrics(oos_trades, req.initial_capital),
        "equity_curve": equity_curve,
        "drawdown_curve": drawdown_curve,
        "recent_trades": trades[-25:][::-1],
    }


def compare_all_strategies(candles: List[Candle], base_req: BacktestRequest) -> List[Dict[str, Any]]:
    labels = {
        "ema_adx_trend": "EMA Crossover + ADX Trend",
        "smc_ob_fvg": "SMC FVG + Trend Pullback",
        "rsi_divergence_reversion": "RSI Extreme Mean-Reversion",
        "vwap_breakout": "10-Bar Breakout + VWAP Filter",
        "bollinger_squeeze": "Bollinger Volatility Squeeze",
    }
    rows = []
    for key, name in labels.items():
        r = run_backtest(candles, model_update(base_req, {"strategy": key}))
        if r.get("available"):
            rows.append({
                "strategy_id": key,
                "name": name,
                "trades": r["overall"]["total_trades"],
                "win_rate_pct": r["overall"]["win_rate_pct"],
                "profit_factor": r["overall"]["profit_factor"],
                "expectancy_usd": r["overall"]["expectancy_usd"],
                "max_drawdown_pct": r["overall"]["max_drawdown_pct"],
                "return_pct": r["overall"]["return_pct"],
                "oos_return_pct": r["out_of_sample"]["return_pct"],
                "oos_profit_factor": r["out_of_sample"]["profit_factor"],
            })
    return sorted(rows, key=lambda x: x["profit_factor"], reverse=True)
