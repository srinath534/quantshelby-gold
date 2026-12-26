/* QuantShelby GOLD — Institutional XAUUSD Trading Workstation Frontend */
(() => {
  "use strict";

  const $ = (id) => document.getElementById(id);
  const state = {
    timeframe: "H1",
    workspace: null,
    ws: null,
    wsRetryMs: 2000,
    pendingOrder: null,
    screenshotB64: null,
    watchLevels: [],
    trendlines: [],
    drawMode: null,
    trendStart: null,
    lastCandle: null,
    lastMid: null,
    newsFilter: "ALL",
    lastRiskResult: null,
    riskTimer: null,
    bmLive: true,
    bmTimer: null,
    orderflow: null,
    bmWhalesOnly: false,
    bmPlotMeta: null,
    journalData: null,
    charts: {
      main: null, candleSeries: null, areaSeries: null, volSeries: null, overlays: [], trendSeries: [], priceLines: [], rsiLines: [],
      rsi: null, rsiSeries: null,
      macd: null, macdLine: null, macdSig: null, macdHist: null,
      btEq: null, btEqSeries: null,
      btDd: null, btDdSeries: null,
    },
  };

  function toast(msg) {
    const wrap = $("toast-wrap");
    const el = document.createElement("div");
    el.className = "toast";
    el.textContent = msg;
    wrap.appendChild(el);
    setTimeout(() => el.remove(), 4200);
  }

  function fmt(v, dec = 2, prefix = "") {
    if (v === null || v === undefined || Number.isNaN(Number(v))) return "--";
    return `${prefix}${Number(v).toLocaleString("en-US", { minimumFractionDigits: dec, maximumFractionDigits: dec })}`;
  }

  function badgeClass(bias) {
    const b = String(bias || "").toUpperCase();
    if (b.includes("BULL") || b === "BUY" || b === "LIVE" || b === "FRESH") return "b-pos";
    if (b.includes("BEAR") || b === "SELL" || b === "CRITICAL" || b === "HIGH") return "b-neg";
    if (b === "WAIT" || b.includes("NEUTRAL") || b === "MEDIUM") return "b-gold";
    return "b-dim";
  }


  // ================= BROADSHEET DAY / PRIVATE CLUB EDITION THEME =================
  function getChartTheme() {
    const dark = document.body.dataset.theme === "dark";
    if (dark) {
      return {
        bg: "#0d0c0b", canvasBg: "#0b0b0d", grid: "#231e18", border: "#3a3023",
        text: "#b5a992", muted: "#7d7261",
        up: "#3dae72", down: "#c94a4a",
        line: "#e3c48e", areaTop: "rgba(201,164,106,0.30)", areaBottom: "rgba(201,164,106,0.02)",
        gold: "#d4af63",
      };
    }
    return {
      bg: "#faf6ec", canvasBg: "#faf6ec", grid: "#e5decb", border: "#c5baa3",
      text: "#3e3a32", muted: "#787062",
      up: "#1e6b43", down: "#8e2a2a",
      line: "#1e324a", areaTop: "rgba(30,50,74,0.16)", areaBottom: "rgba(30,50,74,0.01)",
      gold: "#8c6c37",
    };
  }

  function applyChartTheme() {
    const t = getChartTheme();
    const baseOpts = {
      layout: { background: { color: t.bg }, textColor: t.text },
      grid: { vertLines: { color: t.grid }, horzLines: { color: t.grid } },
      rightPriceScale: { borderColor: t.border },
      timeScale: { borderColor: t.border },
    };
    [state.charts.main, state.charts.rsi, state.charts.macd, state.charts.btEq, state.charts.btDd].forEach((ch) => {
      if (ch) ch.applyOptions(baseOpts);
    });
    if (state.charts.candleSeries) {
      state.charts.candleSeries.applyOptions({
        upColor: t.up, downColor: t.down,
        borderUpColor: t.up, borderDownColor: t.down,
        wickUpColor: t.up, wickDownColor: t.down,
      });
    }
    if (state.charts.areaSeries) {
      state.charts.areaSeries.applyOptions({ lineColor: t.line, topColor: t.areaTop, bottomColor: t.areaBottom });
    }
    if (state.charts.btEqSeries) {
      state.charts.btEqSeries.applyOptions({ lineColor: t.line, topColor: t.areaTop, bottomColor: t.areaBottom });
    }
    if (state.orderflow) { drawBookmapCanvas(state.orderflow); drawCvdCanvas(state.orderflow); }
    if (state.journalData) drawJournalEquity(state.journalData.equity_curve || []);
  }

  function applyEdition(mode) {
    const isDark = mode === "dark";
    if (isDark) document.body.dataset.theme = "dark";
    else delete document.body.dataset.theme;
    $("btn-edition-day")?.classList.toggle("active", !isDark);
    $("btn-edition-club")?.classList.toggle("active", isDark);
    try { localStorage.setItem("qs_gold_edition", isDark ? "dark" : "day"); } catch (_) {}
    applyChartTheme();
  }

  // ================= UTC CLOCK =================
  function startClock() {
    const tick = () => {
      const d = new Date();
      $("utc-clock").textContent = d.toISOString().slice(11, 19) + " UTC";
    };
    tick();
    setInterval(tick, 1000);
  }

  // ================= TAB NAVIGATION =================
  function initTabs() {
    document.querySelectorAll(".tab-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        const target = btn.dataset.tab;
        document.querySelectorAll(".tab-btn").forEach((b) => b.classList.remove("active"));
        document.querySelectorAll(".tab-panel").forEach((p) => p.classList.remove("active"));
        btn.classList.add("active");
        $(`tab-${target}`).classList.add("active");
        if (target === "t2") setTimeout(() => { resizeCharts(); if (state.charts.main) state.charts.main.timeScale().fitContent(); }, 70);
        if (target === "t6") syncFundamentals(false);
        if (target === "t9") setTimeout(resizeBtCharts, 60);
        if (target === "t12") { syncOrderflow(); startBookmapLoop(); } else { stopBookmapLoop(); }
        if (target === "t13") syncDevTelemetry();
        if (target === "t14") syncJournal();
      });
    });
  }

  // ================= HEADER & QUOTE RENDER =================
  function renderQuoteAndSessions(q, sessions) {
    if (!q) return;
    const midEl = $("hdr-mid");
    midEl.textContent = q.mid ? fmt(q.mid, 2, "$") : "--.--";
    if (q.mid && state.lastMid !== null && q.mid !== state.lastMid) {
      const cls = q.mid > state.lastMid ? "flash-up" : "flash-dn";
      midEl.classList.remove("flash-up", "flash-dn");
      void midEl.offsetWidth;
      midEl.classList.add(cls);
    }
    if (q.mid) state.lastMid = q.mid;
    updateOrderTicketPreview();
    $("hdr-bid").textContent = q.bid ? fmt(q.bid, 2) : "--";
    $("hdr-ask").textContent = q.ask ? fmt(q.ask, 2) : "--";
    $("hdr-spr").textContent = q.spread !== null && q.spread !== undefined ? `$${Number(q.spread).toFixed(2)}` : "--";

    const chgEl = $("hdr-chg");
    if (q.change !== null && q.change !== undefined) {
      const sign = q.change >= 0 ? "+" : "";
      chgEl.textContent = `${sign}${fmt(q.change, 2)} (${sign}${fmt(q.change_pct, 2)}%)`;
      chgEl.className = `ticker-meta mono ${q.change >= 0 ? "pos" : "neg"}`;
    } else {
      chgEl.textContent = "--";
      chgEl.className = "ticker-meta mono";
    }

    const pill = $("feed-pill");
    const statusTxt = $("feed-status-txt");
    const warnBox = $("global-feed-warning");
    if (q.status === "LIVE") {
      pill.className = "net-pill live";
      statusTxt.innerHTML = `CONNECTED <span class="net-sub">(GOLD NETWORK • ${q.latency_ms ? q.latency_ms + "ms" : "OK"})</span>`;
      warnBox.style.display = "none";
    } else if (q.status === "STALE") {
      pill.className = "net-pill stale";
      statusTxt.textContent = "STALE CACHE";
      warnBox.style.display = "block";
      warnBox.textContent = `Stale Data Warning: ${q.stale_reason || "Upstream feed delayed."}`;
    } else {
      pill.className = "net-pill offline";
      statusTxt.textContent = "FEED UNAVAILABLE";
      warnBox.style.display = "block";
      warnBox.textContent = `XAUUSD Live Feed Unavailable (${q.error || "Check network or configure server-side provider credentials in .env"}). QuantShelby GOLD never fabricates live prices.`;
    }

    // Tab 1 KPIs
    $("t1-bid-ask").textContent = q.bid ? `${fmt(q.bid, 2)} / ${fmt(q.ask, 2)}` : "UNAVAILABLE";
    $("t1-source").textContent = `Source: ${q.source || "--"}`;
    $("t1-open-chg").textContent = q.open ? `${fmt(q.open, 2, "$")} (${q.change_pct >= 0 ? "+" : ""}${fmt(q.change_pct, 2)}%)` : "--";
    $("t1-prev-close").textContent = `Prev Close: ${q.prev_close ? fmt(q.prev_close, 2, "$") : "--"}`;
    $("t1-hl").textContent = q.high ? `${fmt(q.high, 2)} / ${fmt(q.low, 2)}` : "-- / --";
    $("t1-range").textContent = q.high && q.low ? `Day Range: $${(q.high - q.low).toFixed(2)}` : "Day Range: --";
    $("t1-spread-detail").textContent = `Spread: ${q.spread !== null && q.spread !== undefined ? "$" + Number(q.spread).toFixed(2) : "--"} | Latency: ${q.latency_ms ? q.latency_ms + " ms" : "--"}`;

    if (sessions) {
      $("t1-session-badge").textContent = sessions.status_label;
      $("t1-sessions-grid").innerHTML = sessions.sessions.map((s) => `
        <div class="kpi-card">
          <div class="kpi-lbl">${s.name}</div>
          <div style="margin-top:4px;"><span class="badge ${s.active ? "b-pos" : "b-dim"}">${s.active ? "ACTIVE" : "CLOSED"}</span></div>
          <div class="kpi-sub mono">${s.open_utc} – ${s.close_utc} UTC</div>
        </div>
      `).join("");
    }
  }

  // ================= PAPER ACCOUNT & ALERTS =================
  function renderPaperAccount(acc) {
    if (!acc) return;
    $("t1-equity").textContent = fmt(acc.equity, 2, "$");
    const upnlEl = $("t1-upnl");
    upnlEl.textContent = `Unrealized: ${acc.unrealized_pnl >= 0 ? "+" : ""}${fmt(acc.unrealized_pnl, 2, "$")}`;
    upnlEl.className = `kpi-sub mono ${acc.unrealized_pnl >= 0 ? "pos" : "neg"}`;

    const ksBtn = $("btn-kill-switch");
    if (acc.kill_switch_active) {
      ksBtn.classList.add("engaged");
      ksBtn.textContent = "KILL SWITCH: HALTED";
    } else {
      ksBtn.classList.remove("engaged");
      ksBtn.textContent = "KILL SWITCH";
    }

    const pBody = $("t1-positions-body");
    if (!acc.positions || !acc.positions.length) {
      pBody.innerHTML = `<tr><td colspan="8" class="muted">No open paper positions.</td></tr>`;
    } else {
      pBody.innerHTML = acc.positions.map((p) => `
        <tr>
          <td class="mono">${p.id}</td>
          <td><span class="badge ${p.side === "BUY" ? "b-pos" : "b-neg"}">${p.side}</span></td>
          <td class="mono">${fmt(p.lots, 2)}</td>
          <td class="mono">${fmt(p.entry_price, 2, "$")}</td>
          <td class="mono">${fmt(p.mark_price, 2, "$")}</td>
          <td class="mono">${p.stop_loss ? fmt(p.stop_loss, 2) : "—"} / ${p.take_profit ? fmt(p.take_profit, 2) : "—"}</td>
          <td class="mono ${p.unrealized_pnl >= 0 ? "pos" : "neg"}">${p.unrealized_pnl >= 0 ? "+" : ""}${fmt(p.unrealized_pnl, 2, "$")}</td>
          <td><button class="btn btn-sm btn-sell" onclick="window.__closePos('${p.id}')">Close</button></td>
        </tr>
      `).join("");
    }

    const closed = acc.closed_trades || [];
    const totalRealized = closed.reduce((s, t) => s + Number(t.realized_pnl || 0), 0);
    const wins = closed.filter((t) => Number(t.realized_pnl || 0) > 0).length;
    const wr = closed.length ? ((wins / closed.length) * 100).toFixed(1) + "%" : "--";
    $("t1-closed-summary").innerHTML = `Closed Paper Trades: <strong>${closed.length}</strong> | Realized P&amp;L: <strong class="${totalRealized >= 0 ? "pos" : "neg"}">${totalRealized >= 0 ? "+" : ""}${fmt(totalRealized, 2, "$")}</strong> | Win Rate: <strong class="gold">${wr}</strong>`;

    const aBody = $("t1-audit-body");
    aBody.innerHTML = (acc.audit_log || []).map((l) => `
      <tr>
        <td class="mono dim">${l.timestamp_utc}</td>
        <td><span class="badge b-dim">${l.event}</span></td>
        <td class="mono gold">${l.mode}</td>
        <td>${l.detail}</td>
      </tr>
    `).join("");

    // Alerts table (Tab 2)
    const alBody = $("alerts-body");
    if (!acc.alerts || !acc.alerts.length) {
      alBody.innerHTML = `<tr><td colspan="5" class="muted">No active alerts.</td></tr>`;
    } else {
      alBody.innerHTML = acc.alerts.map((a) => `
        <tr>
          <td class="mono">${fmt(a.price, 2, "$")}</td>
          <td><span class="badge b-gold">${a.condition}</span></td>
          <td>${a.note || "—"}</td>
          <td><span class="badge ${a.triggered ? "b-pos" : "b-dim"}">${a.triggered ? "TRIGGERED" : "ARMED"}</span></td>
          <td><button class="btn btn-sm" onclick="window.__delAlert('${a.id}')">✕</button></td>
        </tr>
      `).join("");
    }
  }

  function updateOrderTicketPreview() {
    const el = $("ord-rk-preview");
    if (!el) return;
    const lots = Number($("ord-lots").value) || 0;
    const entry = Number($("ord-entry").value) || state.workspace?.quote?.mid || state.lastMid || 0;
    const sl = Number($("ord-sl").value) || 0;
    const tp = Number($("ord-tp").value) || 0;
    if (!lots || !entry) {
      el.textContent = "Notional: -- | Est. SL Risk: -- | Est. TP Reward: --";
      return;
    }
    const notional = lots * 100 * entry;
    const slRisk = sl > 0 ? Math.abs(entry - sl) * lots * 100 : null;
    const tpRew = tp > 0 ? Math.abs(tp - entry) * lots * 100 : null;
    const rr = slRisk && tpRew ? (tpRew / slRisk).toFixed(2) + "R" : "--";
    el.innerHTML = `Notional: <strong class="mono gold">${fmt(notional, 0, "$")}</strong> | SL Risk: <strong class="mono neg">${slRisk !== null ? fmt(slRisk, 2, "$") : "--"}</strong> | TP Reward: <strong class="mono pos">${tpRew !== null ? fmt(tpRew, 2, "$") : "--"}</strong> (${rr})`;
  }

  window.__closePos = async (id) => {
    const res = await fetch(`/api/paper/close/${id}`, { method: "POST" });
    const data = await res.json();
    if (!res.ok) return toast(data.error || "Failed to close position");
    renderPaperAccount(data.account);
    toast(`Closed ${id} | Realized P&L: ${data.trade.realized_pnl >= 0 ? "+" : ""}$${data.trade.realized_pnl.toFixed(2)}`);
  };

  window.__delAlert = async (id) => {
    const res = await fetch(`/api/alerts/${id}`, { method: "DELETE" });
    const data = await res.json();
    if (state.workspace && state.workspace.paper_account) {
      state.workspace.paper_account.alerts = data.alerts;
      renderPaperAccount(state.workspace.paper_account);
    }
  };

  // ================= LIGHTWEIGHT CHARTS (TAB 2) =================
  function dedupSort(arr) {
    if (!Array.isArray(arr)) return [];
    const map = new Map();
    for (const item of arr) {
      if (item && Number.isFinite(Number(item.time))) {
        map.set(Number(item.time), { ...item, time: Number(item.time) });
      }
    }
    return Array.from(map.values()).sort((a, b) => a.time - b.time);
  }

  function toHeikinAshi(candles) {
    const out = [];
    let prevOpen = null;
    let prevClose = null;
    for (const c of candles) {
      const haClose = (c.open + c.high + c.low + c.close) / 4;
      const haOpen = prevOpen === null ? (c.open + c.close) / 2 : (prevOpen + prevClose) / 2;
      const haHigh = Math.max(c.high, haOpen, haClose);
      const haLow = Math.min(c.low, haOpen, haClose);
      out.push({
        time: c.time,
        open: Number(haOpen.toFixed(2)),
        high: Number(haHigh.toFixed(2)),
        low: Number(haLow.toFixed(2)),
        close: Number(haClose.toFixed(2)),
        volume: c.volume || 0,
      });
      prevOpen = haOpen;
      prevClose = haClose;
    }
    return out;
  }

  function setDrawMode(mode) {
    state.drawMode = mode;
    state.trendStart = null;
    const banner = $("draw-banner");
    const box = $("chart-main");
    if (!mode) {
      banner.classList.remove("active");
      box.classList.remove("draw-mode");
      return;
    }
    box.classList.add("draw-mode");
    banner.classList.add("active");
    $("draw-banner-txt").textContent =
      mode === "hline"
        ? "Horizontal Line Mode: Click anywhere on the chart to place a price watch line."
        : "2-Point Trendline Mode: Click Point 1 on the chart, then click Point 2.";
  }

  function ensureCharts() {
    if (state.charts.main || typeof LightweightCharts === "undefined") return;
    const mainEl = $("chart-main");
    const rsiEl = $("chart-rsi");
    const macdEl = $("chart-macd");
    const wMain = Math.max(mainEl.clientWidth || 0, 640);
    const wSub = Math.max(rsiEl.clientWidth || 0, 320);

    const baseOpts = {
      layout: { background: { color: getChartTheme().bg }, textColor: getChartTheme().text, fontFamily: "JetBrains Mono, monospace", fontSize: 11 },
      grid: { vertLines: { color: getChartTheme().grid }, horzLines: { color: getChartTheme().grid } },
      crosshair: { mode: 1 },
      rightPriceScale: { borderColor: getChartTheme().border, scaleMargins: { top: 0.1, bottom: 0.2 } },
      timeScale: { borderColor: getChartTheme().border, timeVisible: true, secondsVisible: false, rightOffset: 6 },
    };

    state.charts.main = LightweightCharts.createChart(mainEl, { ...baseOpts, width: wMain, height: 460 });
    state.charts.candleSeries = state.charts.main.addCandlestickSeries({
      upColor: getChartTheme().up, downColor: getChartTheme().down,
      borderUpColor: getChartTheme().up, borderDownColor: getChartTheme().down,
      wickUpColor: getChartTheme().up, wickDownColor: getChartTheme().down,
    });
    state.charts.areaSeries = state.charts.main.addAreaSeries({
      lineColor: getChartTheme().line, topColor: getChartTheme().areaTop, bottomColor: getChartTheme().areaBottom,
      lineWidth: 2, visible: false,
    });
    state.charts.volSeries = state.charts.main.addHistogramSeries({
      priceFormat: { type: "volume" },
      priceScaleId: "",
      scaleMargins: { top: 0.82, bottom: 0 },
    });

    state.charts.rsi = LightweightCharts.createChart(rsiEl, { ...baseOpts, width: wSub, height: 150 });
    state.charts.rsiSeries = state.charts.rsi.addLineSeries({ color: "#c9a46a", lineWidth: 1.8 });
    state.charts.rsiSeries.createPriceLine({ price: 70, color: "#c94a4a", lineWidth: 1, lineStyle: 2, title: "OB 70" });
    state.charts.rsiSeries.createPriceLine({ price: 30, color: "#3dae72", lineWidth: 1, lineStyle: 2, title: "OS 30" });

    state.charts.macd = LightweightCharts.createChart(macdEl, { ...baseOpts, width: wSub, height: 150 });
    state.charts.macdHist = state.charts.macd.addHistogramSeries({ color: "#3dae72" });
    state.charts.macdLine = state.charts.macd.addLineSeries({ color: "#e3c48e", lineWidth: 1.6 });
    state.charts.macdSig = state.charts.macd.addLineSeries({ color: "#c94a4a", lineWidth: 1.4 });

    // Sync timeScale across main -> RSI & MACD
    state.charts.main.timeScale().subscribeVisibleLogicalRangeChange((range) => {
      if (!range) return;
      try { state.charts.rsi.timeScale().setVisibleLogicalRange(range); } catch (_) {}
      try { state.charts.macd.timeScale().setVisibleLogicalRange(range); } catch (_) {}
    });

    // Live OHLCV Crosshair HUD
    state.charts.main.subscribeCrosshairMove((param) => {
      const hud = $("chart-hud");
      if (!param || !param.time) return;
      const activeSeries = $("chart-style").value === "area" ? state.charts.areaSeries : state.charts.candleSeries;
      const bar = param.seriesData.get(activeSeries);
      if (!bar) return;
      if (bar.open !== undefined) {
        const chg = bar.close - bar.open;
        const pct = bar.open ? (chg / bar.open) * 100 : 0;
        const cls = chg >= 0 ? "pos" : "neg";
        hud.innerHTML = `<span class="gold">XAUUSD (${state.timeframe})</span> <span>O: <strong>${bar.open.toFixed(2)}</strong></span> <span>H: <strong>${bar.high.toFixed(2)}</strong></span> <span>L: <strong>${bar.low.toFixed(2)}</strong></span> <span>C: <strong class="${cls}">${bar.close.toFixed(2)}</strong></span> <span class="${cls}">(${chg >= 0 ? "+" : ""}${chg.toFixed(2)} / ${pct >= 0 ? "+" : ""}${pct.toFixed(2)}%)</span>`;
      } else if (bar.value !== undefined) {
        hud.innerHTML = `<span class="gold">XAUUSD (${state.timeframe})</span> <span>Close: <strong>$${bar.value.toFixed(2)}</strong></span>`;
      }
    });

    // Click-on-Chart Drawing Tools (Horizontal Line & 2-Point Trendline)
    state.charts.main.subscribeClick((param) => {
      if (!state.drawMode || !param || !param.point) return;
      const activeSeries = $("chart-style").value === "area" ? state.charts.areaSeries : state.charts.candleSeries;
      const price = activeSeries.coordinateToPrice(param.point.y);
      if (price === null || !Number.isFinite(price)) return;

      if (state.drawMode === "hline") {
        state.watchLevels.push({ price: Number(price.toFixed(2)), label: `Level $${price.toFixed(2)}` });
        setDrawMode(null);
        if (state.workspace) renderCharts(state.workspace.series, state.workspace.technical, state.workspace.smc);
        toast(`Pinned horizontal level at $${price.toFixed(2)}`);
      } else if (state.drawMode === "trend" && param.time) {
        if (!state.trendStart) {
          state.trendStart = { time: Number(param.time), value: Number(price.toFixed(2)) };
          $("draw-banner-txt").textContent = `Trendline Point 1 set ($${price.toFixed(2)}). Now click Point 2 on the chart.`;
        } else {
          const p1 = state.trendStart;
          const p2 = { time: Number(param.time), value: Number(price.toFixed(2)) };
          if (p1.time !== p2.time) {
            const pts = p1.time < p2.time ? [p1, p2] : [p2, p1];
            state.trendlines.push(pts);
            toast(`Trendline drawn: $${pts[0].value} → $${pts[1].value}`);
          }
          setDrawMode(null);
          if (state.workspace) renderCharts(state.workspace.series, state.workspace.technical, state.workspace.smc);
        }
      }
    });

    // ResizeObserver prevents 0px squished charts when switching from hidden tab
    if (typeof ResizeObserver !== "undefined") {
      const ro = new ResizeObserver(() => resizeCharts());
      ro.observe(mainEl);
      ro.observe(rsiEl);
      ro.observe(macdEl);
    }
  }

  function resizeCharts() {
    const mw = $("chart-main")?.clientWidth || 0;
    const rw = $("chart-rsi")?.clientWidth || 0;
    const mcw = $("chart-macd")?.clientWidth || 0;
    if (state.charts.main && mw > 50) state.charts.main.applyOptions({ width: mw });
    if (state.charts.rsi && rw > 50) state.charts.rsi.applyOptions({ width: rw });
    if (state.charts.macd && mcw > 50) state.charts.macd.applyOptions({ width: mcw });
  }

  function renderCharts(seriesObj, tech, smc) {
    ensureCharts();
    const emptyEl = $("chart-empty-msg");
    $("chart-source-badge").textContent = seriesObj ? `${seriesObj.source} (${seriesObj.timeframe})` : "UNAVAILABLE";
    if (state.workspace?.sessions) {
      $("t2-session-strip").textContent = `SESSION: ${state.workspace.sessions.status_label}`;
    }

    if (!seriesObj || !seriesObj.candles || !seriesObj.candles.length) {
      emptyEl.style.display = "flex";
      emptyEl.innerHTML = `<strong>No Verified XAUUSD ${state.timeframe} Candles Available</strong><br><span class="dim">${(seriesObj && seriesObj.error) || "Upstream feed unreachable."}</span>`;
      return;
    }
    emptyEl.style.display = "none";
    if (!state.charts.main) return;

    const cleanRaw = dedupSort(seriesObj.candles).filter(
      (c) => Number.isFinite(c.open) && Number.isFinite(c.high) && Number.isFinite(c.low) && Number.isFinite(c.close)
    );
    if (!cleanRaw.length) return;

    const style = $("chart-style").value || "candles";
    const displayCandles = style === "heikin" ? toHeikinAshi(cleanRaw) : cleanRaw;
    state.lastCandle = { ...displayCandles[displayCandles.length - 1] };

    if (style === "area") {
      state.charts.candleSeries.applyOptions({ visible: false });
      state.charts.areaSeries.applyOptions({ visible: true });
      state.charts.areaSeries.setData(cleanRaw.map((c) => ({ time: c.time, value: c.close })));
    } else {
      state.charts.areaSeries.applyOptions({ visible: false });
      state.charts.candleSeries.applyOptions({ visible: true });
      state.charts.candleSeries.setData(displayCandles.map((c) => ({
        time: c.time, open: c.open, high: c.high, low: c.low, close: c.close,
      })));
    }

    // Volume histogram
    if ($("ind-vol").checked) {
      state.charts.volSeries.applyOptions({ visible: true });
      state.charts.volSeries.setData(cleanRaw.map((c) => ({
        time: c.time,
        value: c.volume > 0 ? c.volume : Math.max(c.high - c.low, 0.2) * 100,
        color: c.close >= c.open ? "rgba(212,175,99,0.28)" : "rgba(201,68,62,0.28)",
      })));
    } else {
      state.charts.volSeries.applyOptions({ visible: false });
    }

    // Update default HUD to latest bar
    const lb = displayCandles[displayCandles.length - 1];
    const chg = lb.close - lb.open;
    const pct = lb.open ? (chg / lb.open) * 100 : 0;
    const cls = chg >= 0 ? "pos" : "neg";
    $("chart-hud").innerHTML = `<span class="gold">XAUUSD (${state.timeframe})</span> <span>O: <strong>${lb.open.toFixed(2)}</strong></span> <span>H: <strong>${lb.high.toFixed(2)}</strong></span> <span>L: <strong>${lb.low.toFixed(2)}</strong></span> <span>C: <strong class="${cls}">${lb.close.toFixed(2)}</strong></span> <span class="${cls}">(${chg >= 0 ? "+" : ""}${chg.toFixed(2)} / ${pct >= 0 ? "+" : ""}${pct.toFixed(2)}%)</span>`;

    // Clear prior overlays, trendlines & price lines
    state.charts.overlays.forEach((s) => { try { state.charts.main.removeSeries(s); } catch (_) {} });
    state.charts.overlays = [];
    state.charts.trendSeries.forEach((s) => { try { state.charts.main.removeSeries(s); } catch (_) {} });
    state.charts.trendSeries = [];
    const lineTarget = style === "area" ? state.charts.areaSeries : state.charts.candleSeries;
    state.charts.priceLines.forEach(({ series, line }) => { try { series.removePriceLine(line); } catch (_) {} });
    state.charts.priceLines = [];

    const addPriceLine = (opts) => {
      const line = lineTarget.createPriceLine(opts);
      state.charts.priceLines.push({ series: lineTarget, line });
    };

    if (tech && tech.available && tech.series) {
      const addLine = (data, color, width = 1.4, lineStyle = 0) => {
        const clean = dedupSort(data).filter((d) => Number.isFinite(d.value));
        if (!clean.length) return;
        const s = state.charts.main.addLineSeries({ color, lineWidth: width, lineStyle, priceLineVisible: false, lastValueVisible: false });
        s.setData(clean);
        state.charts.overlays.push(s);
      };
      if ($("ind-ema").checked) {
        addLine(tech.series.ema20, "#f0ce84", 1.5);
        addLine(tech.series.ema50, "#5c9ce6", 1.5);
        addLine(tech.series.ema200, "#d94c48", 1.8);
      }
      if ($("ind-vwap").checked) addLine(tech.series.vwap, "#2ec282", 1.5, 2);
      if ($("ind-bb").checked) {
        addLine(tech.series.bb_upper, "#8d8474", 1, 2);
        addLine(tech.series.bb_lower, "#8d8474", 1, 2);
      }
      if ($("ind-fib").checked && tech.fibonacci?.levels) {
        tech.fibonacci.levels.filter((f) => ["0.382", "0.500", "0.618", "0.786"].includes(f.ratio)).forEach((f) => {
          addPriceLine({ price: f.price, color: f.is_golden ? "#f0ce84" : "#8d8474", lineWidth: 1, lineStyle: 2, title: f.label });
        });
      }

      // RSI & MACD sub-panes (strictly sorted & deduped)
      state.charts.rsiSeries.setData(dedupSort(tech.series.rsi));
      state.charts.macdLine.setData(dedupSort(tech.series.macd));
      state.charts.macdSig.setData(dedupSort(tech.series.macd_signal));
      state.charts.macdHist.setData(dedupSort(tech.series.macd_hist).map((h) => ({
        time: h.time, value: h.value, color: h.value >= 0 ? "rgba(46,194,130,0.55)" : "rgba(217,76,72,0.55)",
      })));
    }

    // SMC Order Blocks & Unmitigated FVGs
    if ($("ind-smc").checked && smc && smc.available) {
      (smc.order_blocks || []).slice(0, 2).forEach((ob) => {
        const isBull = ob.direction.includes("BULL");
        addPriceLine({
          price: isBull ? ob.zone_high : ob.zone_low,
          color: isBull ? "#2ec282" : "#d94c48",
          lineWidth: 1, lineStyle: 2, title: `${ob.direction} (${ob.status})`,
        });
      });
      (smc.fair_value_gaps || []).slice(0, 1).forEach((g) => {
        addPriceLine({
          price: Number(((g.zone_low + g.zone_high) / 2).toFixed(2)),
          color: "#d4af63", lineWidth: 1, lineStyle: 3, title: `${g.direction}`,
        });
      });
    }

    // Active Paper Positions & Armed Price Alerts Overlay
    if ($("ind-pos")?.checked && state.workspace?.paper_account) {
      (state.workspace.paper_account.positions || []).forEach((p) => {
        addPriceLine({ price: p.entry_price, color: p.side === "BUY" ? "#2ec282" : "#d94c48", lineWidth: 2, lineStyle: 0, title: `${p.side} ${p.lots}L @ $${p.entry_price}` });
        if (p.stop_loss) addPriceLine({ price: p.stop_loss, color: "#d94c48", lineWidth: 1, lineStyle: 2, title: `SL $${p.stop_loss}` });
        if (p.take_profit) addPriceLine({ price: p.take_profit, color: "#2ec282", lineWidth: 1, lineStyle: 2, title: `TP $${p.take_profit}` });
      });
      (state.workspace.paper_account.alerts || []).filter((a) => !a.triggered).forEach((a) => {
        addPriceLine({ price: a.price, color: "#e5b24c", lineWidth: 1, lineStyle: 3, title: `ALERT ${a.condition} $${a.price}` });
      });
    }

    // User-drawn Watch Levels & 2-Point Trendlines
    state.watchLevels.forEach((lv) => {
      addPriceLine({ price: lv.price, color: "#f0ce84", lineWidth: 1.6, lineStyle: 0, title: lv.label || "Watch" });
    });
    state.trendlines.forEach((pts) => {
      const ts = state.charts.main.addLineSeries({ color: "#f0ce84", lineWidth: 2, lineStyle: 0, priceLineVisible: false, lastValueVisible: false });
      ts.setData(pts);
      state.charts.trendSeries.push(ts);
    });

    renderWatchLevels();
    resizeCharts();
    state.charts.main.timeScale().fitContent();
    state.charts.rsi.timeScale().fitContent();
    state.charts.macd.timeScale().fitContent();
  }

  function updateLiveCandleFromTick(quote) {
    if (!quote || !quote.mid || !state.lastCandle || !state.charts.main) return;
    const px = Number(quote.mid);
    if (Math.abs(px - state.lastCandle.close) / Math.max(state.lastCandle.close, 1) > 0.03) return;
    state.lastCandle.close = px;
    state.lastCandle.high = Math.max(state.lastCandle.high, px);
    state.lastCandle.low = Math.min(state.lastCandle.low, px);
    try {
      if ($("chart-style").value === "area") {
        state.charts.areaSeries.update({ time: state.lastCandle.time, value: px });
      } else {
        state.charts.candleSeries.update({
          time: state.lastCandle.time,
          open: state.lastCandle.open,
          high: state.lastCandle.high,
          low: state.lastCandle.low,
          close: state.lastCandle.close,
        });
      }
    } catch (_) {}
  }

  function renderWatchLevels() {
    const el = $("watch-levels-list");
    if (!state.watchLevels.length && !state.trendlines.length) {
      el.innerHTML = `<span class="muted">No drawings yet. Use "Click Horizontal Line", "Click 2-Pt Trendline", or "+ Price Level".</span>`;
      return;
    }
    const hRows = state.watchLevels.map((lv, idx) => `
      <div style="display:flex;justify-content:space-between;align-items:center;padding:5px 0;border-bottom:1px solid var(--border);">
        <span class="mono gold">H-LINE ${fmt(lv.price, 2, "$")} <span class="muted">${lv.label}</span></span>
        <button class="btn btn-sm" onclick="window.__rmWatch(${idx})">Remove</button>
      </div>
    `).join("");
    const tRows = state.trendlines.map((pts, idx) => `
      <div style="display:flex;justify-content:space-between;align-items:center;padding:5px 0;border-bottom:1px solid var(--border);">
        <span class="mono gold">TRENDLINE $${pts[0].value} → $${pts[1].value}</span>
        <button class="btn btn-sm" onclick="window.__rmTrend(${idx})">Remove</button>
      </div>
    `).join("");
    el.innerHTML = hRows + tRows;
  }

  window.__rmWatch = (idx) => {
    state.watchLevels.splice(idx, 1);
    if (state.workspace) renderCharts(state.workspace.series, state.workspace.technical, state.workspace.smc);
  };
  window.__rmTrend = (idx) => {
    state.trendlines.splice(idx, 1);
    if (state.workspace) renderCharts(state.workspace.series, state.workspace.technical, state.workspace.smc);
  };

  // ================= TAB 3: AI MARKET INTELLIGENCE =================
  function renderIntelligence(intel) {
    if (!intel || !intel.available) {
      $("t1-ai-overview").textContent = (intel && intel.error) || "Market intelligence unavailable without verified candle data.";
      $("t3-summary").textContent = (intel && intel.error) || "Unavailable.";
      return;
    }
    $("t1-ai-overview").textContent = intel.ai_summary;
    $("t1-atr").textContent = `ATR $${fmt(intel.atr_usd, 2)}`;
    $("t3-regime").textContent = intel.regime;
    $("t3-trend").textContent = `${intel.trend_strength_score}/100`;
    $("t3-trend-lbl").textContent = intel.trend_strength_label;
    $("t3-vol").textContent = intel.volatility_regime;
    $("t3-atr-pct").textContent = `ATR $${fmt(intel.atr_usd, 2)} (${intel.atr_percentile}th pct)`;
    $("t3-align").textContent = `SMC ${intel.smc_bias} / Macro ${intel.macro_bias}`;
    $("t3-trend-bar").style.width = `${Math.max(4, Math.min(100, intel.trend_strength_score || 0))}%`;
    $("t3-trend-bar").className = `prog-fill ${(intel.trend_strength_score || 0) >= 60 ? "pos" : ""}`;
    $("t3-vol-bar").style.width = `${Math.max(4, Math.min(100, intel.atr_percentile || 0))}%`;
    $("t3-vol-bar").className = `prog-fill ${(intel.atr_percentile || 0) >= 75 ? "neg" : ((intel.atr_percentile || 0) <= 30 ? "pos" : "")}`;
    const hmmState = state.workspace?.quant_lab?.ml_portfolio_risk?.hmm_regimes?.dominant_state || "—";
    const sentLbl = state.workspace?.fundamentals?.news_sentiment?.label || "NEUTRAL";
    $("t3-confluence-strip").innerHTML = [
      ["TECH", intel.regime?.split(" ")[0] || "NEUTRAL"],
      ["SMC", intel.smc_bias || "NEUTRAL"],
      ["MACRO", intel.macro_bias || "NEUTRAL"],
      ["NEWS", sentLbl],
      ["HMM", hmmState.split(" ")[0]],
    ].map(([k, v]) => `<span class="badge ${badgeClass(v)}">${k}: ${v}</span>`).join("");
    $("t3-summary").textContent = intel.ai_summary;
    $("t3-sources").textContent = `Sources: ${(intel.sources || []).join(" • ")} | Updated ${intel.timestamp_utc}`;
    $("t3-mtf-body").innerHTML = (intel.mtf_matrix || []).map((m) => `
      <tr>
        <td class="mono gold">${m.timeframe}</td>
        <td><span class="badge ${badgeClass(m.bias)}">${m.bias}</span></td>
        <td class="mono">${m.close ? fmt(m.close, 2, "$") : "--"}</td>
        <td class="mono">${m.adx !== null ? fmt(m.adx, 1) : "--"}</td>
        <td class="mono">${m.rsi !== null ? fmt(m.rsi, 1) : "--"}</td>
        <td class="muted">${m.ema_stack}</td>
      </tr>
    `).join("");
  }

  function renderWorkflow(wf) {
    if (!wf) return;
    const st = $("t1-wf-status");
    if (st) {
      st.textContent = wf.overall_status || "--";
      st.className = `badge ${wf.overall_status === "PRODUCTION READY" ? "b-pos" : (wf.overall_status === "HALTED / BLOCKED" ? "b-neg" : "b-gold")}`;
    }
    const cb = $("t1-cpp-badge");
    if (cb && wf.cpp_engine) {
      cb.textContent = `${wf.cpp_engine.mode} • ${wf.cpp_engine.last_exec_us}µs`;
      cb.className = `badge ${wf.cpp_engine.native_cpp20 ? "b-pos" : "b-gold"}`;
    }
    const grid = $("t1-wf-grid");
    if (grid && wf.stages) {
      grid.innerHTML = wf.stages.map((s) => `
        <div class="kpi-card" style="padding:6px 8px;">
          <div style="display:flex;justify-content:space-between;align-items:center;gap:6px;">
            <span class="kpi-lbl" style="margin:0;">${s.stage} ${s.name}</span>
            <span class="badge ${s.status === "PASS" ? "b-pos" : (s.status === "BLOCK" ? "b-neg" : "b-gold")}">${s.status}</span>
          </div>
          <div class="kpi-sub mono" style="margin-top:4px;font-size:10px;">${s.detail}</div>
        </div>
      `).join("");
    }
  }

  // ================= TAB 4: AI TRADE SIGNALS =================
  function renderSignals(sigData) {
    if (!sigData || !sigData.available) {
      $("t4-reasoning").textContent = (sigData && sigData.error) || "Signal engine waiting for verified candle data.";
      return;
    }
    const s = sigData.primary_setup;
    const fus = sigData.integrated_fusion || {};
    $("t4-tf").textContent = sigData.timeframe;
    const ab = $("t4-action-badge");
    ab.textContent = s.action;
    ab.className = `badge ${badgeClass(s.action)}`;

    // Populate 4-Layer Hybrid Regime-Adaptive Pipeline Strip (Integrated Output Only)
    const layers = sigData.layers || {};
    const l1 = layers.layer_1_regime || {};
    const l2 = layers.layer_2_macro_sentiment || {};
    const l3 = layers.layer_3_signal_gen || {};
    const l4 = layers.layer_4_execution_ppo || {};
    const dirCls = (act) => act === "BUY" ? "pos" : (act === "SELL" ? "neg" : "gold");

    $("t4-fus-rule").textContent = l1.regime || "TRANSITIONAL";
    $("t4-fus-rule").className = `kpi-val mono ${l1.regime === "HIGH_VOL_SHOCK" ? "neg" : (l1.regime === "TRENDING" ? "pos" : "gold")}`;
    $("t4-fus-rule-sub").textContent = `H=${l1.hurst_exponent ?? "--"} | ATR ${l1.atr_percentile ?? "--"}% • ${l1.strategy_mode || ""}`;

    const mSc = l2.score ?? 0;
    $("t4-fus-ml").textContent = l2.circuit_breaker_active ? "BREAKER TRIPPED" : `${mSc >= 0 ? "+" : ""}${mSc} (${l2.macro_bias || "NEUTRAL"})`;
    $("t4-fus-ml").className = `kpi-val mono ${l2.circuit_breaker_active ? "neg" : (mSc > 0.15 ? "pos" : (mSc < -0.15 ? "neg" : "gold"))}`;
    $("t4-fus-ml-sub").textContent = l2.circuit_breaker_reason || "Normal XAUUSD Liquidity";

    $("t4-fus-final").textContent = s.action;
    $("t4-fus-final").className = `kpi-val mono ${dirCls(s.action)}`;
    $("t4-fus-score").textContent = `Score: ${fus.combined_score >= 0 ? "+" : ""}${fus.combined_score ?? "--"} | WFO OOS: ${l3.wfo_oos_acc_pct ?? "--"}%`;

    $("t4-fus-size").textContent = s.action === "WAIT" ? "0.00 LOTS (WAIT)" : `${l4.recommended_lots ?? "--"} LOTS (${l4.risk_pct_equity ?? "--"}%)`;
    $("t4-fus-size").className = `kpi-val mono ${s.action === "WAIT" ? "gold" : "pos"}`;
    $("t4-fus-align-sub").textContent = `Hard Stop: ${l4.atr_stop_mult ?? "--"}x ATR ($${l4.hard_stop_usd ?? "--"})`;

    const fa = $("t4-fus-align");
    fa.textContent = fus.alignment_status || s.alignment_status || "--";
    fa.className = `badge ${(fus.hard_conflict || l2.circuit_breaker_active) ? "b-neg" : (s.action === "BUY" ? "b-pos" : (s.action === "SELL" ? "b-neg" : "b-gold"))}`;

    $("t4-entry").textContent = fmt(s.entry_price, 2, "$");
    if (s.action === "WAIT") {
      $("t4-zone").textContent = `No-Trade Band: ${fmt(s.entry_zone[0], 2, "$")} – ${fmt(s.entry_zone[1], 2, "$")}`;
      $("t4-sl").textContent = "NO ACTIVE TRADE";
      $("t4-sl").className = "kpi-val mono gold";
      $("t4-tps").textContent = `BUY > ${fmt(s.buy_trigger || s.entry_zone[1], 2, "$")} | SELL < ${fmt(s.sell_trigger || s.entry_zone[0], 2, "$")}`;
      $("t4-tps").className = "kpi-val mono gold";
      $("t4-rr").textContent = "Breakout Triggers (Wait for Alignment)";
    } else {
      $("t4-zone").textContent = `Zone: ${fmt(s.entry_zone[0], 2, "$")} – ${fmt(s.entry_zone[1], 2, "$")}`;
      $("t4-sl").textContent = fmt(s.stop_loss, 2, "$");
      $("t4-sl").className = "kpi-val mono neg";
      $("t4-tps").textContent = `${fmt(s.take_profit_1, 2)} / ${fmt(s.take_profit_2, 2)} / ${fmt(s.take_profit_3, 2)}`;
      $("t4-tps").className = "kpi-val mono pos";
      $("t4-rr").textContent = `R:R TP1 ${s.rr_tp1}R | TP2 ${s.rr_tp2}R`;
    }
    $("t4-conf").textContent = `${s.confidence_pct}%`;
    $("t4-scores").textContent = `Combined ${s.bull_score}% Bull / ${s.bear_score}% Bear`;
    if ($("dock-diag-sig")) {
      $("dock-diag-sig").textContent = `${s.action} (${s.confidence_pct}%)`;
      $("dock-diag-sig").className = dirCls(s.action);
    }
    if ($("dock-diag-ml") && fus.ml_action) {
      $("dock-diag-ml").textContent = `${fus.ml_action} • ${fus.size_label || ""}`;
      $("dock-diag-ml").className = dirCls(fus.ml_action);
    }
    const totS = Math.max((s.bull_score || 0) + (s.bear_score || 0), 1);
    const bullPct = Math.round(((s.bull_score || 0) / totS) * 100);
    const bearPct = 100 - bullPct;
    $("t4-tug-bull").style.width = `${bullPct}%`;
    $("t4-tug-bear").style.width = `${bearPct}%`;
    $("t4-tug-lbl").textContent = `${bullPct}% BULL / ${bearPct}% BEAR`;
    $("t4-reasoning").textContent = s.reasoning_summary;
    $("t4-invalidation").textContent = s.invalidation_condition;
    $("t4-ts").textContent = sigData.timestamp_utc;
    $("t4-evidence").innerHTML = (s.evidence || []).map((e) => `<li>${e}</li>`).join("");
    $("t4-sources").textContent = `Sources: ${(s.data_sources || []).join(" • ")}`;

    // 5-Family Quant ML Ensemble & Triple-Barrier Rendering
    const ml = sigData.ml_ensemble;
    if (ml && ml.available) {
      const cal = $("t4-ml-calib");
      cal.textContent = `${ml.calibration_status} (OOS ${ml.oos_accuracy_pct}%)`;
      cal.className = `badge ${ml.calibration_tier === "HIGH" ? "b-pos" : (ml.calibration_tier === "MEDIUM" ? "b-gold" : "b-neg")}`;
      $("t4-ml-method").textContent = ml.methodology || "";
      $("t4-ml-agree").textContent = ml.agreement_summary || "--";

      $("t4-ml-body").innerHTML = (ml.models || []).map((m) => `
        <tr>
          <td><strong>${m.name}</strong><div class="dim" style="font-size:10px;">${m.family}</div></td>
          <td>
            <div class="hmm-bar-wrap">
              <span class="mono ${m.prob_up_pct >= 54 ? "pos" : (m.prob_up_pct <= 46 ? "neg" : "gold")}" style="min-width:42px;">${m.prob_up_pct}%</span>
              <div class="hmm-bar-bg"><div class="hmm-bar-fg" style="width:${m.prob_up_pct}%;background:${m.prob_up_pct >= 54 ? "var(--pos)" : (m.prob_up_pct <= 46 ? "var(--neg)" : "var(--gold)")};"></div></div>
            </div>
          </td>
          <td><span class="badge b-dim">FUSED</span></td>
          <td class="mono">${m.oos_accuracy_pct}%</td>
          <td class="mono ${m.oos_brier < 0.25 ? "pos" : "neg"}">${m.oos_brier}</td>
          <td class="mono gold">${m.weight_pct}%</td>
        </tr>
      `).join("");

      const tb = ml.triple_barrier_probs || {};
      $("t4-tb-up").textContent = `${tb.upper_profit_pct ?? "--"}%`;
      $("t4-tb-wait").textContent = `${tb.time_barrier_pct ?? "--"}%`;
      $("t4-tb-dn").textContent = `${tb.lower_stop_pct ?? "--"}%`;
      $("t4-tb-bar-up").style.width = `${tb.upper_profit_pct || 33}%`;
      $("t4-tb-bar-wait").style.width = `${tb.time_barrier_pct || 34}%`;
      $("t4-tb-bar-dn").style.width = `${tb.lower_stop_pct || 33}%`;

      $("t4-ev-long").textContent = `${ml.ev_long_r >= 0 ? "+" : ""}${ml.ev_long_r}R`;
      $("t4-ev-long").className = `kpi-val mono ${ml.ev_long_r >= 0 ? "pos" : "neg"}`;
      $("t4-ev-short").textContent = `${ml.ev_short_r >= 0 ? "+" : ""}${ml.ev_short_r}R`;
      $("t4-ev-short").className = `kpi-val mono ${ml.ev_short_r >= 0 ? "pos" : "neg"}`;

      $("t4-ml-feats").innerHTML = (ml.top_features || []).map((f) => `
        <div class="hmm-bar-wrap" style="font-size:11px;">
          <span style="min-width:128px;color:var(--text);">${f.feature}</span>
          <div class="hmm-bar-bg"><div class="hmm-bar-fg" style="width:${Math.min(100, f.importance_pct * 3)}%;"></div></div>
          <span class="mono gold" style="min-width:40px;text-align:right;">${f.importance_pct}%</span>
          <span class="mono dim" style="min-width:48px;text-align:right;">Z:${f.z_value}</span>
        </div>
      `).join("");
    } else {
      $("t4-ml-body").innerHTML = `<tr><td colspan="6" class="muted">${(ml && ml.error) || "Need 85+ verified candles for Purged Walk-Forward ML ensemble."}</td></tr>`;
    }
  }

  // ================= TAB 5: TECHNICAL ANALYSIS =================
  function renderTechnicals(tech) {
    if (!tech || !tech.available) return;
    const s = tech.summary;
    $("t5-kpi-rsi").textContent = fmt(s.rsi_14, 1);
    $("t5-kpi-rsi-sub").textContent = s.rsi_zone || "--";
    $("t5-kpi-adx").textContent = fmt(s.adx_14, 1);
    $("t5-kpi-bbw").textContent = s.bb_width_pct !== undefined && s.bb_width_pct !== null ? `${fmt(s.bb_width_pct, 2)}%` : "--";
    const vwapDiff = (s.close && s.vwap) ? (s.close - s.vwap) : null;
    $("t5-kpi-vwap").textContent = vwapDiff !== null ? `${vwapDiff >= 0 ? "+" : ""}${fmt(vwapDiff, 2, "$")}` : "--";
    $("t5-kpi-vwap").className = `kpi-val mono ${vwapDiff !== null ? (vwapDiff >= 0 ? "pos" : "neg") : ""}`;
    $("t5-ma-score").textContent = `${s.ma_bullish_count}/${s.ma_total_count} BULLISH`;
    $("t5-ma-body").innerHTML = (tech.ma_matrix || []).map((m) => `
      <tr>
        <td class="mono">${m.name}</td>
        <td class="mono">${fmt(m.value, 2, "$")}</td>
        <td class="mono ${m.distance_usd >= 0 ? "pos" : "neg"}">${m.distance_usd >= 0 ? "+" : ""}${fmt(m.distance_usd, 2)}</td>
        <td><span class="badge ${badgeClass(m.signal)}">${m.signal}</span></td>
      </tr>
    `).join("");

    $("t5-fib-dir").textContent = `${tech.fibonacci.direction} (${fmt(tech.fibonacci.swing_low, 2)}–${fmt(tech.fibonacci.swing_high, 2)})`;
    $("t5-fib-body").innerHTML = (tech.fibonacci.levels || []).map((f) => `
      <tr>
        <td class="mono ${f.is_golden ? "gold" : ""}">${f.label}</td>
        <td class="mono">${fmt(f.price, 2, "$")}</td>
        <td>${f.is_golden ? '<span class="badge b-gold">GOLDEN ZONE</span>' : '<span class="dim">Standard</span>'}</td>
      </tr>
    `).join("");

    const srRows = [
      ...(tech.support_resistance.resistances || []).map((r) => ({ type: "RESISTANCE", ...r })),
      ...(tech.support_resistance.supports || []).map((r) => ({ type: "SUPPORT", ...r })),
    ];
    $("t5-sr-body").innerHTML = srRows.map((r) => `
      <tr>
        <td><span class="badge ${r.type === "SUPPORT" ? "b-pos" : "b-neg"}">${r.type}</span></td>
        <td class="mono">${fmt(r.price, 2, "$")}</td>
        <td class="mono">${r.touches}x</td>
        <td class="mono">${fmt(r.distance_usd, 2, "$")}</td>
      </tr>
    `).join("") || `<tr><td colspan="4" class="muted">No clustered pivots detected.</td></tr>`;

    $("t5-macd-badge").textContent = s.macd_status;
    $("t5-macd-badge").className = `badge ${badgeClass(s.macd_status)}`;
    const divs = tech.rsi_divergences || [];
    $("t5-div-list").innerHTML = divs.length
      ? divs.map((d) => `<div class="kpi-card" style="margin-bottom:8px;"><span class="badge ${badgeClass(d.bias)}">${d.type}</span><div class="mono" style="margin-top:4px;">Price: ${d.price_swing} | RSI: ${d.rsi_swing}</div></div>`).join("")
      : `<div class="muted">No active RSI(14) divergence on the last 80 bars. Current RSI: <strong class="mono">${s.rsi_14}</strong> (${s.rsi_zone}).</div>`;

    $("t5-patterns-list").innerHTML = (tech.patterns || []).map((p) => `
      <div class="kpi-card" style="margin-bottom:8px;">
        <div style="display:flex;justify-content:space-between;align-items:center;">
          <strong>${p.name}</strong>
          <span class="badge ${badgeClass(p.bias)}">${p.bias} (${p.confidence}%)</span>
        </div>
        <div class="kpi-sub">${p.detail}</div>
      </div>
    `).join("");
  }

  // ================= TAB 6: FUNDAMENTAL & NEWS =================
  async function syncFundamentals(forceRefresh = false) {
    try {
      const res = await fetch(`/api/fundamentals?refresh=${forceRefresh ? "true" : "false"}`);
      const data = await res.json();
      if (data && data.fundamentals) {
        if (state.workspace) state.workspace.fundamentals = data.fundamentals;
        renderFundamentals(data.fundamentals);
        if (forceRefresh) toast("Macro & Gold News feeds refreshed.");
      }
    } catch (e) {
      if (forceRefresh) toast("Could not refresh Macro feeds right now.");
    }
  }
  function renderFundamentals(f) {
    if (!f) return;
    const dxy = f.dxy || {};
    const us10y = f.us10y || {};
    $("t6-dxy").textContent = dxy.value ? fmt(dxy.value, 2) : "UNAVAILABLE";
    $("t6-dxy-sub").textContent = dxy.value ? `${dxy.change_pct >= 0 ? "+" : ""}${fmt(dxy.change_pct, 2)}% • ${dxy.source}` : (dxy.source || "Offline");
    $("t6-us10y").textContent = us10y.value ? `${fmt(us10y.value, 3)}%` : "UNAVAILABLE";
    $("t6-us10y-sub").textContent = us10y.value ? `${us10y.change_pct >= 0 ? "+" : ""}${fmt(us10y.change_pct, 2)}% • ${us10y.source}` : (us10y.source || "Offline");
    $("t6-corr").textContent = `DXY ${f.correlations?.xau_vs_dxy_30d ?? "—"} | 10Y ${f.correlations?.xau_vs_us10y_30d ?? "—"}`;
    $("t6-sent").textContent = f.news_sentiment?.label || "NEUTRAL";
    $("t6-sent").className = `kpi-val ${f.news_sentiment?.label === "BULLISH" ? "pos" : (f.news_sentiment?.label === "BEARISH" ? "neg" : "gold")}`;
    $("t6-sent-sub").textContent = `Score ${fmt(f.news_sentiment?.score, 2)} (${f.news_sentiment?.headline_count || 0} headlines)`;

    $("t6-macro-bias").textContent = `MACRO: ${f.macro_bias}`;
    $("t6-macro-bias").className = `badge ${badgeClass(f.macro_bias)}`;
    $("t6-macro-factors").innerHTML = (f.macro_factors || []).map((m) => `<div class="muted">• ${m}</div>`).join("");

    $("t6-cal-body").innerHTML = (f.economic_calendar || []).map((e) => `
      <tr>
        <td><strong>${e.event}</strong><div class="dim" style="font-size:10px;">${e.source}</div></td>
        <td><span class="badge ${badgeClass(e.impact)}">${e.impact}</span></td>
        <td class="mono">${e.time_utc || e.cadence || "--"}</td>
        <td class="muted">${e.gold_sensitivity || "--"}</td>
      </tr>
    `).join("");

    const nList = $("t6-news-list");
    const rawNews = f.news || [];
    const filteredNews = state.newsFilter === "ALL"
      ? rawNews
      : rawNews.filter((n) => String(n.sentiment || "").toUpperCase().includes(state.newsFilter));
    if (!filteredNews.length) {
      nList.innerHTML = `<div class="muted">${rawNews.length ? "No headlines match the selected sentiment filter." : "Live news feed unreachable or offline. Add FINNHUB_API_KEY in .env for dedicated forex/gold headlines."}</div>`;
    } else {
      nList.innerHTML = filteredNews.map((n) => `
        <div class="kpi-card">
          <div style="display:flex;justify-content:space-between;gap:8px;align-items:center;">
            <span class="badge ${badgeClass(n.sentiment)}">${n.sentiment}</span>
            <span class="dim" style="font-size:10px;">${n.source} • ${n.published_utc}</span>
          </div>
          <div style="margin-top:5px;">
            ${n.url ? `<a href="${n.url}" target="_blank" rel="noopener" style="color:var(--text);text-decoration:none;font-weight:500;">${n.title}</a>` : n.title}
          </div>
        </div>
      `).join("");
    }
  }

  // ================= TAB 7: SMART MONEY & LIQUIDITY =================
  function renderSMC(smc) {
    if (!smc || !smc.available) return;
    const dr = smc.dealing_range;
    const freshObs = (smc.order_blocks || []).filter((o) => o.status === "FRESH").length;
    const openFvgs = (smc.fair_value_gaps || []).filter((g) => g.status === "UNMITIGATED").length;
    const latestStruct = (smc.structure_events || [])[0];
    const latestSweep = (smc.liquidity_sweeps || [])[0];
    $("t7-kpi-obs").textContent = `${freshObs} / ${(smc.order_blocks || []).length}`;
    $("t7-kpi-fvgs").textContent = `${openFvgs} / ${(smc.fair_value_gaps || []).length}`;
    $("t7-kpi-struct").textContent = latestStruct ? `${latestStruct.event} (${latestStruct.direction})` : "NONE";
    $("t7-kpi-sweep").textContent = latestSweep ? `${latestSweep.type}` : "NONE";
    $("t7-bias-badge").textContent = `STRUCTURE: ${smc.structure_bias}`;
    $("t7-bias-badge").className = `badge ${badgeClass(smc.structure_bias)}`;
    $("t7-low").textContent = fmt(dr.range_low, 2, "$");
    $("t7-eq").textContent = fmt(dr.equilibrium, 2, "$");
    $("t7-high").textContent = fmt(dr.range_high, 2, "$");
    $("t7-marker").style.left = `${Math.max(1, Math.min(99, dr.position_pct))}%`;
    $("t7-zone-lbl").textContent = `${dr.zone} (${dr.position_pct}% of dealing range)`;
    $("t7-ote-lbl").textContent = `Bull OTE: $${dr.ote_bullish_zone[0]}–$${dr.ote_bullish_zone[1]} | Bear OTE: $${dr.ote_bearish_zone[0]}–$${dr.ote_bearish_zone[1]}`;

    $("t7-ob-body").innerHTML = (smc.order_blocks || []).map((o) => `
      <tr>
        <td><span class="badge ${badgeClass(o.direction)}">${o.direction}</span></td>
        <td class="mono">${fmt(o.zone_low, 2, "$")} – ${fmt(o.zone_high, 2, "$")}</td>
        <td class="mono">${fmt(o.displacement_usd, 2, "$")}</td>
        <td><span class="badge ${o.status === "FRESH" ? "b-gold" : "b-dim"}">${o.status}</span></td>
      </tr>
    `).join("") || `<tr><td colspan="4" class="muted">No displacement order blocks in current lookback.</td></tr>`;

    $("t7-fvg-body").innerHTML = (smc.fair_value_gaps || []).map((g) => `
      <tr>
        <td><span class="badge ${badgeClass(g.direction)}">${g.direction}</span></td>
        <td class="mono">${fmt(g.zone_low, 2, "$")} – ${fmt(g.zone_high, 2, "$")}</td>
        <td class="mono">${fmt(g.size_usd, 2, "$")}</td>
        <td><span class="badge ${g.status === "UNMITIGATED" ? "b-gold" : "b-dim"}">${g.status}</span></td>
      </tr>
    `).join("") || `<tr><td colspan="4" class="muted">No open Fair Value Gaps detected.</td></tr>`;

    $("t7-struct-body").innerHTML = (smc.structure_events || []).map((e) => `
      <tr>
        <td><span class="badge ${e.event === "CHoCH" ? "b-gold" : "b-dim"}">${e.event}</span></td>
        <td><span class="badge ${badgeClass(e.direction)}">${e.direction}</span></td>
        <td class="mono">${fmt(e.level, 2, "$")}</td>
        <td class="mono">${fmt(e.close, 2, "$")}</td>
      </tr>
    `).join("") || `<tr><td colspan="4" class="muted">No recent BOS/CHoCH events.</td></tr>`;

    $("t7-sweep-body").innerHTML = (smc.liquidity_sweeps || []).map((s) => `
      <tr>
        <td>${s.type}</td>
        <td class="mono">${fmt(s.swept_level, 2, "$")}</td>
        <td class="mono gold">${fmt(s.wick_extreme, 2, "$")}</td>
        <td><span class="badge ${badgeClass(s.bias)}">${s.bias}</span></td>
      </tr>
    `).join("") || `<tr><td colspan="4" class="muted">No recent liquidity sweeps detected.</td></tr>`;
  }

  // ================= TAB 8: RISK CALCULATOR =================
  async function runRiskCalc() {
    const payload = {
      account_balance: Number($("rk-bal").value),
      risk_pct: Number($("rk-pct").value),
      entry_price: Number($("rk-entry").value),
      stop_loss: Number($("rk-sl").value),
      take_profit: $("rk-tp").value ? Number($("rk-tp").value) : null,
      leverage: Number($("rk-lev").value),
      daily_loss_limit_pct: Number($("rk-dll").value),
      max_drawdown_limit_pct: Number($("rk-mdd").value),
    };
    const res = await fetch("/api/risk/calculate", {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload),
    });
    const d = await res.json();
    if (d.error) return toast(d.error);
    state.lastRiskResult = d;
    $("rk-lots").textContent = `${fmt(d.position_lots, 2)} lots`;
    $("rk-oz").textContent = `${fmt(d.position_ounces, 2)} oz (${d.side})`;
    $("rk-usd").textContent = fmt(d.risk_amount_usd, 2, "$");
    $("rk-sl-dist").textContent = `SL Dist: $${fmt(d.sl_distance_usd, 2)} (${d.sl_distance_pips} pips)`;
    $("rk-rr").textContent = d.rr_ratio ? `${d.rr_ratio}R (${fmt(d.potential_profit_usd, 0, "$")})` : "--";
    $("rk-be").textContent = d.breakeven_win_rate_pct ? `Breakeven WR: ${d.breakeven_win_rate_pct}%` : "Breakeven WR: --";
    $("rk-margin").textContent = `${fmt(d.margin_required_usd, 0, "$")} (${d.margin_utilization_pct}%)`;
    $("rk-notional").textContent = `Notional: ${fmt(d.notional_exposure_usd, 0, "$")}`;
    const sb = $("rk-status-badge");
    sb.textContent = d.approved ? "RISK APPROVED" : "GUARDRAIL BREACH";
    sb.className = `badge ${d.approved ? "b-pos" : "b-neg"}`;
    $("rk-warnings").innerHTML = (d.warnings || []).length
      ? d.warnings.map((w) => `<div class="notice-box err">⚠ ${w}</div>`).join("")
      : `<div class="notice-box">All institutional risk guardrails passed. Daily loss remaining: ${fmt(d.daily_loss_remaining_usd, 2, "$")}.</div>`;
  }

  // ================= TAB 9: STRATEGY LAB & BACKTESTING =================
  function resizeBtCharts() {
    if (state.charts.btEq) state.charts.btEq.applyOptions({ width: $("bt-eq-chart").clientWidth || 500 });
    if (state.charts.btDd) state.charts.btDd.applyOptions({ width: $("bt-dd-chart").clientWidth || 500 });
  }

  async function runBacktestUI() {
    $("bt-status").textContent = "Running historical XAUUSD backtest + IS/OOS validation...";
    const payload = {
      strategy: $("bt-strat").value,
      timeframe: $("bt-tf").value,
      spread_usd: Number($("bt-spr").value),
      slippage_usd: Number($("bt-slip").value),
      commission_per_lot: Number($("bt-comm").value),
      initial_capital: Number($("bt-cap").value),
      risk_per_trade_pct: Number($("bt-risk").value),
      oos_split: Number($("bt-oos").value),
      atr_sl_mult: Number($("bt-slm").value),
      atr_tp_mult: Number($("bt-tpm").value),
    };
    const res = await fetch("/api/backtest", {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload),
    });
    const data = await res.json();
    if (!res.ok || !data.result || !data.result.available) {
      $("bt-status").textContent = data.error || "Backtest failed.";
      return toast(data.error || "Insufficient verified candle data for backtest.");
    }
    const r = data.result;
    const o = r.overall;
    const oos = r.out_of_sample;
    $("bt-status").textContent = `Completed on ${r.bars_tested} bars (${data.source})`;
    const rb = $("bt-robust-badge");
    if (oos.total_trades > 0 && oos.profit_factor >= 1.25) {
      rb.textContent = `ROBUST OOS (PF ${oos.profit_factor})`;
      rb.className = "badge b-pos";
    } else if (oos.total_trades > 0 && oos.profit_factor >= 1.0) {
      rb.textContent = `MODERATE OOS (PF ${oos.profit_factor})`;
      rb.className = "badge b-gold";
    } else {
      rb.textContent = `OVERFIT / WEAK OOS (PF ${oos.profit_factor})`;
      rb.className = "badge b-neg";
    }
    $("bt-ret").textContent = `${o.return_pct >= 0 ? "+" : ""}${o.return_pct}%`;
    $("bt-ret").className = `kpi-val mono ${o.return_pct >= 0 ? "pos" : "neg"}`;
    $("bt-oos-ret").textContent = `OOS Return: ${oos.return_pct >= 0 ? "+" : ""}${oos.return_pct}%`;
    $("bt-wr").textContent = `${o.win_rate_pct}%`;
    $("bt-trades").textContent = `Trades: ${o.total_trades} (OOS: ${oos.total_trades})`;
    $("bt-pf").textContent = `${o.profit_factor}`;
    $("bt-oos-pf").textContent = `OOS PF: ${oos.profit_factor}`;
    $("bt-exp").textContent = `${o.expectancy_usd >= 0 ? "+" : ""}${fmt(o.expectancy_usd, 2, "$")}`;
    $("bt-sharpe").textContent = `Sharpe: ${o.sharpe_ratio}`;
    $("bt-dd").textContent = `-${o.max_drawdown_pct}%`;
    $("bt-rr").textContent = `Avg R:R: ${o.avg_rr}R`;

    if (typeof LightweightCharts !== "undefined") {
      const opts = {
        layout: { background: { color: getChartTheme().bg }, textColor: getChartTheme().text, fontFamily: "JetBrains Mono, monospace", fontSize: 10 },
        grid: { vertLines: { color: getChartTheme().grid }, horzLines: { color: getChartTheme().grid } },
        rightPriceScale: { borderColor: getChartTheme().border },
        timeScale: { borderColor: getChartTheme().border, timeVisible: true },
      };
      if (!state.charts.btEq) {
        state.charts.btEq = LightweightCharts.createChart($("bt-eq-chart"), { ...opts, width: $("bt-eq-chart").clientWidth || 500, height: 240 });
        state.charts.btEqSeries = state.charts.btEq.addAreaSeries({ lineColor: getChartTheme().line, topColor: getChartTheme().areaTop, bottomColor: getChartTheme().areaBottom });
      }
      if (!state.charts.btDd) {
        state.charts.btDd = LightweightCharts.createChart($("bt-dd-chart"), { ...opts, width: $("bt-dd-chart").clientWidth || 500, height: 240 });
        state.charts.btDdSeries = state.charts.btDd.addAreaSeries({ lineColor: "#c94a4a", topColor: "rgba(201,74,74,0.05)", bottomColor: "rgba(201,74,74,0.30)" });
      }
      state.charts.btEqSeries.setData(r.equity_curve);
      state.charts.btDdSeries.setData(r.drawdown_curve);
      state.charts.btEq.timeScale().fitContent();
      state.charts.btDd.timeScale().fitContent();
    }

    $("bt-cmp-body").innerHTML = (data.comparison || []).map((c) => `
      <tr>
        <td><strong>${c.name}</strong></td>
        <td class="mono">${c.trades}</td>
        <td class="mono">${c.win_rate_pct}%</td>
        <td class="mono gold">${c.profit_factor}</td>
        <td class="mono">${c.oos_profit_factor}</td>
        <td class="mono ${c.expectancy_usd >= 0 ? "pos" : "neg"}">${fmt(c.expectancy_usd, 2, "$")}</td>
        <td class="mono neg">-${c.max_drawdown_pct}%</td>
      </tr>
    `).join("");

    $("bt-ledger-body").innerHTML = (r.recent_trades || []).map((t) => `
      <tr>
        <td><span class="badge ${t.segment === "OOS" ? "b-gold" : "b-dim"}">${t.segment}</span></td>
        <td><span class="badge ${t.side === "BUY" ? "b-pos" : "b-neg"}">${t.side}</span></td>
        <td class="mono">${fmt(t.entry_price, 2, "$")}</td>
        <td class="mono">${fmt(t.exit_price, 2, "$")}</td>
        <td class="mono">${fmt(t.lots, 2)}</td>
        <td class="mono ${t.net_pnl >= 0 ? "pos" : "neg"}">${t.net_pnl >= 0 ? "+" : ""}${fmt(t.net_pnl, 2, "$")}</td>
        <td class="dim">${t.exit_reason}</td>
      </tr>
    `).join("") || `<tr><td colspan="7" class="muted">No trades triggered with current parameters.</td></tr>`;
  }


  // ================= TAB 11: ADVANCED QUANT LAB =================
  function renderQuantLab(ql) {
    if (!ql || !ql.available) return;
    const sp = ql.stochastic_pricing || {};
    const rv = sp.rough_volatility || {};
    const ps = sp.path_signature || {};
    const hft = ql.hft_microstructure || {};
    const ml = ql.ml_portfolio_risk || {};
    const hmm = ml.hmm_regimes || {};
    const fd = ml.fractional_diff || {};
    const evt = ml.evt_tail_risk || {};

    $("ql-hurst").textContent = rv.available ? `H = ${rv.hurst_H}` : "--";
    $("ql-hurst-sub").textContent = rv.roughness_regime || "--";
    $("ql-vpin").textContent = hft.vpin_toxicity !== undefined ? `${(hft.vpin_toxicity * 100).toFixed(1)}%` : "--";
    $("ql-vpin-sub").textContent = hft.vpin_status || "--";
    $("ql-hmm").textContent = hmm.dominant_state || "--";
    $("ql-kalman-sub").textContent = `Kalman FV: ${fmt(hft.kalman_filter?.fair_value, 2, "$")} (Z ${hft.kalman_filter?.z_score ?? "--"})`;
    $("ql-evt").textContent = evt.available ? `-${evt.evt_var_99_pct}% / -${evt.evt_cvar_99_pct}%` : "--";
    $("ql-evt-sub").textContent = evt.available ? `GPD ξ = ${evt.tail_index_xi} (${evt.tail_regime})` : "--";

    if (!$("ql-strike").value && sp.aad_call?.strike) $("ql-strike").value = sp.aad_call.strike;

    const opts = [sp.aad_call, sp.aad_put].filter(Boolean);
    $("ql-aad-body").innerHTML = opts.map((o) => `
      <tr>
        <td><span class="badge ${o.option_type === "CALL" ? "b-pos" : "b-neg"}">${o.option_type}</span> <span class="mono dim">${o.strike}</span></td>
        <td class="mono gold">${fmt(o.price_usd, 2, "$")}</td>
        <td class="mono">${o.greeks_aad.delta}</td>
        <td class="mono">${o.greeks_aad.gamma}</td>
        <td class="mono">${o.greeks_aad.vega_per_1pct}</td>
        <td class="mono neg">${o.greeks_aad.theta_per_day}</td>
        <td class="mono">${o.greeks_aad.rho_per_1pct}</td>
      </tr>
    `).join("");

    const liftTxt = (rv.markovian_lifting || []).map((f) => `${f.factor}(κ=${f.mean_reversion_speed}, w=${f.kernel_weight})`).join(" • ");
    $("ql-stoch-extra").innerHTML = `
      <div>Markovian Lifting: ${liftTxt || "--"}</div>
      <div style="margin-top:4px;">Path Signature (Depth 2): S_tx=${ps.depth_2_S_tx ?? "--"}, S_xt=${ps.depth_2_S_xt ?? "--"}, <strong>Lévy Area=${ps.levy_area ?? "--"}</strong> (${ps.path_geometry || "--"})</div>
    `;

    $("ql-hawkes-badge").textContent = hft.hawkes?.clustering_state || "--";
    $("ql-hawkes-badge").className = `badge ${hft.hawkes?.clustering_state?.includes("ACTIVE") ? "b-neg" : "b-pos"}`;
    $("ql-hft-metrics").innerHTML = `
      <div class="kpi-card"><div class="kpi-lbl">HAWKES INTENSITY λ(t)</div><div class="kpi-val mono gold" style="font-size:15px;">${hft.hawkes?.current_intensity ?? "--"}</div><div class="kpi-sub mono">μ=${hft.hawkes?.baseline_mu ?? "--"} | η=${hft.hawkes?.branching_ratio ?? "--"}</div></div>
      <div class="kpi-card"><div class="kpi-lbl">OU HALF-LIFE &amp; EQUILIBRIUM</div><div class="kpi-val mono" style="font-size:15px;">${hft.ornstein_uhlenbeck?.half_life_bars ?? "--"} bars</div><div class="kpi-sub mono">Eq: ${fmt(hft.ornstein_uhlenbeck?.equilibrium_price, 2, "$")}</div></div>
      <div class="kpi-card"><div class="kpi-lbl">KALMAN FILTER SPREAD</div><div class="kpi-val mono" style="font-size:15px;">${fmt(hft.kalman_filter?.spread_usd, 2, "$")}</div><div class="kpi-sub">${hft.kalman_filter?.signal || "--"}</div></div>
      <div class="kpi-card"><div class="kpi-lbl">ALMGREN-CHRISS SHORTFALL</div><div class="kpi-val mono neg" style="font-size:15px;">${fmt(hft.almgren_chriss?.expected_shortfall_usd, 2, "$")}</div><div class="kpi-sub mono">${hft.almgren_chriss?.expected_shortfall_bps ?? "--"} bps (${hft.almgren_chriss?.lots ?? "--"} lots)</div></div>
    `;

    $("ql-ac-body").innerHTML = (hft.almgren_chriss?.schedule || []).map((s) => `
      <tr>
        <td class="mono">#${s.slice}</td>
        <td class="mono">${s.minute}m</td>
        <td class="mono gold">${s.trade_lots}</td>
        <td class="mono">${s.remaining_lots}</td>
        <td class="mono">${s.pct_of_order}%</td>
      </tr>
    `).join("");

    $("ql-hmm-body").innerHTML = (hmm.state_probabilities || []).map((st) => `
      <tr>
        <td><strong>${st.state}</strong></td>
        <td><div class="hmm-bar-wrap"><span class="mono gold" style="min-width:44px;">${st.prob_pct}%</span><div class="hmm-bar-bg"><div class="hmm-bar-fg" style="width:${Math.max(2, Math.min(100, st.prob_pct))}%;"></div></div></div></td>
        <td class="mono ${st.mean_ret_bps >= 0 ? "pos" : "neg"}">${st.mean_ret_bps >= 0 ? "+" : ""}${st.mean_ret_bps}</td>
        <td class="mono">${st.vol_bps}</td>
      </tr>
    `).join("");

    $("ql-ml-extra").innerHTML = `
      <div class="kpi-card"><div class="kpi-lbl">FRACTIONAL DIFFERENTIATION (d = ${fd.d_order ?? 0.4})</div><div class="mono" style="margin-top:4px;">Memory Corr: <strong class="gold">${fd.memory_correlation ?? "--"}</strong> | Lag-1 AC: <strong>${fd.lag1_autocorr ?? "--"}</strong> | Z-Score: <strong>${fd.latest_zscore ?? "--"}</strong></div><div class="kpi-sub">${fd.stationarity_status || "--"}</div></div>
      <div class="kpi-card"><div class="kpi-lbl">EXTREME VALUE THEORY (PEAKS OVER THRESHOLD GPD)</div><div class="mono" style="margin-top:4px;">90% Threshold: ${evt.threshold_pct ?? "--"}% | 99% VaR: <strong class="neg">-${evt.evt_var_99_pct ?? "--"}%</strong> | 99% CVaR: <strong class="neg">-${evt.evt_cvar_99_pct ?? "--"}%</strong></div><div class="kpi-sub">Tail Index ξ = ${evt.tail_index_xi ?? "--"} • ${evt.tail_regime || "--"}</div></div>
    `;
  }

  async function recomputeQuantLab() {
    const strike = Number($("ql-strike").value || 0);
    const tenor = Number($("ql-tenor").value || 30);
    const lots = Number($("ql-lots").value || 10);
    const res = await fetch(`/api/quant?timeframe=${encodeURIComponent(state.timeframe)}&strike=${strike}&tenor_days=${tenor}&exec_lots=${lots}`);
    const d = await res.json();
    if (!d.available) return toast(d.error || "Quant Lab unavailable without candles.");
    renderQuantLab(d);
    toast("Recomputed AAD Greeks & Almgren-Chriss schedule.");
  }

  // ================= TAB 10: AI COPILOT =================
  function renderCopilotContext(ws) {
    if (!ws) return;
    $("cop-provider-badge").textContent = `LLM: ${ws.providers?.llm_provider || "Quant Engine"}`;
    const rows = [
      ["01 Quote", `${ws.quote?.status} • Bid ${fmt(ws.quote?.bid, 2, "$")} / Ask ${fmt(ws.quote?.ask, 2, "$")}`],
      ["02 Chart TF", `${ws.timeframe} • ${ws.series?.candles?.length || 0} verified candles`],
      ["03 Regime", `${ws.intelligence?.regime || "—"} | Vol: ${ws.intelligence?.volatility_regime || "—"}`],
      ["04 Signal", `${ws.signals?.primary_setup?.action || "WAIT"} (${ws.signals?.primary_setup?.confidence_pct || "—"}% conf)`],
      ["05 Tech", `RSI ${ws.technical?.summary?.rsi_14 ?? "—"} | ADX ${ws.technical?.summary?.adx_14 ?? "—"} | ATR $${ws.technical?.summary?.atr_14 ?? "—"}`],
      ["06 Macro", `Bias ${ws.fundamentals?.macro_bias || "—"} | DXY ${ws.fundamentals?.dxy?.value ?? "—"} | 10Y ${ws.fundamentals?.us10y?.value ?? "—"}%`],
      ["07 SMC", `${ws.smc?.structure_bias || "—"} | ${ws.smc?.dealing_range?.zone || "—"}`],
      ["08 Risk/Paper", `Equity ${fmt(ws.paper_account?.equity, 2, "$")} | Open: ${ws.paper_account?.positions?.length || 0}`],
      ["10 Quant Lab", `H=${ws.quant_lab?.stochastic_pricing?.rough_volatility?.hurst_H ?? "—"} | VPIN=${ws.quant_lab?.hft_microstructure?.vpin_toxicity ?? "—"} | HMM=${ws.quant_lab?.ml_portfolio_risk?.hmm_regimes?.dominant_state ?? "—"}`],
    ];
    $("cop-context-box").innerHTML = rows.map(([k, v]) => `
      <div class="kpi-card" style="padding:7px 9px;">
        <div class="kpi-lbl">${k}</div>
        <div style="margin-top:2px;color:var(--text);">${v}</div>
      </div>
    `).join("");
  }

  async function sendCopilot(text) {
    const msg = (text || $("cop-input").value || "").trim();
    if (!msg) return;
    $("cop-input").value = "";
    const log = $("cop-chat-log");
    log.innerHTML += `<div class="chat-msg user"><div class="chat-meta">Operator${state.screenshotB64 ? " • Image Attached" : ""}</div>${msg.replace(/</g, "&lt;")}</div>`;
    log.scrollTop = log.scrollHeight;

    const payload = { message: msg, timeframe: state.timeframe, screenshot_base64: state.screenshotB64 };
    state.screenshotB64 = null;
    $("cop-file-status").textContent = "";

    const res = await fetch("/api/copilot", {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload),
    });
    const d = await res.json();
    const formatMd = (raw) => String(raw || "")
      .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
      .replace(/\*\*(.+?)\*\*/g, "<strong>$1</strong>")
      .replace(/`([^`]+)`/g, "<code>$1</code>");
    log.innerHTML += `<div class="chat-msg ai"><div class="chat-meta">${d.provider || "QuantShelby GOLD Copilot"} • ${d.timestamp_utc || ""}</div>${formatMd(d.reply || d.error || "No response")}</div>`;
    log.scrollTop = log.scrollHeight;
  }

  
  // ================= TAB 12: VOLUME ORDERFLOW & BOOKMAP =================
  function startBookmapLoop() {
    stopBookmapLoop();
    if (!state.bmLive) return;
    state.bmTimer = setInterval(() => {
      if ($("tab-t12")?.classList.contains("active") && state.bmLive) {
        syncOrderflow(true);
      }
    }, 2000);
  }

  function stopBookmapLoop() {
    if (state.bmTimer) {
      clearInterval(state.bmTimer);
      state.bmTimer = null;
    }
  }

  async function syncOrderflow(silent = false) {
    try {
      const bucket = Number($("bm-bucket")?.value || 1.0);
      const res = await fetch(`/api/orderflow?timeframe=${encodeURIComponent(state.timeframe)}&bucket=${bucket}`);
      const d = await res.json();
      state.orderflow = d;
      renderOrderflow(d);
    } catch (err) {
      if (!silent) toast(`Orderflow sync error: ${err.message}`);
    }
  }

  function renderOrderflow(d) {
    if (!d) return;
    const notice = $("bm-notice");
    if (d.l2_available) {
      notice.className = "notice-box";
      notice.innerHTML = `<strong>Live L2 Orderflow Connected:</strong> ${d.source} • Latency ${d.latency_ms} ms • Updated ${d.timestamp_utc}`;
    } else {
      notice.className = "notice-box err";
      notice.innerHTML = `<strong>L2 Order Book Offline:</strong> ${d.error || "Live L2 venue unreachable."} Showing verified OHLCV Volume Profile (POC/VAH/VAL) &amp; Bar Delta — zero fabricated L2 liquidity.`;
    }

    // Top 4 KPIs
    const obiVal = Number(d.obi_pct || 0);
    $("bm-obi").textContent = d.l2_available ? `${obiVal >= 0 ? "+" : ""}${obiVal.toFixed(1)}%` : "OFFLINE";
    $("bm-obi").className = `kpi-val mono ${obiVal > 10 ? "pos" : (obiVal < -10 ? "neg" : "gold")}`;
    $("bm-obi-bar").style.width = `${Math.max(4, Math.min(96, 50 + obiVal / 2))}%`;
    $("bm-obi-bar").className = `prog-fill ${obiVal > 10 ? "pos" : (obiVal < -10 ? "neg" : "")}`;
    $("bm-obi-sub").textContent = d.obi_label || "--";

    const ts = d.tape_stats || {};
    const nd = Number(ts.net_delta || 0);
    $("bm-delta").textContent = `${nd >= 0 ? "+" : ""}${fmt(nd, 2)} oz`;
    $("bm-delta").className = `kpi-val mono ${nd >= 0 ? "pos" : "neg"}`;
    $("bm-delta-sub").textContent = `Buy ${fmt(ts.buy_vol, 2)} / Sell ${fmt(ts.sell_vol, 2)} (Ratio ${ts.buy_sell_ratio ?? "--"}x)`;

    const vp = d.volume_profile || {};
    $("bm-poc").textContent = vp.poc ? fmt(vp.poc, 2, "$") : "--";
    $("bm-va-sub").textContent = `VAH ${vp.vah ? fmt(vp.vah, 2, "$") : "--"} | VAL ${vp.val ? fmt(vp.val, 2, "$") : "--"}`;

    const bw = d.bid_wall ? `BID $${d.bid_wall.price} (${d.bid_wall.size_oz}oz)` : "BID --";
    const aw = d.ask_wall ? `OFFER $${d.ask_wall.price} (${d.ask_wall.size_oz}oz)` : "OFFER --";
    $("bm-walls").textContent = `${bw} | ${aw}`;
    $("bm-venue-sub").textContent = `Venue: ${d.source || "--"}`;
    const ab = d.absorption || { signal: "FLOW ALIGNED", bias: "NEUTRAL" };
    $("bm-abs-badge").textContent = ab.signal;
    $("bm-abs-badge").className = `badge ${badgeClass(ab.bias)}`;
    $("bm-abs-badge").title = ab.detail || "";
    $("bm-basis-badge").textContent = `BASIS: ${d.basis_offset_usd >= 0 ? "+" : ""}${fmt(d.basis_offset_usd, 2, "$")}`;
    $("bm-dom-status").textContent = d.l2_available ? "L2 LIVE" : "CANDLE MODE";
    $("bm-dom-status").className = `badge ${d.l2_available ? "b-pos" : "b-warn"}`;

    // DOM Ladder
    const offersEl = $("bm-dom-offers");
    const bidsEl = $("bm-dom-bids");
    if (d.l2_available && d.dom_asks?.length) {
      offersEl.innerHTML = d.dom_asks.map((r) => `
        <div class="dom-row ${r.is_wall ? "wall" : ""}" onclick="window.__domToTicket(${r.price})">
          <div class="dom-bar offer" style="width:${r.pct_max}%;"></div>
          <span class="neg">${fmt(r.price, 2)}</span>
          <span>${fmt(r.size_oz, 2)}</span>
          <span class="dim">${fmt(r.cum_oz, 1)}</span>
        </div>
      `).join("");
      bidsEl.innerHTML = d.dom_bids.map((r) => `
        <div class="dom-row ${r.is_wall ? "wall" : ""}" onclick="window.__domToTicket(${r.price})">
          <div class="dom-bar bid" style="width:${r.pct_max}%;"></div>
          <span class="pos">${fmt(r.price, 2)}</span>
          <span>${fmt(r.size_oz, 2)}</span>
          <span class="dim">${fmt(r.cum_oz, 1)}</span>
        </div>
      `).join("");
      const spr = (d.best_ask && d.best_bid) ? (d.best_ask - d.best_bid).toFixed(2) : "--";
      $("bm-dom-mid").textContent = `MID ${fmt(d.mid_price, 2, "$")} | SPREAD $${spr}`;
    } else {
      offersEl.innerHTML = `<div class="muted" style="padding:12px;">Live L2 Offers unavailable offline.</div>`;
      bidsEl.innerHTML = `<div class="muted" style="padding:12px;">Live L2 Bids unavailable offline.</div>`;
      $("bm-dom-mid").textContent = `SPOT ${d.mid_price ? fmt(d.mid_price, 2, "$") : "--"} | L2 OFFLINE`;
    }

    // Volume-at-Price Footprint Table
    const fpLevels = vp.levels || [];
    $("bm-fp-body").innerHTML = fpLevels.slice(0, 35).map((lv) => {
      const badge = lv.is_poc
        ? '<span class="badge b-gold">POC</span>'
        : (lv.imbalance !== "BALANCED"
            ? `<span class="badge ${lv.imbalance.includes("BUY") ? "b-pos" : "b-neg"}">${lv.imbalance}</span>`
            : (lv.in_va ? '<span class="badge b-dim">IN VA</span>' : '<span class="dim">—</span>'));
      return `
        <tr>
          <td class="mono ${lv.is_poc ? "gold" : ""}">${fmt(lv.price, 2, "$")}</td>
          <td class="mono neg">${fmt(lv.sell_vol, 2)}</td>
          <td class="mono pos">${fmt(lv.buy_vol, 2)}</td>
          <td class="mono ${lv.delta >= 0 ? "pos" : "neg"}">${lv.delta >= 0 ? "+" : ""}${fmt(lv.delta, 2)}</td>
          <td>${badge}</td>
        </tr>
      `;
    }).join("") || `<tr><td colspan="5" class="muted">Waiting for verified trade or candle data.</td></tr>`;

    // Stacked Imbalances strip
    const stacks = d.stacked_imbalances || [];
    $("bm-stacks-strip").innerHTML = stacks.length
      ? stacks.map((s) => `<span class="badge ${s.direction === "BUY" ? "b-pos" : "b-neg"}">${s.direction} STACK ${s.count}x ($${s.zone_low}–$${s.zone_high})</span>`).join("")
      : '<span class="badge b-dim">NO 3x+ STACK</span>';

    // Liquidity Shifts / Spoof Monitor
    const shifts = d.liquidity_shifts || [];
    $("bm-shifts-body").innerHTML = shifts.length
      ? shifts.map((sh) => `
        <tr>
          <td class="mono dim">${sh.time_utc}</td>
          <td><span class="badge ${sh.delta_oz > 0 ? "b-gold" : "b-neg"}">${sh.event}</span></td>
          <td class="mono">${fmt(sh.price, 2, "$")}</td>
          <td class="mono">${fmt(sh.prev_oz, 2)}</td>
          <td class="mono">${fmt(sh.curr_oz, 2)}</td>
          <td class="mono ${sh.delta_oz > 0 ? "pos" : "neg"}">${sh.delta_oz > 0 ? "+" : ""}${fmt(sh.delta_oz, 2)}</td>
        </tr>
      `).join("")
      : `<tr><td colspan="6" class="muted">Monitoring consecutive L2 depth snapshots for wall additions &amp; pulls (threshold &ge; 4 oz)...</td></tr>`;

    // Live Aggressor Tape
    const rawTape = d.tape || [];
    const tape = state.bmWhalesOnly ? rawTape.filter((t) => t.is_whale) : rawTape;
    $("bm-tape-count").textContent = `${ts.trade_count || 0} real prints`;
    $("bm-tape-body").innerHTML = tape.map((t) => `
      <tr style="${t.is_whale ? "background:rgba(212,175,99,0.10);" : ""}">
        <td class="mono dim">${t.time_utc}</td>
        <td><span class="badge ${t.side === "BUY" ? "b-pos" : "b-neg"}">${t.side}${t.is_whale ? " ★" : ""}</span></td>
        <td class="mono">${fmt(t.price, 2, "$")}</td>
        <td class="mono gold">${fmt(t.size_oz, 3)}</td>
        <td class="mono">${fmt(t.notional_usd, 0, "$")}</td>
      </tr>
    `).join("") || `<tr><td colspan="5" class="muted">Live tick tape requires network connection to L2 venue.</td></tr>`;

    drawBookmapCanvas(d);
    drawCvdCanvas(d);
  }

  function drawBookmapCanvas(d) {
    const canvas = $("bm-canvas");
    if (!canvas) return;
    const rect = canvas.parentElement.getBoundingClientRect();
    const W = Math.max(Math.floor(rect.width), 500);
    const H = Math.max(Math.floor(rect.height), 360);
    canvas.width = W;
    canvas.height = H;
    const ctx = canvas.getContext("2d");
    ctx.fillStyle = getChartTheme().canvasBg;
    ctx.fillRect(0, 0, W, H);

    const padR = 72;
    const padB = 24;
    const padT = 14;
    const plotW = W - padR;
    const plotH = H - padT - padB;

    const hist = d.bookmap_history || [];
    const vp = d.volume_profile || {};
    const fpLevels = vp.levels || [];

    // Determine price range from live L2 history or candle volume profile
    const prices = [];
    hist.forEach((s) => {
      if (s.mid) prices.push(s.mid);
      Object.keys(s.heat || {}).forEach((k) => prices.push(Number(k)));
    });
    if (!prices.length) {
      fpLevels.forEach((l) => prices.push(l.price));
    }
    if (!prices.length) {
      ctx.fillStyle = getChartTheme().text;
      ctx.font = "12px JetBrains Mono, monospace";
      ctx.fillText("Waiting for verified L2 depth or candle volume profile...", 24, H / 2);
      return;
    }

    let pMin = Math.min(...prices);
    let pMax = Math.max(...prices);
    if (pMax - pMin < 2.0) { pMin -= 2.0; pMax += 2.0; }
    const yOf = (p) => padT + ((pMax - p) / (pMax - pMin)) * plotH;
    state.bmPlotMeta = { pMin, pMax, padT, plotH, plotW, hist };

    // Subtle price grid + Y-axis labels
    ctx.strokeStyle = "rgba(58,48,35,0.55)";
    ctx.fillStyle = getChartTheme().text;
    ctx.font = "10px JetBrains Mono, monospace";
    const gridSteps = 8;
    for (let i = 0; i <= gridSteps; i++) {
      const p = pMin + ((pMax - pMin) * i) / gridSteps;
      const y = yOf(p);
      ctx.beginPath(); ctx.moveTo(0, y); ctx.lineTo(plotW, y); ctx.stroke();
      ctx.fillText("$" + p.toFixed(2), plotW + 6, y + 3);
    }

    // Draw Bookmap Heatmap cells (if L2 history available)
    if (hist.length > 0) {
      let maxQ = 1e-6;
      hist.forEach((s) => Object.values(s.heat || {}).forEach((q) => { if (q > maxQ) maxQ = q; }));
      const colW = Math.max(plotW / Math.max(hist.length, 16), 8);
      const bucketPxH = Math.max((Number(d.bucket_size || 1.0) / (pMax - pMin)) * plotH, 4);

      hist.forEach((snap, idx) => {
        const x = plotW - (hist.length - idx) * colW;
        Object.entries(snap.heat || {}).forEach(([pStr, q]) => {
          const inten = Math.min(1, Math.pow(q / maxQ, 0.55));
          const y = yOf(Number(pStr)) - bucketPxH / 2;
          // Smoked Obsidian -> Burnished Brass -> Molten Gold -> Ivory thermal scale
          const r = Math.round(48 + 205 * inten);
          const g = Math.round(36 + 178 * inten);
          const b = Math.round(18 + 110 * Math.pow(inten, 2.1));
          ctx.fillStyle = `rgba(${r},${g},${b},${0.20 + 0.78 * inten})`;
          ctx.fillRect(x, y, colW + 0.5, bucketPxH);
        });
      });

      // Draw Live Mid Price Trace + Aggressive Trade Bubbles
      ctx.strokeStyle = getChartTheme().line;
      ctx.lineWidth = 2;
      ctx.beginPath();
      hist.forEach((snap, idx) => {
        const x = plotW - (hist.length - idx - 0.5) * colW;
        const y = yOf(snap.mid);
        if (idx === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
      });
      ctx.stroke();

      hist.forEach((snap, idx) => {
        const x = plotW - (hist.length - idx - 0.5) * colW;
        const y = yOf(snap.mid);
        if (snap.buy_bubble > 0) {
          const rad = Math.min(20, 4 + Math.sqrt(snap.buy_bubble) * 3.5);
          ctx.fillStyle = "rgba(46,194,130,0.45)";
          ctx.strokeStyle = "#2ec282";
          ctx.lineWidth = 1.5;
          ctx.beginPath(); ctx.arc(x, y - 3, rad, 0, Math.PI * 2); ctx.fill(); ctx.stroke();
        }
        if (snap.sell_bubble > 0) {
          const rad = Math.min(20, 4 + Math.sqrt(snap.sell_bubble) * 3.5);
          ctx.fillStyle = "rgba(217,76,72,0.45)";
          ctx.strokeStyle = "#d94c48";
          ctx.lineWidth = 1.5;
          ctx.beginPath(); ctx.arc(x, y + 3, rad, 0, Math.PI * 2); ctx.fill(); ctx.stroke();
        }
      });

      // X-axis timestamps
      ctx.fillStyle = "#6e675b";
      const stepLbl = Math.max(1, Math.floor(hist.length / 5));
      for (let i = 0; i < hist.length; i += stepLbl) {
        const x = plotW - (hist.length - i - 0.5) * colW;
        ctx.fillText(hist[i].t, Math.max(4, x - 20), H - 7);
      }
    } else if (fpLevels.length > 0) {
      // Offline L2 fallback: draw horizontal Volume Profile histogram from verified OHLCV candles
      const maxV = Math.max(...fpLevels.map((l) => l.total_vol), 1);
      const barH = Math.max(plotH / Math.max(fpLevels.length, 12) - 2, 4);
      fpLevels.forEach((lv) => {
        const y = yOf(lv.price) - barH / 2;
        const bw = (lv.buy_vol / maxV) * (plotW * 0.65);
        const sw = (lv.sell_vol / maxV) * (plotW * 0.65);
        ctx.fillStyle = "rgba(46,194,130,0.45)";
        ctx.fillRect(8, y, bw, barH);
        ctx.fillStyle = "rgba(217,76,72,0.45)";
        ctx.fillRect(8 + bw, y, sw, barH);
      });
      ctx.fillStyle = "#d4af63";
      ctx.font = "11px JetBrains Mono, monospace";
      ctx.fillText("VERIFIED CANDLE VOLUME PROFILE (LIVE L2 HEATMAP ACTIVATES ONLINE)", 16, 26);
    }

    // Overlay POC / VAH / VAL dashed reference lines
    const drawRef = (px, color, lbl) => {
      if (!px || px < pMin || px > pMax) return;
      const y = yOf(px);
      ctx.save();
      ctx.setLineDash([5, 4]);
      ctx.strokeStyle = color;
      ctx.lineWidth = 1.2;
      ctx.beginPath(); ctx.moveTo(0, y); ctx.lineTo(plotW, y); ctx.stroke();
      ctx.fillStyle = color;
      ctx.font = "10px JetBrains Mono, monospace";
      ctx.fillText(`${lbl} $${px.toFixed(2)}`, 8, y - 4);
      ctx.restore();
    };
    drawRef(vp.poc, "#f0ce84", "POC");
    drawRef(vp.vah, "#2ec282", "VAH");
    drawRef(vp.val, "#d94c48", "VAL");
  }

  
  window.__domToTicket = (price) => {
    $("ord-type").value = "LIMIT";
    $("ord-entry").value = Number(price).toFixed(2);
    $("ord-note").value = `DOM Level Entry @ $${Number(price).toFixed(2)}`;
    updateOrderTicketPreview();
    document.querySelector('[data-tab="t1"]').click();
    toast(`Prefilled Limit Entry @ $${Number(price).toFixed(2)} from DOM Ladder.`);
  };

  function drawCvdCanvas(d) {
    const canvas = $("bm-cvd-canvas");
    if (!canvas) return;
    const rect = canvas.parentElement.getBoundingClientRect();
    const W = Math.max(Math.floor(rect.width), 480);
    const H = Math.max(Math.floor(rect.height), 100);
    canvas.width = W;
    canvas.height = H;
    const ctx = canvas.getContext("2d");
    ctx.fillStyle = getChartTheme().canvasBg;
    ctx.fillRect(0, 0, W, H);

    const series = d.cvd_series || [];
    if (series.length < 2) {
      ctx.fillStyle = "#6e675b";
      ctx.font = "10.5px JetBrains Mono, monospace";
      ctx.fillText("Accumulating live CVD & bar delta ticks...", 14, H / 2);
      return;
    }
    const padL = 10, padR = 68, padT = 10, padB = 14;
    const pW = W - padL - padR;
    const pH = H - padT - padB;
    const vals = series.map((s) => Number(s.cvd || 0));
    let mn = Math.min(...vals, 0), mx = Math.max(...vals, 0);
    if (mx - mn < 1) { mn -= 1; mx += 1; }
    const yOf = (v) => padT + ((mx - v) / (mx - mn)) * pH;
    const xOf = (i) => padL + (i / (series.length - 1)) * pW;

    // Zero line
    const y0 = yOf(0);
    ctx.strokeStyle = "rgba(163,155,139,0.28)";
    ctx.setLineDash([4, 3]);
    ctx.beginPath(); ctx.moveTo(padL, y0); ctx.lineTo(padL + pW, y0); ctx.stroke();
    ctx.setLineDash([]);

    // Bar Delta Histogram
    const maxD = Math.max(...series.map((s) => Math.abs(Number(s.delta || 0))), 0.1);
    const bw = Math.max(pW / series.length - 2, 2);
    series.forEach((s, i) => {
      const dl = Number(s.delta || 0);
      const bh = (Math.abs(dl) / maxD) * (pH * 0.42);
      ctx.fillStyle = dl >= 0 ? "rgba(46,194,130,0.45)" : "rgba(217,76,72,0.45)";
      ctx.fillRect(xOf(i) - bw / 2, dl >= 0 ? y0 - bh : y0, bw, bh);
    });

    // CVD Line
    const lastV = vals[vals.length - 1];
    ctx.strokeStyle = lastV >= 0 ? "#2ec282" : "#d94c48";
    ctx.lineWidth = 1.8;
    ctx.beginPath();
    vals.forEach((v, i) => {
      const x = xOf(i), y = yOf(v);
      if (i === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
    });
    ctx.stroke();

    ctx.fillStyle = "#f0ce84";
    ctx.font = "10px JetBrains Mono, monospace";
    ctx.fillText(`CVD ${lastV >= 0 ? "+" : ""}${lastV.toFixed(1)}`, padL + pW + 6, yOf(lastV) + 3);
  }

  // ================= TAB 13: DEV & FEED TELEMETRY =================
  async function syncDevTelemetry() {
    try {
      const res = await fetch("/api/dev/telemetry");
      const d = await res.json();
      $("dev-consensus").textContent = d.consensus_mid ? fmt(d.consensus_mid, 2, "$") : "OFFLINE";
      $("dev-online-cnt").textContent = `${d.online_venues}/${d.total_venues} venues online`;
      const mt = d.exness_mt5 || {};
      $("dev-mt5-state").textContent = mt.connected ? "CONNECTED" : (mt.mt5_installed ? "READY (OPEN MT5)" : "NOT INSTALLED");
      $("dev-mt5-state").className = `kpi-val ${mt.connected ? "pos" : "gold"}`;
      $("dev-mt5-sub").textContent = mt.connected ? `${mt.symbol} @ ${mt.server}` : (mt.error || "Windows: pip install MetaTrader5");
      $("dev-cache-cnt").textContent = `${d.cache_entries ?? 0} keys`;
      $("dev-uptime").textContent = `${Math.floor((d.uptime_sec || 0) / 60)}m ${Math.floor((d.uptime_sec || 0) % 60)}s`;

      $("dev-venues-body").innerHTML = (d.venues || []).map((v) => `
        <tr>
          <td><strong>${v.venue}</strong></td>
          <td><span class="badge ${v.status === "ONLINE" ? "b-pos" : "b-neg"}">${v.status}</span></td>
          <td class="mono">${v.bid ? fmt(v.bid, 2, "$") : "--"}</td>
          <td class="mono">${v.ask ? fmt(v.ask, 2, "$") : "--"}</td>
          <td class="mono gold">${v.mid ? fmt(v.mid, 2, "$") : "--"}</td>
          <td class="mono">${v.spread !== null && v.spread !== undefined ? "$" + Number(v.spread).toFixed(2) : "--"}</td>
          <td class="mono ${v.basis_vs_consensus !== null && Math.abs(v.basis_vs_consensus) > 5 ? "neg" : "pos"}">${v.basis_vs_consensus !== null ? (v.basis_vs_consensus >= 0 ? "+" : "") + "$" + v.basis_vs_consensus.toFixed(2) : "--"}</td>
          <td class="mono">${v.latency_ms} ms</td>
          <td class="dim" style="font-size:10.5px;">${v.error || v.source}</td>
        </tr>
      `).join("");

      $("dev-diag-box").textContent = JSON.stringify({
        timestamp_utc: d.timestamp_utc,
        exness_mt5: d.exness_mt5,
        providers: d.providers,
        cache_keys: d.cache_keys,
        settings: d.settings,
      }, null, 2);
    } catch (err) {
      toast(`Telemetry error: ${err.message}`);
    }
  }

  // ================= TAB 14: TRADE JOURNAL & ANALYTICS =================
  async function syncJournal() {
    try {
      const res = await fetch("/api/journal");
      const d = await res.json();
      state.journalData = d;
      const s = d.stats || {};
      $("jr-net-pnl").textContent = `${s.net_realized_pnl >= 0 ? "+" : ""}${fmt(s.net_realized_pnl, 2, "$")}`;
      $("jr-net-pnl").className = `kpi-val mono ${s.net_realized_pnl >= 0 ? "pos" : "neg"}`;
      $("jr-closed-cnt").textContent = `${s.total_closed || 0} closed trades`;
      $("jr-wr").textContent = `${s.win_rate_pct || 0}%`;
      $("jr-pf").textContent = `Profit Factor: ${s.profit_factor || 0}`;
      $("jr-exp").textContent = `${s.expectancy_usd >= 0 ? "+" : ""}${fmt(s.expectancy_usd, 2, "$")}`;
      $("jr-avg-wl").textContent = `Avg W/L: $${s.avg_win_usd || 0} / $${s.avg_loss_usd || 0}`;
      $("jr-bw").textContent = `${fmt(s.best_trade_usd, 0, "$")} / ${fmt(s.worst_trade_usd, 0, "$")}`;
      $("jr-ls").textContent = `L: ${fmt(s.long_pnl, 0, "$")} | S: ${fmt(s.short_pnl, 0, "$")}`;
      $("jr-ls-cnt").textContent = `${s.long_count || 0} Long / ${s.short_count || 0} Short`;

      const trades = d.closed_trades || [];
      $("jr-trades-body").innerHTML = trades.length
        ? trades.map((t) => `
          <tr>
            <td class="mono">${t.id}</td>
            <td><span class="badge ${t.side === "BUY" ? "b-pos" : "b-neg"}">${t.side}</span></td>
            <td class="mono">${fmt(t.lots, 2)}</td>
            <td class="mono">${fmt(t.entry_price, 2, "$")}</td>
            <td class="mono">${fmt(t.exit_price, 2, "$")}</td>
            <td class="mono ${t.realized_pnl >= 0 ? "pos" : "neg"}">${t.realized_pnl >= 0 ? "+" : ""}${fmt(t.realized_pnl, 2, "$")}</td>
            <td class="mono dim">${t.opened_utc || "--"}</td>
            <td>${t.rationale || "—"}</td>
          </tr>
        `).join("")
        : `<tr><td colspan="8" class="muted">No closed paper trades yet. Execute and close trades in Tab 01 to populate analytics.</td></tr>`;

      drawJournalEquity(d.equity_curve || []);
    } catch (err) {
      toast(`Journal sync error: ${err.message}`);
    }
  }

  function drawJournalEquity(pts) {
    const canvas = $("jr-eq-canvas");
    if (!canvas) return;
    const rect = canvas.parentElement.getBoundingClientRect();
    const W = Math.max(Math.floor(rect.width), 500);
    const H = Math.max(Math.floor(rect.height), 190);
    canvas.width = W;
    canvas.height = H;
    const ctx = canvas.getContext("2d");
    ctx.fillStyle = getChartTheme().canvasBg;
    ctx.fillRect(0, 0, W, H);
    if (pts.length < 2) {
      ctx.fillStyle = getChartTheme().text;
      ctx.font = "11.5px JetBrains Mono, monospace";
      ctx.fillText("Close at least 1 paper trade in Tab 01 to plot your live equity curve.", 20, H / 2);
      return;
    }
    const padL = 14, padR = 82, padT = 16, padB = 22;
    const pW = W - padL - padR, pH = H - padT - padB;
    const vals = pts.map((p) => Number(p.equity));
    let mn = Math.min(...vals), mx = Math.max(...vals);
    if (mx - mn < 50) { mn -= 50; mx += 50; }
    const xOf = (i) => padL + (i / (pts.length - 1)) * pW;
    const yOf = (v) => padT + ((mx - v) / (mx - mn)) * pH;

    ctx.strokeStyle = "rgba(68,59,44,0.35)";
    for (let i = 0; i <= 4; i++) {
      const v = mn + ((mx - mn) * i) / 4;
      const y = yOf(v);
      ctx.beginPath(); ctx.moveTo(padL, y); ctx.lineTo(padL + pW, y); ctx.stroke();
      ctx.fillStyle = getChartTheme().text;
      ctx.font = "10px JetBrains Mono, monospace";
      ctx.fillText("$" + v.toFixed(0), padL + pW + 6, y + 3);
    }

    ctx.strokeStyle = getChartTheme().line;
    ctx.lineWidth = 2;
    ctx.beginPath();
    vals.forEach((v, i) => {
      if (i === 0) ctx.moveTo(xOf(i), yOf(v)); else ctx.lineTo(xOf(i), yOf(v));
    });
    ctx.stroke();
  }



  // ================= RULEBOOK, QUICK DOCK & SELF-TRAINING AI RENDERERS =================
  let _rbFormHydrated = false;

  function renderRulebookAndLearning(data) {
    if (!data) return;
    const m = data.mt5 || {};
    const at = data.autotrade || {};
    const rb = data.rulebook || null;
    const sl = data.learning || null;

    // 1. Top Easy-Access Quick Command Dock
    const dMt5 = $("dock-mt5-pill");
    if (dMt5) {
      dMt5.textContent = m.connected ? `MT5: ${m.symbol || "XAU"} (${m.trade_mode || "DEMO"})` : "MT5: OFF";
      dMt5.className = `badge ${m.connected ? "b-green" : "b-dim"}`;
    }
    const dBot = $("dock-bot-pill");
    const dArm = $("btn-dock-arm");
    if (dBot) {
      dBot.textContent = at.enabled ? `BOT: ARMED (${at.timeframe || "M15"})` : "BOT: OFF";
      dBot.className = `badge ${at.enabled ? "b-green" : "b-gold"}`;
    }
    if (dArm) {
      dArm.textContent = at.enabled ? "DISARM BOT" : "ARM BOT";
      dArm.className = `btn btn-sm ${at.enabled ? "btn-crimson" : "btn-buy"}`;
    }

    if (rb && rb.compliance && rb.compliance.metrics) {
      const cm = rb.compliance.metrics;
      const rules = rb.rules || {};
      const dDd = $("dock-dd-pill");
      if (dDd) {
        dDd.textContent = `DAILY DD: ${Number(cm.daily_loss_pct || 0).toFixed(2)}%/${Number(cm.max_daily_loss_pct || 3).toFixed(1)}%`;
        dDd.className = `badge ${cm.daily_limit_utilization_pct >= 75 ? "b-red" : "b-dim"}`;
      }
      const dOv = $("dock-ov-pill");
      if (dOv) {
        dOv.textContent = `MAX DD: ${Number(cm.overall_dd_pct || 0).toFixed(2)}%/${Number(cm.max_overall_loss_pct || 8).toFixed(1)}%`;
        dOv.className = `badge ${cm.overall_limit_utilization_pct >= 75 ? "b-red" : "b-dim"}`;
      }
      const dCons = $("dock-cons-pill");
      if (dCons) {
        dCons.textContent = `CONSISTENCY: ${cm.consistency_status || "--"}`;
        dCons.className = `badge ${cm.consistency_status === "LOCKED" ? "b-red" : (cm.consistency_status === "PASS" ? "b-green" : "b-dim")}`;
      }

      // Rulebook Panel Badges & Gauges
      if ($("rb-profile-badge")) $("rb-profile-badge").textContent = (rules.profile_name || "CUSTOM RULEBOOK").toUpperCase();
      if ($("rb-status-badge")) {
        const ok = !!rb.compliance.allowed;
        $("rb-status-badge").textContent = ok ? "COMPLIANCE: PASS" : (rb.compliance.hard_breach ? "HARD BREACH LOCKED" : "GUARD ACTIVE");
        $("rb-status-badge").className = `badge ${ok ? "b-green" : "b-red"}`;
      }
      if ($("rb-m-daily")) $("rb-m-daily").textContent = `${Number(cm.daily_loss_pct || 0).toFixed(2)}% / ${Number(cm.max_daily_loss_pct || 3).toFixed(2)}%`;
      if ($("rb-m-daily-sub")) $("rb-m-daily-sub").textContent = `Daily P&L: ${cm.daily_pnl_usd >= 0 ? "+" : ""}$${Number(cm.daily_pnl_usd || 0).toFixed(2)} | Cap -$${Number(cm.max_daily_loss_usd || 0).toFixed(0)}`;
      if ($("rb-m-overall")) $("rb-m-overall").textContent = `${Number(cm.overall_dd_pct || 0).toFixed(2)}% / ${Number(cm.max_overall_loss_pct || 8).toFixed(2)}%`;
      if ($("rb-m-overall-sub")) $("rb-m-overall-sub").textContent = `${cm.drawdown_mode || "TRAILING"} | HWM $${Number(cm.high_water_mark_equity || 0).toFixed(0)}`;
      if ($("rb-m-cons")) $("rb-m-cons").textContent = `${Number(cm.consistency_best_day_share_pct || 0).toFixed(1)}% / ${Number(cm.consistency_cap_pct || 30).toFixed(0)}%`;
      if ($("rb-m-cons-sub")) $("rb-m-cons-sub").textContent = `Status: ${cm.consistency_status} | Profit Days: ${cm.profitable_days || 0}`;
      if ($("rb-m-streak")) $("rb-m-streak").textContent = `${cm.consecutive_losses || 0} / ${cm.max_consecutive_losses || 3} Losses`;
      if ($("rb-m-session-sub")) $("rb-m-session-sub").textContent = `Active: ${cm.primary_session || "--"} (${cm.session_allowed ? "ALLOWED" : "BLOCKED"})`;

      const vBox = $("rb-violations-box");
      if (vBox) {
        const vList = rb.compliance.violations || [];
        const wList = rb.compliance.warnings || [];
        if (vList.length) {
          vBox.innerHTML = vList.map((v) => `<div style="color:var(--crimson);font-weight:600;">[BLOCK] ${esc(v)}</div>`).join("");
        } else if (wList.length) {
          vBox.innerHTML = wList.map((w) => `<div style="color:var(--gold);">[WARN] ${esc(w)}</div>`).join("");
        } else {
          vBox.innerHTML = `<span style="color:var(--emerald);font-weight:600;">All institutional rules CLEAR. Multi-Trade (${rules.max_open_positions || 3} max) &amp; Auto-Repair ACTIVE.</span>`;
        }
      }

      // Hydrate editable form inputs on first load or explicit update
      if (!_rbFormHydrated || data._forceRuleHydrate) {
        _rbFormHydrated = true;
        if ($("rb-daily-pct")) $("rb-daily-pct").value = rules.max_daily_loss_pct ?? 3.0;
        if ($("rb-daily-usd")) $("rb-daily-usd").value = rules.max_daily_loss_usd ?? 0;
        if ($("rb-overall-pct")) $("rb-overall-pct").value = rules.max_overall_loss_pct ?? 8.0;
        if ($("rb-dd-mode")) $("rb-dd-mode").value = rules.drawdown_mode || "TRAILING_EQUITY";
        if ($("rb-cons-pct")) $("rb-cons-pct").value = rules.max_single_day_profit_share_pct ?? 30;
        if ($("rb-profit-cap")) $("rb-profit-cap").value = rules.daily_profit_target_pct ?? 2.5;
        if ($("rb-rk-pct")) $("rb-rk-pct").value = rules.max_risk_per_trade_pct ?? 1.0;
        if ($("rb-max-pos")) $("rb-max-pos").value = rules.max_open_positions ?? 3;
        if ($("rb-total-risk")) $("rb-total-risk").value = rules.max_total_open_risk_pct ?? 2.5;
        if ($("rb-pyramid-atr")) $("rb-pyramid-atr").value = rules.min_pyramid_spacing_atr ?? 0.4;
        if ($("rb-consec")) $("rb-consec").value = rules.max_consecutive_losses ?? 3;
        if ($("rb-spread")) $("rb-spread").value = rules.max_spread_usd ?? 0.55;
        if ($("rb-cons-on")) $("rb-cons-on").checked = !!rules.consistency_rule_enabled;
        if ($("rb-repair-on")) $("rb-repair-on").checked = rules.auto_repair_enabled !== false;
        if ($("rb-flip-cut")) $("rb-flip-cut").checked = rules.regime_flip_cut_enabled !== false;
        if ($("rb-recovery-on")) $("rb-recovery-on").checked = rules.recovery_scale_in_enabled !== false;
        if ($("rb-trail-on")) $("rb-trail-on").checked = rules.trailing_stop_enabled !== false;
        if ($("rb-news-on")) $("rb-news-on").checked = rules.news_blackout_enabled !== false;
        if ($("rb-fri-on")) $("rb-fri-on").checked = rules.friday_flatten_enabled !== false;
        if ($("rb-selftrain-on")) $("rb-selftrain-on").checked = rules.self_training_enabled !== false;
      }
    }

    // 2. Self-Training AI Brain Panel
    if (sl) {
      if ($("dock-gen-pill")) $("dock-gen-pill").textContent = `AI GEN #${sl.generation || 1}`;
      if ($("sl-gen-badge")) $("sl-gen-badge").textContent = `GEN #${sl.generation || 1}`;
      if ($("sl-exp-badge")) $("sl-exp-badge").textContent = `${sl.total_experiences || 0} EXPERIENCES`;
      if ($("sl-k-exp")) $("sl-k-exp").textContent = `${sl.total_experiences || 0} Trades`;
      if ($("sl-k-exp-sub")) $("sl-k-exp-sub").textContent = `MT5 Live: ${sl.live_mt5_experiences || 0} | WFO: ${sl.wfo_bootstrap_experiences || 0}`;
      if ($("sl-k-wr")) $("sl-k-wr").textContent = `${Number(sl.win_rate_pct || 0).toFixed(1)}% | PF ${Number(sl.profit_factor || 0).toFixed(2)}`;
      if ($("sl-k-wr-sub")) $("sl-k-wr-sub").textContent = `Expectancy: ${sl.expectancy_r >= 0 ? "+" : ""}${Number(sl.expectancy_r || 0).toFixed(2)}R | Sharpe ${Number(sl.sharpe_r || 0).toFixed(2)}`;
      const ppo = sl.ppo_policy || {};
      if ($("sl-k-ppo")) $("sl-k-ppo").textContent = `SL ${Number(ppo.sl_atr_mult || 1.25).toFixed(2)}x | TP ${Number(ppo.tp_atr_mult || 2.25).toFixed(2)}x`;
      if ($("sl-k-ppo-sub")) $("sl-k-ppo-sub").textContent = `Kelly Risk Scale: ${Number(ppo.risk_scale || 1.0).toFixed(2)}x`;
      const lw = sl.layer_weights || {};
      if ($("sl-k-weights")) {
        $("sl-k-weights").innerHTML = `Regime ${Math.round((lw.regime_trend || 0.28) * 100)}% | Macro ${Math.round((lw.macro_sentiment || 0.22) * 100)}%<br/>ML/MTF ${Math.round((lw.ml_tabular_mtf || 0.30) * 100)}% | SMC ${Math.round((lw.microstructure_smc || 0.20) * 100)}%`;
      }
      if ($("sl-last-note") && sl.last_update_note) $("sl-last-note").textContent = sl.last_update_note;

      const matBody = $("sl-matrix-body");
      if (matBody) {
        const cells = sl.regime_session_cells || [];
        if (!cells.length) {
          matBody.innerHTML = `<tr><td colspan="6" class="muted">No regime-session cells learned yet. Click SELF-TRAIN NOW or complete live MT5 trades.</td></tr>`;
        } else {
          matBody.innerHTML = cells.map((c) => `
            <tr>
              <td class="mono">${esc(c.regime)} × ${esc(c.session)}</td>
              <td class="mono">${c.trades}</td>
              <td class="mono">${Number(c.win_rate_pct || 0).toFixed(1)}%</td>
              <td class="mono" style="color:${c.expectancy_r >= 0 ? "var(--emerald)" : "var(--crimson)"};">${c.expectancy_r >= 0 ? "+" : ""}${Number(c.expectancy_r || 0).toFixed(2)}R</td>
              <td class="mono">${c.confidence_delta >= 0 ? "+" : ""}${Number(c.confidence_delta || 0).toFixed(1)}%</td>
              <td><span class="badge ${c.blocked ? "b-red" : "b-green"}">${c.blocked ? "BLOCKED" : "ACTIVE"}</span></td>
            </tr>`).join("");
        }
      }

      const logBody = $("sl-log-body");
      if (logBody) {
        const repairs = (at.repair_log || []).map((r) => ({
          ts: r.timestamp_utc || "",
          tag: `REPAIR: ${r.type}`,
          out: "FIXED",
          detail: r.detail || "",
          good: true,
        }));
        const learns = (sl.history_log || []).map((h) => ({
          ts: h.timestamp_utc || "",
          tag: `GEN #${h.generation} (${h.source})`,
          out: `${h.r_multiple >= 0 ? "+" : ""}${Number(h.r_multiple || 0).toFixed(2)}R`,
          detail: h.note || "",
          good: Number(h.r_multiple || 0) >= 0,
        }));
        const merged = [...repairs, ...learns].sort((a, b) => (b.ts || "").localeCompare(a.ts || "")).slice(0, 14);
        if (!merged.length) {
          logBody.innerHTML = `<tr><td colspan="4" class="muted">Online learning &amp; autonomous trade-repair events will stream here live.</td></tr>`;
        } else {
          logBody.innerHTML = merged.map((row) => `
            <tr>
              <td class="mono">${esc((row.ts || "").slice(11, 19))}</td>
              <td class="mono">${esc(row.tag)}</td>
              <td><span class="badge ${row.good ? "b-green" : "b-red"}">${esc(row.out)}</span></td>
              <td class="mono" style="font-size:11px;">${esc(row.detail)}</td>
            </tr>`).join("");
        }
      }
    }
  }

  // ================= METATRADER 5 (MT5) & 4-LAYER AUTO-TRADE DESK =================
  let _atEnabled = false;

  function renderMT5AndAutoTrade(data) {
    if (!data) return;
    renderRulebookAndLearning(data);
    const m = data.mt5 || {};
    const at = data.autotrade || {};
    const pos = data.positions || [];

    const connBadge = $("mt5-conn-badge");
    if (connBadge) {
      if (m.connected) {
        connBadge.textContent = `MT5 ${m.trade_mode || "DEMO"} ONLINE`;
        connBadge.className = "badge b-pos";
      } else {
        connBadge.textContent = "MT5 DISCONNECTED";
        connBadge.className = "badge b-dim";
      }
    }

    const algoBadge = $("mt5-algo-badge");
    if (algoBadge) {
      if (!m.connected) {
        algoBadge.textContent = "ALGO: --";
        algoBadge.className = "badge b-dim";
      } else if (m.trade_allowed) {
        algoBadge.textContent = "ALGO TRADING: ON";
        algoBadge.className = "badge b-pos";
      } else {
        algoBadge.textContent = "ALGO TRADING: OFF IN MT5";
        algoBadge.className = "badge b-neg";
      }
    }

    const acctMeta = $("mt5-acct-meta");
    if (acctMeta) {
      const eq = m.account?.equity != null ? fmt(m.account.equity, 2, "$") : "--";
      const tradableTag = m.symbol_tradable === false ? " [READ-ONLY SYMBOL!]" : " [TRADABLE]";
      const errTag = m.error ? ` | Last Err: ${m.error}` : "";
      acctMeta.textContent = m.connected
        ? `Login #${m.account_login || "--"} @ ${m.server || "MT5"} | Equity: ${eq} | ${m.symbol || "XAUUSD"}${tradableTag}${errTag}`
        : (m.error ? `Status: ${m.error}` : "Account: -- | Equity: -- | Symbol: --");
    }

    const posBody = $("mt5-positions-body");
    if (posBody) {
      if (!pos.length) {
        posBody.innerHTML = `<tr><td colspan="7" class="muted">${m.connected ? "No open MT5 positions." : "Attach MetaTrader 5 to stream live MT5 positions."}</td></tr>`;
      } else {
        posBody.innerHTML = pos.map((p) => `
          <tr>
            <td class="mono">#${p.ticket}</td>
            <td><span class="badge ${p.side === "BUY" ? "b-pos" : "b-neg"}">${p.side}</span></td>
            <td class="mono">${fmt(p.lots, 2)}</td>
            <td class="mono">${fmt(p.entry_price, 2, "$")}</td>
            <td class="mono">${p.sl ? fmt(p.sl, 2) : "—"} / ${p.tp ? fmt(p.tp, 2) : "—"}</td>
            <td class="mono ${p.unrealized_pnl >= 0 ? "pos" : "neg"}">${p.unrealized_pnl >= 0 ? "+" : ""}${fmt(p.unrealized_pnl, 2, "$")}</td>
            <td><button class="btn btn-sm btn-sell" onclick="window.__closeMt5Pos(${p.ticket})">Close</button></td>
          </tr>
        `).join("");
      }
    }

    _atEnabled = Boolean(at.enabled);
    const armBadge = $("at-armed-badge");
    const toggleBtn = $("btn-at-toggle");
    if (armBadge) {
      armBadge.textContent = _atEnabled ? `AUTO-TRADE: ARMED (${at.execution_target})` : "AUTO-TRADE: OFF";
      armBadge.className = `badge ${_atEnabled ? "b-pos" : "b-gold"}`;
    }
    if (toggleBtn) {
      toggleBtn.textContent = _atEnabled ? "DISARM MT5 AUTO-TRADE" : "ARM MT5 AUTO-TRADE";
      toggleBtn.className = `btn btn-sm ${_atEnabled ? "btn-crimson" : "btn-buy"}`;
    }
    if ($("at-last-decision")) {
      $("at-last-decision").textContent = `Last Evaluation (${at.last_eval_utc || "--"}): ${at.last_decision || "IDLE"} | Daily Trades: ${at.daily_trade_count || 0}/${at.max_daily_trades || 6}`;
    }

    const logBody = $("at-log-body");
    const logs = at.decision_log || [];
    if (logBody) {
      logBody.innerHTML = logs.length
        ? logs.slice(0, 12).map((l) => `
          <tr>
            <td class="mono dim">${(l.timestamp_utc || "").slice(11, 19)}</td>
            <td><span class="badge ${String(l.action || "").startsWith("EXECUTED") || l.action === "BREAKEVEN_LOCK" ? "b-pos" : (String(l.action || "").includes("ERROR") || String(l.action || "").includes("BLOCKED") ? "b-neg" : "b-dim")}">${l.action}</span></td>
            <td class="mono">${l.target || "--"}</td>
            <td>${l.detail || ""}</td>
          </tr>
        `).join("")
        : `<tr><td colspan="4" class="muted">No auto-trade evaluations yet. Click EVALUATE NOW or ARM MT5 AUTO-TRADE.</td></tr>`;
    }
  }

  async function syncMT5() {
    try {
      const r = await fetch("/api/mt5/status");
      if (!r.ok) return;
      const d = await r.json();
      renderMT5AndAutoTrade(d);
    } catch (_) {}
  }

  window.__closeMt5Pos = async (ticket) => {
    const r = await fetch(`/api/mt5/close/${ticket}`, { method: "POST" });
    const d = await r.json();
    if (!r.ok) return toast(d.error || "Failed to close MT5 position.");
    toast(`Closed MT5 Ticket #${ticket}`);
    syncMT5();
  };

  // ================= WORKSPACE SYNC & WEBSOCKET =================
  async function syncWorkspace(tf = state.timeframe) {
    state.timeframe = tf;
    try {
      const res = await fetch(`/api/workspace?timeframe=${encodeURIComponent(tf)}`);
      if (!res.ok) {
        const errTxt = await res.text();
        throw new Error(`HTTP ${res.status}: ${errTxt.slice(0, 120)}`);
      }
      const ws = await res.json();
      state.workspace = ws;
      renderQuoteAndSessions(ws.quote, ws.sessions);
      renderPaperAccount(ws.paper_account);
      renderCharts(ws.series, ws.technical, ws.smc);
      renderIntelligence(ws.intelligence);
      renderSignals(ws.signals);
      renderWorkflow(ws.workflow);
      renderTechnicals(ws.technical);
      renderFundamentals(ws.fundamentals);
      renderSMC(ws.smc);
      renderQuantLab(ws.quant_lab);
      renderCopilotContext(ws);

      if (ws.quote?.mid && !$("rk-entry").dataset.edited) {
        $("rk-entry").value = ws.quote.mid.toFixed(2);
        const atr = ws.technical?.summary?.atr_14 || 12;
        $("rk-sl").value = (ws.quote.mid - atr * 1.5).toFixed(2);
        $("rk-tp").value = (ws.quote.mid + atr * 3.0).toFixed(2);
      }
    } catch (err) {
      toast(`Workspace sync error: ${err.message}`);
    }
  }

  function connectWebSocket() {
    const proto = location.protocol === "https:" ? "wss:" : "ws:";
    const ws = new WebSocket(`${proto}//${location.host}/ws/xauusd`);
    state.ws = ws;
    ws.onopen = () => { state.wsRetryMs = 2000; };
    ws.onmessage = (ev) => {
      try {
        const msg = JSON.parse(ev.data);
        if (msg.type === "tick") {
          renderQuoteAndSessions(msg.quote, msg.sessions);
          updateLiveCandleFromTick(msg.quote);
          if (msg.paper_summary) {
            $("t1-equity").textContent = fmt(msg.paper_summary.equity, 2, "$");
          }
          if (msg.triggered_alerts && msg.triggered_alerts.length) {
            msg.triggered_alerts.forEach((a) => toast(`ALERT TRIGGERED: XAUUSD ${a.condition} $${a.price} (${a.note || ""})`));
          }
        }
      } catch (_) {}
    };
    ws.onclose = () => {
      setTimeout(connectWebSocket, state.wsRetryMs);
      state.wsRetryMs = Math.min(state.wsRetryMs * 1.5, 15000);
    };
  }

  // ================= EVENT BINDINGS =================
  function bindEvents() {
    $("btn-refresh").addEventListener("click", () => { syncWorkspace(state.timeframe); toast("Synced all 10 modules."); });

    // Timeframe buttons — instant chart switch via /api/candles, then background workspace sync
    document.querySelectorAll(".btn-tf").forEach((b) => {
      b.addEventListener("click", async () => {
        const tf = b.dataset.tf;
        document.querySelectorAll(".btn-tf").forEach((x) => x.classList.remove("active"));
        b.classList.add("active");
        state.timeframe = tf;
        try {
          const r = await fetch(`/api/candles?timeframe=${encodeURIComponent(tf)}&limit=300`);
          const cData = await r.json();
          if (state.workspace) {
            state.workspace.timeframe = tf;
            state.workspace.series = cData.series;
            state.workspace.technical = cData.technical;
            state.workspace.smc = cData.smc;
          }
          renderCharts(cData.series, cData.technical, cData.smc);
          renderTechnicals(cData.technical);
          renderSMC(cData.smc);
        } catch (_) {}
        syncWorkspace(tf);
      });
    });

    // Chart style & Indicator toggles
    ["chart-style", "ind-ema", "ind-vwap", "ind-bb", "ind-vol", "ind-smc", "ind-fib", "ind-pos"].forEach((id) => {
      $(id).addEventListener("change", () => {
        if (state.workspace) renderCharts(state.workspace.series, state.workspace.technical, state.workspace.smc);
      });
    });

    // Interactive Drawing Tools & Chart Actions
    $("btn-draw-hline").addEventListener("click", () => setDrawMode(state.drawMode === "hline" ? null : "hline"));
    $("btn-draw-trend").addEventListener("click", () => setDrawMode(state.drawMode === "trend" ? null : "trend"));
    $("btn-cancel-draw").addEventListener("click", () => setDrawMode(null));
    document.addEventListener("keydown", (e) => { if (e.key === "Escape") setDrawMode(null); });
    $("btn-draw-prompt").addEventListener("click", () => {
      const def = state.workspace?.quote?.mid || 2650;
      const val = prompt("Enter XAUUSD Watch Level price ($):", def);
      if (!val || Number.isNaN(Number(val))) return;
      const lbl = prompt("Label (optional):", "Key Level") || "Key Level";
      state.watchLevels.push({ price: Number(val), label: lbl });
      if (state.workspace) renderCharts(state.workspace.series, state.workspace.technical, state.workspace.smc);
    });
    $("btn-clear-lines").addEventListener("click", () => {
      state.watchLevels = [];
      state.trendlines = [];
      setDrawMode(null);
      if (state.workspace) renderCharts(state.workspace.series, state.workspace.technical, state.workspace.smc);
      toast("Cleared all chart drawings.");
    });
    $("btn-fit-chart").addEventListener("click", () => {
      if (state.charts.main) state.charts.main.timeScale().fitContent();
    });
    $("btn-snap-chart").addEventListener("click", () => {
      if (!state.charts.main) return;
      const canvas = state.charts.main.takeScreenshot();
      const a = document.createElement("a");
      a.href = canvas.toDataURL("image/png");
      a.download = `quantshelby_gold_XAUUSD_${state.timeframe}.png`;
      a.click();
      toast("Exported chart screenshot PNG.");
    });

    // Alerts
    $("btn-add-alert").addEventListener("click", async () => {
      const px = Number($("alert-price").value);
      if (!px || px <= 0) return toast("Enter a valid XAUUSD alert price.");
      const res = await fetch("/api/alerts", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ price: px, condition: $("alert-cond").value, note: $("alert-note").value }),
      });
      const d = await res.json();
      if (state.workspace?.paper_account) {
        state.workspace.paper_account.alerts = d.alerts;
        renderPaperAccount(state.workspace.paper_account);
      }
      toast(`Price alert armed at $${px.toFixed(2)}`);
    });

    // Paper Order Ticket + Confirmation Modal
    const openOrderConfirm = (side) => {
      const order = {
        side,
        lots: Number($("ord-lots").value),
        order_type: $("ord-type").value,
        entry_price: $("ord-entry").value ? Number($("ord-entry").value) : null,
        stop_loss: $("ord-sl").value ? Number($("ord-sl").value) : null,
        take_profit: $("ord-tp").value ? Number($("ord-tp").value) : null,
        mode: $("ord-mode").value,
        rationale: $("ord-note").value,
        confirmed: true,
      };
      state.pendingOrder = order;
      $("confirm-details").innerHTML = `
        <div><strong>Mode:</strong> ${order.mode}</div>
        <div><strong>Action:</strong> <span class="${side === "BUY" ? "pos" : "neg"}">${side} ${order.lots} lots XAUUSD</span> (${order.order_type})</div>
        <div><strong>Stop-Loss:</strong> ${order.stop_loss ? fmt(order.stop_loss, 2, "$") : "None"} | <strong>Take-Profit:</strong> ${order.take_profit ? fmt(order.take_profit, 2, "$") : "None"}</div>
      `;
      $("confirm-modal").classList.add("open");
    };
    $("btn-order-buy").addEventListener("click", () => openOrderConfirm("BUY"));
    $("btn-order-sell").addEventListener("click", () => openOrderConfirm("SELL"));
    $("btn-confirm-cancel").addEventListener("click", () => $("confirm-modal").classList.remove("open"));
    $("btn-confirm-submit").addEventListener("click", async () => {
      $("confirm-modal").classList.remove("open");
      if (!state.pendingOrder) return;
      const venue = $("ord-venue")?.value || "PAPER";
      if (venue === "MT5") {
        const res = await fetch("/api/mt5/order", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            side: state.pendingOrder.side,
            lots: state.pendingOrder.lots,
            order_type: String(state.pendingOrder.order_type || "MARKET").toLowerCase(),
            price: state.pendingOrder.entry_price || 0,
            stop_loss: state.pendingOrder.stop_loss || 0,
            take_profit: state.pendingOrder.take_profit || 0,
            confirmed: true,
          }),
        });
        const d = await res.json();
        if (!res.ok) return toast(d.error || "MT5 order rejected.");
        toast(`MT5 ORDER FILLED #${d.ticket}: ${d.side} ${d.lots} lots ${d.symbol} @ $${d.fill_price} (${d.latency_ms}ms)`);
        syncMT5();
      } else {
        const res = await fetch("/api/paper/order", {
          method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(state.pendingOrder),
        });
        const d = await res.json();
        if (!res.ok) return toast(d.error || "Order rejected.");
        renderPaperAccount(d.account);
        toast(`Order FILLED: ${d.position.side} ${d.position.lots} lots @ $${d.position.entry_price}`);
      }
    });

    // Kill Switch
    $("btn-kill-switch").addEventListener("click", async () => {
      const currentlyActive = state.workspace?.paper_account?.kill_switch_active || false;
      const res = await fetch(`/api/kill-switch?active=${!currentlyActive}`, { method: "POST" });
      const d = await res.json();
      if (state.workspace) state.workspace.paper_account = d.account;
      renderPaperAccount(d.account);
      toast(d.kill_switch_active ? "KILL SWITCH ENGAGED — Execution halted." : "Kill switch disarmed.");
    });

    // Signal -> Risk / Paper Ticket
    $("btn-sig-to-risk").addEventListener("click", () => {
      const s = state.workspace?.signals?.primary_setup;
      if (!s) return;
      $("rk-entry").value = s.entry_price;
      $("rk-sl").value = s.stop_loss;
      $("rk-tp").value = s.take_profit_2;
      document.querySelector('[data-tab="t8"]').click();
      runRiskCalc();
    });
    $("btn-sig-to-ticket").addEventListener("click", () => {
      const s = state.workspace?.signals?.primary_setup;
      if (!s) return;
      if (s.action === "WAIT") {
        toast("Integrated signal is WAIT (no active trade). Wait for Rule + ML alignment before ordering.");
        return;
      }
      if (s.recommended_lots) $("ord-lots").value = Number(s.recommended_lots).toFixed(2);
      $("ord-sl").value = s.stop_loss;
      $("ord-tp").value = s.take_profit_2;
      $("ord-note").value = `Integrated ${s.action} (${s.confidence_pct}% conf, ${s.size_label || "1.0x"})`;
      document.querySelector('[data-tab="t1"]').click();
      toast(`Integrated ${s.action} setup prefilled into Paper Order Ticket.`);
    });

    // Risk Calculator
    $("rk-entry").addEventListener("input", () => { $("rk-entry").dataset.edited = "1"; });
    $("btn-calc-risk").addEventListener("click", runRiskCalc);
    $("btn-atr-sl").addEventListener("click", () => {
      const px = state.workspace?.quote?.mid || Number($("rk-entry").value);
      const atr = state.workspace?.technical?.summary?.atr_14 || 12;
      $("rk-entry").value = px.toFixed(2);
      $("rk-sl").value = (px - atr * 1.5).toFixed(2);
      $("rk-tp").value = (px + atr * 3.0).toFixed(2);
      runRiskCalc();
    });

    // Backtest & Quant Lab
    $("btn-run-bt").addEventListener("click", runBacktestUI);
    $("btn-run-quant").addEventListener("click", recomputeQuantLab);

    // Copilot
    $("btn-cop-send").addEventListener("click", () => sendCopilot());
    $("cop-input").addEventListener("keydown", (e) => { if (e.key === "Enter") sendCopilot(); });
    document.querySelectorAll(".cop-quick").forEach((b) => b.addEventListener("click", () => sendCopilot(b.dataset.q)));
    $("cop-file").addEventListener("change", (e) => {
      const file = e.target.files[0];
      if (!file) return;
      const reader = new FileReader();
      reader.onload = () => {
        state.screenshotB64 = reader.result;
        $("cop-file-status").textContent = `Attached screenshot: ${file.name} (${Math.round(file.size / 1024)} KB) — ready to send.`;
      };
      reader.readAsDataURL(file);
    });

    // Settings Modal
    $("btn-open-settings").addEventListener("click", async () => {
      const res = await fetch("/api/settings");
      const d = await res.json();
      $("set-tf").value = d.settings.default_timeframe || "H1";
      $("set-max-lots").value = d.settings.max_position_lots || 5.0;
      $("set-dll").value = d.settings.daily_loss_limit_pct || 3.0;
      $("set-stale").value = d.settings.stale_threshold_sec || 30;
      const p = d.providers || {};
      $("set-providers-box").innerHTML = `
        <strong>Server Provider Status (Keys never exposed to browser):</strong><br>
        Exness MT5: <strong>${p.exness_mt5_connected ? "CONNECTED (" + p.exness_mt5_symbol + " @ " + p.exness_mt5_server + ")" : (p.exness_mt5_installed ? "Installed — Open Exness MT5" : "Run pip install MetaTrader5 on Windows")}</strong><br>
        OANDA v20: ${p.oanda_configured ? "Configured (" + p.oanda_env + ")" : "Not configured (using public feeds)"} |
        Twelve Data: ${p.twelvedata_configured ? "Configured" : "Off"} |
        Finnhub: ${p.finnhub_configured ? "Configured" : "Off"} |
        AI Engine: <strong>${p.llm_provider}</strong>
      `;
      $("settings-modal").classList.add("open");
    });
    $("btn-set-close").addEventListener("click", () => $("settings-modal").classList.remove("open"));
    $("btn-set-save").addEventListener("click", async () => {
      await fetch("/api/settings", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          default_timeframe: $("set-tf").value,
          max_position_lots: Number($("set-max-lots").value),
          daily_loss_limit_pct: Number($("set-dll").value),
          stale_threshold_sec: Number($("set-stale").value),
        }),
      });
      $("settings-modal").classList.remove("open");
      toast("Persistent terminal settings saved.");
    });

    // Lot preset pills & live ticket risk preview
    document.querySelectorAll(".lot-pill").forEach((btn) => {
      btn.addEventListener("click", () => {
        document.querySelectorAll(".lot-pill").forEach((x) => x.classList.remove("active"));
        btn.classList.add("active");
        $("ord-lots").value = btn.dataset.lots;
        updateOrderTicketPreview();
      });
    });
    ["ord-lots", "ord-entry", "ord-sl", "ord-tp"].forEach((id) => {
      $(id).addEventListener("input", updateOrderTicketPreview);
    });

    // News sentiment filter buttons
    document.querySelectorAll("[data-news-filter]").forEach((btn) => {
      btn.addEventListener("click", () => {
        document.querySelectorAll("[data-news-filter]").forEach((x) => x.classList.remove("active"));
        btn.classList.add("active");
        state.newsFilter = btn.dataset.newsFilter;
        if (state.workspace?.fundamentals) renderFundamentals(state.workspace.fundamentals);
      });
    });

    // Auto-recalculate risk on input change + 1-click send to Paper Ticket
    ["rk-bal", "rk-pct", "rk-entry", "rk-sl", "rk-tp", "rk-lev", "rk-dll", "rk-mdd"].forEach((id) => {
      $(id).addEventListener("input", () => {
        clearTimeout(state.riskTimer);
        state.riskTimer = setTimeout(runRiskCalc, 260);
      });
    });
    $("btn-rk-to-ticket").addEventListener("click", () => {
      const lots = state.lastRiskResult?.position_lots;
      if (!lots) return toast("Calculate position size first.");
      $("ord-lots").value = Number(lots).toFixed(2);
      $("ord-sl").value = $("rk-sl").value;
      $("ord-tp").value = $("rk-tp").value;
      $("ord-note").value = `Sized (${$("rk-pct").value}% risk, ${state.lastRiskResult.rr_ratio || "--"}R)`;
      updateOrderTicketPreview();
      document.querySelector('[data-tab="t1"]').click();
      toast(`Loaded ${Number(lots).toFixed(2)} lots + SL/TP into Paper Ticket.`);
    });

    // Institutional Keyboard Shortcuts (1-9, 0=Quant, C=Copilot, R=Sync, Esc=Close)
    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape") {
        setDrawMode(null);
        $("confirm-modal").classList.remove("open");
        $("settings-modal").classList.remove("open");
        return;
      }
      const tag = (e.target && e.target.tagName) ? e.target.tagName.toUpperCase() : "";
      if (["INPUT", "TEXTAREA", "SELECT"].includes(tag) || e.ctrlKey || e.metaKey || e.altKey) return;
      const keyMap = { "1": "t1", "2": "t2", "3": "t3", "4": "t4", "5": "t5", "6": "t6", "7": "t7", "8": "t8", "9": "t9", "0": "t11", "c": "t10", "C": "t10", "b": "t12", "B": "t12", "d": "t13", "D": "t13", "j": "t14", "J": "t14" };
      if (e.key === "/") { e.preventDefault(); $("cmd-search")?.focus(); return; }
      if (keyMap[e.key]) {
        const b = document.querySelector(`[data-tab="${keyMap[e.key]}"]`);
        if (b) b.click();
      } else if (e.key === "r" || e.key === "R") {
        syncWorkspace(state.timeframe);
        toast("Synced all 11 modules.");
      }
    });

        // Tab 12 Bookmap controls
    $("btn-bm-sync").addEventListener("click", () => { syncOrderflow(); toast("Synced live L2 Orderflow & Bookmap."); });
    $("bm-bucket").addEventListener("change", () => syncOrderflow());
    $("btn-bm-live").addEventListener("click", () => {
      state.bmLive = !state.bmLive;
      const b = $("btn-bm-live");
      b.textContent = state.bmLive ? "LIVE 2s: ON" : "LIVE 2s: PAUSED";
      b.className = `btn btn-sm ${state.bmLive ? "btn-buy" : ""}`;
      if (state.bmLive) startBookmapLoop(); else stopBookmapLoop();
    });

        // Bookmap Hover HUD & Whale Filter
    $("bm-canvas").addEventListener("mousemove", (e) => {
      const meta = state.bmPlotMeta;
      if (!meta) return;
      const rect = $("bm-canvas").getBoundingClientRect();
      const y = e.clientY - rect.top;
      const frac = (y - meta.padT) / Math.max(meta.plotH, 1);
      if (frac < 0 || frac > 1) return;
      const px = meta.pMax - frac * (meta.pMax - meta.pMin);
      const step = Number($("bm-bucket")?.value || 1.0);
      const bKey = (Math.round(px / step) * step).toFixed(2);
      const lastSnap = meta.hist?.[meta.hist.length - 1];
      const depthOz = lastSnap?.heat?.[bKey] ?? 0;
      $("bm-hover-hud").textContent = `LEVEL $${px.toFixed(2)} (Bucket $${bKey}) • Resting L2: ${depthOz} oz`;
    });
    $("btn-bm-whales").addEventListener("click", () => {
      state.bmWhalesOnly = !state.bmWhalesOnly;
      $("btn-bm-whales").classList.toggle("active", state.bmWhalesOnly);
      $("btn-bm-whales").classList.toggle("btn-gold", state.bmWhalesOnly);
      if (state.orderflow) renderOrderflow(state.orderflow);
    });

    // Topbar Quick Command Search
    $("cmd-search").addEventListener("keydown", (e) => {
      if (e.key !== "Enter") return;
      const q = $("cmd-search").value.trim().toLowerCase();
      const routes = [
        ["terminal", "t1"], ["01", "t1"], ["chart", "t2"], ["02", "t2"],
        ["intel", "t3"], ["03", "t3"], ["signal", "t4"], ["04", "t4"],
        ["tech", "t5"], ["05", "t5"], ["macro", "t6"], ["news", "t6"], ["06", "t6"],
        ["smc", "t7"], ["smart", "t7"], ["07", "t7"], ["size", "t8"], ["08", "t8"],
        ["backtest", "t9"], ["strategy", "t9"], ["09", "t9"], ["quant", "t11"], ["aad", "t11"], ["10", "t11"],
        ["copilot", "t10"], ["11", "t10"], ["bookmap", "t12"], ["orderflow", "t12"], ["12", "t12"],
        ["dev", "t13"], ["telemetry", "t13"], ["exness", "t13"], ["13", "t13"],
        ["journal", "t14"], ["14", "t14"],
      ];
      const hit = routes.find(([kw]) => q.includes(kw));
      if (hit) {
        document.querySelector(`[data-tab="${hit[1]}"]`)?.click();
        $("cmd-search").value = "";
        $("cmd-search").blur();
      } else {
        toast(`No tab matched "${q}". Try: bookmap, exness, dev, journal, quant, smc.`);
      }
    });

    $("btn-bm-snap").addEventListener("click", () => {
      const c = $("bm-canvas");
      if (!c) return;
      const a = document.createElement("a");
      a.href = c.toDataURL("image/png");
      a.download = `quantshelby_gold_bookmap_${Date.now()}.png`;
      a.click();
      toast("Exported Bookmap Heatmap PNG.");
    });

    // 1-Click Exness MT5 Quick-Connect
    const runExnessConnect = async (mode) => {
      const payload = {
        mode,
        symbol: $("ex-sym").value,
        login: $("ex-login").value,
        password: $("ex-pass").value,
        server: $("ex-srv").value,
        path: $("ex-path").value,
      };
      const r = await fetch("/api/dev/exness-connect", {
        method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload),
      });
      const d = await r.json();
      if (d.connected) {
        toast(`Exness MT5 CONNECTED: ${d.exness_mt5.symbol} @ ${d.exness_mt5.server}`);
        syncWorkspace(state.timeframe);
      } else {
        toast(d.exness_mt5?.error || "Could not connect to Exness MT5 — verify MT5 is logged in with green bars.");
      }
      syncDevTelemetry();
    };
    $("btn-ex-auto").addEventListener("click", () => runExnessConnect("auto"));
    $("btn-ex-creds").addEventListener("click", () => runExnessConnect("credentials"));

    // Tab 13 Dev & Telemetry Controls
    $("btn-dev-probe").addEventListener("click", () => { syncDevTelemetry(); toast("Probing all configured XAUUSD venues..."); });
    $("btn-dev-mt5").addEventListener("click", async () => {
      const r = await fetch("/api/dev/reconnect-mt5", { method: "POST" });
      const d = await r.json();
      toast(d.connected ? `Exness MT5 Connected: ${d.exness_mt5.symbol}` : (d.exness_mt5.error || "Exness MT5 not reachable."));
      syncDevTelemetry();
    });
    $("btn-dev-cache").addEventListener("click", async () => {
      const r = await fetch("/api/dev/clear-cache", { method: "POST" });
      const d = await r.json();
      toast(`Cleared ${d.entries_cleared} backend cache entries.`);
      syncDevTelemetry();
    });
    $("btn-dev-run-api").addEventListener("click", async () => {
      const ep = $("dev-api-endpoint").value;
      const t0 = performance.now();
      $("dev-api-meta").textContent = "RUNNING...";
      try {
        const r = await fetch(ep);
        const txt = await r.text();
        const ms = Math.round(performance.now() - t0);
        $("dev-api-meta").textContent = `HTTP ${r.status} • ${ms}ms`;
        $("dev-api-meta").className = `badge ${r.ok ? "b-pos" : "b-neg"}`;
        try { $("dev-api-out").textContent = JSON.stringify(JSON.parse(txt), null, 2); }
        catch (_) { $("dev-api-out").textContent = txt; }
      } catch (err) {
        $("dev-api-out").textContent = String(err);
      }
    });

    // Tab 14 Journal Controls
    $("btn-jr-sync").addEventListener("click", () => { syncJournal(); toast("Journal analytics refreshed."); });
    $("btn-jr-csv").addEventListener("click", () => {
      const trades = state.journalData?.closed_trades || [];
      if (!trades.length) return toast("No closed trades to export yet.");
      const hdr = "ID,Side,Lots,Entry,Exit,RealizedPnL,OpenedUTC,ClosedUTC,Rationale\n";
      const rows = trades.map((t) => `${t.id},${t.side},${t.lots},${t.entry_price},${t.exit_price},${t.realized_pnl},${t.opened_utc || ""},${t.closed_utc || ""},"${String(t.rationale || "").replace(/"/g, '""')}"`).join("\n");
      const blob = new Blob([hdr + rows], { type: "text/csv" });
      const a = document.createElement("a");
      a.href = URL.createObjectURL(blob);
      a.download = "quantshelby_gold_journal.csv";
      a.click();
      toast("Exported quantshelby_gold_journal.csv");
    });
    $("btn-jr-reset").addEventListener("click", async () => {
      if (!confirm("Reset paper trading ledger back to $100,000 and clear all open/closed paper trades?")) return;
      const r = await fetch("/api/journal/reset", { method: "POST" });
      const d = await r.json();
      if (d.account) renderPaperAccount(d.account);
      syncJournal();
      toast("Paper ledger reset to initial capital.");
    });

    // Collapsible Right AI Assistant Dock
    const toggleAiDock = (forceOpen) => {
      const dock = $("right-ai-dock");
      if (!dock) return;
      const open = typeof forceOpen === "boolean" ? forceOpen : !dock.classList.contains("open");
      dock.classList.toggle("open", open);
      setTimeout(() => {
        resizeCharts();
        resizeBtCharts();
        if (state.orderflow) { drawBookmapCanvas(state.orderflow); drawCvdCanvas(state.orderflow); }
        if (state.journalData) drawJournalEquity(state.journalData.equity_curve || []);
      }, 60);
    };
    const sendDockQuery = async (preset) => {
      const inp = $("dock-input");
      const msg = (preset || inp.value || "").trim();
      if (!msg) return;
      if (!preset) inp.value = "";
      const log = $("dock-chat-log");
      log.innerHTML += `<div class="chat-msg user"><div class="chat-meta">Operator</div>${msg.replace(/</g, "&lt;")}</div>`;
      log.scrollTop = log.scrollHeight;
      try {
        const res = await fetch("/api/copilot", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ message: msg, timeframe: state.timeframe }),
        });
        const d = await res.json();
        const fmt = (raw) => String(raw || "")
          .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
          .replace(/\*\*(.+?)\*\*/g, "<strong>$1</strong>")
          .replace(/`([^`]+)`/g, "<code>$1</code>");
        log.innerHTML += `<div class="chat-msg ai"><div class="chat-meta">${d.provider || "QuantShelby AI"} • ${d.timestamp_utc || ""}</div>${fmt(d.reply || d.error || "No response")}</div>`;
        log.scrollTop = log.scrollHeight;
      } catch (e) {
        log.innerHTML += `<div class="chat-msg ai"><div class="chat-meta">Error</div>Could not reach /api/copilot.</div>`;
      }
    };
    $("btn-t6-refresh").addEventListener("click", () => syncFundamentals(true));
    $("btn-cpp-bench").addEventListener("click", async () => {
      const out = $("t1-cpp-bench-out");
      out.textContent = "Running 50,000-tick C++20 orderbook + risk firewall micro-benchmark...";
      try {
        const res = await fetch("/api/system/cpp-benchmark", {
          method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ iterations: 50000 }),
        });
        const b = await res.json();
        out.textContent = `${b.engine}: ${Number(b.iterations).toLocaleString()} ticks in ${b.total_ms}ms | Avg ${b.avg_ns}ns | p99 ${b.p99_ns}ns | Throughput: ${Number(b.ticks_per_sec).toLocaleString()} ticks/sec`;
        toast(`C++20 Benchmark: ${Number(b.ticks_per_sec).toLocaleString()} ticks/sec`);
      } catch (e) {
        out.textContent = "Benchmark request failed.";
      }
    });
    $("btn-flatten-kill").addEventListener("click", async () => {
      if (!confirm("EMERGENCY FLATTEN & KILL: Close ALL open XAUUSD paper positions at live spot and arm the Kill-Switch?")) return;
      const res = await fetch("/api/system/flatten-and-kill", { method: "POST" });
      const d = await res.json();
      if (d.account) renderPaperAccount(d.account);
      toast(`Flattened ${d.closed_positions} position(s), Realized $${d.realized_pnl >= 0 ? "+" : ""}${d.realized_pnl}. Kill-Switch ARMED.`);
      syncWorkspace(state.timeframe);
    });
    $("btn-sys-terminate").addEventListener("click", async () => {
      if (!confirm("GRACEFUL SERVER TERMINATION: Flush ledger, disconnect Exness MT5, and shut down QuantShelby server?")) return;
      const res = await fetch("/api/system/terminate", {
        method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ confirm: true, dry_run: false }),
      });
      const d = await res.json();
      toast(`Server status: ${d.status}. Ledger flushed & MT5 disconnected.`);
    });
            const sendQuickMt5 = async (side) => {
      if (!confirm(`SEND LIVE MT5 ORDER: ${side} 0.01 lots XAUUSD at market directly to your connected MetaTrader 5 terminal?`)) return;
      const r = await fetch("/api/mt5/order", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ side, lots: 0.01, order_type: "market", confirmed: true }),
      });
      const d = await r.json();
      if (!r.ok) return toast(d.error || "MT5 order failed.");
      toast(`MT5 EXECUTED #${d.ticket}: ${d.side} ${d.lots} lots ${d.symbol} @ $${d.fill_price} (${d.latency_ms}ms)`);
      syncMT5();
    };
    $("btn-mt5-test-buy").addEventListener("click", () => sendQuickMt5("BUY"));
    $("btn-mt5-test-sell").addEventListener("click", () => sendQuickMt5("SELL"));
    $("btn-mt5-sync").addEventListener("click", () => { syncMT5(); toast("Synced MetaTrader 5 & Auto-Trade state."); });
    const runMt5Connect = async (mode) => {
      const payload = {
        mode,
        symbol: $("mt5-symbol").value.trim(),
        login: $("mt5-login").value.trim(),
        password: $("mt5-password").value,
        server: $("mt5-server").value.trim(),
      };
      toast(mode === "auto" ? "Attaching to open MetaTrader 5 terminal..." : `Connecting to MT5 (${payload.server})...`);
      const r = await fetch("/api/mt5/connect", {
        method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload),
      });
      const d = await r.json();
      renderMT5AndAutoTrade(d);
      if (d.connected) {
        if ($("ord-venue")) $("ord-venue").value = "MT5";
        toast(`MT5 CONNECTED (${d.mt5.symbol} @ ${d.mt5.server} • ${d.mt5.trade_mode}) — Order Ticket switched to MT5 Direct.`);
        syncWorkspace(state.timeframe);
      } else {
        toast(d.mt5?.error || "Could not connect to MetaTrader 5 — ensure MT5 is open & logged in.");
      }
    };
    $("btn-mt5-auto").addEventListener("click", () => runMt5Connect("auto"));
    $("btn-mt5-creds").addEventListener("click", () => runMt5Connect("credentials"));
    $("btn-mt5-disconnect").addEventListener("click", async () => {
      const r = await fetch("/api/mt5/disconnect", { method: "POST" });
      const d = await r.json();
      renderMT5AndAutoTrade(d);
      toast("MetaTrader 5 disconnected & Auto-Trade disarmed.");
    });
    $("btn-mt5-flatten").addEventListener("click", async () => {
      if (!confirm("FLATTEN MT5: Close ALL open MetaTrader 5 XAUUSD positions and disarm Auto-Trade?")) return;
      const r = await fetch("/api/mt5/flatten", { method: "POST" });
      const d = await r.json();
      toast(`MT5 flattened ${d.closed_count || 0} position(s).`);
      syncMT5();
    });
    const sendAutoTradeConfig = async (enableFlag) => {
      const payload = {
        enabled: enableFlag,
        execution_target: $("at-target").value,
        live_confirmed: $("at-live-confirm").checked,
        auto_breakeven: $("at-breakeven").checked,
        timeframe: $("at-tf").value,
        min_confidence: Number($("at-conf").value) || 65,
        max_lots: Number($("at-lots").value) || 0.5,
        cooldown_sec: Number($("at-cool").value) || 300,
        max_daily_trades: Number($("at-daily").value) || 6,
      };
      const r = await fetch("/api/autotrade/config", {
        method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload),
      });
      const d = await r.json();
      if (!r.ok) {
        toast(d.error || "MT5 Auto-Trade configuration rejected.");
      } else {
        const decTxt = d.decision ? ` | Now: ${d.decision.action} — ${d.decision.detail}` : "";
        toast(enableFlag ? `MT5 Auto-Trade ARMED (${payload.execution_target})${decTxt}` : "MT5 Auto-Trade rules saved (DISARMED).");
      }
      syncMT5();
    };
    $("btn-at-save").addEventListener("click", () => sendAutoTradeConfig(_atEnabled));
    $("btn-at-toggle").addEventListener("click", () => sendAutoTradeConfig(!_atEnabled));
    $("btn-at-eval").addEventListener("click", async () => {
      const r = await fetch("/api/autotrade/evaluate-now", { method: "POST" });
      const d = await r.json();
      toast(`MT5 Auto-Trade Eval: ${d.decision?.action || "--"} — ${d.decision?.detail || ""}`);
      syncMT5();
    });

    // === EASY-ACCESS QUICK COMMAND DOCK ===
    const jumpToTermPanel = (panelId) => {
      document.querySelector('.tab-btn[data-tab="t1"]')?.click();
      setTimeout(() => $(panelId)?.scrollIntoView({ behavior: "smooth", block: "start" }), 60);
    };
    $("btn-dock-mt5")?.addEventListener("click", () => runMt5Connect("auto"));
    $("btn-dock-arm")?.addEventListener("click", () => sendAutoTradeConfig(!_atEnabled));
    $("btn-dock-buy")?.addEventListener("click", () => sendQuickMt5("BUY"));
    $("btn-dock-sell")?.addEventListener("click", () => sendQuickMt5("SELL"));
    $("btn-dock-rules")?.addEventListener("click", () => jumpToTermPanel("panel-rulebook"));
    $("btn-dock-ai")?.addEventListener("click", () => jumpToTermPanel("panel-self-learning"));
    $("btn-dock-flat")?.addEventListener("click", () => $("btn-mt5-flatten")?.click());

    // === INSTITUTIONAL RULEBOOK & UPLOAD DESK ===
    $("btn-rb-save")?.addEventListener("click", async () => {
      const payload = {
        max_daily_loss_pct: Number($("rb-daily-pct")?.value) || 3.0,
        max_daily_loss_usd: Number($("rb-daily-usd")?.value) || 0,
        max_overall_loss_pct: Number($("rb-overall-pct")?.value) || 8.0,
        drawdown_mode: $("rb-dd-mode")?.value || "TRAILING_EQUITY",
        max_single_day_profit_share_pct: Number($("rb-cons-pct")?.value) || 30,
        daily_profit_target_pct: Number($("rb-profit-cap")?.value) || 2.5,
        max_risk_per_trade_pct: Number($("rb-rk-pct")?.value) || 1.0,
        max_open_positions: Number($("rb-max-pos")?.value) || 3,
        max_total_open_risk_pct: Number($("rb-total-risk")?.value) || 2.5,
        min_pyramid_spacing_atr: Number($("rb-pyramid-atr")?.value) || 0.4,
        max_consecutive_losses: Number($("rb-consec")?.value) || 3,
        max_spread_usd: Number($("rb-spread")?.value) || 0.55,
        consistency_rule_enabled: !!$("rb-cons-on")?.checked,
        auto_repair_enabled: !!$("rb-repair-on")?.checked,
        regime_flip_cut_enabled: !!$("rb-flip-cut")?.checked,
        recovery_scale_in_enabled: !!$("rb-recovery-on")?.checked,
        trailing_stop_enabled: !!$("rb-trail-on")?.checked,
        news_blackout_enabled: !!$("rb-news-on")?.checked,
        friday_flatten_enabled: !!$("rb-fri-on")?.checked,
        self_training_enabled: !!$("rb-selftrain-on")?.checked,
      };
      const r = await fetch("/api/rules", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload) });
      const d = await r.json();
      if (!r.ok) return toast(d.error || "Failed to save rulebook.");
      _rbFormHydrated = false;
      toast("Complete Institutional Rulebook SAVED & synced to Auto-Trade bot.");
      syncMT5();
    });

    const uploadRuleText = async (rawText, filename) => {
      const r = await fetch("/api/rules/upload", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ raw_text: rawText, filename: filename || "custom_rules.json" }),
      });
      const d = await r.json();
      if (!r.ok) return toast(d.error || "Rulebook upload failed.");
      _rbFormHydrated = false;
      toast(`Uploaded ${d.filename} (${d.format}) — applied ${d.applied_fields?.length || 0} rule(s).`);
      syncMT5();
    };
    $("btn-rb-upload")?.addEventListener("click", () => $("rb-file-input")?.click());
    $("rb-file-input")?.addEventListener("change", (ev) => {
      const file = ev.target.files && ev.target.files[0];
      if (!file) return;
      const reader = new FileReader();
      reader.onload = () => uploadRuleText(String(reader.result || ""), file.name);
      reader.readAsText(file);
      ev.target.value = "";
    });
    $("btn-rb-paste-apply")?.addEventListener("click", () => {
      const txtVal = ($("rb-paste-box")?.value || "").trim();
      if (!txtVal) return toast("Paste JSON or key: value rules first.");
      uploadRuleText(txtVal, "pasted_rules.txt");
    });
    $("btn-rb-export")?.addEventListener("click", () => {
      window.location.href = "/api/rules/export";
      toast("Downloading active quantshelby_rulebook.json...");
    });
    $("btn-rb-unlock")?.addEventListener("click", async () => {
      const r = await fetch("/api/rules/reset-lock", { method: "POST" });
      if (r.ok) { toast("Daily compliance lock & losing-streak counter reset."); syncMT5(); }
    });
    document.querySelectorAll(".rb-preset-btn").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const pid = btn.dataset.preset;
        const r = await fetch(`/api/rules/preset/${pid}`, { method: "POST" });
        const d = await r.json();
        if (!r.ok) return toast(d.error || "Preset failed.");
        _rbFormHydrated = false;
        toast(`Applied Rulebook Preset: ${d.rules?.profile_name || pid}`);
        syncMT5();
      });
    });

    // === SELF-TRAINING AI BRAIN CONTROLS ===
    $("btn-sl-retrain")?.addEventListener("click", async () => {
      toast("Running Purged Walk-Forward + Experience Replay self-training...");
      const tf = $("at-tf")?.value || state.timeframe || "M15";
      const r = await fetch("/api/learning/retrain", {
        method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ timeframe: tf }),
      });
      const d = await r.json();
      if (!r.ok) return toast(d.error || "Self-training failed.");
      toast(`Self-Trained GEN #${d.generation}: ${d.learned_samples} OOS setups (${d.wfo_win_rate_pct}% WR, ${d.wfo_avg_r >= 0 ? "+" : ""}${d.wfo_avg_r}R).`);
      syncMT5();
    });
    $("btn-sl-sync")?.addEventListener("click", async () => {
      const r = await fetch("/api/learning/sync-mt5", { method: "POST" });
      const d = await r.json();
      toast(`Synced MT5 Closed Deals: learned ${d.learned_new_deals || 0} new live trade(s).`);
      syncMT5();
    });
    $("btn-sl-reset")?.addEventListener("click", async () => {
      if (!confirm("Reset AI learned weights, PPO policy, and regime matrix back to clean institutional priors?")) return;
      const r = await fetch("/api/learning/reset", { method: "POST" });
      if (r.ok) { toast("Self-Training AI Brain reset to institutional priors."); syncMT5(); }
    });

    $("btn-edition-day")?.addEventListener("click", () => applyEdition("day"));
    $("btn-edition-club")?.addEventListener("click", () => applyEdition("dark"));
    $("btn-toggle-dock").addEventListener("click", () => toggleAiDock());
    $("btn-dock-close").addEventListener("click", () => toggleAiDock(false));
    $("btn-dock-send").addEventListener("click", () => sendDockQuery());
    $("dock-input").addEventListener("keydown", (e) => { if (e.key === "Enter") sendDockQuery(); });
    document.querySelectorAll(".dock-quick").forEach((b) => b.addEventListener("click", () => sendDockQuery(b.dataset.q)));

    window.addEventListener("resize", () => { resizeCharts(); resizeBtCharts(); if (state.orderflow) { drawBookmapCanvas(state.orderflow); drawCvdCanvas(state.orderflow); } if (state.journalData) drawJournalEquity(state.journalData.equity_curve || []); });
  }

  // ================= BOOT (PROGRESSIVE SUB-SECOND FIRST PAINT) =================
  async function bootFast() {
    // Paint live quote + H1 candles immediately while full 14-tab workspace loads in parallel
    fetch("/api/quote").then((r) => r.ok ? r.json() : null).then((d) => {
      if (d && d.quote) renderQuoteAndSessions(d.quote, d.sessions);
    }).catch(() => {});
    fetch("/api/candles?timeframe=H1&limit=300").then((r) => r.ok ? r.json() : null).then((c) => {
      if (c && c.series && !state.workspace) {
        renderCharts(c.series, c.technical, c.smc);
        renderTechnicals(c.technical);
        renderSMC(c.smc);
      }
    }).catch(() => {});
    await syncWorkspace("H1");
  }

  try {
    const savedEd = localStorage.getItem("qs_gold_edition");
    if (savedEd === "dark") applyEdition("dark");
  } catch (_) {}
  startClock();
  initTabs();
  bindEvents();
  bootFast();
  syncMT5();
  setInterval(syncMT5, 10000);
  connectWebSocket();
})();
