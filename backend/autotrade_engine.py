"""Institutional 4-Layer Integrated Auto-Trade Daemon — Exclusively for MetaTrader 5 (MT5).

Wall Street Production Architecture:
  - Defaults strictly to DISABLED (enabled=False) and MT5_DEMO.
  - Enforces the full Institutional Rulebook (`rulebook_engine`):
      * Max Daily Loss (% / $) with auto-flatten & day lock
      * Max Overall / Trailing Drawdown (% / $)
      * Consistency Rule (Max Single-Day Share of Total Profit %) + Daily Profit Cap
      * Max Consecutive Losses, Session Whitelist, Friday Close Guard, Spread & Min R:R Gates
  - Multi-Trade Scaling & Pyramiding:
      * Supports multiple concurrent positions (`max_open_positions`, default 3, up to 10)
      * Enforces `min_pyramid_spacing_atr` and `max_total_open_risk_pct` across all open trades
  - Autonomous Trade Repair & Active Position Management ("Position Doctor"):
      1. Missing SL/TP Auto-Repair (attaches ATR-based hard SL/TP immediately)
      2. Adaptive Breakeven Lock (+1.0R -> SL moved to entry ± $0.50)
      3. Dynamic ATR Trailing Stop (+1.5R+ -> trails behind price at trailing_stop_atr_mult * ATR)
      4. Regime-Flip Emergency Cut (closes underwater wrong-way position on high-conf opposite signal)
      5. Controlled Risk-Capped Recovery Scale-In (1-leg pullback recovery + combined TP re-anchor)
  - Online Self-Training (`self_learning_engine`):
      * Adapts confidence, 4-layer weights, Regime x Session edge matrix, and PPO SL/TP/risk policy
      * Automatically ingests closed MT5 deals (`magic == QS_MT5_MAGIC`) into Experience Replay
"""
from __future__ import annotations

import threading
import time
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional

from backend.cpp_bridge import cpp_engine
from backend.exness_mt5 import QS_MT5_MAGIC, exness_mt5_bridge
from backend.market_data import utc_now_iso
from backend.rulebook_engine import primary_session_label, rulebook_engine
from backend.self_learning_engine import self_learning_engine


