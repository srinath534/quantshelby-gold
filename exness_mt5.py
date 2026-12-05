"""QuantShelby GOLD — Native Exness MetaTrader 5 (MT5) Live Data Bridge.

Provides 100% genuine, real-time Exness XAUUSD quotes, spreads, OHLCV candles (M1–W1),
tick tape, and L2 Market Book directly from the local Exness MetaTrader 5 terminal on
Windows via the official `MetaTrader5` Python package.

Zero-password attach mode:
  If Exness MetaTrader 5 is already open and logged into your Exness account on Windows,
  `mt5.initialize()` attaches directly without needing credentials in `.env`.
  Optionally set `EXNESS_MT5_LOGIN`, `EXNESS_MT5_PASSWORD`, `EXNESS_MT5_SERVER`,
  `EXNESS_MT5_PATH`, and `EXNESS_SYMBOL` in `.env` for headless auto-login.
"""
from __future__ import annotations

import os
import threading
import time
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from backend.models import Candle, CandleSeries, QuoteData

try:
    import MetaTrader5 as mt5  # type: ignore

    MT5_INSTALLED = True
except Exception:
    mt5 = None
    MT5_INSTALLED = False

EXNESS_GOLD_CANDIDATES = ["XAUUSDm", "XAUUSD", "XAUUSDc", "XAUUSDz", "XAUUSD.", "GOLD", "GOLDm"]


def _utc_iso(ts: Optional[float] = None) -> str:
    dt = datetime.fromtimestamp(ts, tz=timezone.utc) if ts else datetime.now(timezone.utc)
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


