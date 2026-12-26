"""QuantShelby GOLD — Native MetaTrader 5 (MT5) Live Data & Auto-Trade Execution Bridge.

Provides 100% native, real-time MetaTrader 5 XAUUSD quotes, spreads, OHLCV candles (M1–W1),
tick tape, L2 Market Book, live account state, open positions, order execution (with automatic
broker lot-step & filling-mode normalization), SL/TP modification (breakeven/trailing), and
emergency flatten via the official `MetaTrader5` Python package on Windows.

Works with ANY MetaTrader 5 broker (Exness, ICMarkets, Pepperstone, FTMO, Vantage, XM, etc.):
  - Zero-password Auto-Attach Mode: If MetaTrader 5 is open and logged in on Windows,
    `mt5.initialize()` attaches directly without credentials.
  - Explicit Credentials Mode: Optionally set `EXNESS_MT5_LOGIN`, `EXNESS_MT5_PASSWORD`,
    `EXNESS_MT5_SERVER`, `EXNESS_MT5_PATH`, and `EXNESS_SYMBOL` in `.env` or Tab 01.
"""
from __future__ import annotations

import math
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

EXNESS_GOLD_CANDIDATES = ["XAUUSDm", "XAUUSD", "XAUUSDc", "XAUUSDz", "XAUUSD.", "XAUUSD.raw", "GOLD", "GOLDm"]
QS_MT5_MAGIC = 260919

MT5_RETCODE_HINTS: Dict[int, str] = {
    10004: "Requote — price moved during execution",
    10006: "Request rejected by broker",
    10013: "Invalid request parameters",
    10014: "Invalid lot volume (check min/step)",
    10015: "Invalid price",
    10016: "Invalid SL/TP stops (too close to market)",
    10017: "Trading is disabled on this symbol (switch to tradable XAUUSDm / XAUUSD.raw)",
    10018: "Market is currently CLOSED (holiday/weekend/rollover)",
    10019: "Insufficient free margin / money",
    10026: "AutoTrading disabled by broker server",
    10027: "AutoTrading disabled in MT5 client — click green 'Algo Trading' button in MT5",
    10030: "Unsupported order filling mode",
    10031: "No connection to trade server",
}



def _utc_iso(ts: Optional[float] = None) -> str:
    dt = datetime.fromtimestamp(ts, tz=timezone.utc) if ts else datetime.now(timezone.utc)
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


