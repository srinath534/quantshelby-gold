---
title: QuantShelby GOLD
emoji: 🪙
colorFrom: yellow
colorTo: gray
sdk: docker
app_port: 7860
pinned: false
---

# QuantShelby GOLD — Institutional XAUUSD AI Trading Terminal

Standalone, dedicated **XAUUSD (Gold vs US Dollar)** trading workstation featuring 10 integrated modules, TradingView Lightweight Charts, Smart Money & Liquidity analysis, Strategy Lab with Out-of-Sample backtesting, Paper Execution with Kill Switch & Audit Logs, and a Unified AI Copilot connected to all 9 other tabs.

## 10 Integrated Modules
1. **01 — GOLD TERMINAL:** Live XAUUSD Bid/Ask, Spread, Daily O/H/L/%Chg, Global Gold Session Monitor (Sydney/Tokyo/London/NY + Overlap), Paper Execution Ticket (confirmation modal, lot limits, Kill Switch), and Audit Log.
2. **02 — LIVE CHARTS:** TradingView Lightweight Charts (`M1`–`W1`), EMA 20/50/200, VWAP, Bollinger Bands, RSI(14), MACD(12,26,9), SMC OB/FVG overlays, custom horizontal Watch Levels, and WebSocket-monitored Price Alerts.
3. **03 — AI MARKET INTELLIGENCE:** Regime detection, ADX trend strength, ATR volatility percentile, Multi-Timeframe consensus (`M15`/`H1`/`H4`/`D1`), and AI market summary.
4. **04 — AI TRADE SIGNALS:** Evidence-backed `BUY` / `SELL` / `WAIT` setups with Entry Zone, Stop-Loss, TP1/TP2/TP3, R:R, confidence, invalidation conditions, timestamps, and source attribution.
5. **05 — TECHNICAL ANALYSIS:** Moving average matrix, Fibonacci retracement/extension levels, Support/Resistance clusters, RSI divergence detection, MACD crossover, and chart pattern recognition.
6. **06 — FUNDAMENTAL & NEWS:** US Dollar Index (DXY), US 10Y Treasury Yield, 30D rolling correlations, Fed/CPI/PCE/NFP macro calendar, and live Gold news sentiment feed.
7. **07 — SMART MONEY & LIQUIDITY:** Premium/Equilibrium/Discount dealing range, Order Blocks, Fair Value Gaps (FVG), BOS/CHoCH structure events, and Liquidity Sweeps (BSL/SSL).
8. **08 — RISK MANAGEMENT:** XAUUSD position sizing (100 oz/lot), ATR stop-loss helper, risk/reward & breakeven win rate, margin/exposure, daily loss limit, and max drawdown guardrails.
9. **09 — STRATEGY LAB & BACKTESTING:** 5 XAUUSD strategies with realistic spread, slippage, commission, In-Sample / Out-of-Sample split, equity & drawdown curves, trade ledger, and multi-strategy benchmark comparison.
10. **10 — AI COPILOT:** Unified conversational AI brain reading live verified state across Tabs 01–09, with chart screenshot attachment support and optional server-side Gemini or OpenAI integration.

## Quick Start (Local)
```bash
pip install -r requirements.txt
python server.py
```
Or double-click **`RUN_GOLD.bat`** on Windows. Open **`http://127.0.0.1:8080`**.

## Server-Side API Keys (Optional)
Copy `.env.example` to `.env` and set keys on the server only (keys are never exposed to browser code):
- `OANDA_API_KEY` + `OANDA_ACCOUNT_ID`: Live institutional XAU/USD bid/ask & candles.
- `TWELVEDATA_API_KEY`: Secondary XAU/USD market data feed.
- `FINNHUB_API_KEY`: Live US Economic Calendar & Forex/Gold news.
- `GEMINI_API_KEY` or `OPENAI_API_KEY`: Enables free-form LLM reasoning & screenshot vision in Tab 10 Copilot (otherwise the deterministic quant-agent engine runs automatically).

## Cloud Deployment (Render / Fly.io / Docker)
- **Start Command:** `uvicorn server:app --host 0.0.0.0 --port $PORT`
- **Env:** `QUANTSHELBY_NO_BROWSER=1`

## Run Verification Tests
```bash
python -m unittest discover -s tests -v
```