class ExnessMT5Bridge:
    """Thread-safe bridge to local Exness MetaTrader 5 terminal."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._connected: bool = False
        self._symbol: Optional[str] = None
        self._server: Optional[str] = None
        self._account_login: Optional[int] = None
        self._last_error: Optional[str] = None
        self._last_attempt_ts: float = 0.0
        self._book_subscribed: bool = False

    def _tf_map(self) -> Dict[str, Any]:
        if not MT5_INSTALLED or mt5 is None:
            return {}
        return {
            "M1": mt5.TIMEFRAME_M1,
            "M5": mt5.TIMEFRAME_M5,
            "M15": mt5.TIMEFRAME_M15,
            "M30": mt5.TIMEFRAME_M30,
            "H1": mt5.TIMEFRAME_H1,
            "H4": mt5.TIMEFRAME_H4,
            "D1": mt5.TIMEFRAME_D1,
            "W1": mt5.TIMEFRAME_W1,
        }

    def ensure_connected(self, force: bool = False) -> bool:
        if not MT5_INSTALLED or mt5 is None:
            self._last_error = "MetaTrader5 package not installed (Windows: pip install MetaTrader5)"
            return False

        with self._lock:
            now = time.time()
            if self._connected and not force:
                info = mt5.terminal_info()
                if info is not None and getattr(info, "connected", True):
                    return True
                self._connected = False

            if not force and (now - self._last_attempt_ts) < 5.0:
                return False
            self._last_attempt_ts = now

            path = os.getenv("EXNESS_MT5_PATH", "").strip()
            login_str = os.getenv("EXNESS_MT5_LOGIN", "").strip()
            password = os.getenv("EXNESS_MT5_PASSWORD", "").strip()
            server = os.getenv("EXNESS_MT5_SERVER", "").strip()

            init_kwargs: Dict[str, Any] = {}
            if path:
                init_kwargs["path"] = path
            if login_str.isdigit() and password and server:
                init_kwargs["login"] = int(login_str)
                init_kwargs["password"] = password
                init_kwargs["server"] = server

            ok = mt5.initialize(**init_kwargs) if init_kwargs else mt5.initialize()
            if not ok:
                self._connected = False
                self._last_error = f"MT5 initialize failed: {mt5.last_error()}"
                return False

            acc = mt5.account_info()
            self._server = getattr(acc, "server", "Exness-MT5") if acc else "Exness-MT5"
            self._account_login = getattr(acc, "login", None) if acc else None

            # Resolve exact Exness Gold symbol (XAUUSDm, XAUUSD, XAUUSDc, XAUUSDz, etc.)
            preferred = os.getenv("EXNESS_SYMBOL", "").strip()
            candidates = ([preferred] if preferred else []) + EXNESS_GOLD_CANDIDATES
            found_sym = None
            for sym in candidates:
                if not sym:
                    continue
                s_info = mt5.symbol_info(sym)
                if s_info is not None:
                    if not s_info.visible:
                        mt5.symbol_select(sym, True)
                    found_sym = sym
                    break

            if not found_sym:
                # Scan all symbols containing XAUUSD
                all_syms = mt5.symbols_get("*XAUUSD*") or []
                if all_syms:
                    found_sym = all_syms[0].name
                    mt5.symbol_select(found_sym, True)

            if not found_sym:
                self._connected = False
                self._last_error = "Connected to MT5, but no XAUUSD symbol found in Market Watch."
                return False

            self._symbol = found_sym
            self._connected = True
            self._last_error = None
            if not self._book_subscribed:
                try:
                    self._book_subscribed = bool(mt5.market_book_add(found_sym))
                except Exception:
                    self._book_subscribed = False
            return True

    def get_status(self) -> Dict[str, Any]:
        return {
            "mt5_installed": MT5_INSTALLED,
            "connected": self._connected,
            "server": self._server,
            "symbol": self._symbol,
            "account_login": self._account_login,
            "error": self._last_error,
        }

    def get_live_quote(self) -> Optional[QuoteData]:
        if not self.ensure_connected() or not self._symbol:
            return None
        t0 = time.perf_counter()
        with self._lock:
            tick = mt5.symbol_info_tick(self._symbol)
            d1_rates = mt5.copy_rates_from_pos(self._symbol, mt5.TIMEFRAME_D1, 0, 2)
        if tick is None or not getattr(tick, "bid", 0) or not getattr(tick, "ask", 0):
            return None

        bid = round(float(tick.bid), 2)
        ask = round(float(tick.ask), 2)
        mid = round((bid + ask) / 2.0, 2)
        spread = round(max(ask - bid, 0.0), 2)
        latency_ms = round((time.perf_counter() - t0) * 1000.0, 1)

        day_open = day_high = day_low = prev_close = None
        if d1_rates is not None and len(d1_rates) >= 1:
            today_bar = d1_rates[-1]
            day_open = round(float(today_bar["open"]), 2)
            day_high = round(float(today_bar["high"]), 2)
            day_low = round(float(today_bar["low"]), 2)
            if len(d1_rates) >= 2:
                prev_close = round(float(d1_rates[-2]["close"]), 2)
            else:
                prev_close = day_open

        chg = round(mid - prev_close, 2) if prev_close else None
        chg_pct = round((chg / prev_close) * 100.0, 3) if (chg is not None and prev_close) else None
        tick_ts = float(getattr(tick, "time", time.time()))

        return QuoteData(
            symbol="XAUUSD",
            bid=bid,
            ask=ask,
            mid=mid,
            spread=spread,
            spread_pips=round(spread * 10.0, 1),
            open=day_open,
            high=day_high,
            low=day_low,
            prev_close=prev_close,
            change=chg,
            change_pct=chg_pct,
            timestamp_utc=_utc_iso(tick_ts),
            source=f"Exness MT5 Live ({self._symbol} @ {self._server})",
            latency_ms=latency_ms,
            status="LIVE",
        )

    def get_candles(self, timeframe: str = "H1", limit: int = 300) -> Optional[CandleSeries]:
        if not self.ensure_connected() or not self._symbol:
            return None
        tf_key = timeframe.upper()
        mt5_tf = self._tf_map().get(tf_key)
        if mt5_tf is None:
            return None

        t0 = time.perf_counter()
        with self._lock:
            rates = mt5.copy_rates_from_pos(self._symbol, mt5_tf, 0, min(max(limit, 50), 1000))
        if rates is None or len(rates) == 0:
            return None

        candles: List[Candle] = []
        for r in rates:
            vol = float(r["real_volume"]) if "real_volume" in r.dtype.names and r["real_volume"] > 0 else float(r["tick_volume"])
            candles.append(
                Candle(
                    time=int(r["time"]),
                    open=round(float(r["open"]), 2),
                    high=round(float(r["high"]), 2),
                    low=round(float(r["low"]), 2),
                    close=round(float(r["close"]), 2),
                    volume=round(vol, 2),
                )
            )

        return CandleSeries(
            symbol="XAUUSD",
            timeframe=tf_key,
            candles=candles[-limit:],
            source=f"Exness MT5 Live ({self._symbol} @ {self._server})",
            status="LIVE",
            timestamp_utc=_utc_iso(),
            latency_ms=round((time.perf_counter() - t0) * 1000.0, 1),
        )

    def get_ticks_and_book(self, tick_count: int = 400) -> Optional[Dict[str, Any]]:
        """Fetch real Exness MT5 tick tape + L2 Market Book (when broker provides DOM)."""
        if not self.ensure_connected() or not self._symbol:
            return None
        t0 = time.perf_counter()
        from_ts = datetime.now(timezone.utc).timestamp() - 3600
        with self._lock:
            book = mt5.market_book_get(self._symbol) if self._book_subscribed else None
            ticks = mt5.copy_ticks_from(self._symbol, from_ts, tick_count, mt5.COPY_TICKS_ALL)

        bids: List[Tuple[float, float]] = []
        asks: List[Tuple[float, float]] = []
        if book:
            for lvl in book:
                vol = float(getattr(lvl, "volume_real", 0) or getattr(lvl, "volume", 0))
                px = float(getattr(lvl, "price", 0))
                if px <= 0 or vol <= 0:
                    continue
                if lvl.type in (mt5.BOOK_TYPE_BUY, mt5.BOOK_TYPE_BUY_MARKET):
                    bids.append((px, vol))
                elif lvl.type in (mt5.BOOK_TYPE_SELL, mt5.BOOK_TYPE_SELL_MARKET):
                    asks.append((px, vol))

        tick_rows: List[Dict[str, Any]] = []
        if ticks is not None and len(ticks) > 0:
            prev_mid = None
            for tk in ticks[-tick_count:]:
                bid = float(tk["bid"])
                ask = float(tk["ask"])
                last = float(tk["last"])
                px = last if last > 0 else (bid + ask) / 2.0
                if px <= 0:
                    continue
                flags = int(tk["flags"])
                if flags & getattr(mt5, "TICK_FLAG_BUY", 32):
                    side = "BUY"
                elif flags & getattr(mt5, "TICK_FLAG_SELL", 64):
                    side = "SELL"
                else:
                    side = "BUY" if (prev_mid is None or px >= prev_mid) else "SELL"
                prev_mid = px
                vol = float(tk["volume_real"]) if tk["volume_real"] > 0 else (float(tk["volume"]) if tk["volume"] > 0 else 1.0)
                tick_rows.append({
                    "time_ms": int(tk["time_msc"]) if "time_msc" in tk.dtype.names else int(tk["time"]) * 1000,
                    "price": round(px, 2),
                    "qty": round(vol, 3),
                    "side": side,
                })

        if not bids and not asks and not tick_rows:
            return None

        return {
            "source": f"Exness MT5 Live ({self._symbol} @ {self._server})",
            "latency_ms": round((time.perf_counter() - t0) * 1000.0, 1),
            "bids": sorted(bids, key=lambda x: x[0], reverse=True),
            "asks": sorted(asks, key=lambda x: x[0]),
            "ticks": tick_rows,
        }


exness_mt5_bridge = ExnessMT5Bridge()
