"""Institutional XAUUSD Risk Management & Position Sizing Engine.

Contract standard:
  - 1.00 Standard Lot XAUUSD = 100 troy ounces
  - $1.00 price move on 1.00 lot = $100.00 P&L
  - 1 pip ($0.10 move) on 1.00 lot = $10.00
"""
from __future__ import annotations

from typing import Any, Dict

from backend.models import RiskCalculationRequest

OZ_PER_LOT = 100.0


def calculate_risk_metrics(req: RiskCalculationRequest) -> Dict[str, Any]:
    sl_distance = abs(req.entry_price - req.stop_loss)
    if sl_distance < 0.01:
        return {"error": "Stop-loss must differ from entry price by at least $0.01."}

    side = "BUY" if req.entry_price > req.stop_loss else "SELL"
    risk_amount = req.account_balance * (req.risk_pct / 100.0)
    ounces = risk_amount / sl_distance
    standard_lots = ounces / OZ_PER_LOT
    notional_usd = ounces * req.entry_price
    margin_required = notional_usd / req.leverage
    margin_pct_of_equity = (margin_required / req.account_balance) * 100.0

    tp_distance = None
    rr_ratio = None
    potential_profit = None
    breakeven_win_rate = None

    if req.take_profit is not None:
        if side == "BUY" and req.take_profit > req.entry_price:
            tp_distance = req.take_profit - req.entry_price
        elif side == "SELL" and req.take_profit < req.entry_price:
            tp_distance = req.entry_price - req.take_profit
        if tp_distance and tp_distance > 0:
            rr_ratio = tp_distance / sl_distance
            potential_profit = ounces * tp_distance
            breakeven_win_rate = (1.0 / (1.0 + rr_ratio)) * 100.0

    # Daily loss & drawdown guards
    daily_loss_limit_usd = req.account_balance * (req.daily_loss_limit_pct / 100.0)
    daily_loss_used_usd = max(0.0, -req.current_daily_pnl)
    daily_loss_remaining_usd = max(0.0, daily_loss_limit_usd - daily_loss_used_usd)
    daily_loss_breached = (daily_loss_used_usd + risk_amount) > daily_loss_limit_usd

    dd_remaining_pct = max(0.0, req.max_drawdown_limit_pct - req.current_drawdown_pct)
    dd_breached = req.current_drawdown_pct >= req.max_drawdown_limit_pct

    warnings = []
    if req.risk_pct > 2.0:
        warnings.append(f"Risk per trade ({req.risk_pct:.2f}%) exceeds institutional 2.0% ceiling.")
    if rr_ratio is not None and rr_ratio < 1.5:
        warnings.append(f"Risk/Reward ({rr_ratio:.2f}R) is below 1.5R institutional minimum.")
    if daily_loss_breached:
        warnings.append("This trade's risk would breach your Daily Loss Limit.")
    if dd_breached:
        warnings.append("Account Max Drawdown limit reached — trading should be halted.")
    if margin_pct_of_equity > 30.0:
        warnings.append(f"Margin utilization ({margin_pct_of_equity:.1f}%) is elevated.")

    return {
        "side": side,
        "entry_price": round(req.entry_price, 2),
        "stop_loss": round(req.stop_loss, 2),
        "take_profit": round(req.take_profit, 2) if req.take_profit else None,
        "sl_distance_usd": round(sl_distance, 2),
        "sl_distance_pips": round(sl_distance * 10.0, 1),
        "tp_distance_usd": round(tp_distance, 2) if tp_distance else None,
        "risk_amount_usd": round(risk_amount, 2),
        "potential_profit_usd": round(potential_profit, 2) if potential_profit is not None else None,
        "rr_ratio": round(rr_ratio, 2) if rr_ratio is not None else None,
        "breakeven_win_rate_pct": round(breakeven_win_rate, 1) if breakeven_win_rate is not None else None,
        "position_lots": round(standard_lots, 2),
        "position_ounces": round(ounces, 2),
        "notional_exposure_usd": round(notional_usd, 2),
        "margin_required_usd": round(margin_required, 2),
        "margin_utilization_pct": round(margin_pct_of_equity, 2),
        "daily_loss_limit_usd": round(daily_loss_limit_usd, 2),
        "daily_loss_remaining_usd": round(daily_loss_remaining_usd, 2),
        "daily_loss_breached": daily_loss_breached,
        "max_drawdown_limit_pct": req.max_drawdown_limit_pct,
        "drawdown_remaining_pct": round(dd_remaining_pct, 2),
        "drawdown_breached": dd_breached,
        "approved": len([w for w in warnings if "breach" in w.lower() or "halted" in w.lower()]) == 0,
        "warnings": warnings,
    }
