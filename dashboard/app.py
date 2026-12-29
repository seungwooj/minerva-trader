import logging
from flask import Flask, render_template, jsonify
from core.database import TradeDB, get_conn

app = Flask(__name__)
db = TradeDB()
logger = logging.getLogger(__name__)


def _safe(fn):
    """Wrap a view so exceptions return a JSON error instead of a 500 HTML page."""
    from functools import wraps

    @wraps(fn)
    def wrapper(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except Exception as e:
            logger.exception("API error in %s", fn.__name__)
            return jsonify({"error": str(e)}), 500

    return wrapper


@app.route("/")
def index():
    return render_template("index.html")


@app.route("/api/positions")
@_safe
def api_positions():
    return jsonify(db.get_positions())


@app.route("/api/today")
@_safe
def api_today():
    return jsonify(db.get_daily_summary())


@app.route("/api/trades")
@_safe
def api_trades():
    return jsonify(db.get_today_trades())


@app.route("/api/pnl-history")
@_safe
def api_pnl_history():
    return jsonify(db.get_pnl_history(30))


@app.route("/api/weights")
@_safe
def api_weights():
    return jsonify(db.get_strategy_weights())


@app.route("/api/strategy-performance")
@_safe
def api_strategy_perf():
    return jsonify(db.get_recent_strategy_performance(10))


@app.route("/api/analyst-reports")
@_safe
def api_analyst_reports():
    conn = get_conn()
    rows = conn.execute(
        "SELECT * FROM analyst_reports ORDER BY created_at DESC LIMIT 7"
    ).fetchall()
    conn.close()
    return jsonify([dict(r) for r in rows])


@app.route("/api/system-status")
@_safe
def api_system_status():
    from main import get_system_status
    return jsonify(get_system_status())


@app.route("/api/config")
@_safe
def api_config():
    from config import (
        MARKET, TOTAL_CAPITAL_KRW, MAX_POSITION_RATIO, MAX_POSITIONS,
        STOP_LOSS_PCT, FORCE_CLOSE_MINUTES_BEFORE, SCAN_TOP_N,
        MIN_PRICE_USD, SCAN_INTERVAL_SEC, MIN_CONSENSUS_SCORE,
        VWAP_DEVIATION_ENTRY, VWAP_DEVIATION_EXIT,
        VOLUME_SPIKE_MULTIPLIER, ORB_WINDOW_MINUTES,
        PERFORMANCE_LOOKBACK_DAYS, WEIGHT_ADJUST_STEP,
        MIN_STRATEGY_WEIGHT, MAX_STRATEGY_WEIGHT, STRATEGY_OFF_THRESHOLD,
    )
    return jsonify({
        "market": MARKET,
        "total_capital_krw": TOTAL_CAPITAL_KRW,
        "max_position_ratio": MAX_POSITION_RATIO,
        "max_positions": MAX_POSITIONS,
        "stop_loss_pct": STOP_LOSS_PCT,
        "force_close_minutes_before": FORCE_CLOSE_MINUTES_BEFORE,
        "scan_top_n": SCAN_TOP_N,
        "min_price_usd": MIN_PRICE_USD,
        "scan_interval_sec": SCAN_INTERVAL_SEC,
        "min_consensus_score": MIN_CONSENSUS_SCORE,
        "vwap_deviation_entry": VWAP_DEVIATION_ENTRY,
        "vwap_deviation_exit": VWAP_DEVIATION_EXIT,
        "volume_spike_multiplier": VOLUME_SPIKE_MULTIPLIER,
        "orb_window_minutes": ORB_WINDOW_MINUTES,
        "performance_lookback_days": PERFORMANCE_LOOKBACK_DAYS,
        "weight_adjust_step": WEIGHT_ADJUST_STEP,
        "min_strategy_weight": MIN_STRATEGY_WEIGHT,
        "max_strategy_weight": MAX_STRATEGY_WEIGHT,
        "strategy_off_threshold": STRATEGY_OFF_THRESHOLD,
    })


def run_dashboard(host="0.0.0.0", port=8080):
    app.run(host=host, port=port, debug=False)
