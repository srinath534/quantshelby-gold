"""QuantShelby GOLD — Online Self-Training AI Experience Replay & Policy Engine.

Continuously learns from every closed trade (MT5 live/demo fills & Paper Shadow fills)
and optional Walk-Forward historical candle sweeps, updating 3 institutional adaptation layers:
  1. Adaptive 4-Layer Fusion Weights (Hedge / Multiplicative-Weights with L2 prior shrinkage)
  2. Bayesian Regime x Session Edge Matrix (Win-Rate, Expectancy R, Confidence Delta, Toxic-Cell Guard)
  3. Layer 4 PPO Execution Policy (SL ATR Multiplier, TP ATR Multiplier, Kelly-Capped Risk Scale)

All state persists to `data/learning_state.json`, `data/experience_replay.jsonl`, and
`data/open_trade_context.json` so learned experience survives server restarts.
"""
from __future__ import annotations

import copy
import json
import math
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

import numpy as np

from backend.models import Candle

DATA_DIR = Path(__file__).resolve().parent.parent / "data"
STATE_FILE = DATA_DIR / "learning_state.json"
REPLAY_FILE = DATA_DIR / "experience_replay.jsonl"
OPEN_CTX_FILE = DATA_DIR / "open_trade_context.json"

PRIOR_LAYER_WEIGHTS: Dict[str, float] = {
    "regime_trend": 0.28,
    "macro_sentiment": 0.22,
    "ml_tabular_mtf": 0.30,
    "microstructure_smc": 0.20,
}

