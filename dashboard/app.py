import json
import logging
from flask import Flask, render_template, jsonify, request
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


@app.route("/api/summary")
@_safe
def api_summary():
    """Period summary: ?date=YYYY-MM-DD or ?from=...&to=..."""
    date_param = request.args.get("date")
    from_param = request.args.get("from")
    to_param = request.args.get("to")

    if date_param:
        return jsonify(db.get_daily_summary(date_param))

    if from_param:
        to_date = to_param or __import__("datetime").date.today().isoformat()
        conn = get_conn()
        rows = conn.execute(
            "SELECT * FROM trade_details WHERE trade_date >= ? AND trade_date <= ?",
            (from_param, to_date),
        ).fetchall()
        conn.close()
        if not rows:
            return jsonify({"from": from_param, "to": to_date, "total": 0, "wins": 0, "losses": 0, "net_pnl": 0, "win_rate": 0})
        trades = [dict(r) for r in rows]
        wins = [t for t in trades if t["pnl"] > 0]
        losses = [t for t in trades if t["pnl"] <= 0]
        net_pnl = sum(t["pnl"] for t in trades)
        return jsonify({
            "from": from_param,
            "to": to_date,
            "total": len(trades),
            "wins": len(wins),
            "losses": len(losses),
            "win_rate": len(wins) / len(trades) if trades else 0,
            "net_pnl": net_pnl,
            "net_pnl_pct": sum(t["pnl_pct"] for t in trades) / len(trades) if trades else 0,
        })

    return jsonify(db.get_daily_summary())


@app.route("/api/trade-dates")
@_safe
def api_trade_dates():
    """List all dates that have trades."""
    conn = get_conn()
    rows = conn.execute(
        "SELECT trade_date, COUNT(*) as count FROM trade_details GROUP BY trade_date ORDER BY trade_date DESC"
    ).fetchall()
    conn.close()
    return jsonify([{"date": r["trade_date"], "count": r["count"]} for r in rows])


@app.route("/api/trades")
@_safe
def api_trades():
    date_param = request.args.get("date")
    from_param = request.args.get("from")
    to_param = request.args.get("to")
    page = int(request.args.get("page", 1))
    per_page = int(request.args.get("per_page", 20))
    strategy = request.args.get("strategy")

    if date_param or from_param:
        conn = get_conn()
        if date_param:
            query = "SELECT * FROM trade_details WHERE trade_date = ?"
            params = [date_param]
        else:
            to_date = to_param or date_param or __import__("datetime").date.today().isoformat()
            query = "SELECT * FROM trade_details WHERE trade_date >= ? AND trade_date <= ?"
            params = [from_param, to_date]

        if strategy:
            query += " AND strategy_signals LIKE ?"
            params.append(f'%"{strategy}"%')

        count_query = query.replace("SELECT *", "SELECT COUNT(*)")
        total = conn.execute(count_query, params).fetchone()[0]

        query += " ORDER BY exit_time DESC LIMIT ? OFFSET ?"
        params.extend([per_page, (page - 1) * per_page])
        rows = conn.execute(query, params).fetchall()
        conn.close()
        return jsonify({
            "trades": [dict(r) for r in rows],
            "total": total,
            "page": page,
            "per_page": per_page,
            "total_pages": (total + per_page - 1) // per_page,
        })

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


@app.route("/api/health")
@_safe
def api_health():
    from main import get_health, get_system_status
    health = get_health()
    if health:
        data = health.get_stats()
        data["system"] = get_system_status()
        return jsonify(data)
    return jsonify({"error": "Health monitor not initialized"}), 503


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


@app.route("/review")
def review_page():
    return render_template("review.html")


@app.route("/daily-review")
def daily_review_page():
    return render_template("daily_review.html")


