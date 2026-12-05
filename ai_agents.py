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
) -> Dict[str, Any]:
    """Tab 4: Evidence-backed BUY / SELL / WAIT Trade Signal Evaluator.
    Never guarantees profits; always includes invalidation, confidence, and data sources."""
    if not tech.get("available"):
        return {
            "available": False,
            "timestamp_utc": utc_now_iso(),
            "error": "No verified candle data available to evaluate XAUUSD setups.",
        }

    s = tech["summary"]
    px = quote.get("mid") or s["close"]
    atr = max(s["atr_14"], 2.0)

    bull_pts = 0
    bear_pts = 0
    evidence: List[str] = []

    # 1. Moving average structure
    if s["ma_bullish_count"] >= 6:
        bull_pts += 25
        evidence.append(f"[Verified Technical] Price (${px:.2f}) above {s['ma_bullish_count']}/{s['ma_total_count']} MAs ({s['ema_alignment']}).")
    elif s["ma_bullish_count"] <= 2:
        bear_pts += 25
        evidence.append(f"[Verified Technical] Price (${px:.2f}) below {s['ma_total_count'] - s['ma_bullish_count']}/{s['ma_total_count']} MAs ({s['ema_alignment']}).")
    else:
        evidence.append(f"[Verified Technical] Moving averages mixed ({s['ma_bullish_count']}/{s['ma_total_count']} bullish).")

    # 2. MACD & RSI momentum
    if "BULLISH" in s["macd_status"]:
        bull_pts += 15
        evidence.append(f"[Verified Momentum] MACD {s['macd_status']} (hist {s['macd_hist']:+.3f}); RSI(14) = {s['rsi_14']:.1f}.")
    elif "BEARISH" in s["macd_status"]:
        bear_pts += 15
        evidence.append(f"[Verified Momentum] MACD {s['macd_status']} (hist {s['macd_hist']:+.3f}); RSI(14) = {s['rsi_14']:.1f}.")

    if s["rsi_14"] >= 72:
        bear_pts += 10
        evidence.append(f"[Risk Caution] RSI(14) at {s['rsi_14']:.1f} indicates stretched overbought conditions.")
    elif s["rsi_14"] <= 28:
        bull_pts += 10
        evidence.append(f"[Risk Caution] RSI(14) at {s['rsi_14']:.1f} indicates stretched oversold conditions.")

    # 3. SMC Structure & Dealing Range
    if smc.get("available"):
        sb = smc.get("structure_bias")
        zone = smc.get("dealing_range", {}).get("zone", "")
        if sb == "BULLISH":
            bull_pts += 25
            evidence.append(f"[Verified SMC] Market structure bias is BULLISH; price currently in {zone}.")
        elif sb == "BEARISH":
            bear_pts += 25
            evidence.append(f"[Verified SMC] Market structure bias is BEARISH; price currently in {zone}.")
        if smc.get("order_blocks"):
            ob = smc["order_blocks"][0]
            evidence.append(f"[Verified SMC] Nearest Order Block: {ob['direction']} at ${ob['zone_low']:.2f}–${ob['zone_high']:.2f} ({ob['status']}).")

    # 4. Macro & News Sentiment
    mb = fundamentals.get("macro_bias", "NEUTRAL")
    if mb == "BULLISH":
        bull_pts += 15
        evidence.append("[Verified Macro] Macro drivers (DXY / US10Y / Gold news sentiment) lean BULLISH for Gold.")
    elif mb == "BEARISH":
        bear_pts += 15
        evidence.append("[Verified Macro] Macro drivers (DXY / US10Y / Gold news sentiment) lean BEARISH for Gold.")

    net = bull_pts - bear_pts
    if net >= 20:
        action = "BUY"
        confidence = min(88, 52 + abs(net) // 2)
        entry_low = round(px - 0.35 * atr, 2)
        entry_high = round(px + 0.15 * atr, 2)
        sl = round(px - 1.45 * atr, 2)
        tp1 = round(px + 1.50 * atr, 2)
        tp2 = round(px + 2.60 * atr, 2)
        tp3 = round(px + 3.80 * atr, 2)
        invalidation = f"Confirmed {timeframe} candle close below ${sl:.2f} or bearish CHoCH below prior swing low."
        reasoning = (
            f"Confluence favors long XAUUSD continuation on {timeframe}: bullish moving-average alignment, "
            f"constructive momentum, and supportive structure/macro balance. Optimal execution is on pullbacks into ${entry_low:.2f}–${entry_high:.2f}."
        )
    elif net <= -20:
        action = "SELL"
        confidence = min(88, 52 + abs(net) // 2)
        entry_low = round(px - 0.15 * atr, 2)
        entry_high = round(px + 0.35 * atr, 2)
        sl = round(px + 1.45 * atr, 2)
        tp1 = round(px - 1.50 * atr, 2)
        tp2 = round(px - 2.60 * atr, 2)
        tp3 = round(px - 3.80 * atr, 2)
        invalidation = f"Confirmed {timeframe} candle close above ${sl:.2f} or bullish CHoCH above prior swing high."
        reasoning = (
            f"Confluence favors short XAUUSD pressure on {timeframe}: bearish EMA/momentum alignment "
            f"reinforced by downside structure/macro headwinds. Watch rallies into ${entry_low:.2f}–${entry_high:.2f}."
        )
    else:
        action = "WAIT"
        confidence = max(45, 65 - abs(net))
        entry_low = round(px - 0.5 * atr, 2)
        entry_high = round(px + 0.5 * atr, 2)
        sl = round(px - 1.5 * atr, 2)
        tp1 = round(px + 1.5 * atr, 2)
        tp2 = round(px + 2.5 * atr, 2)
        tp3 = round(px + 3.5 * atr, 2)
        invalidation = f"Wait for clean {timeframe} displacement and close outside ${entry_low:.2f}–${entry_high:.2f} with ADX > 20."
        reasoning = (
            f"Signals are conflicted on {timeframe} (Bull score {bull_pts} vs Bear score {bear_pts}). "
            f"Capital preservation takes priority until price breaks structure with volume/momentum confirmation."
        )

    sl_dist = abs(px - sl)
    rr_tp1 = round(abs(tp1 - px) / max(sl_dist, 0.01), 2)
    rr_tp2 = round(abs(tp2 - px) / max(sl_dist, 0.01), 2)

    return {
        "available": True,
        "timestamp_utc": utc_now_iso(),
        "timeframe": timeframe,
        "disclaimer": "AI-generated analytical setup for research & paper testing only. No trade outcome or profit is guaranteed.",
        "primary_setup": {
            "action": action,
            "entry_price": round(px, 2),
            "entry_zone": [entry_low, entry_high],
            "stop_loss": sl,
            "take_profit_1": tp1,
            "take_profit_2": tp2,
            "take_profit_3": tp3,
            "rr_tp1": rr_tp1,
            "rr_tp2": rr_tp2,
            "confidence_pct": confidence,
            "bull_score": bull_pts,
            "bear_score": bear_pts,
            "reasoning_summary": reasoning,
            "evidence": evidence,
            "invalidation_condition": invalidation,
            "data_sources": [quote.get("source", "XAUUSD Feed"), f"{timeframe} Technical Engine", "SMC Liquidity Engine", "Macro Engine"],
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