class AutoTradeEngine:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        rules = rulebook_engine.get_rules()
        self.enabled: bool = False
        self.execution_target: str = "MT5_DEMO"  # MT5_DEMO | PAPER_SHADOW | MT5_LIVE
        self.live_confirmed: bool = False
        self.auto_breakeven: bool = bool(rules.get("auto_breakeven", True))
        self.timeframe: str = "M15"
        self.min_confidence: float = float(rules.get("min_confidence_pct", 62.0))
        self.max_lots: float = float(rules.get("max_lots", 1.00))
        self.max_open_positions: int = int(rules.get("max_open_positions", 3))
        self.cooldown_sec: int = int(rules.get("cooldown_sec", 180))
        self.max_daily_trades: int = int(rules.get("max_daily_trades", 6))
        self.poll_interval_sec: int = 5

        self._last_trade_ts: float = 0.0
        self._daily_date: str = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        self._daily_trade_count: int = 0
        self._recovery_legs_by_side: Dict[str, int] = {"BUY": 0, "SELL": 0}
        self._trades_since_wfo: int = 0
        self.last_eval_utc: Optional[str] = None
        self.last_decision: str = "IDLE (MT5 AUTO-TRADE OFF)"
        self.decision_log: List[Dict[str, Any]] = []
        self.repair_log: List[Dict[str, Any]] = []

        self._thread: Optional[threading.Thread] = None
        self._stop_evt = threading.Event()
        self._ctx_provider: Optional[Callable[[str], Dict[str, Any]]] = None
        self._paper_executor: Optional[Callable[[Dict[str, Any]], Dict[str, Any]]] = None

    def bind_hooks(
        self,
        ctx_provider: Callable[[str], Dict[str, Any]],
        paper_executor: Callable[[Dict[str, Any]], Dict[str, Any]],
    ) -> None:
        self._ctx_provider = ctx_provider
        self._paper_executor = paper_executor

    def sync_from_rulebook(self) -> None:
        """Keep quick auto-trade fields synchronized whenever the Rulebook is updated or uploaded."""
        rules = rulebook_engine.get_rules()
        with self._lock:
            self.auto_breakeven = bool(rules.get("auto_breakeven", self.auto_breakeven))
            self.min_confidence = float(rules.get("min_confidence_pct", self.min_confidence))
            self.max_lots = float(rules.get("max_lots", self.max_lots))
            self.max_open_positions = int(rules.get("max_open_positions", self.max_open_positions))
            self.cooldown_sec = int(rules.get("cooldown_sec", self.cooldown_sec))
            self.max_daily_trades = int(rules.get("max_daily_trades", self.max_daily_trades))

    def start_daemon(self) -> None:
        with self._lock:
            if self._thread and self._thread.is_alive():
                return
            self._stop_evt.clear()
            self._thread = threading.Thread(target=self._loop, name="QS-MT5-AutoTrade", daemon=True)
            self._thread.start()

    def stop_daemon(self) -> None:
        self._stop_evt.set()
        with self._lock:
            self.enabled = False
            self.last_decision = "DISARMED (STOPPED)"

    def disarm(self, reason: str = "Operator disarmed MT5 auto-trade.") -> None:
        with self._lock:
            self.enabled = False
            self.last_decision = f"DISARMED: {reason}"
            self._record("DISARMED", reason, {})

    def _record(self, action: str, detail: str, meta: Dict[str, Any]) -> Dict[str, Any]:
        entry = {
            "timestamp_utc": utc_now_iso(),
            "action": action,
            "detail": detail,
            "target": self.execution_target,
            "timeframe": self.timeframe,
            "meta": meta,
        }
        self.decision_log.insert(0, entry)
        self.decision_log = self.decision_log[:60]
        self.last_eval_utc = entry["timestamp_utc"]
        self.last_decision = f"{action}: {detail}"
        return entry

    def _record_repair(self, repair_type: str, detail: str, meta: Dict[str, Any]) -> None:
        entry = {
            "timestamp_utc": utc_now_iso(),
            "type": repair_type,
            "detail": detail,
            "meta": meta,
        }
        self.repair_log.insert(0, entry)
        self.repair_log = self.repair_log[:40]
        self._record(f"REPAIR_{repair_type}", detail, meta)

    def update_config(self, cfg: Dict[str, Any]) -> Dict[str, Any]:
        rule_patch: Dict[str, Any] = {}
        with self._lock:
            if "execution_target" in cfg and cfg["execution_target"] in ("MT5_DEMO", "PAPER_SHADOW", "MT5_LIVE"):
                self.execution_target = cfg["execution_target"]
            if "live_confirmed" in cfg:
                self.live_confirmed = bool(cfg["live_confirmed"])
            if "auto_breakeven" in cfg:
                self.auto_breakeven = bool(cfg["auto_breakeven"])
                rule_patch["auto_breakeven"] = self.auto_breakeven
            if "timeframe" in cfg and str(cfg["timeframe"]).upper() in ("M5", "M15", "M30", "H1", "H4"):
                self.timeframe = str(cfg["timeframe"]).upper()
            if "min_confidence" in cfg:
                self.min_confidence = max(45.0, min(95.0, float(cfg["min_confidence"])))
                rule_patch["min_confidence_pct"] = self.min_confidence
            if "max_lots" in cfg:
                self.max_lots = max(0.01, min(20.0, round(float(cfg["max_lots"]), 2)))
                rule_patch["max_lots"] = self.max_lots
            if "max_open_positions" in cfg:
                self.max_open_positions = max(1, min(10, int(cfg["max_open_positions"])))
                rule_patch["max_open_positions"] = self.max_open_positions
            if "cooldown_sec" in cfg:
                self.cooldown_sec = max(10, min(14400, int(cfg["cooldown_sec"])))
                rule_patch["cooldown_sec"] = self.cooldown_sec
            if "max_daily_trades" in cfg:
                self.max_daily_trades = max(1, min(100, int(cfg["max_daily_trades"])))
                rule_patch["max_daily_trades"] = self.max_daily_trades
            if "poll_interval_sec" in cfg:
                self.poll_interval_sec = max(5, min(300, int(cfg["poll_interval_sec"])))

            if "enabled" in cfg:
                want = bool(cfg["enabled"])
                if want and self.execution_target == "MT5_LIVE" and not self.live_confirmed:
                    self.enabled = False
                    self._record("BLOCKED", "MT5_LIVE requires explicit live_confirmed=true.", {})
                    return {"ok": False, "error": "Explicit live_confirmed=true is required to arm MT5_LIVE real-money auto-trade.", "state": self.get_state_unlocked()}
                if want and self.execution_target in ("MT5_DEMO", "MT5_LIVE"):
                    st = exness_mt5_bridge.get_status()
                    if not st.get("connected"):
                        self.enabled = False
                        self._record("BLOCKED", "MetaTrader 5 is not connected.", {})
                        return {"ok": False, "error": "Connect MetaTrader 5 first (or choose PAPER_SHADOW for offline dry-run).", "state": self.get_state_unlocked()}
                    if not st.get("trade_allowed"):
                        self.enabled = False
                        self._record("BLOCKED", "MT5 'Algo Trading' button is OFF in MetaTrader 5.", {})
                        return {"ok": False, "error": "Enable the green 'Algo Trading' button inside MetaTrader 5 before arming.", "state": self.get_state_unlocked()}
                    if self.execution_target == "MT5_DEMO" and st.get("trade_mode") == "REAL":
                        self.enabled = False
                        return {"ok": False, "error": "Connected MT5 account is a REAL account — switch target to MT5_LIVE + confirm to trade real funds.", "state": self.get_state_unlocked()}
                self.enabled = want
                if want and (not self._thread or not self._thread.is_alive()):
                    self._stop_evt.clear()
                    self._thread = threading.Thread(target=self._loop, name="QS-MT5-AutoTrade", daemon=True)
                    self._thread.start()
                self._record("ARMED" if want else "DISARMED", f"MT5 Auto-Trade {'ARMED' if want else 'DISARMED'} ({self.execution_target}, {self.timeframe}, min {self.min_confidence:.0f}%, max {self.max_open_positions} pos).", {})

            state_out = self.get_state_unlocked()

        if rule_patch:
            rulebook_engine.update_rules(rule_patch)
        return {"ok": True, "state": state_out}

    def sync_closed_deals_to_learning(self) -> int:
        """Pull recently closed MT5 deals and feed them into Self-Training + Rulebook compliance."""
        if not exness_mt5_bridge.get_status().get("connected"):
            return 0
        deals = exness_mt5_bridge.get_closed_deals(hours_back=48, magic_filter=QS_MT5_MAGIC)
        learned_count = 0
        for d in deals:
            dticket = int(d.get("deal_ticket") or 0)
            if dticket <= 0 or self_learning_engine.is_deal_processed(dticket):
                continue
            pos_id = str(d.get("position_id") or dticket)
            net_pnl = float(d.get("net_pnl") or 0.0)
            res = self_learning_engine.record_trade_outcome(
                trade_id=pos_id,
                net_pnl_usd=net_pnl,
                exit_price=float(d.get("price") or 0.0),
                exit_reason=d.get("comment") or "MT5_CLOSED",
                source="MT5",
                deal_ticket=dticket,
            )
            if res.get("ok"):
                rulebook_engine.record_closed_trade(net_pnl)
                learned_count += 1
                self._trades_since_wfo += 1
                with self._lock:
                    self._record("SELF_TRAINED", res.get("note", "Learned closed MT5 trade."), {"deal_ticket": dticket, "net_pnl": net_pnl})
        return learned_count

    def _manage_and_repair_positions(self, ctx: Dict[str, Any], rules: Dict[str, Any], compliance: Dict[str, Any]) -> None:
        """Autonomous Position Doctor: repairs missing SL/TP, locks breakeven, trails ATR stops,
        cuts wrong-way trades on high-confidence regime flips, and runs risk-capped 1-leg recovery."""
        if not exness_mt5_bridge.get_status().get("connected"):
            return
        positions = exness_mt5_bridge.get_positions(symbol_only=True)
        qs_positions = [p for p in positions if p.get("magic") == QS_MT5_MAGIC]
        if not qs_positions:
            self._recovery_legs_by_side = {"BUY": 0, "SELL": 0}
            return

        signals = ctx.get("signals") or {}
        setup = signals.get("primary_setup") or {}
        layers = signals.get("layers") or {}
        ai_side = str(setup.get("action") or setup.get("signal") or "WAIT").upper()
        ai_conf = float(setup.get("confidence_pct") or setup.get("confidence") or 0.0)
        regime = str((layers.get("layer_1_regime") or {}).get("regime") or "TRENDING").upper()
        atr = float((ctx.get("technicals") or {}).get("atr_14") or (layers.get("layer_4_execution_ppo") or {}).get("atr_14") or 12.0)
        atr = max(2.0, atr)

        ppo_pol = self_learning_engine.get_summary().get("ppo_policy") or {}
        sl_mult = float(ppo_pol.get("sl_atr_mult", 1.25))
        tp_mult = float(ppo_pol.get("tp_atr_mult", 2.25))
        be_trigger_r = float(rules.get("breakeven_trigger_r", 1.0))
        trail_on = bool(rules.get("trailing_stop_enabled", True))
        trail_mult = float(rules.get("trailing_stop_atr_mult", 0.85))
        repair_on = bool(rules.get("auto_repair_enabled", True))
        flip_cut_on = bool(rules.get("regime_flip_cut_enabled", True))
        recovery_on = bool(rules.get("recovery_scale_in_enabled", True))
        max_rec_legs = int(rules.get("max_recovery_legs", 1))

        for p in qs_positions:
            ticket = int(p["ticket"])
            side = str(p["side"]).upper()
            entry = float(p["entry_price"])
            curr = float(p["current_price"])
            sl = float(p.get("sl") or 0.0)
            tp = float(p.get("tp") or 0.0)
            profit = float(p.get("profit") or 0.0)

            # Repair 1: Missing SL or TP -> attach ATR-based protective levels immediately
            if repair_on and (sl <= 0 or tp <= 0):
                new_sl = sl if sl > 0 else round(entry - sl_mult * atr if side == "BUY" else entry + sl_mult * atr, 2)
                new_tp = tp if tp > 0 else round(entry + tp_mult * atr if side == "BUY" else entry - tp_mult * atr, 2)
                res = exness_mt5_bridge.modify_position_sl_tp(ticket, sl=new_sl, tp=new_tp)
                if res.get("ok"):
                    self._record_repair("ATTACH_SLTP", f"MT5 #{ticket} {side} missing stops repaired -> SL ${new_sl:.2f}, TP ${new_tp:.2f}.", {"ticket": ticket})
                    sl, tp = new_sl, new_tp

            # Repair 2: Regime-Flip Emergency Cut (wrong-way losing trade vs high-confidence opposite AI verdict)
            opposite = (side == "BUY" and ai_side == "SELL") or (side == "SELL" and ai_side == "BUY")
            if repair_on and flip_cut_on and opposite and ai_conf >= 70.0 and profit < -10.0:
                res = exness_mt5_bridge.close_position(ticket)
                if res.get("ok"):
                    self._record_repair(
                        "REGIME_FLIP_CUT",
                        f"Closed wrong-way MT5 #{ticket} {side} (${profit:+.2f}) — 4L AI flipped to {ai_side} ({ai_conf:.1f}% conf, {regime}).",
                        {"ticket": ticket, "profit": profit},
                    )
                    continue

            # Repair 3: Adaptive Breakeven Lock (+be_trigger_r R)
            if self.auto_breakeven and sl > 0:
                if side == "BUY" and sl < entry:
                    risk = entry - sl
                    if risk > 0.5 and (curr - entry) >= risk * be_trigger_r:
                        new_sl = round(entry + 0.50, 2)
                        res = exness_mt5_bridge.modify_position_sl_tp(ticket, sl=new_sl)
                        if res.get("ok"):
                            self._record_repair("BREAKEVEN", f"MT5 #{ticket} BUY hit +{be_trigger_r:.1f}R -> SL locked at ${new_sl:.2f}.", {"ticket": ticket})
                            sl = new_sl
                elif side == "SELL" and sl > entry:
                    risk = sl - entry
                    if risk > 0.5 and (entry - curr) >= risk * be_trigger_r:
                        new_sl = round(entry - 0.50, 2)
                        res = exness_mt5_bridge.modify_position_sl_tp(ticket, sl=new_sl)
                        if res.get("ok"):
                            self._record_repair("BREAKEVEN", f"MT5 #{ticket} SELL hit +{be_trigger_r:.1f}R -> SL locked at ${new_sl:.2f}.", {"ticket": ticket})
                            sl = new_sl

            # Repair 4: Dynamic ATR Trailing Stop (once >= +1.5R in profit)
            if trail_on and sl > 0:
                trail_dist = max(2.0, trail_mult * atr)
                if side == "BUY" and (curr - entry) >= 1.5 * atr:
                    candidate = round(curr - trail_dist, 2)
                    if candidate > sl + 0.50 and candidate > entry:
                        res = exness_mt5_bridge.modify_position_sl_tp(ticket, sl=candidate)
                        if res.get("ok"):
                            self._record_repair("ATR_TRAIL", f"MT5 #{ticket} BUY trailed SL -> ${candidate:.2f} (price ${curr:.2f}).", {"ticket": ticket})
                elif side == "SELL" and (entry - curr) >= 1.5 * atr:
                    candidate = round(curr + trail_dist, 2)
                    if candidate < sl - 0.50 and candidate < entry:
                        res = exness_mt5_bridge.modify_position_sl_tp(ticket, sl=candidate)
                        if res.get("ok"):
                            self._record_repair("ATR_TRAIL", f"MT5 #{ticket} SELL trailed SL -> ${candidate:.2f} (price ${curr:.2f}).", {"ticket": ticket})

        # Repair 5: Controlled 1-Leg Recovery Scale-In + Combined TP Re-Anchor (only if compliance OK & AI still confirms direction)
        if (
            repair_on
            and recovery_on
            and self.enabled
            and compliance.get("allowed")
            and regime != "HIGH_VOL_SHOCK"
            and ai_side in ("BUY", "SELL")
            and ai_conf >= 68.0
            and len(qs_positions) < int(rules.get("max_open_positions", self.max_open_positions))
            and self._recovery_legs_by_side.get(ai_side, 0) < max_rec_legs
        ):
            same_side = [p for p in qs_positions if str(p["side"]).upper() == ai_side]
            if same_side:
                anchor = same_side[0]
                a_entry = float(anchor["entry_price"])
                a_curr = float(anchor["current_price"])
                adverse = (a_entry - a_curr) if ai_side == "BUY" else (a_curr - a_entry)
                if 0.65 * atr <= adverse <= 1.15 * atr:
                    rec_lots = max(float(rules.get("min_lots", 0.01)), round(float(anchor["lots"]) * 0.5, 2))
                    rec_lots = min(rec_lots, float(rules.get("max_lots", self.max_lots)))
                    total_lots = float(anchor["lots"]) + rec_lots
                    weighted_entry = ((a_entry * float(anchor["lots"])) + (a_curr * rec_lots)) / max(0.01, total_lots)
                    combined_tp = round(weighted_entry + (0.55 * atr if ai_side == "BUY" else -0.55 * atr), 2)
                    rec_sl = float(anchor.get("sl") or round(a_curr - (sl_mult * atr if ai_side == "BUY" else -sl_mult * atr), 2))
                    res = exness_mt5_bridge.place_order(
                        side=ai_side,
                        lots=rec_lots,
                        order_type="market",
                        stop_loss=rec_sl,
                        take_profit=combined_tp,
                        comment="QS_REPAIR_LEG",
                        magic=QS_MT5_MAGIC,
                    )
                    if res.get("ok"):
                        self._recovery_legs_by_side[ai_side] = self._recovery_legs_by_side.get(ai_side, 0) + 1
                        # Re-anchor original position TP to combined recovery target
                        exness_mt5_bridge.modify_position_sl_tp(int(anchor["ticket"]), tp=combined_tp)
                        self_learning_engine.register_trade_entry(
                            str(res.get("ticket")),
                            {
                                "side": ai_side,
                                "entry_price": float(res.get("fill_price") or a_curr),
                                "stop_loss": rec_sl,
                                "take_profit": combined_tp,
                                "lots": rec_lots,
                                "atr": atr,
                                "regime": regime,
                                "session": primary_session_label(),
                                "confidence_pct": ai_conf,
                                "source": "MT5",
                                "is_recovery_leg": True,
                            },
                        )
                        self._record_repair(
                            "RECOVERY_LEG",
                            f"Added risk-capped {rec_lots}L recovery {ai_side} #{res.get('ticket')} @ ${res.get('fill_price'):.2f}; re-anchored combined TP -> ${combined_tp:.2f}.",
                            {"ticket": res.get("ticket"), "combined_tp": combined_tp},
                        )

    def _loop(self) -> None:
        while not self._stop_evt.is_set():
            interval = self.poll_interval_sec
            if self._ctx_provider is not None:
                try:
                    # Always sync closed MT5 deals for online self-training even when disarmed
                    self.sync_closed_deals_to_learning()
                    if self.enabled:
                        ctx = self._ctx_provider(self.timeframe)
                        self.evaluate_once(ctx, manual_trigger=False)
                except Exception as exc:
                    with self._lock:
                        self._record("LOOP_ERROR", str(exc)[:140], {})
            self._stop_evt.wait(timeout=max(5, interval))

    def evaluate_once(self, ctx: Dict[str, Any], manual_trigger: bool = False) -> Dict[str, Any]:
        rules = rulebook_engine.get_rules()
        self.sync_from_rulebook()

        with self._lock:
            today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
            if today != self._daily_date:
                self._daily_date = today
                self._daily_trade_count = 0

            settings = ctx.get("settings") or {}
            quote = ctx.get("quote") or {}
            signals = ctx.get("signals") or {}
            account = ctx.get("paper_account") or {}
            mt5_st = exness_mt5_bridge.get_status()
            mt5_acct = mt5_st.get("account") or {}

            equity = float(mt5_acct.get("equity") or account.get("equity") or settings.get("account_balance", 100000.0))
            balance = float(mt5_acct.get("balance") or account.get("balance") or equity)
            spread_usd = float(quote.get("spread") or 0.0)

            # Evaluate full institutional Rulebook Compliance first
            compliance = rulebook_engine.evaluate_compliance(
                equity=equity,
                balance=balance,
                spread_usd=spread_usd,
            )

            # Enforce hard Rulebook breach (Max Daily Loss / Max Overall Drawdown / Friday Close)
            if compliance["hard_breach"] and self.enabled:
                action = compliance["breach_action"]
                reason_txt = "; ".join(compliance["violations"])
                if action in ("FLATTEN_AND_LOCK_DAY", "FLATTEN_AND_KILL_SWITCH"):
                    if self.execution_target in ("MT5_DEMO", "MT5_LIVE") and mt5_st.get("connected"):
                        exness_mt5_bridge.flatten_all_positions()
                self.enabled = False
                return self._record("RULEBOOK_HARD_LOCK", f"{action}: {reason_txt}", {"compliance": compliance["metrics"]})

            # Run Autonomous Trade Repair & Active Position Management on open MT5 positions
            if self.execution_target in ("MT5_DEMO", "MT5_LIVE") and mt5_st.get("connected"):
                self._manage_and_repair_positions(ctx, rules, compliance)

            # Gate 1: Kill-Switch & Armed status
            if settings.get("kill_switch_active"):
                self.enabled = False
                return self._record("SKIP_KILL_SWITCH", "Global Kill-Switch is ACTIVE — MT5 auto-trade disarmed.", {})
            if not self.enabled and not manual_trigger:
                return self._record("IDLE", "MT5 Auto-Trade is disarmed.", {})

            # Gate 2: Institutional Rulebook Check (Daily Loss, Overall DD, Consistency, Session, Spread, Losing Streak)
            if not compliance["allowed"]:
                return self._record("SKIP_RULEBOOK", " | ".join(compliance["violations"][:2]), {"compliance": compliance["metrics"]})

            # Gate 3: Integrated 4-Layer Signal availability & actionability
            if not signals.get("available"):
                return self._record("SKIP_NO_DATA", signals.get("error") or "No verified XAUUSD candles.", {})

            setup = signals.get("primary_setup") or {}
            layers = signals.get("layers") or {}
            side = str(setup.get("action") or setup.get("signal") or "WAIT").upper()
            raw_conf = setup.get("confidence_pct")
            if raw_conf is None:
                raw_conf = setup.get("confidence")
            base_conf = float(raw_conf or 0.0)
            regime = str((layers.get("layer_1_regime") or {}).get("regime") or "TRENDING").upper()
            session = primary_session_label()
            l2 = layers.get("layer_2_macro_sentiment") or {}
            breaker_dict = l2.get("news_circuit_breaker") or {}
            breaker_active = bool(l2.get("circuit_breaker_active") or breaker_dict.get("active"))
            breaker_reason = l2.get("circuit_breaker_reason") or breaker_dict.get("reason") or "High-impact news / spread shock"
            ppo = layers.get("layer_4_execution_ppo") or {}
            atr = max(2.0, float((ctx.get("technicals") or {}).get("atr_14") or ppo.get("atr_14") or 12.0))

            # Online Self-Training Adaptation Hook
            adapt = self_learning_engine.get_live_adaptation(
                regime=regime,
                session=session,
                base_confidence_pct=base_conf,
                enabled=bool(rules.get("self_training_enabled", True)),
                block_negative_cells=bool(rules.get("block_negative_edge_cells", True)),
            )
            conf = float(adapt["adjusted_confidence_pct"])
            meta = {
                "signal": side,
                "base_confidence": base_conf,
                "confidence": conf,
                "conf_delta": adapt["confidence_delta"],
                "ai_gen": adapt["generation"],
                "regime": regime,
                "session": session,
                "mid": quote.get("mid"),
            }

            if side not in ("BUY", "SELL"):
                return self._record("SKIP_WAIT", f"4-Layer Integrated Verdict is WAIT ({conf:.1f}% conf, {regime}, Gen #{adapt['generation']}).", meta)
            if adapt["cell_blocked"]:
                return self._record("SKIP_SELF_LEARN", adapt["cell_reason"], meta)
            if conf < self.min_confidence:
                return self._record("SKIP_CONFIDENCE", f"{side} confidence {conf:.1f}% (base {base_conf:.1f}%, Δ{adapt['confidence_delta']:+.1f}%) < threshold {self.min_confidence:.0f}%.", meta)

            # Gate 4: Layer 2 News / Spread Circuit Breaker (respecting rulebook toggle)
            if breaker_active and bool(rules.get("news_blackout_enabled", True)):
                return self._record("SKIP_NEWS_BREAKER", f"News/Spread Circuit Breaker ACTIVE: {breaker_reason}.", meta)

            # Gate 5: Cooldown & Daily Cap
            now = time.time()
            if (now - self._last_trade_ts) < self.cooldown_sec:
                rem = int(self.cooldown_sec - (now - self._last_trade_ts))
                return self._record("SKIP_COOLDOWN", f"Cooldown active ({rem}s remaining).", meta)
            if self._daily_trade_count >= self.max_daily_trades:
                return self._record("SKIP_DAILY_CAP", f"Daily trade cap reached ({self._daily_trade_count}/{self.max_daily_trades}).", meta)

            # Gate 6: Multi-Trade Open Positions, Pyramid Spacing & Total Open Risk Cap
            if self.execution_target in ("MT5_DEMO", "MT5_LIVE"):
                if not mt5_st.get("connected"):
                    return self._record("SKIP_DISCONNECTED", "MetaTrader 5 is not connected.", meta)
                open_pos = exness_mt5_bridge.get_positions(symbol_only=True)
            else:
                open_pos = account.get("positions") or []

            if len(open_pos) >= self.max_open_positions:
                return self._record("SKIP_MAX_POS", f"Open positions ({len(open_pos)}) >= max ({self.max_open_positions}).", meta)

            entry_px = float((quote.get("ask") if side == "BUY" else quote.get("bid")) or quote.get("mid") or setup.get("entry_price") or setup.get("entry") or 0.0)
            if entry_px <= 0:
                return self._record("SKIP_NO_LEVELS", "Missing valid live entry price.", meta)

            # Enforce minimum ATR spacing between stacked multi-trades so we don't duplicate at the exact same tick
            min_space = float(rules.get("min_pyramid_spacing_atr", 0.40)) * atr
            for p in open_pos:
                if str(p.get("side", "")).upper() == side:
                    p_entry = float(p.get("entry_price") or 0.0)
                    if abs(entry_px - p_entry) < min_space:
                        return self._record(
                            "SKIP_PYRAMID_SPACING",
                            f"Existing {side} @ ${p_entry:.2f} within {min_space:.2f} ({rules.get('min_pyramid_spacing_atr', 0.40)}x ATR) spacing.",
                            meta,
                        )

            # Compute PPO + Self-Learned ATR SL/TP and Risk-Capped Lot Size
            sl_dist = max(2.0, float(adapt["ppo_sl_atr_mult"]) * atr)
            tp_dist = max(sl_dist * float(rules.get("min_risk_reward", 1.4)), float(adapt["ppo_tp_atr_mult"]) * atr)
            sl_px = round(entry_px - sl_dist if side == "BUY" else entry_px + sl_dist, 2)
            tp_px = round(entry_px + tp_dist if side == "BUY" else entry_px - tp_dist, 2)
            rr_actual = round(tp_dist / max(0.01, sl_dist), 2)

            if rr_actual < float(rules.get("min_risk_reward", 1.4)):
                return self._record("SKIP_MIN_RR", f"Setup R:R {rr_actual:.2f} < rulebook min {rules.get('min_risk_reward')}.", meta)

            sizing_mode = str(rules.get("lot_sizing_mode", "PPO_ADAPTIVE")).upper()
            risk_pct = float(rules.get("max_risk_per_trade_pct", 1.0)) * float(adapt["ppo_risk_scale"])
            risk_usd_budget = equity * (risk_pct / 100.0)
            max_loss_usd_cap = float(rules.get("max_loss_per_trade_usd", 0.0))
            if max_loss_usd_cap > 0:
                risk_usd_budget = min(risk_usd_budget, max_loss_usd_cap)

            if sizing_mode == "FIXED_LOT":
                raw_lots = float(rules.get("fixed_lot_size", 0.10))
            elif sizing_mode == "RISK_PCT_DYNAMIC":
                raw_lots = risk_usd_budget / max(1.0, sl_dist * 100.0)
            else:  # PPO_ADAPTIVE
                ppo_lots = float(ppo.get("recommended_lots") or setup.get("recommended_lots") or 0.10) * float(adapt["ppo_risk_scale"])
                dyn_lots = risk_usd_budget / max(1.0, sl_dist * 100.0)
                raw_lots = min(ppo_lots, dyn_lots)

            lots = max(float(rules.get("min_lots", 0.01)), min(self.max_lots, round(raw_lots, 2)))

            # Check total concurrent open risk across all positions
            est_open_risk_usd = sum(
                abs(float(p.get("entry_price") or entry_px) - float(p.get("sl") or (float(p.get("entry_price") or entry_px) - sl_dist)))
                * float(p.get("lots") or 0.01)
                * 100.0
                for p in open_pos
            )
            new_risk_usd = sl_dist * lots * 100.0
            total_risk_pct = ((est_open_risk_usd + new_risk_usd) / max(1.0, equity)) * 100.0
            max_total_risk_pct = float(rules.get("max_total_open_risk_pct", 2.5))
            if total_risk_pct > max_total_risk_pct:
                return self._record(
                    "SKIP_TOTAL_OPEN_RISK",
                    f"Total open risk {total_risk_pct:.2f}% would exceed cap {max_total_risk_pct:.2f}% across {len(open_pos) + 1} trades.",
                    meta,
                )

            # Gate 7: C++20 Sub-Microsecond Pre-Trade Risk Firewall
            gate = cpp_engine.evaluate_risk_gate(
                kill_switch_armed=bool(settings.get("kill_switch_active")),
                lots=lots,
                max_lots=float(rules.get("max_lots", 5.0)),
                entry_price=entry_px,
                stop_loss=sl_px,
                mid_price=float(quote.get("mid") or entry_px),
                spread_usd=spread_usd,
                max_spread_usd=float(rules.get("max_spread_usd", 1.5)),
                equity=equity,
                daily_pnl=float(compliance["metrics"]["daily_pnl_usd"]),
                daily_loss_limit_pct=float(rules.get("max_daily_loss_pct", 3.0)),
                fat_finger_pct=3.5,
            )
            if not gate["allowed"]:
                return self._record("SKIP_CPP_RISK_GATE", f"C++20 Firewall rejected: {', '.join(gate['reasons'])} ({gate['exec_us']}us).", meta)

            meta.update({"lots": lots, "entry": entry_px, "sl": sl_px, "tp": tp_px, "rr": rr_actual, "cpp_us": gate["exec_us"]})
            if not self.enabled and manual_trigger:
                return self._record(
                    "DRY_RUN_READY",
                    f"PASSED all institutional gates ({side} {lots}L @ ${entry_px:.2f}, SL ${sl_px:.2f}, TP ${tp_px:.2f}, {rr_actual:.1f}R, Gen #{adapt['generation']}) — arm MT5 Auto-Trade to execute.",
                    meta,
                )

            entry_snapshot = {
                "side": side,
                "entry_price": entry_px,
                "stop_loss": sl_px,
                "take_profit": tp_px,
                "lots": lots,
                "atr": atr,
                "spread_usd": spread_usd,
                "regime": regime,
                "session": session,
                "confidence_pct": conf,
                "layer_scores": {
                    "regime_trend": float((layers.get("layer_1_regime") or {}).get("trend_strength", 0.6) or 0.6),
                    "macro_sentiment": 0.5 + 0.5 * float(l2.get("sentiment_score", 0.0) or 0.0),
                    "ml_tabular_mtf": conf / 100.0,
                    "microstructure_smc": 0.65,
                },
                "source": "MT5" if self.execution_target in ("MT5_DEMO", "MT5_LIVE") else "PAPER",
            }

            if self.execution_target in ("MT5_DEMO", "MT5_LIVE"):
                res = exness_mt5_bridge.place_order(
                    side=side,
                    lots=lots,
                    order_type="market",
                    stop_loss=sl_px,
                    take_profit=tp_px,
                    comment=f"QS4L_G{adapt['generation']}",
                    magic=QS_MT5_MAGIC,
                )
                if not res.get("ok"):
                    return self._record("EXEC_ERROR", res.get("error", "MT5 order execution failed."), meta)
                self._last_trade_ts = now
                self._daily_trade_count += 1
                meta["ticket"] = res.get("ticket")
                meta["latency_ms"] = res.get("latency_ms")
                self_learning_engine.register_trade_entry(str(res.get("ticket")), entry_snapshot)
                return self._record(
                    f"EXECUTED_{side}",
                    f"MT5 {res.get('trade_mode')} #{res.get('ticket')}: {side} {res.get('lots')}L {res.get('symbol')} @ ${res.get('fill_price'):.2f} | SL ${sl_px:.2f} | TP ${tp_px:.2f} ({rr_actual:.1f}R, Gen #{adapt['generation']}, {res.get('latency_ms')}ms)",
                    meta,
                )
            else:
                if self._paper_executor is None:
                    return self._record("EXEC_ERROR", "Paper shadow executor hook not bound.", meta)
                res = self._paper_executor({
                    "side": side,
                    "lots": lots,
                    "entry_price": entry_px,
                    "stop_loss": sl_px,
                    "take_profit": tp_px,
                    "rationale": f"MT5 Shadow 4L Gen #{adapt['generation']} ({regime}, {conf:.1f}% conf, C++20 {gate['exec_us']}us)",
                })
                if not res.get("ok"):
                    return self._record("EXEC_ERROR", res.get("error", "Paper shadow execution failed."), meta)
                self._last_trade_ts = now
                self._daily_trade_count += 1
                meta["order_id"] = res.get("order_id")
                self_learning_engine.register_trade_entry(str(res.get("order_id")), entry_snapshot)
                return self._record(
                    f"EXECUTED_{side}",
                    f"Paper Shadow #{res.get('order_id')}: {side} {lots}L XAUUSD @ ${entry_px:.2f} | SL ${sl_px:.2f} | TP ${tp_px:.2f} (Gen #{adapt['generation']})",
                    meta,
                )

    def get_state_unlocked(self) -> Dict[str, Any]:
        return {
            "enabled": self.enabled,
            "execution_target": self.execution_target,
            "live_confirmed": self.live_confirmed,
            "auto_breakeven": self.auto_breakeven,
            "timeframe": self.timeframe,
            "min_confidence": self.min_confidence,
            "max_lots": self.max_lots,
            "max_open_positions": self.max_open_positions,
            "cooldown_sec": self.cooldown_sec,
            "max_daily_trades": self.max_daily_trades,
            "daily_trade_count": self._daily_trade_count,
            "poll_interval_sec": self.poll_interval_sec,
            "last_eval_utc": self.last_eval_utc,
            "last_decision": self.last_decision,
            "decision_log": self.decision_log[:20],
            "repair_log": self.repair_log[:15],
        }

    def get_state(self) -> Dict[str, Any]:
        with self._lock:
            return self.get_state_unlocked()


autotrade_engine = AutoTradeEngine()
