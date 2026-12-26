"""QuantShelby GOLD — Institutional Wall Street & Prop-Firm Rulebook Engine.

Enforces complete, operator-configurable & uploadable auto-trade risk rules:
  - Maximum Daily Loss (% and $) with UTC daily reset & auto-flatten/lock
  - Maximum Overall / Trailing Drawdown (% and $) from High-Water Mark or Static Balance
  - Consistency Rule (Max Single-Day Share of Total Profit %) + Daily Profit Target Lock
  - Per-trade Risk Cap (% / $), Min Risk-to-Reward, Max Spread ($), Max Consecutive Losses
  - Session Whitelist (Sydney, Tokyo, London, NY, London/NY Overlap), News Blackout, Friday Flatten
  - Supports JSON file upload, human-readable key:value text upload, export, and 1-click presets.
"""
from __future__ import annotations

import copy
import json
import os
import re
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

DATA_DIR = Path(__file__).resolve().parent.parent / "data"
RULES_FILE = DATA_DIR / "autotrade_rules.json"
COMPLIANCE_FILE = DATA_DIR / "rulebook_compliance.json"

ALL_SESSIONS = ["SYDNEY", "TOKYO", "LONDON", "NEW_YORK", "LONDON_NY_OVERLAP"]

DEFAULT_RULEBOOK: Dict[str, Any] = {
    "profile_name": "Wall Street Prop Desk Standard",
    "version": "2.0",
    # Loss & Drawdown Limits
    "max_daily_loss_pct": 3.0,
    "max_daily_loss_usd": 0.0,  # 0 = derive from pct
    "max_overall_loss_pct": 8.0,
    "max_overall_loss_usd": 0.0,  # 0 = derive from pct
    "drawdown_mode": "TRAILING_EQUITY",  # TRAILING_EQUITY | STATIC_BALANCE
    "daily_loss_action": "FLATTEN_AND_LOCK_DAY",  # FLATTEN_AND_LOCK_DAY | DISARM_ONLY
    "overall_loss_action": "FLATTEN_AND_KILL_SWITCH",  # FLATTEN_AND_KILL_SWITCH | DISARM_ONLY
    "soft_warning_pct": 75.0,
    # Consistency & Profit Protection
    "consistency_rule_enabled": True,
    "max_single_day_profit_share_pct": 30.0,
    "daily_profit_target_pct": 2.5,
    "min_profitable_days_target": 5,
    # Per-Trade & Execution Guardrails
    "max_risk_per_trade_pct": 1.0,
    "max_loss_per_trade_usd": 0.0,
    "min_risk_reward": 1.4,
    "lot_sizing_mode": "PPO_ADAPTIVE",  # PPO_ADAPTIVE | RISK_PCT_DYNAMIC | FIXED_LOT
    "fixed_lot_size": 0.10,
    "min_lots": 0.01,
    "max_lots": 1.00,
    "max_open_positions": 3,
    "max_total_open_risk_pct": 2.5,
    "min_pyramid_spacing_atr": 0.40,
    "auto_repair_enabled": True,
    "regime_flip_cut_enabled": True,
    "recovery_scale_in_enabled": True,
    "max_recovery_legs": 1,
    "max_daily_trades": 6,
    "max_consecutive_losses": 3,
    "cooldown_sec": 180,
    "max_spread_usd": 0.55,
    "min_confidence_pct": 62.0,
    "auto_breakeven": True,
    "breakeven_trigger_r": 1.0,
    "trailing_stop_enabled": True,
    "trailing_stop_atr_mult": 0.85,
    # Sessions & News
    "allowed_sessions": ["LONDON", "NEW_YORK", "LONDON_NY_OVERLAP", "TOKYO"],
    "news_blackout_enabled": True,
    "news_blackout_minutes": 30,
    "friday_flatten_enabled": True,
    "friday_flatten_utc_hour": 20,
    # Self-Training AI Controls
    "self_training_enabled": True,
    "auto_retrain_every_n_trades": 3,
    "block_negative_edge_cells": True,
}

