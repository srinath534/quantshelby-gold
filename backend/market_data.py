"""Billion-Dollar Multi-Provider Spot XAUUSD Market Data Engine.

Upgrades in v3.0:
  - Parallel Multi-Venue Quote Consensus: Queries Swissquote, Gold-API, GoldPrice.org,
    and Binance PAXG (plus OANDA / Twelve Data when configured) in parallel, filters
    outliers (> 1.5% off median), and selects the highest-tier verified institutional quote.
  - Spot-Basis Alignment: Ensures candle series align tightly to live Spot XAUUSD so
    Tab 01 Quote, Tab 02 Chart, Tab 04 Signals, Tab 05 S/R & Fibs, and Tab 07 SMC Zones
    never suffer from a $20–$45 futures contango mismatch.
  - Strict Integrity: Never fabricates live prices, never claims 0 ms latency, attaches
    UTC timestamps, source attribution, latency_ms, and stale-data flags.
"""
from __future__ import annotations

import statistics
import threading
import time
from concurrent.futures import ThreadPoolExecutor, wait, FIRST_COMPLETED
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

import requests

from backend.config import get_env_secrets, load_settings
from backend.models import Candle, CandleSeries, QuoteData, model_update
from backend.exness_mt5 import exness_mt5_bridge

BROWSER_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "en-US,en;q=0.9",
}

TIMEFRAME_MAP = {
    "M1": {"oanda": "M1", "td": "1min", "bn": "1m", "yf_interval": "1m", "yf_range": "1d"},
    "M5": {"oanda": "M5", "td": "5min", "bn": "5m", "yf_interval": "5m", "yf_range": "5d"},
    "M15": {"oanda": "M15", "td": "15min", "bn": "15m", "yf_interval": "15m", "yf_range": "1mo"},
    "M30": {"oanda": "M30", "td": "30min", "bn": "30m", "yf_interval": "30m", "yf_range": "1mo"},
    "H1": {"oanda": "H1", "td": "1h", "bn": "1h", "yf_interval": "60m", "yf_range": "3mo"},
    "H4": {"oanda": "H4", "td": "4h", "bn": "4h", "yf_interval": "60m", "yf_range": "6mo"},
    "D1": {"oanda": "D", "td": "1day", "bn": "1d", "yf_interval": "1d", "yf_range": "2y"},
    "W1": {"oanda": "W", "td": "1week", "bn": "1w", "yf_interval": "1wk", "yf_range": "5y"},
}


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _valid_xau(price: Optional[float]) -> bool:
    return price is not None and 1000.0 <= float(price) <= 15000.0


def _dedup_sort_candles(candles: List[Candle]) -> List[Candle]:
    by_t: Dict[int, Candle] = {}
    for c in candles:
        if _valid_xau(c.close) and _valid_xau(c.open) and c.high >= c.low:
            by_t[int(c.time)] = c
    return [by_t[k] for k in sorted(by_t.keys())]


def get_gold_sessions() -> Dict[str, Any]:
    now = datetime.now(timezone.utc)
    hour = now.hour + now.minute / 60.0
    weekday = now.weekday()

    market_open = not (
        weekday == 5
        or (weekday == 4 and hour >= 22.0)
        or (weekday == 6 and hour < 22.0)
    )

    sessions = [
        {"name": "Sydney", "open_utc": "22:00", "close_utc": "07:00", "active": market_open and (hour >= 22.0 or hour < 7.0)},
        {"name": "Tokyo (Asia)", "open_utc": "00:00", "close_utc": "09:00", "active": market_open and (0.0 <= hour < 9.0)},
        {"name": "London (LBMA)", "open_utc": "08:00", "close_utc": "17:00", "active": market_open and (8.0 <= hour < 17.0)},
        {"name": "New York (COMEX)", "open_utc": "13:00", "close_utc": "22:00", "active": market_open and (13.0 <= hour < 22.0)},
    ]
    london_ny_overlap = market_open and (13.0 <= hour < 17.0)
    active_names = [s["name"] for s in sessions if s["active"]]
    return {
        "utc_time": now.strftime("%H:%M:%S UTC"),
        "market_open": market_open,
        "status_label": (
            "LONDON / NY OVERLAP (PEAK LIQUIDITY)"
            if london_ny_overlap
            else ("OPEN • " + " + ".join(active_names) if active_names else "WEEKEND CLOSED (SPOT FX)")
        ),
        "london_ny_overlap": london_ny_overlap,
        "sessions": sessions,
    }


