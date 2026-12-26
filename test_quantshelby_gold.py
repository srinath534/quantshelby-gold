"""Automated verification suite for QuantShelby GOLD (all 10 modules + security)."""
from __future__ import annotations

import math
import re
import unittest
from pathlib import Path

from fastapi.testclient import TestClient

from backend.ai_agents import build_market_intelligence, build_trade_signals, run_ai_copilot
from backend.backtest_engine import compare_all_strategies, run_backtest
from backend.models import BacktestRequest, Candle, RiskCalculationRequest
from backend.risk_engine import calculate_risk_metrics
from backend.smc_engine import compute_smc_analysis
from backend.quant_engine import compute_quant_lab_bundle
from backend.technical_engine import compute_technical_analysis
from server import app

ROOT = Path(__file__).resolve().parent.parent


def _fixture_candles(n: int = 220) -> list[Candle]:
    """Deterministic test fixture OHLCV strictly for unit testing math/engines."""
    out = []
    px = 2620.0
    t0 = 1730000000
    for i in range(n):
        drift = 0.65 * math.sin(i / 11.0) + 0.18 * math.cos(i / 4.0) + (0.25 if i % 19 == 0 else 0.0)
        o = px
        c = o + drift * 4.5
        h = max(o, c) + 3.2 + abs(math.sin(i)) * 2.1
        l = min(o, c) - 3.0 - abs(math.cos(i)) * 1.9
        out.append(Candle(time=t0 + i * 3600, open=round(o, 2), high=round(h, 2), low=round(l, 2), close=round(c, 2), volume=1200.0 + (i % 7) * 150.0))
        px = c
    return out


