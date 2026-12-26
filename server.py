"""QuantShelby GOLD — Institutional XAUUSD AI Trading Terminal Server.

Standalone FastAPI + WebSocket server serving all 10 integrated modules,
strictly separating Paper Trading from explicitly configured Broker APIs,
with user confirmation, position limits, kill switch, and persistent audit logs.
"""
from __future__ import annotations

import asyncio
import json
import os
import signal
import threading
import uuid
import webbrowser
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Dict, List

from pydantic import BaseModel
from fastapi import FastAPI, Query, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles

from backend.ai_agents import build_market_intelligence, build_trade_signals, run_ai_copilot
from backend.backtest_engine import compare_all_strategies, run_backtest
from backend.config import (
    PAPER_STATE_FILE,
    get_env_secrets,
    get_provider_status,
    load_settings,
    save_settings,
)
from backend.cpp_bridge import cpp_engine
from backend.fundamentals_engine import get_fundamentals_bundle
from backend.workflow_engine import evaluate_workflow_pipeline
from backend.market_data import get_gold_sessions, market_data_engine, utc_now_iso
from backend.models import (
    model_to_dict,
    AlertCreateRequest,
    BacktestRequest,
    CopilotRequest,
    PaperOrderRequest,
    RiskCalculationRequest,
    SettingsUpdateRequest,
)
from backend.risk_engine import OZ_PER_LOT, calculate_risk_metrics
from backend.smc_engine import compute_smc_analysis
from backend.quant_engine import compute_quant_lab_bundle
from backend.orderflow_engine import orderflow_engine
from backend.exness_mt5 import exness_mt5_bridge
from backend.autotrade_engine import autotrade_engine
from backend.rulebook_engine import rulebook_engine
from backend.self_learning_engine import self_learning_engine
import time as _time
_SERVER_START_TS = _time.time()
from backend.technical_engine import compute_technical_analysis

BASE_DIR = Path(__file__).resolve().parent
STATIC_DIR = BASE_DIR / "static"

