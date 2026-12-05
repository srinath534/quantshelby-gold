"""Upgraded Fundamental, Macroeconomic & News Sentiment Engine for XAUUSD.

Data sources (with automatic failover & zero fake values):
  - US Dollar Index (DXY): Yahoo Finance DX-Y.NYB (query1/query2 + browser UA)
    -> Official Federal Reserve FRED Broad USD Index CSV (DTWEXBGS, no key required)
  - US 10-Year Treasury Yield: Official Federal Reserve FRED DGS10 CSV (no key required)
    -> Yahoo Finance ^TNX (properly normalized)
  - Rolling 30D Correlations: XAUUSD vs DXY & US 10Y Yield
  - Live Gold & Fed News: Finnhub (if key set) -> Google News RSS with sentiment scoring
  - Macro Calendar: Finnhub live US economic calendar (if key set) -> Federal Reserve/BLS watchlist
"""
from __future__ import annotations

import csv
import io
import time
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

import numpy as np
import requests

from backend.config import get_env_secrets
from backend.market_data import BROWSER_HEADERS, TTLCache, utc_now_iso

_macro_cache = TTLCache()

BULLISH_GOLD_WORDS = {
    "rate cut", "dovish", "inflation", "safe haven", "geopolitical", "central bank",
    "buying", "surge", "rally", "record high", "weak dollar", "dollar falls",
    "yields drop", "yields fall", "recession", "war", "uncertainty", "etf inflows",
}
BEARISH_GOLD_WORDS = {
    "rate hike", "hawkish", "strong dollar", "dollar surges", "yields rise",
    "yields climb", "higher for longer", "selloff", "drops", "falls", "slumps",
    "strong jobs", "hot payrolls", "tumbles", "retreats", "profit taking",
}


def _fetch_yahoo_series(symbol: str, range_str: str = "3mo") -> Optional[Dict[str, Any]]:
    for host in ("query1.finance.yahoo.com", "query2.finance.yahoo.com"):
        url = f"https://{host}/v8/finance/chart/{symbol}?interval=1d&range={range_str}"
        t0 = time.perf_counter()
        try:
            r = requests.get(url, headers=BROWSER_HEADERS, timeout=5)
        except Exception:
            continue
        latency = round((time.perf_counter() - t0) * 1000.0, 2)
        if r.status_code != 200:
            continue
        res = (r.json().get("chart", {}).get("result") or [None])[0]
        if not res:
            continue
        closes = [
            float(c)
            for c in ((res.get("indicators", {}).get("quote") or [{}])[0].get("close") or [])
            if c is not None
        ]
        if len(closes) < 2:
            continue
        last, prev = closes[-1], closes[-2]
        chg = last - prev
        chg_pct = (chg / prev) * 100.0 if prev else 0.0
        return {
            "status": "LIVE",
            "value": round(last, 3),
            "change": round(chg, 3),
            "change_pct": round(chg_pct, 2),
            "closes": closes,
            "latency_ms": latency,
            "source": f"Yahoo Finance ({symbol})",
        }
    return None


def _fetch_fred_csv(series_id: str, label: str) -> Optional[Dict[str, Any]]:
    """Official Federal Reserve Bank of St. Louis (FRED) public CSV endpoint (no API key needed)."""
    url = f"https://fred.stlouisfed.org/graph/fredgraph.csv?id={series_id}"
    t0 = time.perf_counter()
    r = requests.get(url, headers=BROWSER_HEADERS, timeout=6)
    latency = round((time.perf_counter() - t0) * 1000.0, 2)
    if r.status_code != 200 or "DATE" not in r.text[:40].upper():
        return None
    vals: List[float] = []
    reader = csv.reader(io.StringIO(r.text))
    next(reader, None)
    for row in reader:
        if len(row) >= 2 and row[1] not in ("", "."):
            try:
                vals.append(float(row[1]))
            except ValueError:
                continue
    if len(vals) < 2:
        return None
    closes = vals[-60:]
    last, prev = closes[-1], closes[-2]
    chg = last - prev
    chg_pct = (chg / prev) * 100.0 if prev else 0.0
    return {
        "status": "LIVE",
        "value": round(last, 3),
        "change": round(chg, 3),
        "change_pct": round(chg_pct, 2),
        "closes": closes,
        "latency_ms": latency,
        "source": f"Federal Reserve FRED ({label})",
    }


def _score_headline(title: str) -> Dict[str, Any]:
    tl = title.lower()
    bull = sum(1 for w in BULLISH_GOLD_WORDS if w in tl)
    bear = sum(1 for w in BEARISH_GOLD_WORDS if w in tl)
    if bull > bear:
        return {"sentiment": "BULLISH", "score": min(0.35 + bull * 0.25, 0.95)}
    if bear > bull:
        return {"sentiment": "BEARISH", "score": -min(0.35 + bear * 0.25, 0.95)}
    return {"sentiment": "NEUTRAL", "score": 0.0}


