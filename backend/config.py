"""Server-side configuration, .env loader, secret loading, and persistent settings.

API keys are loaded strictly from server environment variables (and optional local
`.env` file) and are NEVER serialized to frontend responses.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Dict

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "data"
DATA_DIR.mkdir(parents=True, exist_ok=True)
SETTINGS_FILE = DATA_DIR / "terminal_settings.json"
PAPER_STATE_FILE = DATA_DIR / "paper_ledger.json"


def _load_dotenv_file() -> None:
    """Load key=value pairs from .env into os.environ without overwriting existing env vars."""
    env_path = BASE_DIR / ".env"
    if not env_path.exists():
        return
    try:
        for raw_line in env_path.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            k = k.strip()
            v = v.strip().strip('"').strip("'")
            if k and v and k not in os.environ:
                os.environ[k] = v
    except Exception:
        pass


_load_dotenv_file()

DEFAULT_SETTINGS: Dict[str, Any] = {
    "default_timeframe": "H1",
    "account_balance": 100000.0,
    "risk_pct": 1.0,
    "daily_loss_limit_pct": 3.0,
    "max_drawdown_limit_pct": 10.0,
    "max_position_lots": 5.0,
    "stale_threshold_sec": 30,
    "kill_switch_active": False,
    "broker_execution_enabled": False,
}


def get_env_secrets() -> Dict[str, str]:
    """Read server-only API keys from environment variables."""
    return {
        "oanda_api_key": os.getenv("OANDA_API_KEY", "").strip(),
        "oanda_account_id": os.getenv("OANDA_ACCOUNT_ID", "").strip(),
        "oanda_env": os.getenv("OANDA_ENV", "practice").strip().lower(),
        "twelvedata_api_key": os.getenv("TWELVEDATA_API_KEY", "").strip(),
        "finnhub_api_key": os.getenv("FINNHUB_API_KEY", "").strip(),
        "fred_api_key": os.getenv("FRED_API_KEY", "").strip(),
        "gemini_api_key": os.getenv("GEMINI_API_KEY", "").strip(),
        "openai_api_key": os.getenv("OPENAI_API_KEY", "").strip(),
        "openai_model": os.getenv("OPENAI_MODEL", "gpt-4o-mini").strip(),
        "gemini_model": os.getenv("GEMINI_MODEL", "gemini-2.0-flash").strip(),
    }


def get_provider_status() -> Dict[str, Any]:
    """Return boolean capability flags without exposing any secret values."""
    s = get_env_secrets()
    try:
        from backend.exness_mt5 import exness_mt5_bridge
        ex_st = exness_mt5_bridge.get_status()
    except Exception:
        ex_st = {"mt5_installed": False, "connected": False, "server": None, "symbol": None}
    return {
        "exness_mt5_installed": bool(ex_st.get("mt5_installed")),
        "exness_mt5_connected": bool(ex_st.get("connected")),
        "exness_mt5_server": ex_st.get("server"),
        "exness_mt5_symbol": ex_st.get("symbol"),
        "oanda_configured": bool(s["oanda_api_key"] and s["oanda_account_id"]),
        "oanda_env": s["oanda_env"] if s["oanda_api_key"] else None,
        "twelvedata_configured": bool(s["twelvedata_api_key"]),
        "finnhub_configured": bool(s["finnhub_api_key"]),
        "fred_configured": bool(s["fred_api_key"]),
        "llm_provider": (
            "Gemini" if s["gemini_api_key"] else ("OpenAI" if s["openai_api_key"] else "Deterministic Quant Engine")
        ),
        "llm_configured": bool(s["gemini_api_key"] or s["openai_api_key"]),
    }


def load_settings() -> Dict[str, Any]:
    if SETTINGS_FILE.exists():
        try:
            saved = json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
            merged = dict(DEFAULT_SETTINGS)
            merged.update({k: v for k, v in saved.items() if k in DEFAULT_SETTINGS})
            return merged
        except Exception:
            pass
    return dict(DEFAULT_SETTINGS)


def save_settings(updates: Dict[str, Any]) -> Dict[str, Any]:
    current = load_settings()
    for k, v in updates.items():
        if k in DEFAULT_SETTINGS and v is not None:
            current[k] = v
    SETTINGS_FILE.write_text(json.dumps(current, indent=2), encoding="utf-8")
    return current
