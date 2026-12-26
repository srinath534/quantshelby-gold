#include "quantshelby_core.hpp"

#include <algorithm>
#include <chrono>
#include <cmath>
#include <vector>

namespace {
inline double now_us(std::chrono::steady_clock::time_point t0) {
    auto dt = std::chrono::steady_clock::now() - t0;
    return std::chrono::duration<double, std::micro>(dt).count();
}
} // namespace

extern "C" {

QS_API int32_t qs_analyze_orderbook(
    const double* bid_prices,
    const double* bid_qtys,
    int32_t n_bids,
    const double* offer_prices,
    const double* offer_qtys,
    int32_t n_offers,
    QSOrderBookMetrics* out
) {
    auto t0 = std::chrono::steady_clock::now();
    if (!out || !bid_prices || !bid_qtys || !offer_prices || !offer_qtys || n_bids <= 0 || n_offers <= 0) {
        return -1;
    }

    const double bb = bid_prices[0];
    const double bo = offer_prices[0];
    const double bb_q = std::max(bid_qtys[0], 1e-9);
    const double bo_q = std::max(offer_qtys[0], 1e-9);
    const double mid = 0.5 * (bb + bo);
    const double spread = std::max(0.0, bo - bb);
    const double spread_bps = (mid > 0.0) ? (spread / mid) * 10000.0 : 0.0;
    const double micro_price = (bb * bo_q + bo * bb_q) / (bb_q + bo_q);

    double bid_sum = 0.0;
    double best_bid_wall_q = -1.0;
    double best_bid_wall_p = bb;
    for (int32_t i = 0; i < n_bids; ++i) {
        const double q = bid_qtys[i];
        bid_sum += q;
        if (q > best_bid_wall_q) {
            best_bid_wall_q = q;
            best_bid_wall_p = bid_prices[i];
        }
    }

    double offer_sum = 0.0;
    double best_offer_wall_q = -1.0;
    double best_offer_wall_p = bo;
    for (int32_t i = 0; i < n_offers; ++i) {
        const double q = offer_qtys[i];
        offer_sum += q;
        if (q > best_offer_wall_q) {
            best_offer_wall_q = q;
            best_offer_wall_p = offer_prices[i];
        }
    }

    const double tot = bid_sum + offer_sum;
    const double obi = (tot > 1e-9) ? (bid_sum - offer_sum) / tot : 0.0;

    out->best_bid = bb;
    out->best_offer = bo;
    out->mid_price = mid;
    out->spread_usd = spread;
    out->spread_bps = spread_bps;
    out->micro_price = micro_price;
    out->obi = obi;
    out->bid_depth_total = bid_sum;
    out->offer_depth_total = offer_sum;
    out->bid_wall_price = best_bid_wall_p;
    out->bid_wall_qty = best_bid_wall_q;
    out->offer_wall_price = best_offer_wall_p;
    out->offer_wall_qty = best_offer_wall_q;
    out->exec_us = now_us(t0);
    return 0;
}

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
) {
    auto t0 = std::chrono::steady_clock::now();
    if (!out) return -1;

    uint32_t mask = 0;
    if (kill_switch_armed != 0) mask |= 1u;
    if (lots <= 0.0 || !std::isfinite(lots)) mask |= 32u;
    if (lots > max_lots) mask |= 2u;

    const double max_daily_loss_usd = std::max(equity, 1.0) * (daily_loss_limit_pct / 100.0);
    if (daily_pnl <= -max_daily_loss_usd) mask |= 4u;

    if (max_spread_usd > 0.0 && spread_usd > max_spread_usd) mask |= 8u;

    if (mid_price > 0.0 && entry_price > 0.0 && fat_finger_pct > 0.0) {
        const double dev_pct = (std::fabs(entry_price - mid_price) / mid_price) * 100.0;
        if (dev_pct > fat_finger_pct) mask |= 16u;
    }

    // 1 standard XAUUSD lot = 100 troy oz
    const double oz = lots * 100.0;
    const double px = (entry_price > 0.0) ? entry_price : mid_price;
    const double notional = oz * px;
    const double sl_dist = (stop_loss > 0.0) ? std::fabs(px - stop_loss) : 0.0;
    const double risk_usd = oz * sl_dist;

    out->allowed = (mask == 0u) ? 1 : 0;
    out->reason_mask = mask;
    out->notional_usd = notional;
    out->risk_usd = risk_usd;
    out->exec_us = now_us(t0);
    return 0;
}

