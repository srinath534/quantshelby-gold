"""Wall Street 6-Stage Institutional Execution Workflow & Termination Engine.

Provides deterministic pre-trade workflow auditing, C++20 Pre-Trade Risk Firewall gating,
and emergency Flatten-All + Kill-Switch / Graceful Server Termination protocols.
"""
from __future__ import annotations

from typing import Any, Dict, List

from backend.cpp_bridge import cpp_engine
from backend.market_data import utc_now_iso


def evaluate_workflow_pipeline(
    quote: Dict[str, Any],
    signals: Dict[str, Any],
    account: Dict[str, Any],
    settings: Dict[str, Any],
    kill_switch_armed: bool,
    orderflow_cpp: Dict[str, Any] | None = None,
) -> Dict[str, Any]:
    """Evaluate the 6-stage Wall Street XAUUSD Execution Workflow live."""
    stages: List[Dict[str, Any]] = []

    # Stage 1: Market Data & Feed Integrity
    q_live = quote.get("status") == "LIVE" and bool(quote.get("mid"))
    spread = float(quote.get("spread") or 0.0)
    lat = quote.get("latency_ms")
    s1_status = "PASS" if (q_live and spread <= 3.5) else ("WARN" if q_live else "BLOCK")
    stages.append({
        "stage": "01",
        "name": "FEED INTEGRITY",
        "status": s1_status,
        "detail": f"{quote.get('source', 'Offline')} | Spr ${spread:.2f} | RTT {lat if lat is not None else '--'}ms",
    })

    # Stage 2: C++20 Microstructure Engine
    cpp_st = cpp_engine.get_status()
    if orderflow_cpp and orderflow_cpp.get("available"):
        s2_detail = f"{orderflow_cpp['engine']} | OBI {orderflow_cpp['obi']:+.2f} | {orderflow_cpp['exec_us']}µs"
        s2_status = "PASS"
    else:
        s2_detail = f"{cpp_st['mode']} | Last {cpp_st['last_exec_us']}µs"
        s2_status = "PASS" if cpp_st["native_cpp20"] else "WARN"
    stages.append({
        "stage": "02",
        "name": "C++20 MICROSTRUCTURE",
        "status": s2_status,
        "detail": s2_detail,
    })

    # Stage 3: Integrated Rule + 5-Family ML Signal Fusion
    fus = (signals or {}).get("integrated_fusion") or {}
    setup = (signals or {}).get("primary_setup") or {}
    action = setup.get("action", "WAIT")
    hard_conflict = bool(fus.get("hard_conflict", False))
    s3_status = "BLOCK" if hard_conflict else ("PASS" if action in ("BUY", "SELL") else "WARN")
    stages.append({
        "stage": "03",
        "name": "RULE + ML FUSION",
        "status": s3_status,
        "detail": f"{action} ({fus.get('alignment_status', 'WAIT')}) | Size {fus.get('size_label', '0.0x')}",
    })

    # Stage 4: C++20 Pre-Trade Risk Firewall
    equity = float(account.get("equity") or 100000.0)
    daily_pnl = float(account.get("unrealized_pnl") or 0.0) + float(account.get("realized_pnl") or 0.0)
    max_lots = float(settings.get("max_position_lots") or 5.0)
    dll_pct = float(settings.get("daily_loss_limit_pct") or 3.0)
    mid = float(quote.get("mid") or setup.get("entry_price") or 0.0)
    sl = float(setup.get("stop_loss") or 0.0)

    gate = cpp_engine.evaluate_risk_gate(
        kill_switch_armed=kill_switch_armed,
        lots=0.5,
        max_lots=max_lots,
        entry_price=mid,
        stop_loss=sl,
        mid_price=mid,
        spread_usd=spread,
        max_spread_usd=4.5,
        equity=equity,
        daily_pnl=daily_pnl,
        daily_loss_limit_pct=dll_pct,
        fat_finger_pct=2.0,
    )
    stages.append({
        "stage": "04",
        "name": "C++20 RISK FIREWALL",
        "status": "PASS" if gate["allowed"] else "BLOCK",
        "detail": f"{'PASS' if gate['allowed'] else ', '.join(gate['reasons'])} ({gate['exec_us']}µs)",
    })

    # Stage 5: Paper OMS / Position State
    open_cnt = len(account.get("positions") or [])
    stages.append({
        "stage": "05",
        "name": "EXECUTION / OMS",
        "status": "BLOCK" if kill_switch_armed else "PASS",
        "detail": f"Open Pos: {open_cnt} | Equity ${equity:,.2f} | Confirmation Gate ON",
    })

    # Stage 6: Termination & Flatten Readiness
    stages.append({
        "stage": "06",
        "name": "TERMINATION PROTOCOL",
        "status": "BLOCK" if kill_switch_armed else "PASS",
        "detail": "KILL-SWITCH ARMED (HALTED)" if kill_switch_armed else "ARMED & READY (Flatten + Graceful Exit)",
    })

    blocked = any(st["status"] == "BLOCK" for st in stages)
    warned = any(st["status"] == "WARN" for st in stages)
    overall = "HALTED / BLOCKED" if blocked else ("STANDBY / CAUTION" if warned else "PRODUCTION READY")

    return {
        "timestamp_utc": utc_now_iso(),
        "overall_status": overall,
        "kill_switch_armed": kill_switch_armed,
        "cpp_engine": cpp_st,
        "risk_gate_sample": gate,
        "stages": stages,
    }