def _fetch_gold_news() -> List[Dict[str, Any]]:
    secrets = get_env_secrets()
    items: List[Dict[str, Any]] = []

    if secrets["finnhub_api_key"]:
        try:
            r = requests.get(
                f"https://finnhub.io/api/v1/news?category=forex&token={secrets['finnhub_api_key']}",
                headers=BROWSER_HEADERS,
                timeout=5,
            )
            if r.status_code == 200:
                for row in r.json()[:25]:
                    hl = row.get("headline", "")
                    if any(k in hl.lower() for k in ("gold", "xau", "fed", "dollar", "cpi", "inflation", "treasury", "powell")):
                        sc = _score_headline(hl)
                        items.append({
                            "title": hl,
                            "source": row.get("source", "Finnhub"),
                            "url": row.get("url", ""),
                            "published_utc": datetime.fromtimestamp(row.get("datetime", time.time()), tz=timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
                            "sentiment": sc["sentiment"],
                            "score": sc["score"],
                        })
        except Exception:
            pass

    if not items:
        try:
            rss_url = "https://news.google.com/rss/search?q=XAUUSD+OR+%22gold+price%22+OR+%22Federal+Reserve%22+gold&hl=en-US&gl=US&ceid=US:en"
            r = requests.get(rss_url, headers=BROWSER_HEADERS, timeout=5)
            if r.status_code == 200:
                root = ET.fromstring(r.text)
                for item in root.findall(".//item")[:12]:
                    title = (item.findtext("title") or "").strip()
                    link = (item.findtext("link") or "").strip()
                    pub = (item.findtext("pubDate") or "").strip()
                    src_el = item.find("source")
                    src = src_el.text.strip() if (src_el is not None and src_el.text) else "Google News RSS"
                    sc = _score_headline(title)
                    items.append({
                        "title": title,
                        "source": src,
                        "url": link,
                        "published_utc": pub,
                        "sentiment": sc["sentiment"],
                        "score": sc["score"],
                    })
        except Exception:
            pass

    return items[:10]


def _build_economic_calendar() -> List[Dict[str, Any]]:
    secrets = get_env_secrets()
    if secrets["finnhub_api_key"]:
        try:
            r = requests.get(
                f"https://finnhub.io/api/v1/calendar/economic?token={secrets['finnhub_api_key']}",
                headers=BROWSER_HEADERS,
                timeout=5,
            )
            if r.status_code == 200:
                cal = r.json().get("economicCalendar", [])
                us_high = [
                    {
                        "event": e.get("event"),
                        "country": e.get("country"),
                        "impact": (e.get("impact") or "HIGH").upper(),
                        "time_utc": e.get("time"),
                        "estimate": e.get("estimate"),
                        "prev": e.get("prev"),
                        "actual": e.get("actual"),
                        "gold_sensitivity": "Inverse to USD/Yields surprise",
                        "source": "Finnhub Economic Calendar",
                    }
                    for e in cal
                    if e.get("country") == "US" and str(e.get("impact", "")).lower() in ("high", "medium")
                ][:10]
                if us_high:
                    return us_high
        except Exception:
            pass

    return [
        {
            "event": "FOMC Federal Funds Rate Decision & Press Conference",
            "country": "US",
            "impact": "CRITICAL",
            "cadence": "8x / year (Wed 18:00/19:00 UTC)",
            "gold_sensitivity": "Dovish pivot -> Bullish XAUUSD; Hawkish dot-plot -> Bearish XAUUSD",
            "source": "Federal Reserve Schedule (Add FINNHUB_API_KEY in .env for live prints)",
        },
        {
            "event": "US CPI & Core CPI (YoY / MoM)",
            "country": "US",
            "impact": "HIGH",
            "cadence": "Monthly (~10th–15th, 12:30/13:30 UTC)",
            "gold_sensitivity": "Softer CPI -> Lower yields -> Bullish Gold; Hot CPI -> Spike in DXY",
            "source": "BLS Macro Watchlist (Add FINNHUB_API_KEY in .env for live prints)",
        },
        {
            "event": "US Core PCE Price Index (Fed's Preferred Gauge)",
            "country": "US",
            "impact": "HIGH",
            "cadence": "Monthly (Last Friday, 12:30/13:30 UTC)",
            "gold_sensitivity": "Directly drives Fed rate-cut pricing & real Treasury yields",
            "source": "BEA Macro Watchlist (Add FINNHUB_API_KEY in .env for live prints)",
        },
        {
            "event": "US Non-Farm Payrolls (NFP) & Unemployment Rate",
            "country": "US",
            "impact": "CRITICAL",
            "cadence": "First Friday of Month (12:30/13:30 UTC)",
            "gold_sensitivity": "Weak labor print -> Bullish XAUUSD; Strong print -> Bearish XAUUSD",
            "source": "BLS Macro Watchlist (Add FINNHUB_API_KEY in .env for live prints)",
        },
        {
            "event": "US 10-Year TIPS / Real Yield Auction & Treasury Demand",
            "country": "US",
            "impact": "MEDIUM",
            "cadence": "Weekly / Monthly",
            "gold_sensitivity": "Gold holds strong inverse correlation to US real yields",
            "source": "US Treasury Macro Watchlist",
        },
    ]


def get_fundamentals_bundle(xau_d1_closes: Optional[List[float]] = None) -> Dict[str, Any]:
    cached = _macro_cache.get("fundamentals_bundle", ttl=120.0)
    if cached is not None:
        return cached

    # 1. DXY (Yahoo DX-Y.NYB -> Official FRED Broad USD Index)
    dxy = None
    try:
        dxy = _fetch_yahoo_series("DX-Y.NYB", "3mo")
    except Exception:
        pass
    if dxy is None:
        try:
            dxy = _fetch_fred_csv("DTWEXBGS", "DTWEXBGS Broad USD")
        except Exception:
            pass

    # 2. US 10Y Treasury Yield (Official FRED DGS10 -> Yahoo ^TNX normalized)
    us10y = None
    try:
        us10y = _fetch_fred_csv("DGS10", "DGS10 10Y Treasury")
    except Exception:
        pass
    if us10y is None:
        try:
            raw_tnx = _fetch_yahoo_series("^TNX", "3mo")
            if raw_tnx:
                scale = 10.0 if raw_tnx["value"] > 20.0 else 1.0
                raw_tnx["value"] = round(raw_tnx["value"] / scale, 3)
                raw_tnx["change"] = round(raw_tnx["change"] / scale, 3)
                raw_tnx["closes"] = [c / scale for c in raw_tnx["closes"]]
                us10y = raw_tnx
        except Exception:
            pass

    corr_dxy = None
    corr_us10y = None
    if xau_d1_closes and len(xau_d1_closes) >= 20:
        x_arr = np.array(xau_d1_closes[-30:], dtype=float)
        if dxy and len(dxy["closes"]) >= 20:
            n = min(len(x_arr), len(dxy["closes"]))
            corr_dxy = round(float(np.corrcoef(x_arr[-n:], np.array(dxy["closes"][-n:]))[0, 1]), 3)
        if us10y and len(us10y["closes"]) >= 20:
            n = min(len(x_arr), len(us10y["closes"]))
            corr_us10y = round(float(np.corrcoef(x_arr[-n:], np.array(us10y["closes"][-n:]))[0, 1]), 3)

    news = _fetch_gold_news()
    avg_sent = round(float(np.mean([n["score"] for n in news])), 3) if news else 0.0
    sent_label = "BULLISH" if avg_sent > 0.12 else ("BEARISH" if avg_sent < -0.12 else "NEUTRAL")

    macro_factors = []
    macro_score = 0
    if dxy:
        if dxy["change_pct"] < -0.15:
            macro_score += 1
            macro_factors.append(f"USD Index weakening ({dxy['value']}, {dxy['change_pct']:+.2f}%) — Tailwind for Gold")
        elif dxy["change_pct"] > 0.15:
            macro_score -= 1
            macro_factors.append(f"USD Index strengthening ({dxy['value']}, {dxy['change_pct']:+.2f}%) — Headwind for Gold")
        else:
            macro_factors.append(f"USD Index steady ({dxy['value']}, {dxy['change_pct']:+.2f}%)")
    if us10y:
        if us10y["change_pct"] < -0.5:
            macro_score += 1
            macro_factors.append(f"US 10Y Yield easing ({us10y['value']}%, {us10y['change_pct']:+.2f}%) — Supports Gold")
        elif us10y["change_pct"] > 0.5:
            macro_score -= 1
            macro_factors.append(f"US 10Y Yield climbing ({us10y['value']}%, {us10y['change_pct']:+.2f}%) — Pressures Gold")
        else:
            macro_factors.append(f"US 10Y Yield steady ({us10y['value']}%)")
    if news:
        if avg_sent > 0.12:
            macro_score += 1
        elif avg_sent < -0.12:
            macro_score -= 1

    bundle = {
        "timestamp_utc": utc_now_iso(),
        "dxy": {k: v for k, v in dxy.items() if k != "closes"} if dxy else {"status": "UNAVAILABLE", "source": "DXY Feed Offline"},
        "us10y": {k: v for k, v in us10y.items() if k != "closes"} if us10y else {"status": "UNAVAILABLE", "source": "US10Y Feed Offline"},
        "correlations": {
            "xau_vs_dxy_30d": corr_dxy,
            "xau_vs_us10y_30d": corr_us10y,
        },
        "macro_bias": "BULLISH" if macro_score > 0 else ("BEARISH" if macro_score < 0 else "NEUTRAL"),
        "macro_factors": macro_factors or ["Live DXY/US10Y feeds currently unavailable — check network."],
        "news_sentiment": {
            "label": sent_label,
            "score": avg_sent,
            "headline_count": len(news),
        },
        "news": news,
        "economic_calendar": _build_economic_calendar(),
    }
    _macro_cache.set("fundamentals_bundle", bundle)
    return bundle
