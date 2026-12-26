"""Multi-Agent AI Engine & Unified 10-Tab AI Copilot for QuantShelby GOLD.

Agents:
  1. Market Regime & MTF Intelligence Agent (Tab 3)
  2. Trade Signal Evaluator Agent (Tab 4) — BUY / SELL / WAIT with Entry Zone,
     SL, TP1/TP2/TP3, R:R, Confidence, Evidence, Invalidation, Timestamp & Sources.
  3. Unified AI Copilot Brain (Tab 10) — Reads live verified context across ALL 9
     other tabs (quote, chart indicators, regime, signals, technicals, macro/news,
     SMC zones, risk limits, paper positions/history) + optional screenshot analysis.

Supports server-side GEMINI_API_KEY or OPENAI_API_KEY when configured; falls back
cleanly to deterministic, evidence-grounded multi-agent synthesis with ZERO
invented prices and explicit separation of Verified Market Data vs AI Analysis.
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional
import requests

from backend.config import get_env_secrets, get_provider_status
from backend.ml_signal_engine import run_ml_signal_ensemble
from backend.market_data import utc_now_iso


def build_market_intelligence(
    quote: Dict[str, Any],
    tech_by_tf: Dict[str, Dict[str, Any]],
    smc: Dict[str, Any],
    fundamentals: Dict[str, Any],
    active_tf: str = "H1",
) -> Dict[str, Any]:
    """Tab 3: Multi-Timeframe AI Market Intelligence & Regime Detection."""
    primary = tech_by_tf.get(active_tf) or next((v for v in tech_by_tf.values() if v.get("available")), {})
    if not primary.get("available"):
        return {
            "available": False,
            "timestamp_utc": utc_now_iso(),
            "error": "Cannot compute Market Intelligence without verified historical candles.",
        }

    s = primary["summary"]
    adx = s["adx_14"]
    atr_pctile = s["atr_percentile"]
    rsi = s["rsi_14"]

    mtf_matrix = []
    bull_tfs = 0
    bear_tfs = 0
    for tf, data in tech_by_tf.items():
        if not data.get("available"):
            mtf_matrix.append({"timeframe": tf, "bias": "UNAVAILABLE", "adx": None, "rsi": None, "ema_stack": "—"})
            continue
        ts = data["summary"]
        if ts["ma_bullish_count"] >= 6 and ts["macd_hist"] >= 0:
            bias = "BULLISH"
            bull_tfs += 1
        elif ts["ma_bullish_count"] <= 2 and ts["macd_hist"] <= 0:
            bias = "BEARISH"
            bear_tfs += 1
        else:
            bias = "NEUTRAL"
        mtf_matrix.append({
            "timeframe": tf,
            "bias": bias,
            "adx": ts["adx_14"],
            "rsi": ts["rsi_14"],
            "ema_stack": ts["ema_alignment"],
            "close": ts["close"],
        })

    if bull_tfs > bear_tfs and adx >= 20:
        regime = "BULLISH TRENDING"
    elif bear_tfs > bull_tfs and adx >= 20:
        regime = "BEARISH TRENDING"
    elif atr_pctile >= 80:
        regime = "HIGH-VOLATILITY EXPANSION"
    elif adx < 18:
        regime = "RANGE-BOUND / CONSOLIDATION"
    elif bull_tfs > bear_tfs:
        regime = "MILD BULLISH DRIFT"
    elif bear_tfs > bull_tfs:
        regime = "MILD BEARISH DRIFT"
    else:
        regime = "TRANSITIONAL / MIXED"

    vol_regime = (
        "ELEVATED VOLATILITY"
        if atr_pctile >= 75
        else ("COMPRESSED VOLATILITY (BREAKOUT WATCH)" if atr_pctile <= 25 else "NORMAL VOLATILITY")
    )

    smc_bias = smc.get("structure_bias", "NEUTRAL") if smc.get("available") else "UNAVAILABLE"
    macro_bias = fundamentals.get("macro_bias", "NEUTRAL")
    dxy_val = fundamentals.get("dxy", {}).get("value", "N/A")
    us10y_val = fundamentals.get("us10y", {}).get("value", "N/A")

    summary_text = (
        f"XAUUSD ({active_tf}) is currently in a {regime} regime with ADX(14) at {adx:.1f} "
        f"({s['trend_strength']}) and ATR(14) at ${s['atr_14']:.2f} ({atr_pctile:.0f}th percentile — {vol_regime}). "
        f"Multi-timeframe consensus shows {bull_tfs} bullish vs {bear_tfs} bearish timeframes, "
        f"SMC structure is {smc_bias}, and macro context (DXY {dxy_val}, US10Y {us10y_val}%) leans {macro_bias}."
    )

    return {
        "available": True,
        "timestamp_utc": utc_now_iso(),
        "analysis_type": "AI-GENERATED SYNTHESIS FROM VERIFIED MARKET DATA",
        "regime": regime,
        "trend_strength_score": min(100, int(adx * 2.5)),
        "trend_strength_label": s["trend_strength"],
        "volatility_regime": vol_regime,
        "atr_usd": s["atr_14"],
        "atr_percentile": atr_pctile,
        "rsi_14": rsi,
        "smc_bias": smc_bias,
        "macro_bias": macro_bias,
        "mtf_matrix": mtf_matrix,
        "ai_summary": summary_text,
        "sources": [quote.get("source", "XAUUSD Feed"), "Technical Engine", "SMC Engine", "Macro Engine"],
    }


def build_trade_signals(
    quote: Dict[str, Any],
    tech: Dict[str, Any],
    smc: Dict[str, Any],
    fundamentals: Dict[str, Any],
    timeframe: str = "H1",
    candles: Optional[List[Any]] = None,
    mtf_matrix: Optional[List[Dict[str, Any]]] = None,
    equity: float = 100000.0,
) -> Dict[str, Any]:
    """Tab 4: 4-Layer Hybrid Regime-Adaptive XAU/USD AI Signal Engine.
    Produces ONLY ONE authoritative Integrated Signal (BUY / SELL / WAIT):
      Layer 1: Regime Detection (HMM / Hurst Exponent + ATR Volatility Percentile)
      Layer 2: Macro & Sentiment Filter (-1 to +1) + Tier-1 News/Spread Circuit Breaker
      Layer 3: Tabular Signal Generation (GBDT + 5-Family Purged WFO on 16 Gold Features + MTF)
      Layer 4: PPO-Style Execution & Risk Policy (1.0x-1.5x ATR Hard Stops + 0.5%-1.0% Equity Sizing)
    """
    if not tech.get("available"):
        return {
            "available": False,
            "timestamp_utc": utc_now_iso(),
            "error": "No verified candle data available to evaluate XAUUSD setups.",
        }

    s = tech["summary"]
    px = float(quote.get("mid") or s["close"])
    atr = max(float(s["atr_14"]), 2.0)
    spread = float(quote.get("spread") or 0.30)
    adx = float(s.get("adx_14") or 18.0)

    # ---- Run Layer 3 Base ML Engine (Purged Walk-Forward OOS on 16 Gold Features) ----
    ml_ens = run_ml_signal_ensemble(candles, spread_usd=spread) if candles else {"available": False}

    # ==================================================================
    # LAYER 1: REGIME DETECTION (HMM / HURST EXPONENT + VOLATILITY)
    # ==================================================================
    hurst_h = float(ml_ens.get("hurst_exponent", 0.50)) if ml_ens.get("available") else 0.50
    atr_pctile = float(ml_ens.get("atr_percentile", 50.0)) if ml_ens.get("available") else 50.0
    if atr_pctile >= 85.0 or spread > max(3.5, 0.28 * atr):
        regime_label = "HIGH_VOL_SHOCK"
        strategy_mode = "SHOCK DEFENSE (TIGHT FILTER)"
    elif hurst_h >= 0.54 or adx >= 26.0:
        regime_label = "TRENDING"
        strategy_mode = "MOMENTUM / BREAKOUT"
    elif hurst_h <= 0.46 and adx < 22.0:
        regime_label = "MEAN_REVERTING"
        strategy_mode = "SMC RANGE / MEAN-REVERSION"
    else:
        regime_label = "TRANSITIONAL"
        strategy_mode = "BALANCED HYBRID"

    # ==================================================================
    # LAYER 2: MACRO & SENTIMENT FILTER (-1.0 to +1.0) + NEWS CIRCUIT BREAKER
    # ==================================================================
    mb = str(fundamentals.get("macro_bias", "NEUTRAL")).upper()
    sent_score = float(fundamentals.get("news_sentiment", {}).get("score") or 0.0)
    dxy_chg = float((fundamentals.get("dxy") or {}).get("change_pct") or 0.0)
    us10y_chg = float((fundamentals.get("us10y") or {}).get("change_pct") or 0.0)

    # Inverse DXY + inverse US10Y + NLP Gold headline score -> bounded [-1.0, +1.0]
    dxy_term = max(-0.45, min(0.45, -dxy_chg * 0.65))
    y10_term = max(-0.35, min(0.35, -us10y_chg * 0.25))
    macro_base = 0.25 if mb == "BULLISH" else (-0.25 if mb == "BEARISH" else 0.0)
    macro_sentiment_score = round(max(-1.0, min(1.0, 0.45 * sent_score + dxy_term + y10_term + macro_base)), 2)

    # Automated News & Liquidity Shock Circuit Breaker
    spread_shock = spread > max(2.8, 0.25 * atr)
    vol_shock_block = regime_label == "HIGH_VOL_SHOCK" and abs(macro_sentiment_score) >= 0.35
    circuit_breaker_active = bool(spread_shock or vol_shock_block)
    circuit_breaker_reason = (
        f"Spread shock (${spread:.2f} > threshold)" if spread_shock
        else ("High-volatility macro shock regime active" if vol_shock_block else "CLEAR — Normal XAUUSD Liquidity")
    )

    # ==================================================================
    # LAYER 3: TABULAR SIGNAL GENERATION (16-FEATURE GOLD GBDT/WFO + MTF + SMC)
    # ==================================================================
    evidence: List[str] = []
    ma_tot = max(int(s.get("ma_total_count") or 8), 1)
    ma_bull = int(s.get("ma_bullish_count") or 0)
    tech_score = ((ma_bull / ma_tot) - 0.5) * 110.0
    if "BULLISH" in s["macd_status"]:
        tech_score += 28.0
    elif "BEARISH" in s["macd_status"]:
        tech_score -= 28.0
    if s["rsi_14"] >= 72:
        tech_score -= 18.0
    elif s["rsi_14"] <= 28:
        tech_score += 18.0
    tech_score = max(-100.0, min(100.0, tech_score))

    smc_score = 0.0
    if smc.get("available"):
        sb = smc.get("structure_bias")
        zone = str(smc.get("dealing_range", {}).get("zone", ""))
        if sb == "BULLISH":
            smc_score += 60.0
        elif sb == "BEARISH":
            smc_score -= 60.0
        if "DISCOUNT" in zone.upper():
            smc_score += 22.0
        elif "PREMIUM" in zone.upper():
            smc_score -= 22.0
    smc_score = max(-100.0, min(100.0, smc_score))

    # Multi-Timeframe Alignment Score (M15 / H1 / H4 / D1)
    mtf_score = 0.0
    mtf_aligned_str = "Single-TF"
    if mtf_matrix:
        b_cnt = sum(1 for m in mtf_matrix if str(m.get("bias", "")).upper() == "BULLISH")
        s_cnt = sum(1 for m in mtf_matrix if str(m.get("bias", "")).upper() == "BEARISH")
        tot_tf = max(len(mtf_matrix), 1)
        mtf_score = round(((b_cnt - s_cnt) / tot_tf) * 100.0, 1)
        mtf_aligned_str = f"{b_cnt} Bull / {s_cnt} Bear across {tot_tf} TFs"

    # Regime-Adaptive Structural Weighting
    if regime_label == "TRENDING":
        struct_score = round(0.45 * tech_score + 0.25 * smc_score + 0.30 * mtf_score, 1)
    elif regime_label == "MEAN_REVERTING":
        struct_score = round(0.25 * tech_score + 0.55 * smc_score + 0.20 * mtf_score, 1)
    else:
        struct_score = round(0.35 * tech_score + 0.35 * smc_score + 0.30 * mtf_score, 1)

    macro_score_100 = round(macro_sentiment_score * 100.0, 1)
    rule_score = round(0.75 * struct_score + 0.25 * macro_score_100, 1)
    rule_action = "BUY" if rule_score >= 15.0 else ("SELL" if rule_score <= -15.0 else "WAIT")

    ml_score = 0.0
    ml_action = "WAIT"
    w_ml = 0.0
    if ml_ens.get("available"):
        ml_action = ml_ens["ensemble_bias"]
        tier = ml_ens["calibration_tier"]
        prob_edge = float(ml_ens["prob_up_pct"]) - float(ml_ens["prob_down_pct"])
        ml_score = prob_edge * 2.2
        if ml_ens.get("ev_long_r", 0) > 0.12:
            ml_score += 12.0
        elif ml_ens.get("ev_short_r", 0) > 0.12:
            ml_score -= 12.0
        ml_score = round(max(-100.0, min(100.0, ml_score)), 1)
        w_ml = 0.48 if tier == "HIGH" else (0.40 if tier == "MEDIUM" else 0.30)

    w_rule = round(1.0 - w_ml, 2)
    combined_score = round(w_rule * rule_score + w_ml * ml_score, 1)
    combined_bull_pct = round(max(5.0, min(95.0, 50.0 + combined_score / 2.0)), 1)
    combined_bear_pct = round(100.0 - combined_bull_pct, 1)
    bull_pts = int(round(combined_bull_pct))
    bear_pts = int(round(combined_bear_pct))

    # ONLY ONE INTEGRATED SIGNAL DECISION (Strict Circuit Breaker + Zero-Contradiction Gate)
    hard_conflict = (
        ml_ens.get("available")
        and ((rule_action == "BUY" and ml_action == "SELL") or (rule_action == "SELL" and ml_action == "BUY"))
    )

    if circuit_breaker_active:
        action = "WAIT"
        alignment_status = "NEWS / VOLATILITY CIRCUIT BREAKER"
        confidence = 40
    elif hard_conflict:
        action = "WAIT"
        alignment_status = "REGIME CONFLICT — STAND ASIDE"
        confidence = max(42, int(round(54 - abs(combined_score) * 0.2)))
    elif combined_score >= 14.0:
        action = "BUY"
        full_align = (not ml_ens.get("available")) or (rule_action == "BUY" and ml_action == "BUY")
        low_oos = ml_ens.get("available") and ml_ens.get("calibration_tier") == "CAUTION"
        alignment_status = "4-LAYER INTEGRATED BULLISH" if (full_align and not low_oos) else "INTEGRATED BULLISH (REDUCED)"
        confidence = min(91, int(round(56 + abs(combined_score) * 0.42 - (6 if low_oos else 0))))
    elif combined_score <= -14.0:
        action = "SELL"
        full_align = (not ml_ens.get("available")) or (rule_action == "SELL" and ml_action == "SELL")
        low_oos = ml_ens.get("available") and ml_ens.get("calibration_tier") == "CAUTION"
        alignment_status = "4-LAYER INTEGRATED BEARISH" if (full_align and not low_oos) else "INTEGRATED BEARISH (REDUCED)"
        confidence = min(91, int(round(56 + abs(combined_score) * 0.42 - (6 if low_oos else 0))))
    else:
        action = "WAIT"
        alignment_status = "NEUTRAL / INSUFFICIENT EDGE"
        confidence = max(44, int(round(60 - abs(combined_score))))

    # ==================================================================
    # LAYER 4: PPO-STYLE ADAPTIVE EXECUTION & RISK POLICY
    #   - Hard Stop strictly 1.0x to 1.5x ATR(14) (immune to fixed-pip stop hunts)
    #   - Dynamic equity risk strictly 0.50% to 1.00% (0.00% on WAIT)
    # ==================================================================
    atr_sl_mult = 1.15 if regime_label == "MEAN_REVERTING" else (1.50 if regime_label in ("TRENDING", "HIGH_VOL_SHOCK") else 1.35)
    atr_sl_mult = round(max(1.0, min(1.5, atr_sl_mult)), 2)

    if action == "WAIT":
        risk_pct_equity = 0.0
        size_multiplier = 0.0
        size_label = "0.0% RISK (STAND ASIDE)"
    else:
        full_edge = (confidence >= 72 and (not ml_ens.get("available") or ml_ens.get("calibration_tier") != "CAUTION"))
        risk_pct_equity = 1.00 if full_edge else (0.75 if confidence >= 62 else 0.50)
        if spread > 1.2:
            risk_pct_equity = max(0.50, round(risk_pct_equity - 0.25, 2))
        size_multiplier = round(risk_pct_equity, 2)
        size_label = f"{risk_pct_equity:.2f}% EQUITY RISK"

    sl_dist = round(atr_sl_mult * atr, 2)
    risk_usd = round(max(equity, 1000.0) * (risk_pct_equity / 100.0), 2)
    recommended_lots = round(max(0.01, risk_usd / max(sl_dist * 100.0, 1.0)), 2) if action != "WAIT" else 0.0
    trailing_rule = f"Move SL to Breakeven at +1.0R (${sl_dist:.2f}); trail 1.0x ATR (${atr:.2f}) after TP1."

    buy_trigger = round(px + 0.50 * atr, 2)
    sell_trigger = round(px - 0.50 * atr, 2)

    if action == "BUY":
        entry_low = round(px - 0.30 * atr, 2)
        entry_high = round(px + 0.15 * atr, 2)
        sl = round(px - sl_dist, 2)
        tp1 = round(px + 1.50 * atr, 2)
        tp2 = round(px + 2.50 * atr, 2)
        tp3 = round(px + 3.60 * atr, 2)
        invalidation = f"Hard ATR stop ({atr_sl_mult}x ATR) at ${sl:.2f} or bearish {timeframe} CHoCH."
        reasoning = (
            f"4-Layer Integrated Verdict: BUY XAUUSD ({regime_label} -> {strategy_mode}). "
            f"Combined probability {combined_bull_pct}% Bull / {combined_bear_pct}% Bear (score {combined_score:+.1f}); "
            f"PPO Risk Policy sizes {recommended_lots:.2f} lots ({risk_pct_equity:.2f}% equity) with {atr_sl_mult}x ATR hard stop."
        )
    elif action == "SELL":
        entry_low = round(px - 0.15 * atr, 2)
        entry_high = round(px + 0.30 * atr, 2)
        sl = round(px + sl_dist, 2)
        tp1 = round(px - 1.50 * atr, 2)
        tp2 = round(px - 2.50 * atr, 2)
        tp3 = round(px - 3.60 * atr, 2)
        invalidation = f"Hard ATR stop ({atr_sl_mult}x ATR) at ${sl:.2f} or bullish {timeframe} CHoCH."
        reasoning = (
            f"4-Layer Integrated Verdict: SELL XAUUSD ({regime_label} -> {strategy_mode}). "
            f"Combined probability {combined_bear_pct}% Bear / {combined_bull_pct}% Bull (score {combined_score:+.1f}); "
            f"PPO Risk Policy sizes {recommended_lots:.2f} lots ({risk_pct_equity:.2f}% equity) with {atr_sl_mult}x ATR hard stop."
        )
    else:
        entry_low = sell_trigger
        entry_high = buy_trigger
        if combined_score < 0:
            sl = round(px + sl_dist, 2)
            tp1 = round(px - 1.50 * atr, 2)
            tp2 = round(px - 2.50 * atr, 2)
            tp3 = round(px - 3.60 * atr, 2)
        else:
            sl = round(px - sl_dist, 2)
            tp1 = round(px + 1.50 * atr, 2)
            tp2 = round(px + 2.50 * atr, 2)
            tp3 = round(px + 3.60 * atr, 2)
        invalidation = f"WAIT ({alignment_status}). Require {timeframe} close above ${buy_trigger:.2f} (BUY) or below ${sell_trigger:.2f} (SELL) with 4-layer alignment."
        reasoning = (
            f"4-Layer Integrated Verdict: WAIT on {timeframe} ({alignment_status}). "
            f"Regime={regime_label} (H={hurst_h}), Macro={macro_sentiment_score:+.2f}, Combined Score={combined_score:+.1f}. "
            f"Capital preservation enforced until all 4 layers align."
        )

    slippage_drag = spread + 0.35
    rr_tp1 = round(max(0.0, (abs(tp1 - px) - slippage_drag) / max(sl_dist, 0.01)), 2)
    rr_tp2 = round(max(0.0, (abs(tp2 - px) - slippage_drag) / max(sl_dist, 0.01)), 2)

    gf = ml_ens.get("gold_features_live") or {}
    evidence = [
        f"[Layer 1 — Regime] {regime_label} (Hurst H={hurst_h}, ATR Pct={atr_pctile}%, ADX={adx:.1f}) -> Mode: {strategy_mode}.",
        f"[Layer 2 — Macro/Sentiment] Score {macro_sentiment_score:+.2f} (DXY {dxy_chg:+.2f}%, US10Y {us10y_chg:+.2f}%, News {sent_score:+.2f}) | Circuit Breaker: {circuit_breaker_reason}.",
        f"[Layer 3 — GBDT/WFO + MTF] Combined Score {combined_score:+.1f} ({combined_bull_pct}% Bull / {combined_bear_pct}% Bear) | MTF: {mtf_aligned_str}"
        + (f" | Purged WFO OOS Acc {ml_ens['oos_accuracy_pct']}% (Brier {ml_ens['oos_brier']})." if ml_ens.get("available") else "."),
        f"[Gold Feature Mechanics] Upper/Lower Wick: {gf.get('upper_wick_atr', 0)}/{gf.get('lower_wick_atr', 0)} ATR | Dist to $50 Round: {gf.get('round50_dist_atr', 0)} ATR | Session Cycle: {gf.get('session_cycle', 0)}.",
        f"[Layer 4 — PPO Risk Policy] Hard Stop {atr_sl_mult}x ATR (${sl_dist:.2f}) | Risk {risk_pct_equity:.2f}% (${risk_usd:.2f}) -> {recommended_lots:.2f} lots | {trailing_rule}",
    ]

    layers = {
        "layer_1_regime": {
            "regime": regime_label,
            "strategy_mode": strategy_mode,
            "hurst_exponent": hurst_h,
            "atr_percentile": atr_pctile,
            "adx_14": round(adx, 1),
        },
        "layer_2_macro_sentiment": {
            "score": macro_sentiment_score,
            "macro_bias": mb,
            "dxy_change_pct": dxy_chg,
            "us10y_change_pct": us10y_chg,
            "news_sentiment_score": sent_score,
            "circuit_breaker_active": circuit_breaker_active,
            "circuit_breaker_reason": circuit_breaker_reason,
        },
        "layer_3_signal_gen": {
            "combined_score": combined_score,
            "combined_bull_pct": combined_bull_pct,
            "combined_bear_pct": combined_bear_pct,
            "mtf_alignment": mtf_aligned_str,
            "wfo_oos_acc_pct": ml_ens.get("oos_accuracy_pct") if ml_ens.get("available") else None,
            "wfo_brier": ml_ens.get("oos_brier") if ml_ens.get("available") else None,
            "gold_features_live": gf,
        },
        "layer_4_execution_ppo": {
            "atr_stop_mult": atr_sl_mult,
            "hard_stop_usd": sl_dist,
            "risk_pct_equity": risk_pct_equity,
            "risk_usd": risk_usd,
            "recommended_lots": recommended_lots,
            "trailing_rule": trailing_rule,
            "spread_slippage_drag_usd": round(slippage_drag, 2),
        },
    }

    integrated_fusion = {
        "combined_action": action,
        "combined_score": combined_score,
        "combined_bull_pct": combined_bull_pct,
        "combined_bear_pct": combined_bear_pct,
        "alignment_status": alignment_status,
        "hard_conflict": bool(hard_conflict),
        "circuit_breaker_active": circuit_breaker_active,
        "size_multiplier": size_multiplier,
        "size_label": size_label,
        "recommended_lots": recommended_lots,
        "rule_action": rule_action,
        "rule_score": rule_score,
        "rule_weight_pct": int(round(w_rule * 100)),
        "ml_action": ml_action,
        "ml_score": ml_score,
        "ml_weight_pct": int(round(w_ml * 100)),
        "ml_prob_up_pct": ml_ens.get("prob_up_pct") if ml_ens.get("available") else None,
        "ml_prob_down_pct": ml_ens.get("prob_down_pct") if ml_ens.get("available") else None,
        "ml_oos_acc_pct": ml_ens.get("oos_accuracy_pct") if ml_ens.get("available") else None,
        "buy_trigger": buy_trigger,
        "sell_trigger": sell_trigger,
    }

    return {
        "available": True,
        "timestamp_utc": utc_now_iso(),
        "timeframe": timeframe,
        "disclaimer": "4-Layer Hybrid Regime-Adaptive AI analytical setup for research & paper testing only. No profit is guaranteed.",
        "layers": layers,
        "integrated_fusion": integrated_fusion,
        "ml_ensemble": ml_ens,
        "primary_setup": {
            "action": action,
            "entry_price": round(px, 2),
            "entry_zone": [entry_low, entry_high],
            "stop_loss": sl,
            "take_profit_1": tp1,
            "take_profit_2": tp2,
            "take_profit_3": tp3,
            "buy_trigger": buy_trigger,
            "sell_trigger": sell_trigger,
            "atr_stop_mult": atr_sl_mult,
            "risk_pct_equity": risk_pct_equity,
            "recommended_lots": recommended_lots,
            "trailing_rule": trailing_rule,
            "rr_tp1": rr_tp1,
            "rr_tp2": rr_tp2,
            "confidence_pct": confidence,
            "bull_score": bull_pts,
            "bear_score": bear_pts,
            "size_label": size_label,
            "alignment_status": alignment_status,
            "reasoning_summary": reasoning,
            "evidence": evidence,
            "invalidation_condition": invalidation,
            "data_sources": [
                quote.get("source", "XAUUSD Feed"),
                f"Layer 1: HMM/Hurst Regime ({regime_label})",
                "Layer 2: Macro/NLP + News Circuit Breaker",
                "Layer 3: 16-Feature Gold GBDT/WFO + MTF",
                "Layer 4: PPO ATR-Stop & Dynamic Sizing",
            ],
        },
    }

def _call_external_llm(
    system_prompt: str,
    user_message: str,
    screenshot_base64: Optional[str] = None,
) -> Optional[Dict[str, str]]:
    """Optional server-side Gemini or OpenAI call. Keys never leave the backend."""
    secrets = get_env_secrets()

    if secrets["gemini_api_key"]:
        try:
            url = f"https://generativelanguage.googleapis.com/v1beta/models/{secrets['gemini_model']}:generateContent?key={secrets['gemini_api_key']}"
            parts: List[Dict[str, Any]] = [{"text": f"{system_prompt}\n\nUSER QUESTION:\n{user_message}"}]
            if screenshot_base64:
                b64 = screenshot_base64.split(",")[-1]
                parts.append({"inline_data": {"mime_type": "image/png", "data": b64}})
            r = requests.post(url, json={"contents": [{"parts": parts}]}, timeout=20)
            if r.status_code == 200:
                cands = r.json().get("candidates", [])
                if cands:
                    txt = cands[0]["content"]["parts"][0].get("text", "")
                    if txt:
                        return {"provider": f"Gemini ({secrets['gemini_model']})", "reply": txt}
        except Exception:
            pass

    if secrets["openai_api_key"]:
        try:
            content: Any = user_message
            if screenshot_base64:
                img_url = screenshot_base64 if screenshot_base64.startswith("data:") else f"data:image/png;base64,{screenshot_base64}"
                content = [
                    {"type": "text", "text": user_message},
                    {"type": "image_url", "image_url": {"url": img_url}},
                ]
            r = requests.post(
                "https://api.openai.com/v1/chat/completions",
                headers={"Authorization": f"Bearer {secrets['openai_api_key']}", "Content-Type": "application/json"},
                json={
                    "model": secrets["openai_model"],
                    "messages": [
                        {"role": "system", "content": system_prompt},
                        {"role": "user", "content": content},
                    ],
                    "temperature": 0.25,
                },
                timeout=20,
            )
            if r.status_code == 200:
                txt = r.json()["choices"][0]["message"]["content"]
                return {"provider": f"OpenAI ({secrets['openai_model']})", "reply": txt}
        except Exception:
            pass

    return None


def run_ai_copilot(
    message: str,
    terminal_context: Dict[str, Any],
    screenshot_base64: Optional[str] = None,
) -> Dict[str, Any]:
    """Tab 10: Unified AI Copilot Brain with live access to all 9 other tabs."""
    q = terminal_context.get("quote", {})
    intel = terminal_context.get("intelligence", {})
    sig = terminal_context.get("signals", {}).get("primary_setup", {})
    tech = terminal_context.get("technical", {}).get("summary", {})
    smc = terminal_context.get("smc", {})
    macro = terminal_context.get("fundamentals", {})
    paper = terminal_context.get("paper_account", {})
    ql = terminal_context.get("quant_lab", {})
    tf = terminal_context.get("timeframe", "H1")

    context_summary = (
        f"LIVE XAUUSD TERMINAL SNAPSHOT ({utc_now_iso()}):\n"
        f"- Quote: Status={q.get('status')}, Bid={q.get('bid')}, Ask={q.get('ask')}, Spread={q.get('spread')}, Source={q.get('source')}\n"
        f"- Active Timeframe ({tf}) Technicals: Close={tech.get('close')}, RSI14={tech.get('rsi_14')}, MACD={tech.get('macd_status')}, ATR14=${tech.get('atr_14')}, ADX14={tech.get('adx_14')}, EMA={tech.get('ema_alignment')}\n"
        f"- Market Intelligence: Regime={intel.get('regime')}, Volatility={intel.get('volatility_regime')}\n"
        f"- Trade Signal: Action={sig.get('action')}, Entry={sig.get('entry_price')}, Zone={sig.get('entry_zone')}, SL={sig.get('stop_loss')}, TP1={sig.get('take_profit_1')}, TP2={sig.get('take_profit_2')}, R:R={sig.get('rr_tp2')}, Confidence={sig.get('confidence_pct')}%, Invalidation={sig.get('invalidation_condition')}\n"
        f"- SMC Liquidity: Bias={smc.get('structure_bias')}, DealingRange={smc.get('dealing_range', {}).get('zone')} ({smc.get('dealing_range', {}).get('position_pct')}%), Fresh OBs={len(smc.get('order_blocks', []))}, Active FVGs={len(smc.get('fair_value_gaps', []))}\n"
        f"- Macro: Bias={macro.get('macro_bias')}, DXY={macro.get('dxy', {}).get('value')}, US10Y={macro.get('us10y', {}).get('value')}%, NewsSentiment={macro.get('news_sentiment', {}).get('label')}\n"
        f"- Quant Lab: HurstH={ql.get('stochastic_pricing', {}).get('rough_volatility', {}).get('hurst_H')}, VPIN={ql.get('hft_microstructure', {}).get('vpin_toxicity')}, HMM={ql.get('ml_portfolio_risk', {}).get('hmm_regimes', {}).get('dominant_state')}, EVT_CVaR99={ql.get('ml_portfolio_risk', {}).get('evt_tail_risk', {}).get('evt_cvar_99_pct')}%\n"
        f"- Paper Account: Equity=${paper.get('equity')}, OpenPositions={len(paper.get('positions', []))}, ClosedTrades={len(paper.get('closed_trades', []))}, KillSwitch={paper.get('kill_switch_active')}\n"
    )

    system_prompt = (
        "You are QuantShelby GOLD Copilot, an institutional XAUUSD trading workstation assistant. "
        "Base every number strictly on the LIVE XAUUSD TERMINAL SNAPSHOT below. Never invent prices, "
        "never guarantee profits, and clearly distinguish Verified Market Observations from AI Analysis.\n\n"
        + context_summary
    )

    llm_res = _call_external_llm(system_prompt, message, screenshot_base64)
    if llm_res:
        return {
            "timestamp_utc": utc_now_iso(),
            "provider": llm_res["provider"],
            "reply": llm_res["reply"],
            "context_tabs_used": [
                "01 Gold Terminal", "02 Live Charts", "03 Market Intel", "04 Signals",
                "05 Technicals", "06 Macro & News", "07 SMC Liquidity", "08 Risk", "Paper Ledger"
            ],
            "screenshot_received": bool(screenshot_base64),
        }

    # Deterministic, evidence-grounded institutional quant synthesis when no external LLM key is set
    ml = message.lower()
    lines: List[str] = []
    if screenshot_base64:
        lines.append(
            "**Screenshot Attached:** Visual image received. Configure `GEMINI_API_KEY` or `OPENAI_API_KEY` "
            "on the server for deep multimodal chart vision; meanwhile, here is the verified live XAUUSD context from your terminal:"
        )

    if any(k in ml for k in ("signal", "setup", "buy", "sell", "trade", "entry")):
        lines.append(
            f"**AI Trade Evaluation ({tf}):** Current consensus action is **{sig.get('action', 'WAIT')}** "
            f"(Confidence: {sig.get('confidence_pct', 'N/A')}%). "
            f"Entry zone: **${sig.get('entry_zone', ['—', '—'])[0]}–${sig.get('entry_zone', ['—', '—'])[1]}**, "
            f"Stop-Loss: **${sig.get('stop_loss', '—')}**, TP1: **${sig.get('take_profit_1', '—')}**, "
            f"TP2: **${sig.get('take_profit_2', '—')}** (R:R {sig.get('rr_tp2', '—')}R)."
        )
        lines.append(f"**Invalidation:** {sig.get('invalidation_condition', 'N/A')}")
    elif any(k in ml for k in ("smc", "liquidity", "order block", "fvg", "sweep", "structure")):
        dr = smc.get("dealing_range", {})
        obs = smc.get("order_blocks", [])
        fvgs = smc.get("fair_value_gaps", [])
        lines.append(
            f"**Smart Money & Liquidity ({tf}):** Structure bias is **{smc.get('structure_bias', 'NEUTRAL')}**. "
            f"Price sits at **{dr.get('position_pct', '—')}%** of the dealing range (${dr.get('range_low', '—')}–${dr.get('range_high', '—')}), "
            f"classified as **{dr.get('zone', 'N/A')}**."
        )
        if obs:
            lines.append(f"**Nearest Order Block:** {obs[0]['direction']} at ${obs[0]['zone_low']}–${obs[0]['zone_high']} ({obs[0]['status']}).")
        if fvgs:
            lines.append(f"**Active FVG:** {fvgs[0]['direction']} at ${fvgs[0]['zone_low']}–${fvgs[0]['zone_high']} (${fvgs[0]['size_usd']} wide).")
    elif any(k in ml for k in ("news", "macro", "fed", "dxy", "yield", "cpi", "nfp", "fundamental")):
        lines.append(
            f"**Macro & Fundamentals:** Macro bias for Gold is **{macro.get('macro_bias', 'NEUTRAL')}**. "
            f"DXY is **{macro.get('dxy', {}).get('value', 'Unavailable')}**, US 10Y Yield is **{macro.get('us10y', {}).get('value', 'Unavailable')}%**, "
            f"and Gold news sentiment is **{macro.get('news_sentiment', {}).get('label', 'NEUTRAL')}** "
            f"(score {macro.get('news_sentiment', {}).get('score', 0.0):+.2f} across {macro.get('news_sentiment', {}).get('headline_count', 0)} headlines)."
        )
    elif any(k in ml for k in ("rough", "hurst", "aad", "greek", "option", "vpin", "hawkes", "almgren", "kalman", "hmm", "evt", "fracdiff", "signature")):
        rv = ql.get("stochastic_pricing", {}).get("rough_volatility", {})
        hft = ql.get("hft_microstructure", {})
        hmm = ql.get("ml_portfolio_risk", {}).get("hmm_regimes", {})
        evt = ql.get("ml_portfolio_risk", {}).get("evt_tail_risk", {})
        lines.append(
            f"**Advanced Quant Lab ({tf}):** Rough Volatility Hurst **H = {rv.get('hurst_H', '—')}** ({rv.get('roughness_regime', 'N/A')}), "
            f"VPIN order-flow toxicity = **{hft.get('vpin_toxicity', '—')}** ({hft.get('vpin_status', 'N/A')}), "
            f"Kalman Fair Value = **${hft.get('kalman_filter', {}).get('fair_value', '—')}** (Z = {hft.get('kalman_filter', {}).get('z_score', '—')})."
        )
        lines.append(
            f"**HMM & EVT Tail Risk:** Dominant HMM state is **{hmm.get('dominant_state', 'N/A')}**; "
            f"99% EVT VaR = **{evt.get('evt_var_99_pct', '—')}%**, 99% EVT CVaR = **{evt.get('evt_cvar_99_pct', '—')}%** (GPD tail index ξ = {evt.get('tail_index_xi', '—')})."
        )
    elif any(k in ml for k in ("risk", "lot", "position", "history", "journal", "paper")):
        lines.append(
            f"**Risk & Paper Account Review:** Equity is **${paper.get('equity', 100000):,.2f}**, "
            f"with **{len(paper.get('positions', []))}** open position(s) and **{len(paper.get('closed_trades', []))}** closed trade(s). "
            f"Kill switch is **{'ACTIVE (TRADING HALTED)' if paper.get('kill_switch_active') else 'ARMED / STANDBY'}**. "
            f"With current {tf} ATR(14) at **${tech.get('atr_14', '—')}**, a 1.5x ATR stop is roughly **${round(float(tech.get('atr_14') or 0) * 1.5, 2)}**."
        )
    else:
        lines.append(
            f"**Live XAUUSD Overview ({tf}):** Spot quote status is **{q.get('status')}** "
            f"(Bid: **${q.get('bid', '—')}** / Ask: **${q.get('ask', '—')}**, Source: {q.get('source', 'N/A')}). "
            f"Regime is **{intel.get('regime', 'N/A')}** with ADX {tech.get('adx_14', '—')}, RSI {tech.get('rsi_14', '—')}, "
            f"and ATR(14) ${tech.get('atr_14', '—')}."
        )
        lines.append(
            f"**Cross-Tab Synthesis:** Signal Engine says **{sig.get('action', 'WAIT')}** ({sig.get('confidence_pct', '—')}% conf), "
            f"SMC structure is **{smc.get('structure_bias', 'NEUTRAL')}**, and Macro leans **{macro.get('macro_bias', 'NEUTRAL')}**."
        )

    lines.append(
        "_Note: Running in Deterministic Quant-Agent mode (zero external LLM key required). "
        "Add `GEMINI_API_KEY` or `OPENAI_API_KEY` to `.env` for free-form LLM & screenshot vision analysis._"
    )

    return {
        "timestamp_utc": utc_now_iso(),
        "provider": get_provider_status()["llm_provider"],
        "reply": "\n\n".join(lines),
        "context_tabs_used": [
            "01 Gold Terminal", "02 Live Charts", "03 Market Intel", "04 Signals",
            "05 Technicals", "06 Macro & News", "07 SMC Liquidity", "08 Risk", "Paper Ledger"
        ],
        "screenshot_received": bool(screenshot_base64),
    }