class ExnessMT5Bridge:
    """Thread-safe native MetaTrader 5 data & order execution bridge."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._connected: bool = False
        self._symbol: Optional[str] = None
        self._server: Optional[str] = None
        self._company: Optional[str] = None
        self._account_login: Optional[int] = None
        self._trade_mode: str = "DEMO"  # DEMO | CONTEST | REAL
        self._trade_allowed: bool = False
        self._trade_expert: bool = True
        self._symbol_tradable: bool = False
        self._last_retcode: Optional[int] = None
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

    def _detect_filling_mode(self, s_info: Any) -> int:
        """Auto-detect the broker's supported MT5 filling mode to avoid retcode 10030."""
        filling_flags = int(getattr(s_info, "filling_mode", 0) or 0)
        if filling_flags & 1:
            return getattr(mt5, "ORDER_FILLING_FOK", 0)
        if filling_flags & 2:
            return getattr(mt5, "ORDER_FILLING_IOC", 1)
        return getattr(mt5, "ORDER_FILLING_RETURN", 2)

    def _normalize_lots(self, s_info: Any, lots: float) -> float:
        vmin = float(getattr(s_info, "volume_min", 0.01) or 0.01)
        vmax = float(getattr(s_info, "volume_max", 100.0) or 100.0)
        vstep = float(getattr(s_info, "volume_step", 0.01) or 0.01)
        clamped = max(vmin, min(vmax, float(lots)))
        steps = round((clamped - vmin) / vstep) if vstep > 0 else 0
        norm = vmin + steps * vstep
        decimals = max(0, int(round(-math.log10(vstep)))) if 0 < vstep < 1 else 2
        return round(max(vmin, min(vmax, norm)), decimals)

    def ensure_connected(self, force: bool = False) -> bool:
        if not MT5_INSTALLED or mt5 is None:
            self._last_error = "MetaTrader5 package not installed (Windows: py -m pip install MetaTrader5)"
            return False

        with self._lock:
            now = time.time()
            if self._connected and not force:
                info = mt5.terminal_info()
                if info is not None and getattr(info, "connected", True):
                    self._trade_allowed = bool(getattr(info, "trade_allowed", False))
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
            t_info = mt5.terminal_info()
            self._server = getattr(acc, "server", "MetaTrader5") if acc else "MetaTrader5"
            self._company = getattr(acc, "company", "") if acc else ""
            self._account_login = getattr(acc, "login", None) if acc else None
            tm = int(getattr(acc, "trade_mode", 0) or 0) if acc else 0
            self._trade_mode = "REAL" if tm == 2 else ("CONTEST" if tm == 1 else "DEMO")
            self._trade_allowed = bool(getattr(t_info, "trade_allowed", False)) if t_info else False

            self._trade_expert = bool(getattr(acc, "trade_expert", True)) if acc else True

            # Prefer a TRADABLE Gold symbol (trade_mode == 4 FULL) so we never attach to read-only XAUUSD when XAUUSDm is tradable!
            preferred = os.getenv("EXNESS_SYMBOL", "").strip()
            raw_candidates = ([preferred] if preferred else []) + EXNESS_GOLD_CANDIDATES
            all_gold_syms = list(mt5.symbols_get("*XAU*") or []) + list(mt5.symbols_get("*GOLD*") or [])
            for s_obj in all_gold_syms:
                if s_obj.name not in raw_candidates:
                    raw_candidates.append(s_obj.name)

            found_sym = None
            fallback_sym = None
            full_mode = getattr(mt5, "SYMBOL_TRADE_MODE_FULL", 4)
            for sym in raw_candidates:
                if not sym:
                    continue
                s_info = mt5.symbol_info(sym)
                if s_info is None:
                    continue
                if not s_info.visible:
                    mt5.symbol_select(sym, True)
                    s_info = mt5.symbol_info(sym) or s_info
                if int(getattr(s_info, "trade_mode", 0) or 0) == full_mode:
                    found_sym = sym
                    self._symbol_tradable = True
                    break
                if fallback_sym is None:
                    fallback_sym = sym

            if not found_sym and fallback_sym:
                found_sym = fallback_sym
                self._symbol_tradable = False

            if not found_sym:
                self._connected = False
                self._last_error = "Connected to MT5, but no XAUUSD/GOLD symbol found in Market Watch."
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

    def get_account_summary(self) -> Dict[str, Any]:
        if not self._connected or not MT5_INSTALLED or mt5 is None:
            return {}
        with self._lock:
            acc = mt5.account_info()
            t_info = mt5.terminal_info()
        if acc is None:
            return {}
        tm = int(getattr(acc, "trade_mode", 0) or 0)
        self._trade_mode = "REAL" if tm == 2 else ("CONTEST" if tm == 1 else "DEMO")
        self._trade_allowed = bool(getattr(t_info, "trade_allowed", False)) if t_info else False
        return {
            "login": getattr(acc, "login", None),
            "server": getattr(acc, "server", self._server),
            "company": getattr(acc, "company", ""),
            "currency": getattr(acc, "currency", "USD"),
            "trade_mode": self._trade_mode,
            "balance": round(float(getattr(acc, "balance", 0.0)), 2),
            "equity": round(float(getattr(acc, "equity", 0.0)), 2),
            "margin": round(float(getattr(acc, "margin", 0.0)), 2),
            "margin_free": round(float(getattr(acc, "margin_free", 0.0)), 2),
            "profit": round(float(getattr(acc, "profit", 0.0)), 2),
            "leverage": int(getattr(acc, "leverage", 0) or 0),
            "trade_allowed": self._trade_allowed,
        }

    def get_status(self) -> Dict[str, Any]:
        acct = self.get_account_summary() if self._connected else {}
        return {
            "mt5_installed": MT5_INSTALLED,
            "connected": self._connected,
            "server": self._server,
            "company": self._company,
            "symbol": self._symbol,
            "account_login": self._account_login,
            "trade_mode": self._trade_mode,
            "trade_allowed": self._trade_allowed,
            "trade_expert": self._trade_expert,
            "symbol_tradable": self._symbol_tradable,
            "last_retcode": self._last_retcode,
            "account": acct,
            "error": self._last_error,
        }

    def get_positions(self, symbol_only: bool = True) -> List[Dict[str, Any]]:
        if not self.ensure_connected() or not MT5_INSTALLED or mt5 is None:
            return []
        with self._lock:
            raw = mt5.positions_get(symbol=self._symbol) if (symbol_only and self._symbol) else mt5.positions_get()
        if not raw:
            return []
        out = []
        for p in raw:
            ptype = int(getattr(p, "type", 0))
            out.append({
                "ticket": int(p.ticket),
                "symbol": str(p.symbol),
                "side": "BUY" if ptype == 0 else "SELL",
                "lots": round(float(p.volume), 2),
                "entry_price": round(float(p.price_open), 2),
                "current_price": round(float(p.price_current), 2),
                "sl": round(float(p.sl), 2) if getattr(p, "sl", 0) else None,
                "tp": round(float(p.tp), 2) if getattr(p, "tp", 0) else None,
                "unrealized_pnl": round(float(p.profit), 2),
                "magic": int(getattr(p, "magic", 0)),
                "comment": str(getattr(p, "comment", "")),
                "opened_utc": _utc_iso(float(getattr(p, "time", time.time()))),
            })
        return out

    def place_order(
        self,
        side: str,
        lots: float,
        order_type: str = "market",
        price: float = 0.0,
        stop_loss: Optional[float] = None,
        take_profit: Optional[float] = None,
        comment: str = "QS_GOLD_4L",
        magic: int = QS_MT5_MAGIC,
    ) -> Dict[str, Any]:
        if not self.ensure_connected() or not self._symbol or not MT5_INSTALLED or mt5 is None:
            return {"ok": False, "error": self._last_error or "MetaTrader 5 is not connected."}

        with self._lock:
            t_info = mt5.terminal_info()
            if t_info is not None and not getattr(t_info, "trade_allowed", False):
                return {"ok": False, "error": "MT5 Algo Trading is disabled. Enable the 'Algo Trading' button in MetaTrader 5."}

            s_info = mt5.symbol_info(self._symbol)
            tick = mt5.symbol_info_tick(self._symbol)
            if s_info is None or tick is None:
                return {"ok": False, "error": f"Could not fetch live tick/symbol info for {self._symbol}."}

            digits = int(getattr(s_info, "digits", 2) or 2)
            norm_lots = self._normalize_lots(s_info, lots)
            filling = self._detect_filling_mode(s_info)
            is_buy = str(side).upper() == "BUY"
            is_limit = str(order_type).lower() == "limit" and price > 0

            exec_price = round(float(price), digits) if is_limit else round(float(tick.ask if is_buy else tick.bid), digits)
            action = mt5.TRADE_ACTION_PENDING if is_limit else mt5.TRADE_ACTION_DEAL
            if is_limit:
                m_type = mt5.ORDER_TYPE_BUY_LIMIT if is_buy else mt5.ORDER_TYPE_SELL_LIMIT
            else:
                m_type = mt5.ORDER_TYPE_BUY if is_buy else mt5.ORDER_TYPE_SELL

            req: Dict[str, Any] = {
                "action": action,
                "symbol": self._symbol,
                "volume": norm_lots,
                "type": m_type,
                "price": exec_price,
                "deviation": 25,
                "magic": int(magic),
                "comment": str(comment)[:30],
                "type_time": mt5.ORDER_TIME_GTC,
                "type_filling": filling,
            }
            # Respect broker minimum stops level to prevent retcode 10016 (Invalid stops)
            point = float(getattr(s_info, "point", 0.01) or 0.01)
            min_stop_dist = max(float(getattr(s_info, "trade_stops_level", 0) or 0) * point * 1.2, point * 10.0)
            if stop_loss and float(stop_loss) > 0:
                sl_v = float(stop_loss)
                if is_buy and (exec_price - sl_v) < min_stop_dist:
                    sl_v = exec_price - min_stop_dist
                elif (not is_buy) and (sl_v - exec_price) < min_stop_dist:
                    sl_v = exec_price + min_stop_dist
                req["sl"] = round(sl_v, digits)
            if take_profit and float(take_profit) > 0:
                tp_v = float(take_profit)
                if is_buy and (tp_v - exec_price) < min_stop_dist:
                    tp_v = exec_price + min_stop_dist
                elif (not is_buy) and (exec_price - tp_v) < min_stop_dist:
                    tp_v = exec_price - min_stop_dist
                req["tp"] = round(tp_v, digits)

            # Auto-fallback across MT5 filling modes (prevents retcode 10030 on Exness/ICMarkets/FTMO)
            fill_candidates = []
            for fm in (
                filling,
                getattr(mt5, "ORDER_FILLING_IOC", 1),
                getattr(mt5, "ORDER_FILLING_FOK", 0),
                getattr(mt5, "ORDER_FILLING_RETURN", 2),
            ):
                if fm not in fill_candidates:
                    fill_candidates.append(fm)

            t0 = time.perf_counter()
            res = None
            for fm in fill_candidates:
                req["type_filling"] = fm
                res = mt5.order_send(req)
                if res is not None and int(getattr(res, "retcode", 0)) != 10030:
                    break

            # ECN / Market Execution 2-step fallback: if broker rejected SL/TP on initial market deal (10013/10015/10016),
            # execute market deal first and attach SL/TP immediately via TRADE_ACTION_SLTP.
            ok_codes = {getattr(mt5, "TRADE_RETCODE_DONE", 10009), getattr(mt5, "TRADE_RETCODE_PLACED", 10008)}
            deferred_sl = req.get("sl")
            deferred_tp = req.get("tp")
            if (
                not is_limit
                and (deferred_sl or deferred_tp)
                and res is not None
                and int(getattr(res, "retcode", 0)) in (10013, 10015, 10016)
            ):
                req_no_sl = {k: v for k, v in req.items() if k not in ("sl", "tp")}
                for fm in fill_candidates:
                    req_no_sl["type_filling"] = fm
                    res = mt5.order_send(req_no_sl)
                    if res is not None and int(getattr(res, "retcode", 0)) != 10030:
                        break
                if res is not None and int(getattr(res, "retcode", 0)) in ok_codes:
                    pos_ticket = int(getattr(res, "order", 0) or getattr(res, "deal", 0))
                    if pos_ticket > 0:
                        mt5.order_send({
                            "action": mt5.TRADE_ACTION_SLTP,
                            "symbol": self._symbol,
                            "position": pos_ticket,
                            "sl": deferred_sl or 0.0,
                            "tp": deferred_tp or 0.0,
                        })

            latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)

        if res is None:
            err = f"MT5 order_send returned None: {mt5.last_error()}"
            self._last_error = err
            return {"ok": False, "error": err, "latency_ms": latency_ms}

        rc = int(res.retcode)
        self._last_retcode = rc
        if rc not in ok_codes:
            hint = MT5_RETCODE_HINTS.get(rc, getattr(res, "comment", "Rejected"))
            err = f"MT5 order rejected (retcode {rc}): {hint}"
            self._last_error = err
            return {"ok": False, "error": err, "retcode": rc, "latency_ms": latency_ms}

        return {
            "ok": True,
            "ticket": int(getattr(res, "order", 0) or getattr(res, "deal", 0)),
            "deal": int(getattr(res, "deal", 0)),
            "symbol": self._symbol,
            "side": "BUY" if is_buy else "SELL",
            "lots": norm_lots,
            "fill_price": round(float(getattr(res, "price", exec_price) or exec_price), digits),
            "stop_loss": req.get("sl"),
            "take_profit": req.get("tp"),
            "trade_mode": self._trade_mode,
            "latency_ms": latency_ms,
            "timestamp_utc": _utc_iso(),
        }

    def close_position(self, ticket: int) -> Dict[str, Any]:
        if not self.ensure_connected() or not MT5_INSTALLED or mt5 is None:
            return {"ok": False, "error": "MetaTrader 5 is not connected."}

        with self._lock:
            pos_list = mt5.positions_get(ticket=int(ticket))
            if not pos_list:
                return {"ok": False, "error": f"MT5 position #{ticket} not found."}
            p = pos_list[0]
            s_info = mt5.symbol_info(p.symbol)
            tick = mt5.symbol_info_tick(p.symbol)
            if s_info is None or tick is None:
                return {"ok": False, "error": f"No live quote to close {p.symbol}."}

            is_buy = int(p.type) == 0
            close_type = mt5.ORDER_TYPE_SELL if is_buy else mt5.ORDER_TYPE_BUY
            close_px = float(tick.bid if is_buy else tick.ask)
            req = {
                "action": mt5.TRADE_ACTION_DEAL,
                "symbol": p.symbol,
                "volume": float(p.volume),
                "type": close_type,
                "position": int(p.ticket),
                "price": close_px,
                "deviation": 30,
                "magic": QS_MT5_MAGIC,
                "comment": "QS_CLOSE",
                "type_time": mt5.ORDER_TIME_GTC,
                "type_filling": self._detect_filling_mode(s_info),
            }
            res = None
            for fm in (
                self._detect_filling_mode(s_info),
                getattr(mt5, "ORDER_FILLING_IOC", 1),
                getattr(mt5, "ORDER_FILLING_FOK", 0),
                getattr(mt5, "ORDER_FILLING_RETURN", 2),
            ):
                req["type_filling"] = fm
                res = mt5.order_send(req)
                if res is not None and int(getattr(res, "retcode", 0)) != 10030:
                    break

        if res is None or int(res.retcode) != getattr(mt5, "TRADE_RETCODE_DONE", 10009):
            return {"ok": False, "error": f"MT5 close failed: {getattr(res, 'retcode', 'None')} {getattr(res, 'comment', '')}"}
        return {"ok": True, "ticket": int(ticket), "close_price": round(close_px, 2), "timestamp_utc": _utc_iso()}

    def modify_position_sl_tp(self, ticket: int, sl: Optional[float] = None, tp: Optional[float] = None) -> Dict[str, Any]:
        if not self.ensure_connected() or not MT5_INSTALLED or mt5 is None:
            return {"ok": False, "error": "MetaTrader 5 is not connected."}
        with self._lock:
            pos_list = mt5.positions_get(ticket=int(ticket))
            if not pos_list:
                return {"ok": False, "error": f"MT5 position #{ticket} not found."}
            p = pos_list[0]
            s_info = mt5.symbol_info(p.symbol)
            digits = int(getattr(s_info, "digits", 2) or 2) if s_info else 2
            req = {
                "action": mt5.TRADE_ACTION_SLTP,
                "symbol": p.symbol,
                "position": int(p.ticket),
                "sl": round(float(sl), digits) if sl is not None else float(p.sl),
                "tp": round(float(tp), digits) if tp is not None else float(p.tp),
            }
            res = mt5.order_send(req)
        if res is None or int(res.retcode) != getattr(mt5, "TRADE_RETCODE_DONE", 10009):
            return {"ok": False, "error": f"MT5 SL/TP modify failed: {getattr(res, 'retcode', 'None')}"}
        return {"ok": True, "ticket": int(ticket), "sl": req["sl"], "tp": req["tp"], "timestamp_utc": _utc_iso()}

    def flatten_all_positions(self) -> Dict[str, Any]:
        positions = self.get_positions(symbol_only=True)
        closed = []
        errors = []
        for p in positions:
            r = self.close_position(p["ticket"])
            if r.get("ok"):
                closed.append(p["ticket"])
            else:
                errors.append(r.get("error", "unknown"))
        return {"ok": len(errors) == 0, "closed_count": len(closed), "closed_tickets": closed, "errors": errors, "timestamp_utc": _utc_iso()}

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
            prev_close = round(float(d1_rates[-2]["close"]), 2) if len(d1_rates) >= 2 else day_open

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
            source=f"MT5 Live ({self._symbol} @ {self._server})",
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
            source=f"MT5 Live ({self._symbol} @ {self._server})",
            status="LIVE",
            timestamp_utc=_utc_iso(),
            latency_ms=round((time.perf_counter() - t0) * 1000.0, 1),
        )

    def get_ticks_and_book(self, tick_count: int = 400) -> Optional[Dict[str, Any]]:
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
                px = round(float(lvl.price), 2)
                if lvl.type in (1, 3):
                    asks.append((px, vol))
                elif lvl.type in (2, 4):
                    bids.append((px, vol))

        tick_list: List[Dict[str, Any]] = []
        if ticks is not None and len(ticks) > 0:
            for t in ticks[-tick_count:]:
                flags = int(t["flags"])
                side = "BUY" if (flags & 32) else ("SELL" if (flags & 64) else "MID")
                px = round(float(t["last"] if t["last"] > 0 else (t["bid"] + t["ask"]) / 2.0), 2)
                vol = float(t["volume_real"] if "volume_real" in t.dtype.names and t["volume_real"] > 0 else max(float(t["volume"]), 1.0))
                tick_list.append({"time": int(t["time"]), "price": px, "volume": round(vol, 2), "side": side})

        return {
            "source": f"MT5 Live ({self._symbol} @ {self._server})",
            "latency_ms": round((time.perf_counter() - t0) * 1000.0, 1),
            "bids": sorted(bids, key=lambda x: -x[0])[:12],
            "asks": sorted(asks, key=lambda x: x[0])[:12],
            "ticks": tick_list,
        }

    def get_closed_deals(self, hours_back: int = 48, magic_filter: Optional[int] = QS_MT5_MAGIC) -> List[Dict[str, Any]]:
        """Read closed MT5 exit deals (DEAL_ENTRY_OUT) for automatic self-training & compliance tracking."""
        if not self.ensure_connected() or not MT5_INSTALLED or mt5 is None:
            return []
        now = datetime.now(timezone.utc)
        start = datetime.fromtimestamp(now.timestamp() - max(1, hours_back) * 3600, tz=timezone.utc)
        with self._lock:
            deals = mt5.history_deals_get(start, now)
        if not deals:
            return []
        deal_entry_out = getattr(mt5, "DEAL_ENTRY_OUT", 1)
        deal_entry_inout = getattr(mt5, "DEAL_ENTRY_INOUT", 2)
        out: List[Dict[str, Any]] = []
        for d in deals:
            entry_flag = int(getattr(d, "entry", -1))
            if entry_flag not in (deal_entry_out, deal_entry_inout):
                continue
            d_magic = int(getattr(d, "magic", 0) or 0)
            if magic_filter is not None and d_magic != int(magic_filter):
                continue
            net_pnl = float(getattr(d, "profit", 0.0) or 0.0) + float(getattr(d, "commission", 0.0) or 0.0) + float(getattr(d, "swap", 0.0) or 0.0)
            out.append({
                "deal_ticket": int(getattr(d, "ticket", 0)),
                "position_id": int(getattr(d, "position_id", 0)),
                "symbol": str(getattr(d, "symbol", "")),
                "volume": round(float(getattr(d, "volume", 0.0) or 0.0), 2),
                "price": round(float(getattr(d, "price", 0.0) or 0.0), 2),
                "net_pnl": round(net_pnl, 2),
                "time_utc": _utc_iso(float(getattr(d, "time", time.time()))),
                "comment": str(getattr(d, "comment", "")),
            })
        return out

    def shutdown(self) -> None:
        with self._lock:
            if MT5_INSTALLED and mt5 is not None and self._connected:
                if self._book_subscribed and self._symbol:
                    try:
                        mt5.market_book_release(self._symbol)
                    except Exception:
                        pass
                try:
                    mt5.shutdown()
                except Exception:
                    pass
            self._connected = False
            self._book_subscribed = False


exness_mt5_bridge = ExnessMT5Bridge()