RULEBOOK_PRESETS: Dict[str, Dict[str, Any]] = {
    "ftmo_2step": {
        "profile_name": "FTMO / Prop Challenge (5% Daily / 10% Overall / 30% Consistency)",
        "max_daily_loss_pct": 4.5,  # 0.5% safety buffer inside 5% prop limit
        "max_overall_loss_pct": 9.0,  # 1.0% safety buffer inside 10% prop limit
        "drawdown_mode": "STATIC_BALANCE",
        "consistency_rule_enabled": True,
        "max_single_day_profit_share_pct": 30.0,
        "daily_profit_target_pct": 2.5,
        "max_risk_per_trade_pct": 0.75,
        "max_lots": 1.0,
        "max_open_positions": 3,
        "max_daily_trades": 6,
        "max_consecutive_losses": 2,
        "cooldown_sec": 300,
        "max_spread_usd": 0.45,
        "min_confidence_pct": 65.0,
        "allowed_sessions": ["LONDON", "NEW_YORK", "LONDON_NY_OVERLAP"],
        "news_blackout_enabled": True,
        "friday_flatten_enabled": True,
    },
    "wall_street_desk": {
        "profile_name": "Wall Street Institutional Desk (2% Daily / 6% Trailing / 25% Consistency)",
        "max_daily_loss_pct": 2.0,
        "max_overall_loss_pct": 6.0,
        "drawdown_mode": "TRAILING_EQUITY",
        "consistency_rule_enabled": True,
        "max_single_day_profit_share_pct": 25.0,
        "daily_profit_target_pct": 1.8,
        "max_risk_per_trade_pct": 0.50,
        "max_lots": 1.5,
        "max_open_positions": 2,
        "max_daily_trades": 6,
        "max_consecutive_losses": 2,
        "cooldown_sec": 300,
        "max_spread_usd": 0.40,
        "min_confidence_pct": 68.0,
        "allowed_sessions": ["LONDON", "NEW_YORK", "LONDON_NY_OVERLAP"],
        "news_blackout_enabled": True,
        "friday_flatten_enabled": True,
    },
    "xau_active_pro": {
        "profile_name": "XAU/USD Active Pro Desk (3% Daily / 8% Trailing / 35% Consistency)",
        "max_daily_loss_pct": 3.0,
        "max_overall_loss_pct": 8.0,
        "drawdown_mode": "TRAILING_EQUITY",
        "consistency_rule_enabled": True,
        "max_single_day_profit_share_pct": 35.0,
        "daily_profit_target_pct": 3.0,
        "max_risk_per_trade_pct": 1.0,
        "max_lots": 1.0,
        "max_open_positions": 4,
        "max_daily_trades": 12,
        "max_consecutive_losses": 3,
        "cooldown_sec": 120,
        "max_spread_usd": 0.60,
        "min_confidence_pct": 60.0,
        "allowed_sessions": ["SYDNEY", "TOKYO", "LONDON", "NEW_YORK", "LONDON_NY_OVERLAP"],
        "news_blackout_enabled": True,
        "friday_flatten_enabled": True,
    },
    "demo_fast_verify": {
        "profile_name": "Demo Fast Verification (5% Daily / 12% Overall / All Sessions)",
        "max_daily_loss_pct": 5.0,
        "max_overall_loss_pct": 12.0,
        "drawdown_mode": "STATIC_BALANCE",
        "consistency_rule_enabled": False,
        "max_single_day_profit_share_pct": 50.0,
        "daily_profit_target_pct": 6.0,
        "max_risk_per_trade_pct": 1.0,
        "max_lots": 0.50,
        "max_open_positions": 5,
        "max_daily_trades": 25,
        "max_consecutive_losses": 5,
        "cooldown_sec": 30,
        "max_spread_usd": 1.20,
        "min_confidence_pct": 52.0,
        "allowed_sessions": ["SYDNEY", "TOKYO", "LONDON", "NEW_YORK", "LONDON_NY_OVERLAP"],
        "news_blackout_enabled": False,
        "friday_flatten_enabled": False,
    },
}