QS_API int32_t qs_compute_fast_indicators(
    const double* highs,
    const double* lows,
    const double* closes,
    int32_t n,
    QSFastIndicators* out
) {
    auto t0 = std::chrono::steady_clock::now();
    if (!out || !highs || !lows || !closes || n < 15) return -1;

    const double k9 = 2.0 / 10.0;
    const double k21 = 2.0 / 22.0;
    const double k50 = 2.0 / 51.0;
    const double k200 = 2.0 / 201.0;

    double e9 = closes[0], e21 = closes[0], e50 = closes[0], e200 = closes[0];
    double avg_gain = 0.0, avg_loss = 0.0;
    double atr = highs[0] - lows[0];

    double ret_sum = 0.0, ret_sq_sum = 0.0;
    int32_t ret_cnt = 0;
    double last_ret = 0.0;

    for (int32_t i = 1; i < n; ++i) {
        const double c = closes[i];
        const double pc = closes[i - 1];
        e9 = c * k9 + e9 * (1.0 - k9);
        e21 = c * k21 + e21 * (1.0 - k21);
        e50 = c * k50 + e50 * (1.0 - k50);
        e200 = c * k200 + e200 * (1.0 - k200);

        const double diff = c - pc;
        const double gain = (diff > 0.0) ? diff : 0.0;
        const double loss = (diff < 0.0) ? -diff : 0.0;
        if (i <= 14) {
            avg_gain += gain / 14.0;
            avg_loss += loss / 14.0;
        } else {
            avg_gain = (avg_gain * 13.0 + gain) / 14.0;
            avg_loss = (avg_loss * 13.0 + loss) / 14.0;
        }

        const double tr = std::max({
            highs[i] - lows[i],
            std::fabs(highs[i] - pc),
            std::fabs(lows[i] - pc)
        });
        atr = (atr * 13.0 + tr) / 14.0;

        if (pc > 0.0) {
            last_ret = std::log(c / pc);
            if (i >= std::max(1, n - 60)) {
                ret_sum += last_ret;
                ret_sq_sum += last_ret * last_ret;
                ret_cnt++;
            }
        }
    }

    const double rs = (avg_loss > 1e-12) ? (avg_gain / avg_loss) : 100.0;
    const double rsi14 = 100.0 - (100.0 / (1.0 + rs));

    double mean_r = (ret_cnt > 0) ? (ret_sum / ret_cnt) : 0.0;
    double var_r = (ret_cnt > 1) ? std::max(0.0, (ret_sq_sum / ret_cnt) - mean_r * mean_r) : 0.0;
    double std_r = std::sqrt(var_r);
    // Annualized vol assuming H1 ~ 252 * 24 bars/yr
    double ann_vol_pct = std_r * std::sqrt(252.0 * 24.0) * 100.0;
    double zscore = (std_r > 1e-9) ? (last_ret - mean_r) / std_r : 0.0;

    out->ema9 = e9;
    out->ema21 = e21;
    out->ema50 = e50;
    out->ema200 = e200;
    out->rsi14 = rsi14;
    out->atr14 = atr;
    out->realized_vol_pct = ann_vol_pct;
    out->zscore_ret = zscore;
    out->exec_us = now_us(t0);
    return 0;
}

QS_API int32_t qs_benchmark_engine(
    int32_t iterations,
    QSBenchmarkResult* out
) {
    if (!out || iterations <= 0) return -1;
    const int32_t iters = std::min(iterations, 250000);

    // 20-level XAUUSD orderbook fixture for deterministic micro-benchmarking
    double bp[20], bq[20], op[20], oq[20];
    for (int i = 0; i < 20; ++i) {
        bp[i] = 3794.50 - i * 0.25;
        bq[i] = 12.0 + (i % 5) * 4.5;
        op[i] = 3794.80 + i * 0.25;
        oq[i] = 11.5 + ((i + 2) % 5) * 4.2;
    }

    std::vector<double> samples_ns;
    samples_ns.reserve(iters);

    QSOrderBookMetrics obm{};
    QSRiskGateResult rgr{};

    auto t_all_0 = std::chrono::steady_clock::now();
    for (int32_t i = 0; i < iters; ++i) {
        bp[0] = 3794.50 + ((i & 7) - 3) * 0.01;
        op[0] = bp[0] + 0.30;
        auto t0 = std::chrono::steady_clock::now();
        qs_analyze_orderbook(bp, bq, 20, op, oq, 20, &obm);
        qs_evaluate_risk_gate(0, 1.0, 5.0, obm.mid_price, obm.mid_price - 12.0, obm.mid_price, obm.spread_usd, 5.0, 100000.0, 250.0, 3.0, 2.0, &rgr);
        auto dt_ns = std::chrono::duration<double, std::nano>(std::chrono::steady_clock::now() - t0).count();
        samples_ns.push_back(dt_ns);
    }
    double total_ms = std::chrono::duration<double, std::milli>(std::chrono::steady_clock::now() - t_all_0).count();

    std::sort(samples_ns.begin(), samples_ns.end());
    double p99 = samples_ns[static_cast<size_t>(samples_ns.size() * 0.99)];
    double avg = (total_ms * 1e6) / static_cast<double>(iters);

    out->iterations = iters;
    out->total_ms = total_ms;
    out->avg_ns = avg;
    out->p99_ns = p99;
    out->ticks_per_sec = (total_ms > 0.0) ? (static_cast<double>(iters) / (total_ms / 1000.0)) : 0.0;
    return 0;
}

} // extern "C"