app = FastAPI(
    title="QuantShelby GOLD — XAUUSD Institutional AI Trading Terminal",
    version="1.0.0",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

if STATIC_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

# ------------------------------------------------------------------
# PERSISTENT PAPER EXECUTION LEDGER, ALERTS & AUDIT LOG
# ------------------------------------------------------------------
_ledger_lock = threading.Lock()
_ledger_mem_cache: Dict[str, Any] = {"mtime": -1.0, "state": None}
_ws_cache_lock = threading.Lock()
_ws_cache: Dict[str, Any] = {}
_shared_pool = ThreadPoolExecutor(max_workers=10)


def _invalidate_ws_cache() -> None:
    with _ws_cache_lock:
        _ws_cache.clear()


def _load_ledger() -> Dict[str, Any]:
    if PAPER_STATE_FILE.exists():
        try:
            mt = PAPER_STATE_FILE.stat().st_mtime
            if _ledger_mem_cache["state"] is not None and _ledger_mem_cache["mtime"] == mt:
                return _ledger_mem_cache["state"]
            data = json.loads(PAPER_STATE_FILE.read_text(encoding="utf-8"))
            _ledger_mem_cache["mtime"] = mt
            _ledger_mem_cache["state"] = data
            return data
        except Exception:
            pass
    settings = load_settings()
    state = {
        "balance": settings["account_balance"],
        "positions": [],
        "closed_trades": [],
        "alerts": [],
        "audit_log": [
            {
                "timestamp_utc": utc_now_iso(),
                "event": "SYSTEM_INIT",
                "mode": "PAPER",
                "detail": "QuantShelby GOLD initialized in Paper Execution mode. Live broker routing disabled.",
            }
        ],
    }
    _ledger_mem_cache["mtime"] = -1.0
    _ledger_mem_cache["state"] = state
    return state


def _save_ledger(state: Dict[str, Any]) -> None:
    PAPER_STATE_FILE.write_text(json.dumps(state, indent=2), encoding="utf-8")
    try:
        _ledger_mem_cache["mtime"] = PAPER_STATE_FILE.stat().st_mtime
    except Exception:
        _ledger_mem_cache["mtime"] = -1.0
    _ledger_mem_cache["state"] = state
    _invalidate_ws_cache()


def _append_audit(state: Dict[str, Any], event: str, mode: str, detail: str) -> None:
    state.setdefault("audit_log", []).insert(
        0,
        {"timestamp_utc": utc_now_iso(), "event": event, "mode": mode, "detail": detail},
    )
    state["audit_log"] = state["audit_log"][:100]


def _enrich_paper_account(state: Dict[str, Any], quote: Dict[str, Any]) -> Dict[str, Any]:
    settings = load_settings()
    bid = quote.get("bid")
    ask = quote.get("ask")
    unrealized = 0.0
    enriched_pos = []
    for pos in state.get("positions", []):
        mark = (bid if pos["side"] == "BUY" else ask) or quote.get("mid") or pos["entry_price"]
        pnl = (mark - pos["entry_price"]) * (1 if pos["side"] == "BUY" else -1) * pos["lots"] * OZ_PER_LOT
        unrealized += pnl
        p_copy = dict(pos)
        p_copy["mark_price"] = round(float(mark), 2)
        p_copy["unrealized_pnl"] = round(float(pnl), 2)
        enriched_pos.append(p_copy)

    balance = float(state.get("balance", settings["account_balance"]))
    equity = round(balance + unrealized, 2)
    return {
        "mode": "PAPER",
        "balance": round(balance, 2),
        "equity": equity,
        "unrealized_pnl": round(unrealized, 2),
        "positions": enriched_pos,
        "closed_trades": state.get("closed_trades", [])[:40],
        "alerts": state.get("alerts", []),
        "audit_log": state.get("audit_log", [])[:50],
        "kill_switch_active": settings.get("kill_switch_active", False),
        "max_position_lots": settings.get("max_position_lots", 5.0),
    }


# ------------------------------------------------------------------
# UI & HEALTH ROUTES
# ------------------------------------------------------------------
@app.get("/")
def serve_ui():
    idx = STATIC_DIR / "index.html"
    if idx.exists():
        return FileResponse(str(idx))
    return JSONResponse({"error": "Frontend static/index.html missing"}, status_code=500)


@app.get("/api/health")
def api_health():
    return {
        "status": "ok",
        "product": "QuantShelby GOLD",
        "instrument": "XAUUSD",
        "timestamp_utc": utc_now_iso(),
        "providers": get_provider_status(),
        "sessions": get_gold_sessions(),
    }


# ------------------------------------------------------------------
# TAB 1 & TAB 2: LIVE QUOTE, SESSIONS & CANDLES
# ------------------------------------------------------------------
@app.get("/api/quote")
def api_quote():
    q = model_to_dict(market_data_engine.get_live_quote())
    return {
        "quote": q,
        "sessions": get_gold_sessions(),
        "providers": get_provider_status(),
    }


@app.get("/api/candles")
def api_candles(
    timeframe: str = Query("H1"),
    limit: int = Query(250, ge=30, le=500),
):
    series = market_data_engine.get_candles(timeframe, limit=limit)
    tech = compute_technical_analysis(series.candles) if series.candles else {"available": False}
    smc = compute_smc_analysis(series.candles) if series.candles else {"available": False}
    return {
        "series": model_to_dict(series),
        "technical": tech,
        "smc": smc,
    }


# ------------------------------------------------------------------
# TAB 3, 4, 5, 6, 7: FULL INSTITUTIONAL WORKSPACE SNAPSHOT
# ------------------------------------------------------------------
def _build_full_context(timeframe: str = "H1", force_refresh: bool = False) -> Dict[str, Any]:
    tf = timeframe.upper()
    if not force_refresh:
        with _ws_cache_lock:
            hit = _ws_cache.get(tf)
            if hit and (_time.time() - hit["ts"] <= 3.0):
                return hit["data"]

    settings = load_settings()

    # Deduplicate timeframe fetches and run fundamentals in parallel with candles
    f_q = _shared_pool.submit(market_data_engine.get_live_quote)
    f_fund = _shared_pool.submit(get_fundamentals_bundle, None, False)

    tf_limits = {"M15": 150, "H1": 300 if tf == "H1" else 200, "H4": 150, "D1": 150}
    if tf not in tf_limits:
        tf_limits[tf] = 300
    else:
        tf_limits[tf] = max(tf_limits[tf], 300)

    c_futs = {k: _shared_pool.submit(market_data_engine.get_candles, k, lim) for k, lim in tf_limits.items()}

    quote = model_to_dict(f_q.result())
    series_map = {k: fut.result() for k, fut in c_futs.items()}
    main_series = series_map[tf]
    c_m15 = series_map["M15"]
    c_h1 = series_map["H1"]
    c_h4 = series_map["H4"]
    c_d1 = series_map["D1"]
    fundamentals = f_fund.result()

    tech_main = compute_technical_analysis(main_series.candles) if main_series.candles else {"available": False}
    smc_main = compute_smc_analysis(main_series.candles) if main_series.candles else {"available": False}
    quant_lab = compute_quant_lab_bundle(main_series.candles, spot_price=quote.get("mid")) if main_series.candles else {"available": False}

    tech_by_tf = {
        "M15": tech_main if tf == "M15" else (compute_technical_analysis(c_m15.candles) if c_m15.candles else {"available": False}),
        "H1": tech_main if tf == "H1" else (compute_technical_analysis(c_h1.candles) if c_h1.candles else {"available": False}),
        "H4": tech_main if tf == "H4" else (compute_technical_analysis(c_h4.candles) if c_h4.candles else {"available": False}),
        "D1": tech_main if tf == "D1" else (compute_technical_analysis(c_d1.candles) if c_d1.candles else {"available": False}),
    }
    if tf not in tech_by_tf:
        tech_by_tf[tf] = tech_main

    with _ledger_lock:
        ledger = _load_ledger()
        paper_account = _enrich_paper_account(ledger, quote)

    intelligence = build_market_intelligence(quote, tech_by_tf, smc_main, fundamentals, active_tf=tf)
    signals = build_trade_signals(
        quote,
        tech_main,
        smc_main,
        fundamentals,
        timeframe=tf,
        candles=main_series.candles,
        mtf_matrix=intelligence.get("mtf_matrix"),
        equity=float(paper_account.get("equity") or settings.get("account_balance", 100000.0)),
    )

    payload = {
        "timeframe": tf,
        "timestamp_utc": utc_now_iso(),
        "quote": quote,
        "sessions": get_gold_sessions(),
        "providers": get_provider_status(),
        "settings": settings,
        "series": model_to_dict(main_series),
        "technical": tech_main,
        "smc": smc_main,
        "quant_lab": quant_lab,
        "fundamentals": fundamentals,
        "intelligence": intelligence,
        "signals": signals,
        "paper_account": paper_account,
        "cpp_engine": cpp_engine.get_status(),
        "workflow": evaluate_workflow_pipeline(
            quote=quote,
            signals=signals,
            account=paper_account,
            settings=settings,
            kill_switch_armed=bool(settings.get("kill_switch_active")),
        ),
    }
    with _ws_cache_lock:
        _ws_cache[tf] = {"ts": _time.time(), "data": payload}
    return payload


@app.get("/api/workspace")
def api_workspace(timeframe: str = Query("H1")):
    return _build_full_context(timeframe)


@app.get("/api/intelligence")
def api_intelligence(timeframe: str = Query("H1")):
    ctx = _build_full_context(timeframe)
    return ctx["intelligence"]


@app.get("/api/signals")
def api_signals(timeframe: str = Query("H1")):
    ctx = _build_full_context(timeframe)
    return ctx["signals"]


@app.get("/api/fundamentals")
def api_fundamentals(refresh: bool = Query(False)):
    d1 = market_data_engine.get_candles("D1", limit=100)
    closes = [c.close for c in d1.candles] if d1.candles else None
    data = get_fundamentals_bundle(closes, force_refresh=refresh)
    return {"fundamentals": data, **data}




@app.get("/api/quant")
def api_quant(
    timeframe: str = Query("H1"),
    strike: float = Query(0.0),
    tenor_days: float = Query(30.0, ge=1.0, le=365.0),
    exec_lots: float = Query(10.0, ge=0.1, le=500.0),
):
    series = market_data_engine.get_candles(timeframe, limit=300)
    quote = model_to_dict(market_data_engine.get_live_quote())
    if not series.candles:
        return {"available": False, "error": "No verified XAUUSD candles available for Quant Lab."}
    return compute_quant_lab_bundle(
        series.candles,
        spot_price=quote.get("mid"),
        option_strike=(strike if strike > 0 else None),
        tenor_days=tenor_days,
        exec_lots=exec_lots,
    )

# ------------------------------------------------------------------
# TAB 8: RISK MANAGEMENT
# ------------------------------------------------------------------
@app.post("/api/risk/calculate")
def api_risk_calculate(req: RiskCalculationRequest):
    return calculate_risk_metrics(req)


# ------------------------------------------------------------------
# TAB 9: STRATEGY LAB & BACKTESTING
# ------------------------------------------------------------------
@app.post("/api/backtest")
def api_backtest(req: BacktestRequest):
    series = market_data_engine.get_candles(req.timeframe, limit=450)
    if not series.candles or len(series.candles) < 60:
        return JSONResponse(
            {
                "available": False,
                "error": f"Insufficient verified historical {req.timeframe} XAUUSD candles ({len(series.candles)} bars). Connect an upstream feed or try H1/D1.",
            },
            status_code=503,
        )
    result = run_backtest(series.candles, req)
    comparison = compare_all_strategies(series.candles, req)
    return {
        "source": series.source,
        "timestamp_utc": utc_now_iso(),
        "result": result,
        "comparison": comparison,
    }


# ------------------------------------------------------------------
# TAB 10: UNIFIED AI COPILOT (9-TAB CONTEXT BRAIN)
# ------------------------------------------------------------------

# ------------------------------------------------------------------
# TAB 12: VOLUME ORDERFLOW, FOOTPRINT & BOOKMAP LIQUIDITY HEATMAP
# ------------------------------------------------------------------
@app.get("/api/orderflow")
def api_orderflow(
    timeframe: str = Query("H1"),
    bucket: float = Query(1.0, ge=0.25, le=10.0),
):
    quote = model_to_dict(market_data_engine.get_live_quote())
    series = market_data_engine.get_candles(timeframe, limit=180)
    return orderflow_engine.get_orderflow_bundle(
        spot_mid=quote.get("mid"),
        candles=series.candles,
        bucket_size=bucket,
    )




# ------------------------------------------------------------------
# TAB 13: DEV & FEED TELEMETRY DIAGNOSTICS
# ------------------------------------------------------------------
@app.get("/api/dev/telemetry")
def api_dev_telemetry():
    probe = market_data_engine.probe_all_venues()
    probe["uptime_sec"] = round(_time.time() - _SERVER_START_TS, 1)
    probe["providers"] = get_provider_status()
    probe["settings"] = load_settings()
    return probe


@app.post("/api/dev/clear-cache")
def api_dev_clear_cache():
    cleared = market_data_engine.clear_all_caches()
    _invalidate_ws_cache()
    return {"status": "cleared", "entries_cleared": cleared, "timestamp_utc": utc_now_iso()}




class ExnessConnectRequest(BaseModel):
    mode: str = "auto"  # "auto" or "credentials"
    symbol: str = "XAUUSD"
    login: str = ""
    password: str = ""
    server: str = ""
    path: str = ""


def _upsert_dotenv(updates: Dict[str, str]) -> None:
    env_file = Path(__file__).resolve().parent / ".env"
    lines = env_file.read_text(encoding="utf-8").splitlines() if env_file.exists() else []
    seen = set()
    out_lines = []
    for line in lines:
        stripped = line.strip()
        if stripped and not stripped.startswith("#") and "=" in stripped:
            k = stripped.split("=", 1)[0].strip()
            if k in updates:
                out_lines.append(f"{k}={updates[k]}")
                seen.add(k)
                continue
        out_lines.append(line)
    for k, v in updates.items():
        if k not in seen:
            out_lines.append(f"{k}={v}")
    env_file.write_text("\n".join(out_lines) + "\n", encoding="utf-8")


@app.post("/api/dev/exness-connect")
def api_dev_exness_connect(req: ExnessConnectRequest):
    updates = {
        "EXNESS_SYMBOL": req.symbol.strip(),
        "EXNESS_MT5_PATH": req.path.strip(),
    }
    if req.mode == "auto":
        updates["EXNESS_MT5_LOGIN"] = ""
        updates["EXNESS_MT5_PASSWORD"] = ""
        updates["EXNESS_MT5_SERVER"] = ""
    else:
        updates["EXNESS_MT5_LOGIN"] = req.login.strip()
        updates["EXNESS_MT5_PASSWORD"] = req.password.strip()
        updates["EXNESS_MT5_SERVER"] = req.server.strip()

    for k, v in updates.items():
        os.environ[k] = v
    try:
        _upsert_dotenv(updates)
    except Exception:
        pass

    ok = exness_mt5_bridge.ensure_connected(force=True)
    market_data_engine.clear_all_caches()
    return {
        "connected": ok,
        "exness_mt5": exness_mt5_bridge.get_status(),
        "timestamp_utc": utc_now_iso(),
    }


@app.post("/api/dev/reconnect-mt5")
def api_dev_reconnect_mt5():
    ok = exness_mt5_bridge.ensure_connected(force=True)
    return {"connected": ok, "exness_mt5": exness_mt5_bridge.get_status(), "timestamp_utc": utc_now_iso()}


# ------------------------------------------------------------------
# TAB 14: INSTITUTIONAL TRADE JOURNAL & ANALYTICS
# ------------------------------------------------------------------
@app.get("/api/journal")
def api_journal():
    quote = model_to_dict(market_data_engine.get_live_quote())
    with _ledger_lock:
        state = _load_ledger()
        acc = _enrich_paper_account(state, quote)
        closed = list(state.get("closed_trades", []))

    pnls = [float(t.get("realized_pnl", 0.0)) for t in closed]
    wins = [p for p in pnls if p > 0]
    losses = [p for p in pnls if p < 0]
    gross_win = sum(wins)
    gross_loss = abs(sum(losses))
    pf = round(gross_win / gross_loss, 2) if gross_loss > 0 else (99.0 if gross_win > 0 else 0.0)
    wr = round((len(wins) / len(pnls)) * 100.0, 1) if pnls else 0.0
    expectancy = round(sum(pnls) / len(pnls), 2) if pnls else 0.0
    avg_win = round(sum(wins) / len(wins), 2) if wins else 0.0
    avg_loss = round(sum(losses) / len(losses), 2) if losses else 0.0

    longs = [t for t in closed if t.get("side") == "BUY"]
    shorts = [t for t in closed if t.get("side") == "SELL"]
    long_pnl = round(sum(float(t.get("realized_pnl", 0.0)) for t in longs), 2)
    short_pnl = round(sum(float(t.get("realized_pnl", 0.0)) for t in shorts), 2)

    # Chronological equity curve
    base_bal = float(load_settings().get("account_balance", 100000.0))
    running = base_bal
    eq_curve = [{"idx": 0, "equity": round(running, 2), "label": "Start"}]
    for idx, t in enumerate(reversed(closed), start=1):
        running += float(t.get("realized_pnl", 0.0))
        eq_curve.append({"idx": idx, "equity": round(running, 2), "label": t.get("id", f"T{idx}")})

    return {
        "timestamp_utc": utc_now_iso(),
        "account": acc,
        "stats": {
            "total_closed": len(closed),
            "win_rate_pct": wr,
            "profit_factor": pf,
            "net_realized_pnl": round(sum(pnls), 2),
            "expectancy_usd": expectancy,
            "avg_win_usd": avg_win,
            "avg_loss_usd": avg_loss,
            "best_trade_usd": round(max(pnls), 2) if pnls else 0.0,
            "worst_trade_usd": round(min(pnls), 2) if pnls else 0.0,
            "long_count": len(longs),
            "long_pnl": long_pnl,
            "short_count": len(shorts),
            "short_pnl": short_pnl,
        },
        "equity_curve": eq_curve,
        "closed_trades": closed[:100],
    }


@app.post("/api/journal/reset")
def api_journal_reset():
    base_bal = float(load_settings().get("account_balance", 100000.0))
    quote = model_to_dict(market_data_engine.get_live_quote())
    with _ledger_lock:
        state = {"balance": base_bal, "positions": [], "closed_trades": [], "alerts": [], "audit_log": []}
        _append_audit(state, "LEDGER_RESET", "PAPER", f"Paper ledger reset to ${base_bal:,.2f}.")
        _save_ledger(state)
        acc = _enrich_paper_account(state, quote)
    return {"status": "reset", "account": acc}

@app.post("/api/copilot")
def api_copilot(req: CopilotRequest):
    ctx = _build_full_context(req.timeframe)
    return run_ai_copilot(req.message, ctx, screenshot_base64=req.screenshot_base64)


# ------------------------------------------------------------------
# PAPER TRADING, KILL SWITCH, ALERTS & PERSISTENT SETTINGS
# ------------------------------------------------------------------
@app.get("/api/paper/account")
def api_paper_account():
    q = model_to_dict(market_data_engine.get_live_quote())
    with _ledger_lock:
        return _enrich_paper_account(_load_ledger(), q)


@app.post("/api/paper/order")
def api_paper_order(req: PaperOrderRequest):
    settings = load_settings()
    if settings.get("kill_switch_active"):
        return JSONResponse({"error": "KILL SWITCH ACTIVE — All order execution is halted."}, status_code=403)
    if not req.confirmed:
        return JSONResponse({"error": "Explicit user confirmation is required before order submission."}, status_code=400)
    if req.mode == "BROKER":
        secrets = get_env_secrets()
        if not (settings.get("broker_execution_enabled") and secrets["oanda_api_key"] and secrets["oanda_account_id"]):
            return JSONResponse(
                {"error": "Live broker execution is disabled. Configure OANDA_API_KEY + OANDA_ACCOUNT_ID on the server and enable broker mode explicitly."},
                status_code=403,
            )
    if req.lots > float(settings.get("max_position_lots", 5.0)):
        return JSONResponse(
            {"error": f"Order size ({req.lots} lots) exceeds configured max position limit ({settings['max_position_lots']} lots)."},
            status_code=400,
        )

    quote = model_to_dict(market_data_engine.get_live_quote())
    fill_px = req.entry_price
    if req.order_type == "MARKET" or fill_px is None:
        fill_px = (quote.get("ask") if req.side == "BUY" else quote.get("bid")) or quote.get("mid")
    if not fill_px or fill_px <= 0:
        return JSONResponse({"error": "Cannot execute market order while live XAUUSD quote is UNAVAILABLE."}, status_code=503)

    # C++20 Pre-Trade Risk Firewall (sub-microsecond check)
    with _ledger_lock:
        _st_pre = _load_ledger()
        _acc_pre = _enrich_paper_account(_st_pre, quote)
    gate = cpp_engine.evaluate_risk_gate(
        kill_switch_armed=bool(settings.get("kill_switch_active")),
        lots=float(req.lots),
        max_lots=float(settings.get("max_position_lots", 5.0)),
        entry_price=float(fill_px),
        stop_loss=float(req.stop_loss or 0.0),
        mid_price=float(quote.get("mid") or fill_px),
        spread_usd=float(quote.get("spread") or 0.0),
        max_spread_usd=10.0,
        equity=float(_acc_pre.get("equity") or 100000.0),
        daily_pnl=float(_acc_pre.get("unrealized_pnl") or 0.0) + float(_acc_pre.get("realized_pnl") or 0.0),
        daily_loss_limit_pct=float(settings.get("daily_loss_limit_pct", 3.0)),
        fat_finger_pct=3.5,
    )
    if not gate["allowed"]:
        return JSONResponse(
            {"error": f"C++20 Pre-Trade Risk Firewall REJECTED order: {', '.join(gate['reasons'])} ({gate['exec_us']}us)", "risk_gate": gate},
            status_code=403,
        )

    pos = {
        "id": f"XAU-{uuid.uuid4().hex[:8].upper()}",
        "symbol": "XAUUSD",
        "mode": "PAPER",
        "side": req.side,
        "order_type": req.order_type,
        "lots": round(req.lots, 2),
        "entry_price": round(float(fill_px), 2),
        "stop_loss": round(req.stop_loss, 2) if req.stop_loss else None,
        "take_profit": round(req.take_profit, 2) if req.take_profit else None,
        "opened_utc": utc_now_iso(),
        "rationale": req.rationale[:240],
        "quote_source": quote.get("source"),
    }

    with _ledger_lock:
        state = _load_ledger()
        state.setdefault("positions", []).insert(0, pos)
        _append_audit(
            state,
            "ORDER_FILLED",
            "PAPER",
            f"{req.side} {pos['lots']} lots XAUUSD @ ${pos['entry_price']:.2f} (SL: {pos['stop_loss']}, TP: {pos['take_profit']})",
        )
        _save_ledger(state)
        return {"status": "FILLED", "position": pos, "account": _enrich_paper_account(state, quote)}


@app.post("/api/paper/close/{pos_id}")
def api_paper_close(pos_id: str):
    quote = model_to_dict(market_data_engine.get_live_quote())
    with _ledger_lock:
        state = _load_ledger()
        target = next((p for p in state.get("positions", []) if p["id"] == pos_id), None)
        if not target:
            return JSONResponse({"error": f"Position {pos_id} not found."}, status_code=404)
        exit_px = (quote.get("bid") if target["side"] == "BUY" else quote.get("ask")) or quote.get("mid") or target["entry_price"]
        pnl = (exit_px - target["entry_price"]) * (1 if target["side"] == "BUY" else -1) * target["lots"] * OZ_PER_LOT
        state["positions"] = [p for p in state["positions"] if p["id"] != pos_id]
        state["balance"] = round(float(state.get("balance", 100000.0)) + pnl, 2)
        closed = dict(target)
        closed["exit_price"] = round(float(exit_px), 2)
        closed["realized_pnl"] = round(float(pnl), 2)
        closed["closed_utc"] = utc_now_iso()
        state.setdefault("closed_trades", []).insert(0, closed)
        _append_audit(state, "POSITION_CLOSED", "PAPER", f"Closed {pos_id} @ ${closed['exit_price']:.2f} | Realized P&L: ${closed['realized_pnl']:+.2f}")
        _save_ledger(state)
        return {"status": "CLOSED", "trade": closed, "account": _enrich_paper_account(state, quote)}


@app.post("/api/kill-switch")
def api_kill_switch(active: bool = Query(...)):
    settings = save_settings({"kill_switch_active": active})
    if active:
        autotrade_engine.disarm("Global Kill-Switch engaged by operator.")
    _invalidate_ws_cache()
    quote = model_to_dict(market_data_engine.get_live_quote())
    with _ledger_lock:
        state = _load_ledger()
        _append_audit(
            state,
            "KILL_SWITCH_ENGAGED" if active else "KILL_SWITCH_DISARMED",
            "SAFETY",
            "All order execution halted by operator." if active else "Kill switch disarmed by operator.",
        )
        _save_ledger(state)
    return {"kill_switch_active": settings["kill_switch_active"], "account": _enrich_paper_account(state, quote)}


@app.post("/api/alerts")
def api_add_alert(req: AlertCreateRequest):
    alert = {
        "id": f"ALT-{uuid.uuid4().hex[:6].upper()}",
        "price": round(req.price, 2),
        "condition": req.condition,
        "note": req.note[:120],
        "created_utc": utc_now_iso(),
        "triggered": False,
    }
    with _ledger_lock:
        state = _load_ledger()
        state.setdefault("alerts", []).insert(0, alert)
        _append_audit(state, "ALERT_CREATED", "SYSTEM", f"Price alert: XAUUSD {req.condition} ${alert['price']:.2f}")
        _save_ledger(state)
        return {"alert": alert, "alerts": state["alerts"]}


@app.delete("/api/alerts/{alert_id}")
def api_delete_alert(alert_id: str):
    with _ledger_lock:
        state = _load_ledger()
        state["alerts"] = [a for a in state.get("alerts", []) if a["id"] != alert_id]
        _save_ledger(state)
        return {"alerts": state["alerts"]}


@app.get("/api/settings")
def api_get_settings():
    return {"settings": load_settings(), "providers": get_provider_status()}


@app.post("/api/settings")
def api_update_settings(req: SettingsUpdateRequest):
    updated = save_settings(model_to_dict(req, exclude_none=True))
    _invalidate_ws_cache()
    return {"settings": updated, "providers": get_provider_status()}


# ------------------------------------------------------------------
# WEBSOCKET LIVE STREAM (/ws/xauusd)
# ------------------------------------------------------------------
# ------------------------------------------------------------------
# WALL STREET C++20 LOW-LATENCY CORE, WORKFLOW & TERMINATION ROUTES
# ------------------------------------------------------------------
class TerminateRequest(BaseModel):
    confirm: bool = False
    dry_run: bool = False


class BenchmarkRequest(BaseModel):
    iterations: int = 50000


@app.get("/api/system/cpp-status")
def api_system_cpp_status():
    return cpp_engine.get_status()


@app.post("/api/system/cpp-benchmark")
def api_system_cpp_benchmark(req: BenchmarkRequest = BenchmarkRequest()):
    return cpp_engine.run_benchmark(req.iterations)


@app.post("/api/system/flatten-and-kill")
def api_system_flatten_and_kill():
    """Emergency Wall Street Flatten-All Positions + Arm Kill-Switch protocol."""
    quote = model_to_dict(market_data_engine.get_live_quote())
    closed_count = 0
    total_realized = 0.0
    with _ledger_lock:
        state = _load_ledger()
        remaining = []
        for p in state.get("positions", []):
            exit_px = (quote.get("bid") if p["side"] == "BUY" else quote.get("ask")) or quote.get("mid") or p["entry_price"]
            sign = 1.0 if p["side"] == "BUY" else -1.0
            pnl = round((float(exit_px) - float(p["entry_price"])) * sign * float(p["lots"]) * 100.0, 2)
            state["balance"] = round(float(state.get("balance", 100000.0)) + pnl, 2)
            total_realized += pnl
            closed_count += 1
            closed_rec = dict(p)
            closed_rec["exit_price"] = round(float(exit_px), 2)
            closed_rec["pnl"] = pnl
            closed_rec["closed_utc"] = utc_now_iso()
            closed_rec["close_reason"] = "EMERGENCY_FLATTEN_KILL"
            state.setdefault("closed_trades", []).insert(0, closed_rec)
        state["positions"] = remaining
        _append_audit(
            state,
            "EMERGENCY_FLATTEN_KILL",
            "TERMINATION",
            f"Flattened {closed_count} position(s), realized ${total_realized:+.2f}, Kill-Switch ARMED.",
        )
        _save_ledger(state)
        account = _enrich_paper_account(state, quote)

    autotrade_engine.disarm("Emergency Flatten & Kill triggered.")
    mt5_flat = exness_mt5_bridge.flatten_all_positions() if exness_mt5_bridge.get_status().get("connected") else {"closed_count": 0}
    settings = load_settings()
    settings["kill_switch_active"] = True
    save_settings(settings)
    _invalidate_ws_cache()
    return {
        "status": "FLATTENED_AND_HALTED",
        "closed_positions": closed_count,
        "realized_pnl": round(total_realized, 2),
        "kill_switch_active": True,
        "account": account,
    }


@app.post("/api/system/terminate")
def api_system_terminate(req: TerminateRequest):
    """Graceful Wall Street Terminal Termination: flushes ledger, disconnects MT5, exits cleanly."""
    if not req.confirm:
        return JSONResponse({"error": "Explicit confirmation (confirm=true) is required to terminate server."}, status_code=400)

    with _ledger_lock:
        state = _load_ledger()
        _append_audit(state, "GRACEFUL_TERMINATION", "SYSTEM", "Operator initiated graceful server shutdown.")
        _save_ledger(state)

    autotrade_engine.stop_daemon()
    try:
        exness_mt5_bridge.shutdown()
    except Exception:
        pass

    if not req.dry_run:
        def _delayed_exit():
            import time as _t
            _t.sleep(0.4)
            os.kill(os.getpid(), signal.SIGINT)
        threading.Thread(target=_delayed_exit, daemon=True).start()

    return {
        "status": "TERMINATING" if not req.dry_run else "TERMINATION_DRY_RUN_OK",
        "ledger_flushed": True,
        "mt5_disconnected": True,
        "timestamp_utc": utc_now_iso(),
    }


@app.websocket("/ws/xauusd")
async def ws_xauusd(websocket: WebSocket):
    await websocket.accept()
    try:
        while True:
            quote = await asyncio.to_thread(lambda: model_to_dict(market_data_engine.get_live_quote()))
            sessions = get_gold_sessions()
            with _ledger_lock:
                state = _load_ledger()
                # Check price alerts
                mid = quote.get("mid")
                triggered_now = []
                if mid:
                    changed = False
                    for a in state.get("alerts", []):
                        if not a.get("triggered"):
                            if (a["condition"] == "ABOVE" and mid >= a["price"]) or (
                                a["condition"] == "BELOW" and mid <= a["price"]
                            ):
                                a["triggered"] = True
                                a["triggered_utc"] = utc_now_iso()
                                triggered_now.append(a)
                                _append_audit(state, "ALERT_TRIGGERED", "ALERT", f"XAUUSD hit ${mid:.2f} ({a['condition']} ${a['price']:.2f})")
                                changed = True
                    if changed:
                        _save_ledger(state)
                account = _enrich_paper_account(state, quote)

            await websocket.send_json({
                "type": "tick",
                "quote": quote,
                "sessions": sessions,
                "triggered_alerts": triggered_now,
                "paper_summary": {
                    "equity": account["equity"],
                    "unrealized_pnl": account["unrealized_pnl"],
                    "open_positions": len(account["positions"]),
                },
            })
            await asyncio.sleep(0.35)
    except WebSocketDisconnect:
        return
    except Exception:
        return




# ------------------------------------------------------------------
# METATRADER 5 (MT5) EXECUTION & 4-LAYER AUTO-TRADE ENGINE ROUTES
# ------------------------------------------------------------------
class MT5ConnectRequest(BaseModel):
    mode: str = "auto"  # "auto" (attach to open MT5) or "credentials"
    symbol: str = "XAUUSD"
    login: str = ""
    password: str = ""
    server: str = ""
    path: str = ""


class MT5OrderRequest(BaseModel):
    side: str
    lots: float = 0.10
    order_type: str = "market"
    price: float = 0.0
    stop_loss: float = 0.0
    take_profit: float = 0.0
    confirmed: bool = False


class AutoTradeConfigRequest(BaseModel):
    enabled: bool = False
    execution_target: str = "MT5_DEMO"
    live_confirmed: bool = False
    auto_breakeven: bool = True
    timeframe: str = "M15"
    min_confidence: float = 65.0
    max_lots: float = 0.50
    max_open_positions: int = 1
    cooldown_sec: int = 300
    max_daily_trades: int = 6
    poll_interval_sec: int = 10


def _execute_paper_shadow(order: Dict[str, Any]) -> Dict[str, Any]:
    quote = model_to_dict(market_data_engine.get_live_quote())
    fill_px = float(order.get("entry_price") or quote.get("mid") or 0.0)
    if fill_px <= 0:
        return {"ok": False, "error": "No live price for paper shadow execution."}
    pos = {
        "id": f"MT5S-{uuid.uuid4().hex[:6].upper()}",
        "symbol": "XAUUSD",
        "mode": "AUTO_MT5_SHADOW",
        "side": order["side"],
        "order_type": "MARKET",
        "lots": round(float(order["lots"]), 2),
        "entry_price": round(fill_px, 2),
        "stop_loss": round(float(order["stop_loss"]), 2) if order.get("stop_loss") else None,
        "take_profit": round(float(order["take_profit"]), 2) if order.get("take_profit") else None,
        "opened_utc": utc_now_iso(),
        "rationale": str(order.get("rationale") or "MT5 Shadow 4L")[:240],
        "quote_source": quote.get("source"),
    }
    with _ledger_lock:
        state = _load_ledger()
        state.setdefault("positions", []).insert(0, pos)
        _append_audit(
            state,
            "AUTOTRADE_FILLED",
            "MT5_SHADOW",
            f"{pos['side']} {pos['lots']} lots XAUUSD @ ${pos['entry_price']:.2f} (SL: {pos['stop_loss']}, TP: {pos['take_profit']})",
        )
        _save_ledger(state)
    return {"ok": True, "order_id": pos["id"], "position": pos}


autotrade_engine.bind_hooks(
    ctx_provider=lambda tf: _build_full_context(tf, force_refresh=False),
    paper_executor=_execute_paper_shadow,
)


@app.get("/api/mt5/status")
def api_mt5_status():
    st = exness_mt5_bridge.get_status()
    pos = exness_mt5_bridge.get_positions(symbol_only=True) if st.get("connected") else []
    acct = st.get("account") or {}
    settings = load_settings()
    eq = float(acct.get("equity") or settings.get("account_balance", 100000.0))
    bal = float(acct.get("balance") or eq)
    return {
        "mt5": st,
        "positions": pos,
        "autotrade": autotrade_engine.get_state(),
        "rulebook": rulebook_engine.get_summary(equity=eq, balance=bal),
        "learning": self_learning_engine.get_summary(),
        "timestamp_utc": utc_now_iso(),
    }


@app.post("/api/mt5/connect")
def api_mt5_connect(req: MT5ConnectRequest):
    updates = {
        "EXNESS_SYMBOL": req.symbol.strip() or "XAUUSD",
        "EXNESS_MT5_PATH": req.path.strip(),
    }
    if req.mode == "auto":
        updates["EXNESS_MT5_LOGIN"] = ""
        updates["EXNESS_MT5_PASSWORD"] = ""
        updates["EXNESS_MT5_SERVER"] = ""
    else:
        updates["EXNESS_MT5_LOGIN"] = req.login.strip()
        updates["EXNESS_MT5_PASSWORD"] = req.password.strip()
        updates["EXNESS_MT5_SERVER"] = req.server.strip()

    for k, v in updates.items():
        os.environ[k] = v
    try:
        _upsert_dotenv(updates)
    except Exception:
        pass

    ok = exness_mt5_bridge.ensure_connected(force=True)
    market_data_engine.clear_all_caches()
    _invalidate_ws_cache()
    st = exness_mt5_bridge.get_status()
    pos = exness_mt5_bridge.get_positions(symbol_only=True) if ok else []
    return {
        "connected": ok,
        "mt5": st,
        "positions": pos,
        "autotrade": autotrade_engine.get_state(),
    }


@app.post("/api/mt5/disconnect")
def api_mt5_disconnect():
    autotrade_engine.disarm("MetaTrader 5 disconnected by operator.")
    exness_mt5_bridge.shutdown()
    return {"connected": False, "mt5": exness_mt5_bridge.get_status(), "positions": [], "autotrade": autotrade_engine.get_state()}


@app.post("/api/mt5/order")
def api_mt5_order(req: MT5OrderRequest):
    settings = load_settings()
    if settings.get("kill_switch_active"):
        return JSONResponse({"error": "KILL SWITCH ACTIVE — MT5 order execution halted."}, status_code=403)
    if not req.confirmed:
        return JSONResponse({"error": "Explicit confirmation required before sending an MT5 order."}, status_code=400)
    st = exness_mt5_bridge.get_status()
    if not st.get("connected"):
        return JSONResponse({"error": "MetaTrader 5 is not connected."}, status_code=400)

    quote = model_to_dict(market_data_engine.get_live_quote())
    entry_px = req.price if (req.order_type.lower() == "limit" and req.price > 0) else float(quote.get("mid") or 0.0)
    acct = st.get("account") or {}
    equity = float(acct.get("equity") or settings.get("account_balance", 100000.0))
    gate = cpp_engine.evaluate_risk_gate(
        kill_switch_armed=bool(settings.get("kill_switch_active")),
        lots=float(req.lots),
        max_lots=float(settings.get("max_position_lots", 5.0)),
        entry_price=entry_px if entry_px > 0 else 2600.0,
        stop_loss=float(req.stop_loss or 0.0),
        mid_price=float(quote.get("mid") or entry_px or 2600.0),
        spread_usd=float(quote.get("spread") or 0.0),
        max_spread_usd=10.0,
        equity=equity,
        daily_pnl=float(acct.get("profit") or 0.0),
        daily_loss_limit_pct=float(settings.get("daily_loss_limit_pct", 3.0)),
        fat_finger_pct=3.5,
    )
    if not gate["allowed"]:
        return JSONResponse({"error": f"C++20 Firewall rejected MT5 order: {', '.join(gate['reasons'])}", "risk_gate": gate}, status_code=403)

    res = exness_mt5_bridge.place_order(
        side=req.side,
        lots=req.lots,
        order_type=req.order_type,
        price=req.price,
        stop_loss=req.stop_loss if req.stop_loss > 0 else None,
        take_profit=req.take_profit if req.take_profit > 0 else None,
        comment="QS_MANUAL",
    )
    if not res.get("ok"):
        return JSONResponse({"error": res.get("error", "MT5 order failed.")}, status_code=400)
    return res


@app.post("/api/mt5/close/{ticket}")
def api_mt5_close(ticket: int):
    res = exness_mt5_bridge.close_position(ticket)
    if not res.get("ok"):
        return JSONResponse({"error": res.get("error", "MT5 close failed.")}, status_code=400)
    return {"status": "CLOSED", **res, "positions": exness_mt5_bridge.get_positions(symbol_only=True)}


@app.post("/api/mt5/flatten")
def api_mt5_flatten():
    autotrade_engine.disarm("MT5 Flatten-All triggered.")
    res = exness_mt5_bridge.flatten_all_positions()
    return {"status": "FLATTENED", **res, "autotrade": autotrade_engine.get_state()}


@app.post("/api/autotrade/config")
def api_autotrade_config(req: AutoTradeConfigRequest):
    res = autotrade_engine.update_config(model_to_dict(req))
    if not res.get("ok"):
        return JSONResponse({"error": res.get("error", "MT5 Auto-Trade config rejected."), "autotrade": res.get("state")}, status_code=400)
    decision = None
    if req.enabled and autotrade_engine.enabled:
        try:
            ctx = _build_full_context(autotrade_engine.timeframe, force_refresh=False)
            decision = autotrade_engine.evaluate_once(ctx, manual_trigger=False)
        except Exception:
            pass
    return {"status": "UPDATED", "decision": decision, "autotrade": autotrade_engine.get_state()}


@app.post("/api/autotrade/evaluate-now")
def api_autotrade_evaluate_now():
    ctx = _build_full_context(autotrade_engine.timeframe, force_refresh=False)
    entry = autotrade_engine.evaluate_once(ctx, manual_trigger=True)
    return {"decision": entry, "autotrade": autotrade_engine.get_state()}




class RulebookUploadRequest(BaseModel):
    raw_text: str = ""
    filename: str = "uploaded_rules.json"


class LearningRetrainRequest(BaseModel):
    timeframe: str = "M15"


@app.get("/api/rules")
def api_get_rules():
    st = exness_mt5_bridge.get_status()
    acct = st.get("account") or {}
    settings = load_settings()
    eq = float(acct.get("equity") or settings.get("account_balance", 100000.0))
    bal = float(acct.get("balance") or eq)
    return rulebook_engine.get_summary(equity=eq, balance=bal)


@app.post("/api/rules")
def api_update_rules(payload: Dict[str, Any]):
    updated = rulebook_engine.update_rules(payload)
    autotrade_engine.sync_from_rulebook()
    st = exness_mt5_bridge.get_status()
    acct = st.get("account") or {}
    eq = float(acct.get("equity") or load_settings().get("account_balance", 100000.0))
    return {"status": "SAVED", "rules": updated, **rulebook_engine.get_summary(equity=eq)}


@app.post("/api/rules/upload")
def api_upload_rules(req: RulebookUploadRequest):
    try:
        res = rulebook_engine.upload_rules_text(req.raw_text)
    except Exception as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)
    autotrade_engine.sync_from_rulebook()
    st = exness_mt5_bridge.get_status()
    acct = st.get("account") or {}
    eq = float(acct.get("equity") or load_settings().get("account_balance", 100000.0))
    return {**res, "filename": req.filename, **rulebook_engine.get_summary(equity=eq)}