# Friendly key aliases when user uploads custom text/JSON rulebooks
KEY_ALIASES: Dict[str, str] = {
    "name": "profile_name",
    "rulebook_name": "profile_name",
    "max_daily_loss": "max_daily_loss_pct",
    "daily_loss_limit": "max_daily_loss_pct",
    "daily_loss_pct": "max_daily_loss_pct",
    "maximum_loss_per_day": "max_daily_loss_pct",
    "max_loss_per_day": "max_daily_loss_pct",
    "max_daily_loss_dollar": "max_daily_loss_usd",
    "max_loss": "max_overall_loss_pct",
    "maximum_loss": "max_overall_loss_pct",
    "max_drawdown": "max_overall_loss_pct",
    "max_overall_drawdown": "max_overall_loss_pct",
    "max_overall_loss": "max_overall_loss_pct",
    "overall_loss_pct": "max_overall_loss_pct",
    "max_overall_loss_dollar": "max_overall_loss_usd",
    "consistency_rule": "max_single_day_profit_share_pct",
    "consistency_pct": "max_single_day_profit_share_pct",
    "consistency": "max_single_day_profit_share_pct",
    "daily_profit_cap": "daily_profit_target_pct",
    "daily_profit_target": "daily_profit_target_pct",
    "risk_per_trade": "max_risk_per_trade_pct",
    "max_risk_pct": "max_risk_per_trade_pct",
    "min_rr": "min_risk_reward",
    "max_lot": "max_lots",
    "max_positions": "max_open_positions",
    "max_trades_per_day": "max_daily_trades",
    "consecutive_losses": "max_consecutive_losses",
    "max_losing_streak": "max_consecutive_losses",
    "cooldown": "cooldown_sec",
    "max_spread": "max_spread_usd",
    "min_confidence": "min_confidence_pct",
    "sessions": "allowed_sessions",
    "news_filter": "news_blackout_enabled",
    "self_train": "self_training_enabled",
}


def detect_active_sessions(dt_utc: Optional[datetime] = None) -> List[str]:
    dt = dt_utc or datetime.now(timezone.utc)
    h = dt.hour
    active: List[str] = []
    if h >= 22 or h < 7:
        active.append("SYDNEY")
    if 0 <= h < 9:
        active.append("TOKYO")
    if 8 <= h < 17:
        active.append("LONDON")
    if 13 <= h < 22:
        active.append("NEW_YORK")
    if 13 <= h < 17:
        active.append("LONDON_NY_OVERLAP")
    return active or ["SYDNEY"]


def primary_session_label(dt_utc: Optional[datetime] = None) -> str:
    active = detect_active_sessions(dt_utc)
    if "LONDON_NY_OVERLAP" in active:
        return "LONDON_NY_OVERLAP"
    if "NEW_YORK" in active:
        return "NEW_YORK"
    if "LONDON" in active:
        return "LONDON"
    if "TOKYO" in active:
        return "TOKYO"
    return "SYDNEY"


def _clamp_float(val: Any, lo: float, hi: float, default: float) -> float:
    try:
        if isinstance(val, str):
            val = val.strip().replace("%", "").replace("$", "").replace(",", "")
        return round(max(lo, min(hi, float(val))), 4)
    except Exception:
        return default


def _clamp_int(val: Any, lo: int, hi: int, default: int) -> int:
    try:
        if isinstance(val, str):
            val = val.strip().replace("%", "").replace("s", "")
        return max(lo, min(hi, int(float(val))))
    except Exception:
        return default


def _parse_bool(val: Any, default: bool) -> bool:
    if isinstance(val, bool):
        return val
    if isinstance(val, (int, float)):
        return bool(val)
    if isinstance(val, str):
        s = val.strip().lower()
        if s in ("true", "yes", "on", "1", "enabled"):
            return True
        if s in ("false", "no", "off", "0", "disabled"):
            return False
    return default