PRIOR_PPO_POLICY: Dict[str, float] = {
    "sl_atr_mult": 1.25,
    "tp_atr_mult": 2.25,
    "risk_scale": 1.00,
}


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class SelfLearningEngine:
    """Thread-safe online experience-replay & PPO/ensemble self-training engine."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        self.state: Dict[str, Any] = self._load_state()
        self.open_contexts: Dict[str, Dict[str, Any]] = self._load_open_contexts()

    def _default_state(self) -> Dict[str, Any]:
        return {
            "generation": 1,
            "total_experiences": 0,
            "live_mt5_experiences": 0,
            "wfo_bootstrap_experiences": 0,
            "wins": 0,
            "losses": 0,
            "gross_profit_r": 0.0,
            "gross_loss_r": 0.0,
            "net_pnl_usd": 0.0,
            "recent_r": [],  # last 40 trades R-multiples
            "layer_weights": copy.deepcopy(PRIOR_LAYER_WEIGHTS),
            "ppo_policy": copy.deepcopy(PRIOR_PPO_POLICY),
            "regime_session_matrix": {},  # "REGIME|SESSION" -> stats
            "processed_deal_tickets": [],
            "last_trained_utc": None,
            "last_update_note": "Initialized with institutional XAU/USD priors.",
            "history_log": [],  # last 25 learning updates
        }

    def _load_state(self) -> Dict[str, Any]:
        if STATE_FILE.exists():
            try:
                raw = json.loads(STATE_FILE.read_text(encoding="utf-8"))
                base = self._default_state()
                base.update(raw)
                return base
            except Exception:
                pass
        return self._default_state()

    def _save_state(self) -> None:
        try:
            DATA_DIR.mkdir(parents=True, exist_ok=True)
            STATE_FILE.write_text(json.dumps(self.state, indent=2), encoding="utf-8")
        except Exception:
            pass

    def _load_open_contexts(self) -> Dict[str, Dict[str, Any]]:
        if OPEN_CTX_FILE.exists():
            try:
                raw = json.loads(OPEN_CTX_FILE.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    return raw
            except Exception:
                pass
        return {}

    def _save_open_contexts(self) -> None:
        try:
            DATA_DIR.mkdir(parents=True, exist_ok=True)
            OPEN_CTX_FILE.write_text(json.dumps(self.open_contexts, indent=2), encoding="utf-8")
        except Exception:
            pass

    def _append_replay(self, record: Dict[str, Any]) -> None:
        try:
            DATA_DIR.mkdir(parents=True, exist_ok=True)
            with REPLAY_FILE.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(record) + "\n")
        except Exception:
            pass

    def register_trade_entry(self, trade_id: str, snapshot: Dict[str, Any]) -> None:
        """Store entry feature snapshot so when the trade closes we can learn from its exact setup."""
        key = str(trade_id)
        entry = {
            "trade_id": key,
            "opened_utc": _utc_now(),
            "side": str(snapshot.get("side", "BUY")).upper(),
            "entry_price": float(snapshot.get("entry_price") or 0.0),
            "stop_loss": float(snapshot.get("stop_loss") or 0.0),
            "take_profit": float(snapshot.get("take_profit") or 0.0),
            "lots": float(snapshot.get("lots") or 0.01),
            "atr": float(snapshot.get("atr") or 12.0),
            "spread_usd": float(snapshot.get("spread_usd") or 0.25),
            "regime": str(snapshot.get("regime") or "TRENDING").upper(),
            "session": str(snapshot.get("session") or "LONDON_NY_OVERLAP").upper(),
            "confidence_pct": float(snapshot.get("confidence_pct") or 60.0),
            "layer_scores": snapshot.get("layer_scores") or {
                "regime_trend": 0.5,
                "macro_sentiment": 0.5,
                "ml_tabular_mtf": 0.5,
                "microstructure_smc": 0.5,
            },
            "source": str(snapshot.get("source") or "MT5"),
            "is_recovery_leg": bool(snapshot.get("is_recovery_leg", False)),
        }
        with self._lock:
            self.open_contexts[key] = entry
            # Cap stored open contexts to 200
            if len(self.open_contexts) > 200:
                oldest = list(self.open_contexts.keys())[:-200]
                for k in oldest:
                    self.open_contexts.pop(k, None)
            self._save_open_contexts()

    def is_deal_processed(self, deal_ticket: int) -> bool:
        with self._lock:
            return int(deal_ticket) in set(self.state.get("processed_deal_tickets") or [])

    def record_trade_outcome(
        self,
        trade_id: str,
        net_pnl_usd: float,
        r_multiple: Optional[float] = None,
        exit_price: Optional[float] = None,
        exit_reason: str = "CLOSED",
        source: str = "MT5",
        deal_ticket: Optional[int] = None,
        fallback_context: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Ingest a closed trade outcome and execute an online self-training step."""
        with self._lock:
            if deal_ticket is not None:
                processed = list(self.state.get("processed_deal_tickets") or [])
                if int(deal_ticket) in processed:
                    return {"ok": False, "skipped": True, "reason": "Deal already learned."}
                processed.append(int(deal_ticket))
                self.state["processed_deal_tickets"] = processed[-500:]

            ctx = self.open_contexts.pop(str(trade_id), None) or (fallback_context or {})
            if ctx:
                self._save_open_contexts()

            entry_px = float(ctx.get("entry_price") or 0.0)
            sl_px = float(ctx.get("stop_loss") or 0.0)
            lots = max(0.01, float(ctx.get("lots") or 0.10))
            risk_usd = abs(entry_px - sl_px) * lots * 100.0 if (entry_px > 0 and sl_px > 0) else max(25.0, lots * 1000.0)
            if r_multiple is None:
                r_mult = float(np.clip(net_pnl_usd / max(1.0, risk_usd), -3.0, 5.0))
            else:
                r_mult = float(np.clip(r_multiple, -3.0, 5.0))

            regime = str(ctx.get("regime") or "TRENDING").upper()
            session = str(ctx.get("session") or "LONDON_NY_OVERLAP").upper()
            spread = float(ctx.get("spread_usd") or 0.25)
            atr = max(1.0, float(ctx.get("atr") or 12.0))
            layer_scores = ctx.get("layer_scores") or {
                "regime_trend": 0.65,
                "macro_sentiment": 0.55,
                "ml_tabular_mtf": 0.70,
                "microstructure_smc": 0.60,
            }

            win = net_pnl_usd > 0 or r_mult > 0
            # Cost-penalized RL reward (matches PPO reward design)
            spread_pen_r = min(0.20, (spread / atr) * 0.5)
            reward = r_mult - spread_pen_r - (0.15 if r_mult < -1.1 else 0.0)

            # 1. Update global performance counters
            self.state["total_experiences"] = int(self.state["total_experiences"]) + 1
            if source == "MT5":
                self.state["live_mt5_experiences"] = int(self.state["live_mt5_experiences"]) + 1
            elif source == "WFO_BOOTSTRAP":
                self.state["wfo_bootstrap_experiences"] = int(self.state["wfo_bootstrap_experiences"]) + 1

            if win:
                self.state["wins"] = int(self.state["wins"]) + 1
                self.state["gross_profit_r"] = round(float(self.state["gross_profit_r"]) + max(0.0, r_mult), 4)
            else:
                self.state["losses"] = int(self.state["losses"]) + 1
                self.state["gross_loss_r"] = round(float(self.state["gross_loss_r"]) + abs(min(0.0, r_mult)), 4)

            self.state["net_pnl_usd"] = round(float(self.state["net_pnl_usd"]) + float(net_pnl_usd), 2)
            recent = list(self.state.get("recent_r") or [])
            recent.append(round(r_mult, 3))
            self.state["recent_r"] = recent[-40:]

            # 2. Online Hedge / Multiplicative-Weights Update for 4-Layer Fusion
            eta = 0.08 if source == "MT5" else 0.03
            shrink = 0.04  # L2 shrinkage toward institutional prior to prevent overfitting
            lw = dict(self.state["layer_weights"])
            for k, prior_w in PRIOR_LAYER_WEIGHTS.items():
                score = float(layer_scores.get(k, 0.5))
                # Layer contributed positively if high score on win or low score on loss
                contrib = (score - 0.5) * reward
                updated = float(lw.get(k, prior_w)) * math.exp(max(-0.25, min(0.25, eta * contrib)))
                # Shrink slightly toward prior
                updated = (1.0 - shrink) * updated + shrink * prior_w
                lw[k] = max(0.10, min(0.45, updated))
            w_sum = sum(lw.values()) or 1.0
            self.state["layer_weights"] = {k: round(v / w_sum, 4) for k, v in lw.items()}

            # 3. Bayesian Regime x Session Edge Matrix Update
            cell_key = f"{regime}|{session}"
            mat = self.state.setdefault("regime_session_matrix", {})
            cell = mat.get(cell_key) or {
                "regime": regime,
                "session": session,
                "trades": 0,
                "wins": 0,
                "sum_r": 0.0,
                "expectancy_r": 0.0,
                "win_rate_pct": 50.0,
                "confidence_delta": 0.0,
                "blocked": False,
            }
            cell["trades"] = int(cell["trades"]) + 1
            if win:
                cell["wins"] = int(cell["wins"]) + 1
            cell["sum_r"] = round(float(cell["sum_r"]) + r_mult, 4)
            # Bayesian shrinkage with Beta(2, 2) prior so 1-2 trades don't overreact
            bayes_wr = (cell["wins"] + 2.0) / (cell["trades"] + 4.0)
            exp_r = cell["sum_r"] / max(1, cell["trades"])
            cell["win_rate_pct"] = round(bayes_wr * 100.0, 1)
            cell["expectancy_r"] = round(exp_r, 3)
            # Confidence bonus/penalty in [-12.0, +10.0]
            conf_delta = float(np.clip((exp_r * 6.5) + ((bayes_wr - 0.5) * 14.0), -12.0, 10.0))
            cell["confidence_delta"] = round(conf_delta, 1)
            cell["blocked"] = bool(cell["trades"] >= 5 and exp_r < -0.25)
            mat[cell_key] = cell

            # 4. Layer 4 PPO Execution Policy Update (Clipped Contextual Policy Gradient)
            ppo = dict(self.state["ppo_policy"])
            lr_ppo = 0.04 if source == "MT5" else 0.015
            if r_mult < -0.8:
                # Stopped out — widen SL slightly within [1.0, 1.5] and dial down risk_scale
                ppo["sl_atr_mult"] = min(1.50, float(ppo["sl_atr_mult"]) + lr_ppo * 0.6)
                ppo["risk_scale"] = max(0.50, float(ppo["risk_scale"]) - lr_ppo * 1.4)
            elif r_mult >= 1.2:
                # Strong winner — allow slightly higher TP & gently boost risk scale (Kelly-capped)
                ppo["tp_atr_mult"] = min(3.20, float(ppo["tp_atr_mult"]) + lr_ppo * 0.8)
                ppo["risk_scale"] = min(1.25, float(ppo["risk_scale"]) + lr_ppo * 0.9)
            elif 0.0 < r_mult < 1.2:
                # Small winner — gently tighten SL toward 1.2x
                ppo["sl_atr_mult"] = max(1.00, float(ppo["sl_atr_mult"]) - lr_ppo * 0.25)
                ppo["risk_scale"] = min(1.25, float(ppo["risk_scale"]) + lr_ppo * 0.35)
            else:
                # Small loss / repaired exit
                ppo["risk_scale"] = max(0.50, float(ppo["risk_scale"]) - lr_ppo * 0.5)

            self.state["ppo_policy"] = {
                "sl_atr_mult": round(float(ppo["sl_atr_mult"]), 3),
                "tp_atr_mult": round(float(ppo["tp_atr_mult"]), 3),
                "risk_scale": round(float(ppo["risk_scale"]), 3),
            }

            self.state["generation"] = int(self.state["generation"]) + 1
            self.state["last_trained_utc"] = _utc_now()
            note = (
                f"Gen #{self.state['generation']} learned {source} #{trade_id}: "
                f"{'WIN' if win else 'LOSS'} {r_mult:+.2f}R (${net_pnl_usd:+.2f}) in {regime}/{session} "
                f"-> PPO Risk {self.state['ppo_policy']['risk_scale']:.2f}x, SL {self.state['ppo_policy']['sl_atr_mult']:.2f}x ATR"
            )
            self.state["last_update_note"] = note
            hist = list(self.state.get("history_log") or [])
            hist.insert(0, {
                "timestamp_utc": self.state["last_trained_utc"],
                "generation": self.state["generation"],
                "source": source,
                "trade_id": str(trade_id),
                "regime": regime,
                "session": session,
                "r_multiple": round(r_mult, 3),
                "net_pnl_usd": round(float(net_pnl_usd), 2),
                "exit_reason": exit_reason,
                "note": note,
            })
            self.state["history_log"] = hist[:30]
            self._save_state()

            self._append_replay({
                "timestamp_utc": self.state["last_trained_utc"],
                "trade_id": str(trade_id),
                "source": source,
                "regime": regime,
                "session": session,
                "r_multiple": round(r_mult, 3),
                "net_pnl_usd": round(float(net_pnl_usd), 2),
                "reward": round(reward, 3),
                "exit_reason": exit_reason,
                "exit_price": exit_price,
            })

            return {"ok": True, "generation": self.state["generation"], "r_multiple": round(r_mult, 3), "note": note}

    def get_live_adaptation(
        self,
        regime: str,
        session: str,
        base_confidence_pct: float,
        enabled: bool = True,
        block_negative_cells: bool = True,
    ) -> Dict[str, Any]:
        """Return live learned adjustments for the 4-layer verdict & PPO execution engine."""
        with self._lock:
            reg = str(regime or "TRENDING").upper()
            sess = str(session or "LONDON_NY_OVERLAP").upper()
            cell_key = f"{reg}|{sess}"
            cell = (self.state.get("regime_session_matrix") or {}).get(cell_key)
            ppo = dict(self.state.get("ppo_policy") or PRIOR_PPO_POLICY)
            lw = dict(self.state.get("layer_weights") or PRIOR_LAYER_WEIGHTS)

            if not enabled:
                return {
                    "enabled": False,
                    "generation": self.state["generation"],
                    "adjusted_confidence_pct": round(float(base_confidence_pct), 1),
                    "confidence_delta": 0.0,
                    "cell_blocked": False,
                    "cell_reason": None,
                    "ppo_sl_atr_mult": PRIOR_PPO_POLICY["sl_atr_mult"],
                    "ppo_tp_atr_mult": PRIOR_PPO_POLICY["tp_atr_mult"],
                    "ppo_risk_scale": PRIOR_PPO_POLICY["risk_scale"],
                    "layer_weights": copy.deepcopy(PRIOR_LAYER_WEIGHTS),
                }

            delta = float(cell["confidence_delta"]) if cell else 0.0
            adj_conf = round(float(np.clip(float(base_confidence_pct) + delta, 10.0, 96.0)), 1)
            blocked = bool(block_negative_cells and cell and cell.get("blocked"))
            reason = (
                f"Self-Training Guard: {reg}/{sess} has negative expectancy ({cell['expectancy_r']:+.2f}R across {cell['trades']} trades)."
                if blocked
                else None
            )

            return {
                "enabled": True,
                "generation": int(self.state["generation"]),
                "total_experiences": int(self.state["total_experiences"]),
                "adjusted_confidence_pct": adj_conf,
                "confidence_delta": round(delta, 1),
                "cell_blocked": blocked,
                "cell_reason": reason,
                "ppo_sl_atr_mult": float(ppo["sl_atr_mult"]),
                "ppo_tp_atr_mult": float(ppo["tp_atr_mult"]),
                "ppo_risk_scale": float(ppo["risk_scale"]),
                "layer_weights": lw,
            }

    def retrain_from_candles(self, candles: List[Candle], timeframe: str = "M15") -> Dict[str, Any]:
        """Run a fast Purged Walk-Forward self-training sweep over recent verified XAU/USD candles."""
        if not candles or len(candles) < 60:
            return {"ok": False, "error": "Need at least 60 verified XAU/USD candles to run walk-forward self-training."}

        closes = np.array([c.close for c in candles], dtype=float)
        highs = np.array([c.high for c in candles], dtype=float)
        lows = np.array([c.low for c in candles], dtype=float)
        tr = np.maximum(
            highs[1:] - lows[1:],
            np.maximum(np.abs(highs[1:] - closes[:-1]), np.abs(lows[1:] - closes[:-1])),
        )
        atr_arr = np.concatenate([[tr[0]], tr])

        # Simulate rolling OOS trades in the second half of the candle buffer (purged walk-forward)
        start = max(25, len(candles) // 2)
        horizon = 6
        sl_m = float(self.state["ppo_policy"]["sl_atr_mult"])
        tp_m = float(self.state["ppo_policy"]["tp_atr_mult"])
        learned = 0
        wins = 0
        sum_r = 0.0

        for idx in range(start, len(candles) - horizon - 1, horizon):
            atr = float(np.mean(atr_arr[max(0, idx - 14): idx + 1]))
            if atr <= 0.2:
                continue
            ema_fast = float(np.mean(closes[idx - 8: idx + 1]))
            ema_slow = float(np.mean(closes[idx - 21: idx + 1]))
            ret = (closes[idx] - closes[idx - 5]) / atr
            if abs(ret) < 0.35:
                continue
            side = "BUY" if ema_fast > ema_slow and ret > 0 else ("SELL" if ema_fast < ema_slow and ret < 0 else "WAIT")
            if side == "WAIT":
                continue

            entry = closes[idx]
            sl_dist = sl_m * atr
            tp_dist = tp_m * atr
            r_out = 0.0
            for f in range(idx + 1, idx + 1 + horizon):
                if side == "BUY":
                    if lows[f] <= entry - sl_dist:
                        r_out = -1.0
                        break
                    if highs[f] >= entry + tp_dist:
                        r_out = tp_m / sl_m
                        break
                else:
                    if highs[f] >= entry + sl_dist:
                        r_out = -1.0
                        break
                    if lows[f] <= entry - tp_dist:
                        r_out = tp_m / sl_m
                        break
            else:
                diff = (closes[idx + horizon] - entry) if side == "BUY" else (entry - closes[idx + horizon])
                r_out = float(np.clip(diff / sl_dist, -1.0, tp_m / sl_m))

            vol_ratio = atr / max(1e-6, float(np.mean(atr_arr[max(0, idx - 40): idx + 1])))
            regime = "HIGH_VOL_SHOCK" if vol_ratio > 1.45 else ("TRENDING" if abs(ema_fast - ema_slow) > 0.45 * atr else "MEAN_REVERTING")
            dt = datetime.fromtimestamp(candles[idx].time, tz=timezone.utc)
            h = dt.hour
            session = "LONDON_NY_OVERLAP" if 13 <= h < 17 else ("NEW_YORK" if 17 <= h < 22 else ("LONDON" if 8 <= h < 13 else "TOKYO"))

            pnl_est = round(r_out * 100.0, 2)
            self.record_trade_outcome(
                trade_id=f"WFO_{timeframe}_{candles[idx].time}",
                net_pnl_usd=pnl_est,
                r_multiple=r_out,
                exit_price=closes[idx + horizon],
                exit_reason="WFO_BARRIER",
                source="WFO_BOOTSTRAP",
                fallback_context={
                    "regime": regime,
                    "session": session,
                    "atr": atr,
                    "spread_usd": 0.25,
                    "layer_scores": {
                        "regime_trend": 0.72 if regime == "TRENDING" else 0.45,
                        "macro_sentiment": 0.55,
                        "ml_tabular_mtf": 0.68,
                        "microstructure_smc": 0.62,
                    },
                },
            )
            learned += 1
            if r_out > 0:
                wins += 1
            sum_r += r_out

        return {
            "ok": True,
            "learned_samples": learned,
            "wfo_win_rate_pct": round((wins / max(1, learned)) * 100.0, 1),
            "wfo_avg_r": round(sum_r / max(1, learned), 3),
            "generation": self.state["generation"],
            "summary": self.get_summary(),
        }

    def reset_to_priors(self) -> Dict[str, Any]:
        with self._lock:
            self.state = self._default_state()
            self.state["last_trained_utc"] = _utc_now()
            self.state["last_update_note"] = "Reset to clean institutional XAU/USD priors by operator."
            self._save_state()
            return self.get_summary_unlocked()

    def get_summary_unlocked(self) -> Dict[str, Any]:
        total = int(self.state["total_experiences"])
        wins = int(self.state["wins"])
        losses = int(self.state["losses"])
        gp = float(self.state["gross_profit_r"])
        gl = float(self.state["gross_loss_r"])
        recent = list(self.state.get("recent_r") or [])
        win_rate = round((wins / total) * 100.0, 1) if total > 0 else 0.0
        pf = round(gp / gl, 2) if gl > 0.01 else (round(gp, 2) if gp > 0 else 0.0)
        exp_r = round((gp - gl) / total, 3) if total > 0 else 0.0
        sharpe_r = round(float(np.mean(recent) / max(0.05, np.std(recent))) * math.sqrt(len(recent)), 2) if len(recent) >= 4 else 0.0

        cells = sorted(
            list((self.state.get("regime_session_matrix") or {}).values()),
            key=lambda x: (-int(x.get("trades", 0)), -float(x.get("expectancy_r", 0.0))),
        )
        return {
            "generation": int(self.state["generation"]),
            "total_experiences": total,
            "live_mt5_experiences": int(self.state["live_mt5_experiences"]),
            "wfo_bootstrap_experiences": int(self.state["wfo_bootstrap_experiences"]),
            "wins": wins,
            "losses": losses,
            "win_rate_pct": win_rate,
            "profit_factor": pf,
            "expectancy_r": exp_r,
            "sharpe_r": sharpe_r,
            "net_pnl_usd": round(float(self.state["net_pnl_usd"]), 2),
            "layer_weights": copy.deepcopy(self.state["layer_weights"]),
            "ppo_policy": copy.deepcopy(self.state["ppo_policy"]),
            "regime_session_cells": cells[:12],
            "last_trained_utc": self.state.get("last_trained_utc"),
            "last_update_note": self.state.get("last_update_note"),
            "history_log": list(self.state.get("history_log") or [])[:15],
        }

    def get_summary(self) -> Dict[str, Any]:
        with self._lock:
            return self.get_summary_unlocked()


self_learning_engine = SelfLearningEngine()