class TTLCache:
    def __init__(self) -> None:
        self._store: Dict[str, Tuple[float, Any]] = {}
        self._lock = threading.Lock()

    def get(self, key: str, ttl: float) -> Optional[Any]:
        with self._lock:
            item = self._store.get(key)
            if not item:
                return None
            ts, val = item
            if time.time() - ts <= ttl:
                return val
            return None

    def get_stale(self, key: str) -> Optional[Tuple[float, Any]]:
        with self._lock:
            return self._store.get(key)

    def set(self, key: str, val: Any) -> None:
        with self._lock:
            self._store[key] = (time.time(), val)


class XAUUSDMarketDataEngine:
    def __init__(self) -> None:
        self.cache = TTLCache()
        self.session = requests.Session()
        self.session.headers.update(BROWSER_HEADERS)
        self._pool = ThreadPoolExecutor(max_workers=12)
        self._quote_lock = threading.Lock()
        self._cooldown_lock = threading.Lock()
        self._venue_cooldown: Dict[str, float] = {}

    def _is_cooled_down(self, name: str) -> bool:
        with self._cooldown_lock:
            until = self._venue_cooldown.get(name, 0.0)
            return time.time() < until

    def _mark_venue_failed(self, name: str, cooldown_sec: float = 90.0) -> None:
        with self._cooldown_lock:
            self._venue_cooldown[name] = time.time() + cooldown_sec

    def _mark_venue_ok(self, name: str) -> None:
        with self._cooldown_lock:
            self._venue_cooldown.pop(name, None)

    # ------------------------------------------------------------------
    # LIVE SPOT QUOTE ADAPTERS
    # ------------------------------------------------------------------
    def _quote_from_oanda(self, api_key: str, account_id: str, env: str) -> Optional[QuoteData]:
        host = "https://api-fxtrade.oanda.com" if env == "live" else "https://api-fxpractice.oanda.com"
        url = f"{host}/v3/accounts/{account_id}/pricing?instruments=XAU_USD"
        t0 = time.perf_counter()
        r = self.session.get(url, headers={"Authorization": f"Bearer {api_key}"}, timeout=(1.2, 2.0))
        latency = round((time.perf_counter() - t0) * 1000.0, 2)
        if r.status_code != 200:
            return None
        prices = r.json().get("prices", [])
        if not prices:
            return None
        p = prices[0]
        bid, ask = float(p["bids"][0]["price"]), float(p["asks"][0]["price"])
        if not (_valid_xau(bid) and _valid_xau(ask) and ask >= bid):
            return None
        mid = round((bid + ask) / 2.0, 2)
        spr = round(ask - bid, 3)
        return QuoteData(
            status="LIVE", bid=round(bid, 2), ask=round(ask, 2), mid=mid,
            spread=spr, spread_pips=round(spr * 10.0, 1),
            timestamp_utc=p.get("time") or utc_now_iso(),
            source=f"OANDA v20 Spot ({env})", latency_ms=latency,
        )

    def _quote_from_twelvedata(self, api_key: str) -> Optional[QuoteData]:
        url = f"https://api.twelvedata.com/quote?symbol=XAU/USD&apikey={api_key}"
        t0 = time.perf_counter()
        r = self.session.get(url, timeout=(1.2, 2.0))
        latency = round((time.perf_counter() - t0) * 1000.0, 2)
        if r.status_code != 200:
            return None
        d = r.json()
        if "close" not in d:
            return None
        px = float(d["close"])
        if not _valid_xau(px):
            return None
        prev = float(d.get("previous_close") or 0)
        return QuoteData(
            status="LIVE", bid=round(px, 2), ask=round(px, 2), mid=round(px, 2),
            open=round(float(d["open"]), 2) if d.get("open") else None,
            high=round(float(d["high"]), 2) if d.get("high") else None,
            low=round(float(d["low"]), 2) if d.get("low") else None,
            prev_close=round(prev, 2) if _valid_xau(prev) else None,
            change=round(float(d["change"]), 2) if d.get("change") else None,
            change_pct=round(float(d["percent_change"]), 3) if d.get("percent_change") else None,
            timestamp_utc=utc_now_iso(), source="Twelve Data Spot XAU/USD", latency_ms=latency,
        )

    def _quote_from_swissquote(self) -> Optional[QuoteData]:
        url = "https://forex-data-feed.swissquote.com/public-quotes/bboquotes/instrument/XAU/USD"
        t0 = time.perf_counter()
        r = self.session.get(url, timeout=(1.2, 1.8))
        latency = round((time.perf_counter() - t0) * 1000.0, 2)
        if r.status_code != 200:
            return None
        data = r.json()
        if not isinstance(data, list) or not data:
            return None
        best = None
        for entry in data:
            for prof in entry.get("spreadProfilePrices", []):
                bid, ask = float(prof.get("bid") or 0), float(prof.get("ask") or 0)
                if _valid_xau(bid) and _valid_xau(ask) and 0 <= (ask - bid) <= 10.0:
                    spr = ask - bid
                    if best is None or spr < best[0]:
                        best = (spr, entry, bid, ask)
        if best is None:
            return None
        spr, entry, bid, ask = best
        mid = round((bid + ask) / 2.0, 2)
        ts_ms = entry.get("ts")
        ts_iso = datetime.fromtimestamp(ts_ms / 1000.0, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ") if ts_ms else utc_now_iso()
        return QuoteData(
            status="LIVE", bid=round(bid, 2), ask=round(ask, 2), mid=mid,
            spread=round(spr, 3), spread_pips=round(spr * 10.0, 1),
            timestamp_utc=ts_iso, source="Swissquote Institutional Spot XAU/USD", latency_ms=latency,
        )

    def _quote_from_goldprice(self) -> Optional[QuoteData]:
        url = "https://data-asg.goldprice.org/dbXRates/USD"
        t0 = time.perf_counter()
        r = self.session.get(url, timeout=(1.2, 1.8))
        latency = round((time.perf_counter() - t0) * 1000.0, 2)
        if r.status_code != 200:
            return None
        items = r.json().get("items", [])
        if not items:
            return None
        it = items[0]
        xau, prev = float(it.get("xauPrice") or 0), float(it.get("xauClose") or 0)
        if not _valid_xau(xau):
            return None
        chg = float(it["chgXau"]) if it.get("chgXau") is not None else (xau - prev if _valid_xau(prev) else None)
        chg_pct = float(it["pcXau"]) if it.get("pcXau") is not None else ((chg / prev) * 100.0 if (chg is not None and _valid_xau(prev)) else None)
        return QuoteData(
            status="LIVE", bid=round(xau, 2), ask=round(xau, 2), mid=round(xau, 2),
            spread=0.0, spread_pips=0.0,
            prev_close=round(prev, 2) if _valid_xau(prev) else None,
            change=round(chg, 2) if chg is not None else None,
            change_pct=round(chg_pct, 3) if chg_pct is not None else None,
            timestamp_utc=utc_now_iso(), source="GoldPrice.org Spot XAU/USD", latency_ms=latency,
        )

    def _quote_from_goldapi_free(self) -> Optional[QuoteData]:
        url = "https://api.gold-api.com/price/XAU"
        t0 = time.perf_counter()
        r = self.session.get(url, timeout=(1.2, 1.8))
        latency = round((time.perf_counter() - t0) * 1000.0, 2)
        if r.status_code != 200:
            return None
        d = r.json()
        px = float(d.get("price") or 0)
        if not _valid_xau(px):
            return None
        return QuoteData(
            status="LIVE", bid=round(px, 2), ask=round(px, 2), mid=round(px, 2),
            spread=0.0, spread_pips=0.0,
            timestamp_utc=d.get("updatedAt") or utc_now_iso(),
            source="Gold-API Live Spot XAU/USD", latency_ms=latency,
        )

    def _quote_from_binance_paxg(self) -> Optional[QuoteData]:
        url = "https://api.binance.com/api/v3/ticker/24hr?symbol=PAXGUSDT"
        t0 = time.perf_counter()
        r = self.session.get(url, timeout=(1.2, 1.8))
        latency = round((time.perf_counter() - t0) * 1000.0, 2)
        if r.status_code != 200:
            return None
        d = r.json()
        bid, ask = float(d.get("bidPrice") or 0), float(d.get("askPrice") or 0)
        if not (_valid_xau(bid) and _valid_xau(ask)):
            return None
        mid = round((bid + ask) / 2.0, 2)
        spr = round(max(0.0, ask - bid), 3)
        return QuoteData(
            status="LIVE", bid=round(bid, 2), ask=round(ask, 2), mid=mid,
            spread=spr, spread_pips=round(spr * 10.0, 1),
            open=round(float(d.get("openPrice") or mid), 2),
            high=round(float(d.get("highPrice") or mid), 2),
            low=round(float(d.get("lowPrice") or mid), 2),
            prev_close=round(float(d.get("prevClosePrice") or mid), 2),
            change=round(float(d.get("priceChange") or 0), 2),
            change_pct=round(float(d.get("priceChangePercent") or 0), 3),
            timestamp_utc=utc_now_iso(), source="Binance Spot Gold Proxy (PAXG/USDT)", latency_ms=latency,
        )

    def get_live_quote(self) -> QuoteData:
        cached = self.cache.get("xau_quote", ttl=0.35)
        if cached is not None:
            return cached
        with self._quote_lock:
            cached = self.cache.get("xau_quote", ttl=0.35)
            if cached is not None:
                return cached
            return self._fetch_live_quote_uncached()

    def _fetch_live_quote_uncached(self) -> QuoteData:

        # Priority #1: Direct Native Exness MetaTrader 5 Live Feed (exact Exness Bid/Ask/Spread)
        try:
            ex_q = exness_mt5_bridge.get_live_quote()
            if ex_q is not None and _valid_xau(ex_q.mid):
                self.cache.set("xau_quote", ex_q)
                return ex_q
        except Exception:
            pass

        secrets = get_env_secrets()
        tasks: List[Tuple[int, str, Any]] = []
        if secrets["oanda_api_key"] and secrets["oanda_account_id"]:
            tasks.append((1, "OANDA", lambda: self._quote_from_oanda(secrets["oanda_api_key"], secrets["oanda_account_id"], secrets["oanda_env"])))
        if secrets["twelvedata_api_key"]:
            tasks.append((2, "TwelveData", lambda: self._quote_from_twelvedata(secrets["twelvedata_api_key"])))
        tasks.append((3, "Swissquote", self._quote_from_swissquote))
        tasks.append((4, "GoldAPI", self._quote_from_goldapi_free))
        tasks.append((5, "GoldPrice", self._quote_from_goldprice))
        tasks.append((6, "BinancePAXG", self._quote_from_binance_paxg))

        results: List[Tuple[int, QuoteData]] = []
        errors: List[str] = []

        def _run(item):
            prio, name, fn = item
            try:
                q = fn()
                return (prio, name, q, None)
            except Exception as exc:
                return (prio, name, None, str(exc))

        active_tasks = [t for t in tasks if not self._is_cooled_down(t[1])]
        if not active_tasks:
            active_tasks = tasks  # retry all if everything was cooled down

        futs = {self._pool.submit(_run, item): item for item in active_tasks}
        pending = set(futs.keys())
        deadline = time.time() + 2.0
        first_hit_ts = None

        while pending:
            now = time.time()
            rem = (min(deadline, first_hit_ts + 0.22) if first_hit_ts else deadline) - now
            if rem <= 0:
                break
            done, pending = wait(pending, timeout=rem, return_when=FIRST_COMPLETED)
            if not done:
                break
            for f in done:
                prio, name, q, err = f.result()
                if q is not None and _valid_xau(q.mid):
                    self._mark_venue_ok(name)
                    results.append((prio, q))
                    if first_hit_ts is None:
                        first_hit_ts = time.time()
                else:
                    self._mark_venue_failed(name, 90.0)
                    if err:
                        errors.append(f"{name}: {err}")
        for f in pending:
            _, name, _ = futs[f]
            self._mark_venue_failed(name, 60.0)
            f.cancel()

        if results:
            results.sort(key=lambda x: x[0])
            # Cross-venue median consensus filter (reject outliers > 1.5% from median)
            mids = [q.mid for _, q in results if q.mid]
            med = statistics.median(mids)
            verified = [(p, q) for p, q in results if q.mid and abs(q.mid - med) / med <= 0.015]
            if not verified:
                verified = results

            primary = verified[0][1]
            # Enrich missing prev_close/O/H/L accurately without cross-basis drift (fixes weekend % inflation):
            # 1) Prefer verified Spot D1 candle close-to-close if cached
            d1_cached = self.cache.get("candles_D1_150", ttl=600.0) or self.cache.get("candles_D1_300", ttl=600.0)
            if primary.prev_close is None and d1_cached and len(d1_cached.candles) >= 2:
                prev_bar = d1_cached.candles[-2]
                curr_bar = d1_cached.candles[-1]
                if abs(primary.mid - curr_bar.close) / primary.mid <= 0.015:
                    primary.prev_close = round(prev_bar.close, 2)
                    primary.change = round(primary.mid - primary.prev_close, 2)
                    primary.change_pct = round((primary.change / primary.prev_close) * 100.0, 3)
                    if primary.open is None:
                        primary.open = round(curr_bar.open, 2)
                        primary.high = round(max(curr_bar.high, primary.mid), 2)
                        primary.low = round(min(curr_bar.low, primary.mid), 2)

            # 2) Otherwise enrich from a same-basis Spot peer (within 0.4% of primary.mid);
            #    if peer has a basis offset (e.g. PAXG weekend basis), preserve its % change rather than raw prev_close.
            for _, other in verified[1:]:
                same_basis = bool(other.mid and abs(primary.mid - other.mid) / primary.mid <= 0.004)
                if primary.prev_close is None and other.prev_close:
                    if same_basis and abs(primary.mid - other.prev_close) / primary.mid < 0.06:
                        primary.prev_close = other.prev_close
                        primary.change = round(primary.mid - other.prev_close, 2)
                        primary.change_pct = round((primary.change / other.prev_close) * 100.0, 3)
                    elif other.change_pct is not None and abs(other.change_pct) < 6.0:
                        est_prev = round(primary.mid / (1.0 + other.change_pct / 100.0), 2)
                        primary.prev_close = est_prev
                        primary.change = round(primary.mid - est_prev, 2)
                        primary.change_pct = round(other.change_pct, 3)
                if primary.open is None and other.open and same_basis:
                    primary.open = other.open
                    primary.high = round(max(other.high or primary.mid, primary.mid), 2)
                    primary.low = round(min(other.low or primary.mid, primary.mid), 2)

            if len(verified) >= 2:
                primary.source = f"{primary.source} • {len(verified)}-Venue Verified"

            self.cache.set("xau_quote", primary)
            return primary

        stale = self.cache.get_stale("xau_quote")
        settings = load_settings()
        if stale is not None:
            ts, old_q = stale
            age = round(time.time() - ts, 1)
            q_copy = model_update(old_q, {"status": "STALE", "is_stale": True, "stale_reason": f"Upstream feed unreachable ({age}s old)"})
            if age <= max(settings.get("stale_threshold_sec", 30) * 10, 300):
                return q_copy

        return QuoteData(
            status="UNAVAILABLE",
            timestamp_utc=utc_now_iso(),
            source="No Upstream Feed Connected",
            is_stale=True,
            stale_reason="All XAUUSD data providers failed or network is offline.",
            error="; ".join(errors) if errors else "Upstream XAUUSD feeds unreachable.",
        )

    # ------------------------------------------------------------------
    # HISTORICAL & INTRADAY SPOT CANDLE ADAPTERS
    # ------------------------------------------------------------------
    def _candles_from_oanda(self, tf: str, limit: int, api_key: str, env: str) -> Optional[CandleSeries]:
        host = "https://api-fxtrade.oanda.com" if env == "live" else "https://api-fxpractice.oanda.com"
        gran = TIMEFRAME_MAP[tf]["oanda"]
        url = f"{host}/v3/instruments/XAU_USD/candles?granularity={gran}&count={min(limit, 500)}&price=M"
        t0 = time.perf_counter()
        r = self.session.get(url, headers={"Authorization": f"Bearer {api_key}"}, timeout=(1.5, 2.5))
        latency = round((time.perf_counter() - t0) * 1000.0, 2)
        if r.status_code != 200:
            return None
        candles = []
        for c in r.json().get("candles", []):
            mid = c.get("mid")
            if not mid:
                continue
            dt = datetime.fromisoformat(c["time"].replace("Z", "+00:00"))
            candles.append(Candle(time=int(dt.timestamp()), open=round(float(mid["o"]), 2), high=round(float(mid["h"]), 2), low=round(float(mid["l"]), 2), close=round(float(mid["c"]), 2), volume=float(c.get("volume", 0))))
        candles = _dedup_sort_candles(candles)
        if not candles:
            return None
        return CandleSeries(timeframe=tf, status="LIVE", candles=candles, timestamp_utc=utc_now_iso(), source=f"OANDA v20 Spot ({env})", latency_ms=latency)

    def _candles_from_twelvedata(self, tf: str, limit: int, api_key: str) -> Optional[CandleSeries]:
        interval = TIMEFRAME_MAP[tf]["td"]
        url = f"https://api.twelvedata.com/time_series?symbol=XAU/USD&interval={interval}&outputsize={min(limit, 500)}&apikey={api_key}"
        t0 = time.perf_counter()
        r = self.session.get(url, timeout=(1.5, 2.5))
        latency = round((time.perf_counter() - t0) * 1000.0, 2)
        if r.status_code != 200:
            return None
        vals = r.json().get("values", [])
        if not vals:
            return None
        candles = []
        for v in reversed(vals):
            dt_str = v["datetime"]
            fmt = "%Y-%m-%d %H:%M:%S" if len(dt_str) > 10 else "%Y-%m-%d"
            dt = datetime.strptime(dt_str, fmt).replace(tzinfo=timezone.utc)
            candles.append(Candle(time=int(dt.timestamp()), open=round(float(v["open"]), 2), high=round(float(v["high"]), 2), low=round(float(v["low"]), 2), close=round(float(v["close"]), 2), volume=float(v.get("volume") or 0)))
        candles = _dedup_sort_candles(candles)
        if not candles:
            return None
        return CandleSeries(timeframe=tf, status="LIVE", candles=candles, timestamp_utc=utc_now_iso(), source="Twelve Data Spot XAU/USD", latency_ms=latency)

    def _candles_from_binance_paxg(self, tf: str, limit: int) -> Optional[CandleSeries]:
        interval = TIMEFRAME_MAP[tf]["bn"]
        url = f"https://api.binance.com/api/v3/klines?symbol=PAXGUSDT&interval={interval}&limit={min(limit, 500)}"
        t0 = time.perf_counter()
        r = self.session.get(url, timeout=(1.5, 2.2))
        latency = round((time.perf_counter() - t0) * 1000.0, 2)
        if r.status_code != 200:
            return None
        raw = r.json()
        if not isinstance(raw, list) or not raw:
            return None
        candles = [
            Candle(time=int(row[0] // 1000), open=round(float(row[1]), 2), high=round(float(row[2]), 2), low=round(float(row[3]), 2), close=round(float(row[4]), 2), volume=round(float(row[5]), 2))
            for row in raw
        ]
        candles = _dedup_sort_candles(candles)
        if not candles:
            return None
        return CandleSeries(timeframe=tf, status="LIVE", candles=candles, timestamp_utc=utc_now_iso(), source="Binance Spot Gold (PAXG/USDT 1oz LBMA)", latency_ms=latency)

    def _resample_h4(self, h1_candles: List[Candle]) -> List[Candle]:
        buckets: Dict[int, List[Candle]] = {}
        for c in h1_candles:
            b = (c.time // 14400) * 14400
            buckets.setdefault(b, []).append(c)
        return [
            Candle(time=b, open=grp[0].open, high=max(x.high for x in grp), low=min(x.low for x in grp), close=grp[-1].close, volume=sum(x.volume for x in grp))
            for b, grp in sorted(buckets.items())
        ]

    def _candles_from_yahoo(self, symbol: str, label: str, tf: str, limit: int) -> Optional[CandleSeries]:
        cfg = TIMEFRAME_MAP[tf]
        for host in ("query1.finance.yahoo.com", "query2.finance.yahoo.com"):
            url = f"https://{host}/v8/finance/chart/{symbol}?interval={cfg['yf_interval']}&range={cfg['yf_range']}"
            t0 = time.perf_counter()
            try:
                r = self.session.get(url, timeout=(1.5, 2.5))
            except Exception:
                continue
            latency = round((time.perf_counter() - t0) * 1000.0, 2)
            if r.status_code != 200:
                continue
            result = (r.json().get("chart", {}).get("result") or [None])[0]
            if not result:
                continue
            timestamps = result.get("timestamp") or []
            quote = (result.get("indicators", {}).get("quote") or [{}])[0]
            opens, highs, lows, closes = quote.get("open") or [], quote.get("high") or [], quote.get("low") or [], quote.get("close") or []
            vols = quote.get("volume") or []
            candles = []
            for i, ts in enumerate(timestamps):
                if i >= len(closes):
                    break
                o, h, l, c = opens[i], highs[i], lows[i], closes[i]
                if None in (o, h, l, c):
                    continue
                v = vols[i] if i < len(vols) and vols[i] is not None else 0.0
                candles.append(Candle(time=int(ts), open=round(float(o), 2), high=round(float(h), 2), low=round(float(l), 2), close=round(float(c), 2), volume=float(v)))
            candles = _dedup_sort_candles(candles)
            if not candles:
                continue
            if tf == "H4":
                candles = self._resample_h4(candles)
            return CandleSeries(timeframe=tf, status="LIVE", candles=candles[-limit:], timestamp_utc=utc_now_iso(), source=label, latency_ms=latency)
        return None

    def get_candles(self, timeframe: str = "H1", limit: int = 300) -> CandleSeries:
        tf = timeframe.upper()
        if tf not in TIMEFRAME_MAP:
            tf = "H1"
        ttl = 12.0 if tf in ("M1", "M5") else (35.0 if tf in ("M15", "M30", "H1") else 150.0)
        cache_key = f"candles_{tf}_{limit}"
        cached = self.cache.get(cache_key, ttl=ttl)
        if cached is not None:
            return cached

        # Priority #1: Direct Native Exness MetaTrader 5 Candles (exact Exness M1-W1 OHLCV)
        try:
            ex_s = exness_mt5_bridge.get_candles(tf, limit=limit)
            if ex_s is not None and ex_s.candles:
                self.cache.set(cache_key, ex_s)
                return ex_s
        except Exception:
            pass

        secrets = get_env_secrets()
        series: Optional[CandleSeries] = None
        errors: List[str] = []

        if secrets["oanda_api_key"]:
            try:
                series = self._candles_from_oanda(tf, limit, secrets["oanda_api_key"], secrets["oanda_env"])
            except Exception as exc:
                errors.append(f"OANDA: {exc}")

        if series is None and secrets["twelvedata_api_key"]:
            try:
                series = self._candles_from_twelvedata(tf, limit, secrets["twelvedata_api_key"])
            except Exception as exc:
                errors.append(f"TwelveData: {exc}")

        if series is None:
            candle_tasks = [
                (1, "CandleYahooSpot", lambda: self._candles_from_yahoo("XAUUSD=X", "Yahoo Finance Spot XAU/USD (XAUUSD=X)", tf, limit)),
                (2, "CandleYahooGCF", lambda: self._candles_from_yahoo("GC=F", "Yahoo Finance COMEX Gold (GC=F)", tf, limit)),
                (3, "CandleBinancePAXG", lambda: self._candles_from_binance_paxg(tf, limit)),
            ]
            active_c = [t for t in candle_tasks if not self._is_cooled_down(t[1])] or candle_tasks

            def _run_c(item):
                prio, name, fn = item
                try:
                    return (prio, name, fn(), None)
                except Exception as exc:
                    return (prio, name, None, str(exc))

            c_futs = {self._pool.submit(_run_c, item): item for item in active_c}
            c_pending = set(c_futs.keys())
            c_hits: List[Tuple[int, CandleSeries]] = []
            c_deadline = time.time() + 3.0
            c_first = None

            while c_pending:
                rem = (min(c_deadline, c_first + 0.30) if c_first else c_deadline) - time.time()
                if rem <= 0:
                    break
                done, c_pending = wait(c_pending, timeout=rem, return_when=FIRST_COMPLETED)
                if not done:
                    break
                for f in done:
                    prio, name, s_res, err = f.result()
                    if s_res is not None and s_res.candles:
                        self._mark_venue_ok(name)
                        c_hits.append((prio, s_res))
                        if c_first is None:
                            c_first = time.time()
                        if prio == 1:
                            c_pending.clear()
                            break
                    else:
                        self._mark_venue_failed(name, 90.0)
                        if err:
                            errors.append(f"{name}: {err}")
            for f in c_pending:
                f.cancel()
            if c_hits:
                c_hits.sort(key=lambda x: x[0])
                series = c_hits[0][1]

        # Spot-Basis Alignment: if candle source is a futures/token proxy with a small basis offset
        # relative to verified Spot XAUUSD, align candles cleanly so every tab shares one exact Spot price
        if series is not None and series.candles and any(tag in series.source for tag in ("GC=F", "PAXG")):
            cached_q = self.cache.get("xau_quote", ttl=30.0)
            if cached_q and cached_q.mid and "PAXG" not in cached_q.source:
                basis = cached_q.mid - series.candles[-1].close
                if 0.25 < abs(basis) <= cached_q.mid * 0.025:
                    aligned = [
                        Candle(
                            time=c.time,
                            open=round(c.open + basis, 2),
                            high=round(c.high + basis, 2),
                            low=round(c.low + basis, 2),
                            close=round(c.close + basis, 2),
                            volume=c.volume,
                        )
                        for c in series.candles
                    ]
                    series = model_update(series, {"candles": aligned, "source": f"{series.source} (Spot-Aligned {basis:+.2f})"})

        if series is not None:
            self.cache.set(cache_key, series)
            return series

        stale = self.cache.get_stale(cache_key)
        if stale is not None:
            ts, old_s = stale
            return model_update(old_s, {"status": "STALE", "is_stale": True, "error": f"Serving cached candles ({round(time.time() - ts, 1)}s old)"})

        return CandleSeries(
            timeframe=tf, status="UNAVAILABLE", candles=[], timestamp_utc=utc_now_iso(),
            source="No Upstream Candle Feed", is_stale=True,
            error="; ".join(errors) if errors else "Historical candle providers unreachable.",
        )



    def clear_all_caches(self) -> int:
        with self._cooldown_lock:
            self._venue_cooldown.clear()
        with self.cache._lock:
            n = len(self.cache._store)
            self.cache._store.clear()
            return n

    def probe_all_venues(self) -> Dict[str, Any]:
        """Concurrently probe every configured XAUUSD venue for Dev & Data-Accuracy Diagnostics."""
        secrets = get_env_secrets()
        venues: List[Tuple[str, Any]] = [
            ("Exness MT5 (Native)", exness_mt5_bridge.get_live_quote),
            ("Swissquote BBO", self._quote_from_swissquote),
            ("Gold-API.com Spot", self._quote_from_goldapi_free),
            ("GoldPrice.org Spot", self._quote_from_goldprice),
            ("Binance PAXG/USDT", self._quote_from_binance_paxg),
        ]
        if secrets["oanda_api_key"] and secrets["oanda_account_id"]:
            venues.insert(1, ("OANDA v20", lambda: self._quote_from_oanda(secrets["oanda_api_key"], secrets["oanda_account_id"], secrets["oanda_env"])))
        if secrets["twelvedata_api_key"]:
            venues.insert(2, ("Twelve Data", lambda: self._quote_from_twelvedata(secrets["twelvedata_api_key"])))

        def _probe(item):
            name, fn = item
            t0 = time.perf_counter()
            try:
                q = fn()
                ms = round((time.perf_counter() - t0) * 1000.0, 1)
                if q and _valid_xau(q.mid):
                    return {"venue": name, "status": "ONLINE", "bid": q.bid, "ask": q.ask, "mid": q.mid, "spread": q.spread, "latency_ms": q.latency_ms or ms, "source": q.source, "error": None}
                return {"venue": name, "status": "OFFLINE", "bid": None, "ask": None, "mid": None, "spread": None, "latency_ms": ms, "source": name, "error": "No valid quote returned"}
            except Exception as exc:
                ms = round((time.perf_counter() - t0) * 1000.0, 1)
                return {"venue": name, "status": "ERROR", "bid": None, "ask": None, "mid": None, "spread": None, "latency_ms": ms, "source": name, "error": str(exc)[:120]}

        rows = []
        with ThreadPoolExecutor(max_workers=len(venues)) as ex:
            for r in ex.map(_probe, venues):
                rows.append(r)

        online_mids = [r["mid"] for r in rows if r["status"] == "ONLINE" and r["mid"]]
        consensus_mid = round(statistics.median(online_mids), 2) if online_mids else None
        for r in rows:
            if r["mid"] and consensus_mid:
                r["basis_vs_consensus"] = round(r["mid"] - consensus_mid, 2)
            else:
                r["basis_vs_consensus"] = None

        with self.cache._lock:
            cache_keys = list(self.cache._store.keys())

        return {
            "timestamp_utc": utc_now_iso(),
            "consensus_mid": consensus_mid,
            "online_venues": len(online_mids),
            "total_venues": len(rows),
            "venues": rows,
            "exness_mt5": exness_mt5_bridge.get_status(),
            "cache_entries": len(cache_keys),
            "cache_keys": cache_keys[:25],
        }


market_data_engine = XAUUSDMarketDataEngine()
