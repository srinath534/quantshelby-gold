#pragma once
#include <cstdint>

#if defined(_WIN32) || defined(_WIN64)
  #define QS_API __declspec(dllexport)
#else
  #define QS_API __attribute__((visibility("default")))
#endif

extern "C" {

struct QSOrderBookMetrics {
    double best_bid;
    double best_offer;
    double mid_price;
    double spread_usd;
    double spread_bps;
    double micro_price;
    double obi;                // Order Book Imbalance in [-1.0, +1.0]
    double bid_depth_total;
    double offer_depth_total;
    double bid_wall_price;
    double bid_wall_qty;
    double offer_wall_price;
    double offer_wall_qty;
    double exec_us;            // Measured C++ execution time in microseconds
};

struct QSRiskGateResult {
    int32_t allowed;           // 1 = PASS, 0 = REJECT
    uint32_t reason_mask;      // Bitmask: 1=KILL_SWITCH, 2=MAX_LOTS, 4=DAILY_LOSS, 8=SPREAD_SPIKE, 16=FAT_FINGER, 32=BAD_QTY
    double notional_usd;
    double risk_usd;
    double exec_us;
};

struct QSFastIndicators {
    double ema9;
    double ema21;
    double ema50;
    double ema200;
    double rsi14;
    double atr14;
    double realized_vol_pct;
    double zscore_ret;
    double exec_us;
};

struct QSBenchmarkResult {
    int32_t iterations;
    double total_ms;
    double avg_ns;
    double p99_ns;
    double ticks_per_sec;
};

QS_API int32_t qs_analyze_orderbook(
    const double* bid_prices,
    const double* bid_qtys,
    int32_t n_bids,
    const double* offer_prices,
    const double* offer_qtys,
    int32_t n_offers,
    QSOrderBookMetrics* out
);

QS_API int32_t qs_evaluate_risk_gate(
    int32_t kill_switch_armed,
    double lots,
    double max_lots,
    double entry_price,
    double stop_loss,
    double mid_price,
    double spread_usd,
    double max_spread_usd,
    double equity,
    double daily_pnl,
    double daily_loss_limit_pct,
    double fat_finger_pct,
    QSRiskGateResult* out
);

QS_API int32_t qs_compute_fast_indicators(
    const double* highs,
    const double* lows,
    const double* closes,
    int32_t n,
    QSFastIndicators* out
);

QS_API int32_t qs_benchmark_engine(
    int32_t iterations,
    QSBenchmarkResult* out
);

} // extern "C"