@app.get("/api/rules/export")
def api_export_rules():
    body = json.dumps(rulebook_engine.get_rules(), indent=2)
    return Response(
        content=body,
        media_type="application/json",
        headers={"Content-Disposition": 'attachment; filename="quantshelby_rulebook.json"'},
    )


@app.post("/api/rules/preset/{preset_id}")
def api_apply_rule_preset(preset_id: str):
    try:
        updated = rulebook_engine.apply_preset(preset_id)
    except KeyError as exc:
        return JSONResponse({"error": str(exc)}, status_code=404)
    autotrade_engine.sync_from_rulebook()
    st = exness_mt5_bridge.get_status()
    acct = st.get("account") or {}
    eq = float(acct.get("equity") or load_settings().get("account_balance", 100000.0))
    return {"status": "PRESET_APPLIED", "preset_id": preset_id, "rules": updated, **rulebook_engine.get_summary(equity=eq)}


@app.post("/api/rules/reset-lock")
def api_reset_rule_lock():
    st = exness_mt5_bridge.get_status()
    acct = st.get("account") or {}
    eq = float(acct.get("equity") or load_settings().get("account_balance", 100000.0))
    comp = rulebook_engine.reset_day_lock(equity=eq)
    return {"status": "UNLOCKED", "compliance_state": comp, **rulebook_engine.get_summary(equity=eq)}