@app.route("/api/daily-review/<date>")
@_safe
def api_daily_review(date):
    from pathlib import Path
    reviews_dir = Path(__file__).parent.parent / "reviews"
    # executive summary 우선 로드
    summary_file = reviews_dir / f"{date}_summary.md"
    full_review_file = None
    for f in sorted(reviews_dir.glob(f"{date}*_review.md"), reverse=True):
        full_review_file = f
        break
    if not summary_file.exists() and not full_review_file:
        return jsonify({"error": "No review found for this date"}), 404
    summary = summary_file.read_text(encoding="utf-8") if summary_file.exists() else None
    full_review = full_review_file.read_text(encoding="utf-8") if full_review_file else None
    return jsonify({
        "date": date,
        "summary": summary,
        "full_review": full_review,
        "content": summary or full_review,
    })


@app.route("/api/daily-reviews")
@_safe
def api_daily_reviews_list():
    from pathlib import Path
    reviews_dir = Path(__file__).parent.parent / "reviews"
    if not reviews_dir.exists():
        return jsonify([])
    files = sorted(reviews_dir.glob("*.md"), reverse=True)
    return jsonify([{"date": f.stem.split("_")[0], "filename": f.name} for f in files])


@app.route("/api/review-actions/<date>")
@_safe
def api_review_actions(date):
    actions = db.get_review_actions(date)
    return jsonify(actions)


@app.route("/api/review-actions/<int:action_id>/approve", methods=["POST"])
@_safe
def api_approve_review_action(action_id):
    db.resolve_review_action(action_id, "approved")
    return jsonify({"result": "approved", "id": action_id})


@app.route("/api/review-actions/<int:action_id>/reject", methods=["POST"])
@_safe
def api_reject_review_action(action_id):
    db.resolve_review_action(action_id, "rejected")
    return jsonify({"result": "rejected", "id": action_id})


@app.route("/api/review-actions/<date>/approve-all", methods=["POST"])
@_safe
def api_approve_all_review_actions(date):
    actions = db.get_review_actions(date)
    approved = 0
    for a in actions:
        if a["status"] == "pending":
            db.resolve_review_action(a["id"], "approved")
            approved += 1
    return jsonify({"result": "approved_all", "count": approved})


@app.route("/api/proposal")
@_safe
def api_proposal():
    proposal = db.get_pending_proposal()
    if not proposal:
        return jsonify({"status": "none"})
    proposal["current_weights"] = json.loads(proposal["current_weights"])
    proposal["proposed_weights"] = json.loads(proposal["proposed_weights"])
    return jsonify(proposal)


@app.route("/api/proposal/<int:pid>/approve", methods=["POST"])
@_safe
def api_approve(pid):
    proposal = db.get_pending_proposal()
    if not proposal or proposal["id"] != pid:
        return jsonify({"error": "No matching pending proposal"}), 404
    proposed = json.loads(proposal["proposed_weights"])
    db.save_strategy_weights(proposed)
    db.resolve_proposal(pid, "approved")
    from main import get_aggregator
    agg = get_aggregator()
    if agg:
        agg.update_weights(proposed)
    return jsonify({"result": "approved", "weights": proposed})


@app.route("/api/proposal/<int:pid>/reject", methods=["POST"])
@_safe
def api_reject(pid):
    proposal = db.get_pending_proposal()
    if not proposal or proposal["id"] != pid:
        return jsonify({"error": "No matching pending proposal"}), 404
    db.resolve_proposal(pid, "rejected")
    return jsonify({"result": "rejected"})


@app.route("/api/proxy/holdings")
@_safe
def api_proxy_holdings():
    """봇의 토큰을 사용해 보유종목 조회 (별도 토큰 발급 불필요)."""
    from main import get_client
    client = get_client()
    if not client:
        return jsonify({"error": "Bot not running"}), 503
    return jsonify(client.get_holding_items())


@app.route("/api/proxy/buying-power")
@_safe
def api_proxy_buying_power():
    from main import get_client
    client = get_client()
    if not client:
        return jsonify({"error": "Bot not running"}), 503
    return jsonify(client.get_buying_power())


@app.route("/api/proxy/market-calendar")
@_safe
def api_proxy_calendar():
    from main import get_client
    client = get_client()
    if not client:
        return jsonify({"error": "Bot not running"}), 503
    return jsonify(client.get_us_market_calendar())


def run_dashboard(host="0.0.0.0", port=8080):
    app.run(host=host, port=port, debug=False)