def sanitize_rulebook(raw: Dict[str, Any], base: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Validate and clamp all rulebook fields against safe institutional bounds."""
    out = copy.deepcopy(base or DEFAULT_RULEBOOK)
    if not isinstance(raw, dict):
        return out

    # Normalize aliases first
    normalized: Dict[str, Any] = {}
    for k, v in raw.items():
        lk = str(k).strip().lower().replace(" ", "_").replace("-", "_")
        target_k = KEY_ALIASES.get(lk, lk)
        normalized[target_k] = v

    if "profile_name" in normalized and str(normalized["profile_name"]).strip():
        out["profile_name"] = str(normalized["profile_name"]).strip()[:80]

    float_specs = {
        "max_daily_loss_pct": (0.25, 25.0),
        "max_daily_loss_usd": (0.0, 1_000_000.0),
        "max_overall_loss_pct": (0.5, 50.0),
        "max_overall_loss_usd": (0.0, 5_000_000.0),
        "soft_warning_pct": (30.0, 95.0),
        "max_single_day_profit_share_pct": (10.0, 100.0),
        "daily_profit_target_pct": (0.5, 50.0),
        "max_risk_per_trade_pct": (0.1, 5.0),
        "max_loss_per_trade_usd": (0.0, 250_000.0),
        "min_risk_reward": (0.5, 10.0),
        "fixed_lot_size": (0.01, 20.0),
        "min_lots": (0.01, 5.0),
        "max_lots": (0.01, 20.0),
        "max_spread_usd": (0.05, 10.0),
        "min_confidence_pct": (45.0, 95.0),
        "breakeven_trigger_r": (0.3, 5.0),
        "trailing_stop_atr_mult": (0.3, 3.0),
        "max_total_open_risk_pct": (0.5, 15.0),
        "min_pyramid_spacing_atr": (0.10, 3.0),
    }
    for k, (lo, hi) in float_specs.items():
        if k in normalized:
            out[k] = _clamp_float(normalized[k], lo, hi, out[k])

    int_specs = {
        "min_profitable_days_target": (1, 60),
        "max_open_positions": (1, 10),
        "max_daily_trades": (1, 100),
        "max_consecutive_losses": (1, 20),
        "cooldown_sec": (10, 14400),
        "news_blackout_minutes": (5, 180),
        "friday_flatten_utc_hour": (12, 23),
        "auto_retrain_every_n_trades": (1, 50),
        "max_recovery_legs": (0, 3),
    }
    for k, (lo, hi) in int_specs.items():
        if k in normalized:
            out[k] = _clamp_int(normalized[k], lo, hi, out[k])

    bool_keys = [
        "consistency_rule_enabled",
        "auto_breakeven",
        "trailing_stop_enabled",
        "news_blackout_enabled",
        "friday_flatten_enabled",
        "self_training_enabled",
        "block_negative_edge_cells",
        "auto_repair_enabled",
        "regime_flip_cut_enabled",
        "recovery_scale_in_enabled",
    ]
    for k in bool_keys:
        if k in normalized:
            out[k] = _parse_bool(normalized[k], out[k])

    if "drawdown_mode" in normalized:
        dm = str(normalized["drawdown_mode"]).strip().upper()
        if dm in ("TRAILING_EQUITY", "STATIC_BALANCE"):
            out["drawdown_mode"] = dm
    if "daily_loss_action" in normalized:
        da = str(normalized["daily_loss_action"]).strip().upper()
        if da in ("FLATTEN_AND_LOCK_DAY", "DISARM_ONLY"):
            out["daily_loss_action"] = da
    if "overall_loss_action" in normalized:
        oa = str(normalized["overall_loss_action"]).strip().upper()
        if oa in ("FLATTEN_AND_KILL_SWITCH", "DISARM_ONLY"):
            out["overall_loss_action"] = oa
    if "lot_sizing_mode" in normalized:
        lm = str(normalized["lot_sizing_mode"]).strip().upper()
        if lm in ("PPO_ADAPTIVE", "RISK_PCT_DYNAMIC", "FIXED_LOT"):
            out["lot_sizing_mode"] = lm

    if "allowed_sessions" in normalized:
        raw_s = normalized["allowed_sessions"]
        if isinstance(raw_s, str):
            raw_s = [x.strip().upper() for x in re.split(r"[,;/|]+", raw_s) if x.strip()]
        if isinstance(raw_s, list):
            cleaned = [str(x).strip().upper() for x in raw_s if str(x).strip().upper() in ALL_SESSIONS]
            if cleaned:
                out["allowed_sessions"] = cleaned

    if out["max_lots"] < out["min_lots"]:
        out["max_lots"] = out["min_lots"]
    return out


def parse_uploaded_rulebook_text(raw_text: str) -> Tuple[Dict[str, Any], str]:
    """Parse an uploaded JSON rulebook or plain-text key:value / key=value rule file."""
    text = (raw_text or "").strip()
    if not text:
        raise ValueError("Uploaded rulebook is empty.")

    # 1. Try JSON first
    if text.startswith("{"):
        parsed = json.loads(text)
        if not isinstance(parsed, dict):
            raise ValueError("JSON rulebook must be an object of key-value rules.")
        if "rules" in parsed and isinstance(parsed["rules"], dict):
            parsed = parsed["rules"]
        return parsed, "JSON"

    # 2. Fallback: human-readable key: value or key = value lines (# comments allowed)
    parsed_kv: Dict[str, Any] = {}
    for line in text.splitlines():
        clean = line.split("#", 1)[0].strip()
        if not clean or (":" not in clean and "=" not in clean):
            continue
        sep = ":" if ":" in clean else "="
        k, v = clean.split(sep, 1)
        k = k.strip()
        v = v.strip()
        if k and v != "":
            parsed_kv[k] = v
    if not parsed_kv:
        raise ValueError("Could not parse any valid rules. Upload valid JSON or 'key: value' lines.")
    return parsed_kv, "KEY_VALUE_TEXT"


class RulebookEngine:
    """Thread-safe institutional compliance & rulebook enforcement engine."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        self.rules: Dict[str, Any] = self._load_rules()
        self.compliance: Dict[str, Any] = self._load_compliance()

    def _load_rules(self) -> Dict[str, Any]:
        if RULES_FILE.exists():
            try:
                return sanitize_rulebook(json.loads(RULES_FILE.read_text(encoding="utf-8")))
            except Exception:
                pass
        return copy.deepcopy(DEFAULT_RULEBOOK)

    def _save_rules(self) -> None:
        try:
            DATA_DIR.mkdir(parents=True, exist_ok=True)
            RULES_FILE.write_text(json.dumps(self.rules, indent=2), encoding="utf-8")
        except Exception:
            pass

    def _default_compliance(self) -> Dict[str, Any]:
        today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        return {
            "initial_balance": 0.0,
            "high_water_mark_equity": 0.0,
            "current_utc_day": today,
            "day_start_equity": 0.0,
            "daily_realized_pnl": {},  # { "YYYY-MM-DD": float }
            "consecutive_losses": 0,
            "locked_utc_day": None,
            "lock_reason": None,
            "last_checked_utc": None,
        }

    def _load_compliance(self) -> Dict[str, Any]:
        if COMPLIANCE_FILE.exists():
            try:
                raw = json.loads(COMPLIANCE_FILE.read_text(encoding="utf-8"))
                base = self._default_compliance()
                base.update(raw)
                return base
            except Exception:
                pass
        return self._default_compliance()

    def _save_compliance(self) -> None:
        try:
            DATA_DIR.mkdir(parents=True, exist_ok=True)
            COMPLIANCE_FILE.write_text(json.dumps(self.compliance, indent=2), encoding="utf-8")
        except Exception:
            pass

    def get_rules(self) -> Dict[str, Any]:
        with self._lock:
            return copy.deepcopy(self.rules)

    def update_rules(self, patch: Dict[str, Any]) -> Dict[str, Any]:
        with self._lock:
            self.rules = sanitize_rulebook(patch, base=self.rules)
            self._save_rules()
            return copy.deepcopy(self.rules)

    def apply_preset(self, preset_id: str) -> Dict[str, Any]:
        key = str(preset_id).strip().lower()
        if key not in RULEBOOK_PRESETS:
            raise KeyError(f"Unknown preset '{preset_id}'. Available: {', '.join(RULEBOOK_PRESETS.keys())}")
        with self._lock:
            self.rules = sanitize_rulebook(RULEBOOK_PRESETS[key], base=DEFAULT_RULEBOOK)
            self._save_rules()
            return copy.deepcopy(self.rules)

    def upload_rules_text(self, raw_text: str) -> Dict[str, Any]:
        parsed, fmt = parse_uploaded_rulebook_text(raw_text)
        with self._lock:
            self.rules = sanitize_rulebook(parsed, base=self.rules)
            self._save_rules()
            return {
                "ok": True,
                "format": fmt,
                "applied_fields": list(parsed.keys()),
                "rules": copy.deepcopy(self.rules),
            }

    def reset_day_lock(self, equity: Optional[float] = None) -> Dict[str, Any]:
        with self._lock:
            today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
            self.compliance["locked_utc_day"] = None
            self.compliance["lock_reason"] = None
            self.compliance["consecutive_losses"] = 0
            self.compliance["current_utc_day"] = today
            if equity and equity > 0:
                self.compliance["day_start_equity"] = round(float(equity), 2)
                if self.compliance["initial_balance"] <= 0:
                    self.compliance["initial_balance"] = round(float(equity), 2)
                self.compliance["high_water_mark_equity"] = max(
                    float(self.compliance.get("high_water_mark_equity", 0.0)), round(float(equity), 2)
                )
            self._save_compliance()
            return copy.deepcopy(self.compliance)

    def record_closed_trade(self, net_pnl: float, dt_utc: Optional[datetime] = None) -> None:
        dt = dt_utc or datetime.now(timezone.utc)
        day_key = dt.strftime("%Y-%m-%d")
        with self._lock:
            dpnl = self.compliance.setdefault("daily_realized_pnl", {})
            dpnl[day_key] = round(float(dpnl.get(day_key, 0.0)) + float(net_pnl), 2)
            # Keep last 90 trading days
            if len(dpnl) > 90:
                for old_k in sorted(dpnl.keys())[:-90]:
                    dpnl.pop(old_k, None)
            if net_pnl < 0:
                self.compliance["consecutive_losses"] = int(self.compliance.get("consecutive_losses", 0)) + 1
            elif net_pnl > 0:
                self.compliance["consecutive_losses"] = 0
            self._save_compliance()

    def evaluate_compliance(
        self,
        equity: float,
        balance: Optional[float] = None,
        spread_usd: float = 0.0,
        rr_ratio: Optional[float] = None,
        dt_utc: Optional[datetime] = None,
    ) -> Dict[str, Any]:
        """Evaluate every active rulebook guardrail against live account & market telemetry."""
        dt = dt_utc or datetime.now(timezone.utc)
        today = dt.strftime("%Y-%m-%d")
        eq = max(1.0, float(equity or 100000.0))
        bal = max(1.0, float(balance if (balance and balance > 0) else eq))

        with self._lock:
            r = copy.deepcopy(self.rules)
            c = self.compliance

            # Initialize baselines on first live observation
            if c.get("initial_balance", 0.0) <= 0:
                c["initial_balance"] = round(bal, 2)
            if c.get("high_water_mark_equity", 0.0) <= 0:
                c["high_water_mark_equity"] = round(max(eq, bal), 2)
            else:
                c["high_water_mark_equity"] = round(max(float(c["high_water_mark_equity"]), eq), 2)

            if c.get("current_utc_day") != today or c.get("day_start_equity", 0.0) <= 0:
                c["current_utc_day"] = today
                c["day_start_equity"] = round(max(eq, bal), 2)
                c["consecutive_losses"] = 0
                if c.get("locked_utc_day") and c.get("locked_utc_day") != today:
                    c["locked_utc_day"] = None
                    c["lock_reason"] = None

            day_start = max(1.0, float(c["day_start_equity"]))
            init_bal = max(1.0, float(c["initial_balance"]))
            hwm = max(init_bal, float(c["high_water_mark_equity"]))

            # 1. Daily Loss calculation
            daily_pnl_usd = round(eq - day_start, 2)
            daily_loss_usd = round(max(0.0, day_start - eq), 2)
            daily_loss_pct = round((daily_loss_usd / day_start) * 100.0, 3)
            max_daily_usd = float(r["max_daily_loss_usd"]) if float(r["max_daily_loss_usd"]) > 0 else round(day_start * float(r["max_daily_loss_pct"]) / 100.0, 2)
            daily_util_pct = round(min(999.0, (daily_loss_usd / max(1.0, max_daily_usd)) * 100.0), 1)

            # 2. Overall / Trailing Drawdown calculation
            dd_anchor = hwm if r["drawdown_mode"] == "TRAILING_EQUITY" else init_bal
            overall_dd_usd = round(max(0.0, dd_anchor - eq), 2)
            overall_dd_pct = round((overall_dd_usd / max(1.0, dd_anchor)) * 100.0, 3)
            max_overall_usd = float(r["max_overall_loss_usd"]) if float(r["max_overall_loss_usd"]) > 0 else round(dd_anchor * float(r["max_overall_loss_pct"]) / 100.0, 2)
            overall_util_pct = round(min(999.0, (overall_dd_usd / max(1.0, max_overall_usd)) * 100.0), 1)

            # 3. Consistency Rule (Largest Single-Day Profit / Total Positive Profit)
            daily_map: Dict[str, float] = dict(c.get("daily_realized_pnl") or {})
            today_effective = max(float(daily_map.get(today, 0.0)), daily_pnl_usd)
            daily_map[today] = round(today_effective, 2)
            pos_days = [v for v in daily_map.values() if v > 0]
            total_pos_profit = sum(pos_days)
            best_day_profit = max(pos_days) if pos_days else 0.0
            profitable_days_count = len(pos_days)
            # Only enforce consistency breach once >= 2 profitable days or today exceeds daily profit cap
            if total_pos_profit > 0 and profitable_days_count >= 2:
                best_day_share_pct = round((best_day_profit / total_pos_profit) * 100.0, 1)
            elif total_pos_profit > 0:
                best_day_share_pct = 100.0
            else:
                best_day_share_pct = 0.0

            daily_profit_pct = round((max(0.0, daily_pnl_usd) / day_start) * 100.0, 3)
            daily_profit_cap_hit = bool(r["consistency_rule_enabled"]) and daily_profit_pct >= float(r["daily_profit_target_pct"])
            consistency_breached = (
                bool(r["consistency_rule_enabled"])
                and profitable_days_count >= 2
                and today_effective > 0
                and best_day_share_pct > float(r["max_single_day_profit_share_pct"])
                and today_effective >= best_day_profit - 1e-6
            )

            violations: List[str] = []
            warnings: List[str] = []
            hard_breach = False
            breach_action = "NONE"

            if c.get("locked_utc_day") == today:
                violations.append(f"Day Lock Active: {c.get('lock_reason') or 'Daily limit reached'}")

            if overall_dd_usd >= max_overall_usd or overall_dd_pct >= float(r["max_overall_loss_pct"]):
                violations.append(
                    f"MAX OVERALL LOSS BREACHED: -${overall_dd_usd:,.2f} ({overall_dd_pct:.2f}% >= {r['max_overall_loss_pct']}% {r['drawdown_mode']})"
                )
                hard_breach = True
                breach_action = r["overall_loss_action"]
                c["locked_utc_day"] = today
                c["lock_reason"] = "Max Overall Drawdown Breached"
            elif overall_util_pct >= float(r["soft_warning_pct"]):
                warnings.append(f"Overall drawdown at {overall_util_pct:.0f}% of limit.")

            if daily_loss_usd >= max_daily_usd or daily_loss_pct >= float(r["max_daily_loss_pct"]):
                violations.append(
                    f"MAX DAILY LOSS BREACHED: -${daily_loss_usd:,.2f} ({daily_loss_pct:.2f}% >= {r['max_daily_loss_pct']}%)"
                )
                hard_breach = True
                if breach_action == "NONE":
                    breach_action = r["daily_loss_action"]
                c["locked_utc_day"] = today
                c["lock_reason"] = "Max Daily Loss Breached"
            elif daily_util_pct >= float(r["soft_warning_pct"]):
                warnings.append(f"Daily loss at {daily_util_pct:.0f}% of daily limit.")

            if daily_profit_cap_hit:
                violations.append(
                    f"DAILY PROFIT CAP LOCKED (+{daily_profit_pct:.2f}% >= {r['daily_profit_target_pct']}%) to protect Consistency Rule."
                )
            elif consistency_breached:
                violations.append(
                    f"CONSISTENCY RULE GUARD: Today's profit share ({best_day_share_pct:.1f}%) exceeds {r['max_single_day_profit_share_pct']:.0f}% cap."
                )

            consec = int(c.get("consecutive_losses", 0))
            if consec >= int(r["max_consecutive_losses"]):
                violations.append(
                    f"MAX CONSECUTIVE LOSSES ({consec}/{r['max_consecutive_losses']}) — session paused to prevent tilt."
                )

            # Session gate
            active_sessions = detect_active_sessions(dt)
            allowed_sessions = r.get("allowed_sessions") or ALL_SESSIONS
            session_ok = any(s in allowed_sessions for s in active_sessions)
            if not session_ok:
                violations.append(
                    f"SESSION FILTER: Active {', '.join(active_sessions)} not in allowed [{', '.join(allowed_sessions)}]."
                )

            # Friday close flatten window
            friday_blocked = bool(r["friday_flatten_enabled"]) and dt.weekday() == 4 and dt.hour >= int(r["friday_flatten_utc_hour"])
            if friday_blocked:
                violations.append(f"FRIDAY CLOSE GUARD: After {r['friday_flatten_utc_hour']}:00 UTC Friday — weekend gap protection.")
                hard_breach = True
                if breach_action == "NONE":
                    breach_action = "FLATTEN_AND_LOCK_DAY"

            # Spread gate
            if spread_usd > 0 and spread_usd > float(r["max_spread_usd"]):
                violations.append(f"SPREAD GUARD: Live spread ${spread_usd:.2f} > max ${float(r['max_spread_usd']):.2f}.")

            # Minimum R:R gate
            if rr_ratio is not None and rr_ratio > 0 and rr_ratio < float(r["min_risk_reward"]):
                violations.append(f"MIN R:R GUARD: Setup R:R {rr_ratio:.2f} < min {float(r['min_risk_reward']):.2f}.")

            c["last_checked_utc"] = dt.strftime("%Y-%m-%dT%H:%M:%SZ")
            self._save_compliance()

            consistency_status = "DISABLED"
            if r["consistency_rule_enabled"]:
                if daily_profit_cap_hit or consistency_breached:
                    consistency_status = "LOCKED"
                elif profitable_days_count < 2:
                    consistency_status = "BUILDING"
                elif best_day_share_pct <= float(r["max_single_day_profit_share_pct"]):
                    consistency_status = "PASS"
                else:
                    consistency_status = "WATCH"

            return {
                "allowed": len(violations) == 0,
                "hard_breach": hard_breach,
                "breach_action": breach_action,
                "violations": violations,
                "warnings": warnings,
                "metrics": {
                    "profile_name": r["profile_name"],
                    "initial_balance": init_bal,
                    "high_water_mark_equity": hwm,
                    "day_start_equity": day_start,
                    "live_equity": round(eq, 2),
                    "daily_pnl_usd": daily_pnl_usd,
                    "daily_loss_usd": daily_loss_usd,
                    "daily_loss_pct": daily_loss_pct,
                    "max_daily_loss_pct": float(r["max_daily_loss_pct"]),
                    "max_daily_loss_usd": max_daily_usd,
                    "daily_limit_utilization_pct": daily_util_pct,
                    "overall_dd_usd": overall_dd_usd,
                    "overall_dd_pct": overall_dd_pct,
                    "max_overall_loss_pct": float(r["max_overall_loss_pct"]),
                    "max_overall_loss_usd": max_overall_usd,
                    "overall_limit_utilization_pct": overall_util_pct,
                    "drawdown_mode": r["drawdown_mode"],
                    "daily_profit_pct": daily_profit_pct,
                    "daily_profit_target_pct": float(r["daily_profit_target_pct"]),
                    "consistency_status": consistency_status,
                    "consistency_best_day_share_pct": best_day_share_pct,
                    "consistency_cap_pct": float(r["max_single_day_profit_share_pct"]),
                    "profitable_days": profitable_days_count,
                    "consecutive_losses": consec,
                    "max_consecutive_losses": int(r["max_consecutive_losses"]),
                    "active_sessions": active_sessions,
                    "primary_session": primary_session_label(dt),
                    "session_allowed": session_ok,
                    "day_locked": c.get("locked_utc_day") == today,
                    "lock_reason": c.get("lock_reason"),
                },
            }

    def get_summary(self, equity: float = 100000.0, balance: Optional[float] = None, spread_usd: float = 0.0) -> Dict[str, Any]:
        comp = self.evaluate_compliance(equity=equity, balance=balance, spread_usd=spread_usd)
        return {
            "rules": self.get_rules(),
            "compliance": comp,
            "presets": {k: {"id": k, "profile_name": v["profile_name"]} for k, v in RULEBOOK_PRESETS.items()},
        }


rulebook_engine = RulebookEngine()