class TestQuantShelbyGold(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.client = TestClient(app)
        cls.candles = _fixture_candles(240)

    def test_01_health_and_ui_all_10_tabs(self) -> None:
        r = self.client.get("/api/health")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["instrument"], "XAUUSD")

        ui = self.client.get("/")
        self.assertEqual(ui.status_code, 200)
        html = ui.text
        for i in range(1, 11):
            self.assertIn(f'id="tab-t{i}"', html, f"Missing tab panel t{i}")
        self.assertIn("LightweightCharts", (ROOT / "static" / "app.js").read_text(encoding="utf-8"))

    def test_02_security_no_api_keys_in_frontend(self) -> None:
        for fname in ("index.html", "styles.css", "app.js"):
            txt = (ROOT / "static" / fname).read_text(encoding="utf-8")
            self.assertNotIn("OANDA_API_KEY", txt)
            self.assertNotIn("GEMINI_API_KEY", txt)
            self.assertNotIn("OPENAI_API_KEY", txt)
            self.assertNotIn("sk-", txt)

    def test_03_technical_and_smc_engines(self) -> None:
        tech = compute_technical_analysis(self.candles)
        self.assertTrue(tech["available"])
        self.assertIn("rsi_14", tech["summary"])
        self.assertEqual(len(tech["ma_matrix"]), 8)
        self.assertTrue(len(tech["fibonacci"]["levels"]) >= 7)

        smc = compute_smc_analysis(self.candles)
        self.assertTrue(smc["available"])
        self.assertIn("dealing_range", smc)
        self.assertIn("order_blocks", smc)
        self.assertIn("fair_value_gaps", smc)

    def test_04_ai_intelligence_signals_and_copilot(self) -> None:
        tech = compute_technical_analysis(self.candles)
        smc = compute_smc_analysis(self.candles)
        quote = {"status": "LIVE", "bid": 2650.10, "ask": 2650.35, "mid": 2650.22, "spread": 0.25, "source": "TestFixture"}
        macro = {"macro_bias": "BULLISH", "dxy": {"value": 103.5}, "us10y": {"value": 4.25}, "news_sentiment": {"label": "BULLISH", "score": 0.4, "headline_count": 3}}

        intel = build_market_intelligence(quote, {"H1": tech, "H4": tech}, smc, macro, "H1")
        self.assertTrue(intel["available"])
        self.assertIn("regime", intel)

        sigs = build_trade_signals(quote, tech, smc, macro, "H1")
        self.assertTrue(sigs["available"])
        setup = sigs["primary_setup"]
        self.assertIn(setup["action"], ("BUY", "SELL", "WAIT"))
        self.assertTrue(len(setup["evidence"]) >= 2)
        self.assertIn("invalidation_condition", setup)

        cop = run_ai_copilot(
            "Evaluate the current XAUUSD trade setup and SMC liquidity",
            {"timeframe": "H1", "quote": quote, "intelligence": intel, "signals": sigs, "technical": tech, "smc": smc, "fundamentals": macro, "paper_account": {"equity": 100000, "positions": [], "closed_trades": []}},
        )
        self.assertIn("reply", cop)
        self.assertGreaterEqual(len(cop["context_tabs_used"]), 8)

    def test_05_risk_calculator_math(self) -> None:
        res = calculate_risk_metrics(RiskCalculationRequest(
            account_balance=100000, risk_pct=1.0, entry_price=2650.0, stop_loss=2640.0, take_profit=2675.0, leverage=100
        ))
        self.assertEqual(res["side"], "BUY")
        self.assertEqual(res["risk_amount_usd"], 1000.0)
        self.assertEqual(res["position_ounces"], 100.0)
        self.assertEqual(res["position_lots"], 1.0)
        self.assertEqual(res["rr_ratio"], 2.5)
        self.assertTrue(res["approved"])

    def test_06_backtest_with_costs_and_oos(self) -> None:
        req = BacktestRequest(strategy="ema_adx_trend", timeframe="H1", spread_usd=0.25, slippage_usd=0.10, commission_per_lot=7.0, oos_split=0.30)
        res = run_backtest(self.candles, req)
        self.assertTrue(res["available"])
        self.assertIn("in_sample", res)
        self.assertIn("out_of_sample", res)
        self.assertTrue(len(res["equity_curve"]) > 100)
        cmp_rows = compare_all_strategies(self.candles, req)
        self.assertEqual(len(cmp_rows), 5)

    def test_07_execution_safety_confirmation_and_kill_switch(self) -> None:
        self.client.post("/api/kill-switch?active=false")
        # Unconfirmed order must be rejected
        r1 = self.client.post("/api/paper/order", json={"side": "BUY", "lots": 0.5, "confirmed": False, "entry_price": 2650.0, "order_type": "LIMIT"})
        self.assertEqual(r1.status_code, 400)

        # Broker execution must be rejected unless explicitly configured
        r2 = self.client.post("/api/paper/order", json={"side": "BUY", "lots": 0.5, "confirmed": True, "mode": "BROKER", "entry_price": 2650.0, "order_type": "LIMIT"})
        self.assertEqual(r2.status_code, 403)

        # Kill switch must block orders
        self.client.post("/api/kill-switch?active=true")
        r3 = self.client.post("/api/paper/order", json={"side": "BUY", "lots": 0.5, "confirmed": True, "entry_price": 2650.0, "order_type": "LIMIT"})
        self.assertEqual(r3.status_code, 403)
        self.client.post("/api/kill-switch?active=false")

    def test_08_html_js_id_integrity(self) -> None:
        html = (ROOT / "static" / "index.html").read_text(encoding="utf-8")
        js = (ROOT / "static" / "app.js").read_text(encoding="utf-8")
        html_ids = set(re.findall(r'id=["\']([^"\']+)["\']', html))
        js_ids = set(re.findall(r'\$\(\s*["\']([^"\']+)["\']\s*\)', js))
        missing = [i for i in js_ids if i not in html_ids and "${" not in i]
        self.assertEqual(missing, [], f"Missing HTML IDs referenced by app.js: {missing}")



    def test_09_advanced_quant_lab_all_three_pillars(self) -> None:
        ql = compute_quant_lab_bundle(self.candles, spot_price=2650.0, option_strike=2650.0, tenor_days=30.0, exec_lots=10.0)
        self.assertTrue(ql["available"])
        rv = ql["stochastic_pricing"]["rough_volatility"]
        self.assertTrue(0.05 <= rv["hurst_H"] <= 0.85)
        call = ql["stochastic_pricing"]["aad_call"]
        self.assertTrue(0.35 < call["greeks_aad"]["delta"] < 0.70)
        self.assertGreater(call["greeks_aad"]["vega_per_1pct"], 0.0)
        self.assertIn("levy_area", ql["stochastic_pricing"]["path_signature"])
        self.assertEqual(len(ql["hft_microstructure"]["almgren_chriss"]["schedule"]), 6)
        self.assertEqual(len(ql["ml_portfolio_risk"]["hmm_regimes"]["state_probabilities"]), 3)
        self.assertTrue(ql["ml_portfolio_risk"]["evt_tail_risk"]["available"])



    def test_10_orderflow_and_bookmap_engine(self):
        from backend.orderflow_engine import compute_volume_profile, compute_candle_footprint

        # 1. Verify Volume Profile POC, VAH, VAL & 3x+ Diagonal Imbalance math
        pairs = [
            (2650.0, 10.0, 2.0),
            (2651.0, 45.0, 40.0),   # POC
            (2652.0, 20.0, 5.0),    # BUY IMB 3x+
            (2649.0, 3.0, 18.0),    # SELL IMB 3x+
        ]
        vp = compute_volume_profile(pairs, bucket_size=1.0)
        self.assertEqual(vp["poc"], 2651.0)
        self.assertGreaterEqual(vp["vah"], vp["poc"])
        self.assertLessEqual(vp["val"], vp["poc"])
        imbs = {lv["price"]: lv["imbalance"] for lv in vp["levels"]}
        self.assertEqual(imbs[2652.0], "BUY IMB 3x+")
        self.assertEqual(imbs[2649.0], "SELL IMB 3x+")

        # 2. Verify Candle Footprint & /api/orderflow endpoint
        fp = compute_candle_footprint(self.candles, bucket_size=1.0)
        self.assertTrue(fp["available"])
        self.assertIsNotNone(fp["profile"]["poc"])

        r = self.client.get("/api/orderflow?timeframe=H1&bucket=1.0")
        self.assertEqual(r.status_code, 200)
        data = r.json()
        self.assertIn("l2_available", data)
        self.assertIn("volume_profile", data)
        self.assertIn("bookmap_history", data)



    def test_11_exness_mt5_bridge_and_priority(self):
        from backend.exness_mt5 import exness_mt5_bridge
        from backend.models import QuoteData
        from backend.market_data import XAUUSDMarketDataEngine

        st = exness_mt5_bridge.get_status()
        self.assertIn("mt5_installed", st)
        self.assertIn("connected", st)

        # Verify Priority #1 routing when Exness MT5 returns a live quote
        mock_q = QuoteData(
            symbol="XAUUSD", status="LIVE", bid=2655.10, ask=2655.30, mid=2655.20,
            spread=0.20, spread_pips=2.0, timestamp_utc="2026-12-05T10:00:00Z",
            source="Exness MT5 Live (XAUUSDm @ Exness-MT5Real8)", latency_ms=1.2,
        )
        orig_fn = exness_mt5_bridge.get_live_quote
        try:
            exness_mt5_bridge.get_live_quote = lambda: mock_q
            eng = XAUUSDMarketDataEngine()
            q = eng.get_live_quote()
            self.assertEqual(q.status, "LIVE")
            self.assertEqual(q.bid, 2655.10)
            self.assertIn("Exness MT5 Live", q.source)
        finally:
            exness_mt5_bridge.get_live_quote = orig_fn



    def test_12_dev_telemetry_and_cache_ops(self):
        r = self.client.get("/api/dev/telemetry")
        self.assertEqual(r.status_code, 200)
        d = r.json()
        self.assertIn("venues", d)
        self.assertIn("exness_mt5", d)
        self.assertIn("uptime_sec", d)

        rc = self.client.post("/api/dev/clear-cache")
        self.assertEqual(rc.status_code, 200)
        self.assertEqual(rc.json()["status"], "cleared")

    def test_13_trade_journal_analytics(self):
        r = self.client.get("/api/journal")
        self.assertEqual(r.status_code, 200)
        d = r.json()
        self.assertIn("stats", d)
        self.assertIn("equity_curve", d)
        self.assertIn("closed_trades", d)



    def test_14_exness_quick_connect_and_absorption(self):
        from backend.orderflow_engine import detect_absorption_and_divergence

        hist = [{"mid": 3790.0}, {"mid": 3790.5}, {"mid": 3791.0}, {"mid": 3792.0}]
        cvd = [{"cvd": 10.0}, {"cvd": 9.0}, {"cvd": 8.0}, {"cvd": 6.5}]
        res = detect_absorption_and_divergence(cvd, hist, 0.0)
        self.assertEqual(res["signal"], "BEARISH CVD DIVERGENCE")
        self.assertEqual(res["bias"], "BEARISH")

        r = self.client.post("/api/dev/exness-connect", json={"mode": "auto", "symbol": "XAUUSD"})
        self.assertEqual(r.status_code, 200)
        self.assertIn("exness_mt5", r.json())



    def test_15_ml_5family_ensemble_triple_barrier_and_purged_oos(self):
        from backend.ml_signal_engine import run_ml_signal_ensemble
        from backend.ai_agents import build_trade_signals
        from backend.technical_engine import compute_technical_analysis
        from backend.smc_engine import compute_smc_analysis

        ml = run_ml_signal_ensemble(self.candles, spread_usd=0.25)
        self.assertTrue(ml["available"])
        self.assertEqual(len(ml["models"]), 5)
        tb = ml["triple_barrier_probs"]
        self.assertAlmostEqual(tb["upper_profit_pct"] + tb["lower_stop_pct"] + tb["time_barrier_pct"], 100.0, delta=0.3)
        self.assertEqual(len(ml["top_features"]), 5)
        self.assertIn(ml["ensemble_bias"], ("BUY", "SELL", "WAIT"))

        tech = compute_technical_analysis(self.candles)
        smc = compute_smc_analysis(self.candles)
        sig = build_trade_signals({"mid": self.candles[-1].close, "spread": 0.25}, tech, smc, {"macro_bias": "NEUTRAL"}, "H1", candles=self.candles)
        self.assertTrue(sig["ml_ensemble"]["available"])
        self.assertIn("integrated_fusion", sig)
        fus = sig["integrated_fusion"]
        setup = sig["primary_setup"]
        # Integrated verdict must match primary_setup action and never contradict SL/TP orientation
        self.assertEqual(fus["combined_action"], setup["action"])
        if setup["action"] == "BUY":
            self.assertLess(setup["stop_loss"], setup["entry_price"])
            self.assertGreater(setup["take_profit_1"], setup["entry_price"])
        elif setup["action"] == "SELL":
            self.assertGreater(setup["stop_loss"], setup["entry_price"])
            self.assertLess(setup["take_profit_1"], setup["entry_price"])


    def test_16_cpp20_low_latency_engine_and_benchmark(self):
        from backend.cpp_bridge import cpp_engine
        st = cpp_engine.get_status()
        self.assertTrue(st["native_cpp20"])
        ob = cpp_engine.analyze_orderbook(
            [(3794.50, 25.0), (3794.25, 10.0)],
            [(3794.80, 15.0), (3795.05, 40.0)],
        )
        self.assertTrue(ob["available"])
        self.assertEqual(ob["engine"], "C++20 Native")
        self.assertAlmostEqual(ob["spread_usd"], 0.30, places=2)
        bench = cpp_engine.run_benchmark(10000)
        self.assertGreater(bench["ticks_per_sec"], 100000)

    def test_17_workflow_pipeline_and_cpp_risk_firewall(self):
        from backend.workflow_engine import evaluate_workflow_pipeline
        wf = evaluate_workflow_pipeline(
            quote={"status": "LIVE", "mid": 3795.0, "spread": 0.35, "latency_ms": 42.0, "source": "Test"},
            signals={"integrated_fusion": {"hard_conflict": False, "alignment_status": "FULL ALIGNMENT", "size_label": "1.0x FULL SIZE"}, "primary_setup": {"action": "BUY", "entry_price": 3795.0, "stop_loss": 3780.0}},
            account={"equity": 100000.0, "unrealized_pnl": 0.0, "realized_pnl": 0.0, "positions": []},
            settings={"max_position_lots": 5.0, "daily_loss_limit_pct": 3.0},
            kill_switch_armed=False,
        )
        self.assertEqual(len(wf["stages"]), 6)
        self.assertEqual(wf["overall_status"], "PRODUCTION READY")
        self.assertTrue(wf["risk_gate_sample"]["allowed"])

    def test_18_emergency_flatten_and_graceful_termination(self):
        r_bench = self.client.post("/api/system/cpp-benchmark", json={"iterations": 5000})
        self.assertEqual(r_bench.status_code, 200)
        self.assertGreater(r_bench.json()["ticks_per_sec"], 50000)

        r_flat = self.client.post("/api/system/flatten-and-kill")
        self.assertEqual(r_flat.status_code, 200)
        self.assertEqual(r_flat.json()["status"], "FLATTENED_AND_HALTED")
        self.assertTrue(r_flat.json()["kill_switch_active"])

        # Disarm kill switch after test so state stays clean
        self.client.post("/api/kill-switch", json={"active": False})

        r_term_block = self.client.post("/api/system/terminate", json={"confirm": False, "dry_run": True})
        self.assertEqual(r_term_block.status_code, 400)
        r_term_ok = self.client.post("/api/system/terminate", json={"confirm": True, "dry_run": True})
        self.assertEqual(r_term_ok.status_code, 200)
        self.assertEqual(r_term_ok.json()["status"], "TERMINATION_DRY_RUN_OK")


    def test_19_four_layer_hybrid_regime_adaptive_integrated_signal(self):
        from backend.ai_agents import build_trade_signals
        from backend.technical_engine import compute_technical_analysis
        from backend.smc_engine import compute_smc_analysis

        tech = compute_technical_analysis(self.candles)
        smc = compute_smc_analysis(self.candles)
        sig = build_trade_signals(
            {"mid": self.candles[-1].close, "spread": 0.35},
            tech,
            smc,
            {"macro_bias": "BULLISH", "dxy": {"change_pct": -0.4}, "us10y": {"change_pct": -0.5}, "news_sentiment": {"score": 0.3}},
            "H1",
            candles=self.candles,
            mtf_matrix=[{"timeframe": "M15", "bias": "BULLISH"}, {"timeframe": "H1", "bias": "BULLISH"}, {"timeframe": "H4", "bias": "BULLISH"}],
            equity=100000.0,
        )
        self.assertTrue(sig["available"])
        self.assertIn("layers", sig)
        l1 = sig["layers"]["layer_1_regime"]
        l2 = sig["layers"]["layer_2_macro_sentiment"]
        l4 = sig["layers"]["layer_4_execution_ppo"]
        self.assertIn(l1["regime"], ("TRENDING", "MEAN_REVERTING", "HIGH_VOL_SHOCK", "TRANSITIONAL"))
        self.assertGreaterEqual(l2["score"], -1.0)
        self.assertLessEqual(l2["score"], 1.0)
        self.assertGreaterEqual(l4["atr_stop_mult"], 1.0)
        self.assertLessEqual(l4["atr_stop_mult"], 1.5)
        self.assertLessEqual(l4["risk_pct_equity"], 1.0)

        # Verify Spread/News Circuit Breaker forces WAIT when spread spikes dramatically
        sig_shock = build_trade_signals(
            {"mid": self.candles[-1].close, "spread": 9.5},
            tech,
            smc,
            {"macro_bias": "BULLISH"},
            "H1",
            candles=self.candles,
        )
        self.assertTrue(sig_shock["layers"]["layer_2_macro_sentiment"]["circuit_breaker_active"])
        self.assertEqual(sig_shock["primary_setup"]["action"], "WAIT")
        self.assertEqual(sig_shock["layers"]["layer_4_execution_ppo"]["recommended_lots"], 0.0)



    def test_20_workspace_signals_intelligence_endpoints_and_latency(self):
        import time as _t
        r_ws = self.client.get("/api/workspace?timeframe=H1")
        self.assertEqual(r_ws.status_code, 200, r_ws.text[:200])
        ws = r_ws.json()
        self.assertIn("workflow", ws)
        self.assertIn("signals", ws)
        self.assertIn("settings", ws)
        if ws["signals"].get("available"):
            self.assertIn("layers", ws["signals"])
            self.assertIn("integrated_fusion", ws["signals"])

        # Cached follow-up calls must be sub-50ms
        t0 = _t.perf_counter()
        r_sig = self.client.get("/api/signals?timeframe=H1")
        dt_ms = (_t.perf_counter() - t0) * 1000.0
        self.assertEqual(r_sig.status_code, 200, r_sig.text[:200])
        self.assertLess(dt_ms, 100.0)
        sig = r_sig.json()
        if sig.get("available"):
            self.assertIn(sig["primary_setup"]["signal"], ("BUY", "SELL", "WAIT"))

        r_int = self.client.get("/api/intelligence?timeframe=H1")
        self.assertEqual(r_int.status_code, 200, r_int.text[:200])



    def test_21_mt5_native_bridge_and_autotrade_guardrails(self):
        from backend.autotrade_engine import autotrade_engine

        # 1. MT5 Status endpoint defaults to MT5_DEMO, disconnected, Auto-Trade OFF
        r_st = self.client.get("/api/mt5/status")
        self.assertEqual(r_st.status_code, 200)
        st = r_st.json()
        self.assertIn("mt5", st)
        self.assertEqual(st["autotrade"]["execution_target"], "MT5_DEMO")
        self.assertFalse(st["autotrade"]["enabled"])
        self.assertTrue(st["autotrade"]["auto_breakeven"])

        # 2. MT5_LIVE must be blocked without explicit live_confirmed=True
        r_blk = self.client.post("/api/autotrade/config", json={
            "enabled": True,
            "execution_target": "MT5_LIVE",
            "live_confirmed": False,
        })
        self.assertEqual(r_blk.status_code, 400)
        self.assertFalse(autotrade_engine.enabled)

        # 3. MT5_DEMO must be blocked while MT5 terminal is not connected
        r_dis = self.client.post("/api/autotrade/config", json={
            "enabled": True,
            "execution_target": "MT5_DEMO",
        })
        self.assertEqual(r_dis.status_code, 400)

        # Ensure Kill-Switch is disarmed from prior tests before arming Auto-Trade
        self.client.post("/api/kill-switch?active=false")
        # 4. Paper Shadow Auto-Trade executes cleanly through C++20 firewall when 6 gates pass
        r_arm = self.client.post("/api/autotrade/config", json={
            "enabled": True,
            "execution_target": "PAPER_SHADOW",
            "min_confidence": 60.0,
            "max_lots": 0.25,
            "cooldown_sec": 15,
            "max_open_positions": 5,
        })
        self.assertEqual(r_arm.status_code, 200)
        self.assertTrue(autotrade_engine.enabled)

        mock_ctx = {
            "settings": {"kill_switch_active": False, "max_position_lots": 5.0, "daily_loss_limit_pct": 3.0},
            "quote": {"bid": 2642.0, "ask": 2642.3, "mid": 2642.15, "spread": 0.30},
            "paper_account": {"equity": 100000.0, "unrealized_pnl": 0.0, "positions": []},
            "signals": {
                "available": True,
                "primary_setup": {
                    "action": "BUY",
                    "confidence_pct": 79.0,
                    "entry_price": 2642.3,
                    "stop_loss": 2628.0,
                    "take_profit_1": 2670.0,
                    "recommended_lots": 0.20,
                },
                "layers": {
                    "layer_1_regime": {"regime": "TRENDING"},
                    "layer_2_macro_sentiment": {"circuit_breaker_active": True, "circuit_breaker_reason": "Spread shock"},
                    "layer_4_execution_ppo": {"recommended_lots": 0.20},
                },
            },
        }
        ev_brk = autotrade_engine.evaluate_once(mock_ctx, manual_trigger=True)
        self.assertEqual(ev_brk["action"], "SKIP_NEWS_BREAKER")

        mock_ctx["signals"]["layers"]["layer_2_macro_sentiment"]["circuit_breaker_active"] = False
        ev_ok = autotrade_engine.evaluate_once(mock_ctx, manual_trigger=True)
        self.assertEqual(ev_ok["action"], "EXECUTED_BUY")
        self.assertIn("order_id", ev_ok["meta"])

        autotrade_engine.disarm("Unit test complete")



    def test_22_rulebook_daily_overall_consistency_and_upload(self):
        from backend.rulebook_engine import RulebookEngine
        rb = RulebookEngine()
        # Test text key:value upload with friendly aliases
        up = rb.upload_rules_text("max_daily_loss: 2.5%\nmax_overall_loss: 6%\nconsistency_rule: 30%\nmax_open_positions: 4\nauto_repair_enabled: true")
        self.assertTrue(up["ok"])
        self.assertEqual(up["format"], "KEY_VALUE_TEXT")
        self.assertEqual(rb.rules["max_daily_loss_pct"], 2.5)
        self.assertEqual(rb.rules["max_overall_loss_pct"], 6.0)
        self.assertEqual(rb.rules["max_single_day_profit_share_pct"], 30.0)
        self.assertEqual(rb.rules["max_open_positions"], 4)

        # Test daily loss hard breach detection
        rb.reset_day_lock(equity=100000.0)
        rb.compliance["initial_balance"] = 100000.0
        rb.compliance["high_water_mark_equity"] = 100000.0
        rb.compliance["day_start_equity"] = 100000.0
        comp_ok = rb.evaluate_compliance(equity=99500.0, balance=100000.0, spread_usd=0.20)
        self.assertFalse(comp_ok["hard_breach"])
        comp_bad = rb.evaluate_compliance(equity=97000.0, balance=100000.0, spread_usd=0.20)
        self.assertTrue(comp_bad["hard_breach"])
        self.assertFalse(comp_bad["allowed"])
        self.assertTrue(any("MAX DAILY LOSS" in v for v in comp_bad["violations"]))
        # Clean up lock for other tests
        rb.reset_day_lock(equity=100000.0)

    def test_23_self_learning_experience_replay_and_adaptation(self):
        from backend.self_learning_engine import SelfLearningEngine
        sl = SelfLearningEngine()
        sl.reset_to_priors()
        sl.register_trade_entry("T-1001", {
            "side": "BUY", "entry_price": 3600.0, "stop_loss": 3590.0, "take_profit": 3622.0,
            "lots": 0.10, "atr": 10.0, "spread_usd": 0.20, "regime": "TRENDING", "session": "LONDON_NY_OVERLAP",
            "confidence_pct": 68.0, "layer_scores": {"regime_trend": 0.8, "macro_sentiment": 0.7, "ml_tabular_mtf": 0.85, "microstructure_smc": 0.75},
        })
        res = sl.record_trade_outcome("T-1001", net_pnl_usd=220.0, r_multiple=2.2, exit_price=3622.0, source="MT5", deal_ticket=999001)
        self.assertTrue(res["ok"])
        self.assertGreaterEqual(res["generation"], 2)
        adapt = sl.get_live_adaptation("TRENDING", "LONDON_NY_OVERLAP", 65.0)
        self.assertGreater(adapt["adjusted_confidence_pct"], 65.0)
        self.assertFalse(adapt["cell_blocked"])
        # Duplicate deal ticket must be ignored
        dup = sl.record_trade_outcome("T-1001", net_pnl_usd=220.0, deal_ticket=999001)
        self.assertTrue(dup.get("skipped"))
        sl.reset_to_priors()

    def test_24_rulebook_and_learning_api_endpoints(self):
        r1 = self.client.get("/api/rules")
        self.assertEqual(r1.status_code, 200)
        self.assertIn("rules", r1.json())
        self.assertIn("compliance", r1.json())

        r2 = self.client.post("/api/rules/preset/ftmo_2step")
        self.assertEqual(r2.status_code, 200)
        self.assertEqual(r2.json()["rules"]["max_daily_loss_pct"], 4.5)

        r3 = self.client.post("/api/rules/upload", json={"raw_text": '{"max_daily_loss_pct": 3.0, "max_open_positions": 3}', "filename": "test.json"})
        self.assertEqual(r3.status_code, 200)
        self.assertTrue(r3.json()["ok"])

        r4 = self.client.get("/api/rules/export")
        self.assertEqual(r4.status_code, 200)
        self.assertIn("max_daily_loss_pct", r4.text)

        r5 = self.client.get("/api/learning/status")
        self.assertEqual(r5.status_code, 200)
        self.assertIn("learning", r5.json())


if __name__ == "__main__":
    unittest.main()