@app.get("/api/learning/status")
def api_learning_status():
    return {"learning": self_learning_engine.get_summary(), "timestamp_utc": utc_now_iso()}


@app.post("/api/learning/retrain")
def api_learning_retrain(req: LearningRetrainRequest):
    tf = (req.timeframe or "M15").upper()
    series = market_data_engine.get_candles(tf, limit=250)
    res = self_learning_engine.retrain_from_candles(series.candles, timeframe=tf)
    if not res.get("ok"):
        return JSONResponse({"error": res.get("error", "Self-training failed.")}, status_code=400)
    return res


@app.post("/api/learning/sync-mt5")
def api_learning_sync_mt5():
    learned = autotrade_engine.sync_closed_deals_to_learning()
    return {"status": "SYNCED", "learned_new_deals": learned, "learning": self_learning_engine.get_summary()}


@app.post("/api/learning/reset")
def api_learning_reset():
    summary = self_learning_engine.reset_to_priors()
    return {"status": "RESET", "learning": summary}

def _prewarm_caches() -> None:
    try:
        _build_full_context("H1", force_refresh=True)
    except Exception:
        pass


@app.on_event("startup")
def _on_startup_prewarm() -> None:
    autotrade_engine.start_daemon()
    threading.Thread(target=_prewarm_caches, daemon=True).start()


if __name__ == "__main__":
    import uvicorn

    port = int(os.getenv("PORT", os.getenv("QUANTSHELBY_GOLD_PORT", "8080")))
    host = os.getenv("QUANTSHELBY_GOLD_HOST", "127.0.0.1")
    url = f"http://127.0.0.1:{port}"
    print(f"\n>>> QuantShelby GOLD (XAUUSD Institutional AI Terminal) running at {url} <<<\n")
    if not os.getenv("QUANTSHELBY_NO_BROWSER"):
        threading.Timer(1.5, lambda: webbrowser.open(url)).start()
    uvicorn.run(app, host=host, port=port, reload=False, log_level="info")
