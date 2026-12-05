"""Typed Pydantic data models for QuantShelby GOLD (XAUUSD only)."""
from __future__ import annotations

from typing import Any, Dict, List, Literal, Optional
from pydantic import BaseModel, Field


class QuoteData(BaseModel):
    symbol: str = "XAUUSD"
    status: Literal["LIVE", "STALE", "UNAVAILABLE"] = "UNAVAILABLE"
    bid: Optional[float] = None
    ask: Optional[float] = None
    mid: Optional[float] = None
    spread: Optional[float] = None
    spread_pips: Optional[float] = None
    open: Optional[float] = None
    high: Optional[float] = None
    low: Optional[float] = None
    prev_close: Optional[float] = None
    change: Optional[float] = None
    change_pct: Optional[float] = None
    timestamp_utc: str
    source: str
    latency_ms: Optional[float] = None
    is_stale: bool = False
    stale_reason: Optional[str] = None
    error: Optional[str] = None


class Candle(BaseModel):
    time: int  # Unix timestamp in seconds (UTC)
    open: float
    high: float
    low: float
    close: float
    volume: float = 0.0


class CandleSeries(BaseModel):
    symbol: str = "XAUUSD"
    timeframe: str
    status: Literal["LIVE", "STALE", "UNAVAILABLE"]
    candles: List[Candle] = Field(default_factory=list)
    timestamp_utc: str
    source: str
    latency_ms: Optional[float] = None
    is_stale: bool = False
    error: Optional[str] = None


class RiskCalculationRequest(BaseModel):
    account_balance: float = Field(gt=0, default=100000.0)
    risk_pct: float = Field(gt=0, le=25.0, default=1.0)
    entry_price: float = Field(gt=0)
    stop_loss: float = Field(gt=0)
    take_profit: Optional[float] = Field(default=None, gt=0)
    leverage: float = Field(gt=0, le=500.0, default=100.0)
    daily_loss_limit_pct: float = Field(gt=0, le=50.0, default=3.0)
    max_drawdown_limit_pct: float = Field(gt=0, le=80.0, default=10.0)
    current_daily_pnl: float = 0.0
    current_drawdown_pct: float = 0.0


class BacktestRequest(BaseModel):
    strategy: Literal[
        "ema_adx_trend",
        "smc_ob_fvg",
        "rsi_divergence_reversion",
        "vwap_breakout",
        "bollinger_squeeze",
    ] = "ema_adx_trend"
    timeframe: str = "H1"
    initial_capital: float = Field(gt=0, default=100000.0)
    risk_per_trade_pct: float = Field(gt=0, le=10.0, default=1.0)
    spread_usd: float = Field(ge=0.0, le=5.0, default=0.25)
    slippage_usd: float = Field(ge=0.0, le=5.0, default=0.10)
    commission_per_lot: float = Field(ge=0.0, le=50.0, default=7.0)
    oos_split: float = Field(ge=0.1, le=0.5, default=0.30)
    fast_ema: int = Field(ge=3, le=50, default=20)
    slow_ema: int = Field(ge=10, le=200, default=50)
    atr_sl_mult: float = Field(ge=0.5, le=5.0, default=1.5)
    atr_tp_mult: float = Field(ge=0.5, le=10.0, default=3.0)


class PaperOrderRequest(BaseModel):
    side: Literal["BUY", "SELL"]
    lots: float = Field(gt=0, le=100.0)
    order_type: Literal["MARKET", "LIMIT"] = "MARKET"
    entry_price: Optional[float] = None
    stop_loss: Optional[float] = None
    take_profit: Optional[float] = None
    confirmed: bool = False
    mode: Literal["PAPER", "BROKER"] = "PAPER"
    rationale: str = ""


class AlertCreateRequest(BaseModel):
    price: float = Field(gt=0)
    condition: Literal["ABOVE", "BELOW"] = "ABOVE"
    note: str = ""


class SettingsUpdateRequest(BaseModel):
    default_timeframe: Optional[str] = None
    account_balance: Optional[float] = None
    risk_pct: Optional[float] = None
    daily_loss_limit_pct: Optional[float] = None
    max_position_lots: Optional[float] = None
    stale_threshold_sec: Optional[int] = None
    kill_switch_active: Optional[bool] = None
    broker_execution_enabled: Optional[bool] = None


class CopilotRequest(BaseModel):
    message: str = Field(min_length=1, max_length=4000)
    timeframe: str = "H1"
    screenshot_base64: Optional[str] = None
    history: List[Dict[str, str]] = Field(default_factory=list)


def model_to_dict(obj, exclude_none: bool = False) -> Dict[str, Any]:
    if hasattr(obj, "model_dump"):
        return obj.model_dump(exclude_none=exclude_none)
    return obj.dict(exclude_none=exclude_none)


def model_update(obj, update: Dict[str, Any]):
    if hasattr(obj, "model_copy"):
        return obj.model_copy(update=update)
    return obj.copy(update=update)
