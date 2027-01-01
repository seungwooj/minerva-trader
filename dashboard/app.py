import logging
import re
import threading
from datetime import datetime
from flask import Flask, render_template, jsonify, request
from core import impl_engine
from core.database import TradeDB, get_conn, session_date, SESSION_DATE_SQL

app = Flask(__name__)
db = TradeDB()
logger = logging.getLogger(__name__)
_submit_lock = threading.Lock()  # 트리거 파일 쓰기와 처리가 겹치지 않게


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
        to_date = to_param or session_date()
        conn = get_conn()
        rows = conn.execute(
            f"SELECT * FROM trade_details WHERE {SESSION_DATE_SQL} >= ? AND {SESSION_DATE_SQL} <= ?",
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
        f"SELECT {SESSION_DATE_SQL} as trade_date, COUNT(*) as count FROM trade_details GROUP BY 1 ORDER BY 1 DESC"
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
            query = f"SELECT * FROM trade_details WHERE {SESSION_DATE_SQL} = ?"
            params = [date_param]
        else:
            to_date = to_param or date_param or session_date()
            query = f"SELECT * FROM trade_details WHERE {SESSION_DATE_SQL} >= ? AND {SESSION_DATE_SQL} <= ?"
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
    from core.registry import get_status
    status = get_status()
    return jsonify(dict(status) if status else {})


@app.route("/api/health")
@_safe
def api_health():
    from core.registry import get_health, get_status
    health = get_health()
    if health:
        data = health.get_stats()
        status = get_status()
        data["system"] = dict(status) if status else {}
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
        PERFORMANCE_LOOKBACK_DAYS,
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
    })



@app.route("/api/daily-review/<date>")
@_safe
def api_daily_review(date):
    import re
    from pathlib import Path
    reviews_dir = Path(__file__).parent.parent / "reviews"
    review_file = reviews_dir / f"{date}_review.md"
    if not review_file.exists():
        return jsonify({"error": "No review found for this date"}), 404
    content = review_file.read_text(encoding="utf-8")

    recs = []
    in_rec = False
    current_priority = "medium"
    prio_map = {"critical": "critical", "high": "high", "medium": "medium"}
    for line in content.split("\n"):
        if re.match(r"^#{1,3}\s.*개선\s*권고", line):
            in_rec = True
            continue
        if in_rec and re.match(r"^#{1,2}\s", line) and "개선" not in line and "Critical" not in line and "High" not in line and "Medium" not in line:
            break
        if in_rec:
            prio_match = re.match(r"^###\s*(Critical|High|Medium)", line, re.IGNORECASE)
            if prio_match:
                current_priority = prio_map.get(prio_match.group(1).lower(), "medium")
                continue
            m = re.match(r"^-\s*\*\*#?(\d+)\*\*\s*(.+)", line)
            if not m:
                m = re.match(r"^(\d+)\.\s*\*\*(.+?)\*\*\s*[:\-—]\s*(.+)", line)
                if m:
                    recs.append({"action_key": f"rec_{m.group(1)}", "title": m.group(2).strip(), "description": m.group(3).strip(), "priority": current_priority})
                    continue
            if m:
                num = m.group(1)
                rest = m.group(2).strip()
                parts = re.split(r"\s*—\s*|\s+-\s+", rest, maxsplit=1)
                title = parts[0].strip()
                desc = parts[1].strip() if len(parts) > 1 else title
                recs.append({"action_key": f"rec_{num}", "title": title, "description": desc, "priority": current_priority})
    if recs:
        # 리뷰 파일이 다시 쓰였으면 아직 결정하지 않은 항목은 파일 번호에 맞춘다
        db.replace_pending_review_actions(date, recs)

    return jsonify({"date": date, "content": content})


@app.route("/api/daily-reviews")
@_safe
def api_daily_reviews_list():
    from pathlib import Path
    reviews_dir = Path(__file__).parent.parent / "reviews"
    if not reviews_dir.exists():
        return jsonify([])
    files = sorted(reviews_dir.glob("*_review.md"), reverse=True)
    return jsonify([{"date": f.stem.replace("_review", ""), "filename": f.name} for f in files])


@app.route("/api/review-actions/<date>")
@_safe
def api_review_actions(date):
    actions = db.get_review_actions(date)
    return jsonify(actions)


@app.route("/api/review-actions/<date>/submission")
@_safe
def api_review_submission(date):
    return jsonify({"submitted_at": db.get_review_submitted_at(date)})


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


@app.route("/api/review-actions/<date>/implementation-status")
@_safe
def api_implementation_status(date):
    actions = db.get_review_actions(date)
    result = []
    for a in actions:
        item = {
            "action_key": a["action_key"],
            "title": a["title"],
            "status": a["status"],
        }
        try:
            item["implementation_status"] = a.get("implementation_status", "none")
            item["pr_number"] = a.get("pr_number")
            item["branch_name"] = a.get("branch_name")
            item["commit_sha"] = a.get("commit_sha")
            item["implementation_note"] = a.get("implementation_note")
        except Exception:
            item["implementation_status"] = "unknown"
            item["pr_number"] = None
            item["branch_name"] = None
        result.append(item)
    return jsonify(result)


@app.route("/api/review-actions/<date>/reset", methods=["POST"])
@_safe
def api_reset_review_actions(date):
    actions = db.get_review_actions(date)
    reset_count = 0
    for a in actions:
        if a["status"] != "pending":
            db.resolve_review_action(a["id"], "pending")
            reset_count += 1
    return jsonify({"result": "reset", "count": reset_count})


@app.route("/api/review-actions/<date>/submit", methods=["POST"])
@_safe
def api_submit_review_decisions(date):
    import requests, os, json
    from datetime import datetime as dt
    actions = db.get_review_actions(date)
    if not actions:
        return jsonify({"error": "No actions found"}), 404

    approved = [a for a in actions if a["status"] == "approved"]
    rejected = [a for a in actions if a["status"] == "rejected"]
    pending = [a for a in actions if a["status"] == "pending"]

    lines = [f":clipboard: *{date} 리뷰 결정 전송*\n"]
    if approved:
        lines.append(f":white_check_mark: *승인 ({len(approved)}건)*")
        for a in approved:
            lines.append(f"  • {a['title']}: {a.get('description','')}")
    if rejected:
        lines.append(f":x: *거부 ({len(rejected)}건)*")
        for a in rejected:
            lines.append(f"  • {a['title']}: {a.get('description','')}")
    if pending:
        lines.append(f":hourglass_flowing_sand: *미결정 ({len(pending)}건)*")
        for a in pending:
            lines.append(f"  • {a['title']}")

    if approved:
        lines.append(f"\n> 승인된 {len(approved)}건의 구현을 요청합니다.")

    token = os.getenv("SLACK_BOT_TOKEN", "")
    channel = os.getenv("SLACK_CHANNEL_ID", "")
    slack_error = None
    if token and channel:
        try:
            requests.post("https://slack.com/api/chat.postMessage",
                          headers={"Authorization": f"Bearer {token}"},
                          json={"channel": channel, "text": "\n".join(lines)},
                          timeout=impl_engine.SLACK_TIMEOUT_SEC)
        except Exception as e:
            logger.error("Slack send failed: %s", e)
            slack_error = str(e)

    trigger_items = []
    for a in actions:
        if a["status"] in ("approved", "rejected"):
            trigger_items.append({
                "action_id": a["id"],
                "action_key": a["action_key"],
                "title": a["title"],
                "description": a.get("description", ""),
                "status": a["status"],
                "priority": a.get("priority", "medium"),
            })
    implementation = None
    engine_error = None
    if trigger_items:
        try:
            with _submit_lock:
                impl_engine.TRIGGER_FILE.parent.mkdir(parents=True, exist_ok=True)
                with open(impl_engine.TRIGGER_FILE, "w") as f:
                    json.dump({
                        "review_date": date,
                        "submitted_at": dt.now().isoformat(),
                        "items": trigger_items,
                    }, f, ensure_ascii=False, indent=2)
                implementation = impl_engine.process_trigger()
            if implementation is None:
                raise RuntimeError("트리거 파일을 읽지 못함")
        except Exception as e:
            logger.exception("implementation engine failed for %s", date)
            engine_error = f"{type(e).__name__}: {e}"

    # 구현 요청 처리에 실패하면 다시 보낼 수 있게 전송 기록을 남기지 않는다
    if not engine_error:
        db.mark_review_submitted(date)

    return jsonify({
        "result": "submitted",
        "approved": len(approved),
        "rejected": len(rejected),
        "pending": len(pending),
        "implementation": implementation,
        "engine_error": engine_error,
        "slack_error": slack_error,
    })


@app.route("/api/proxy/holdings")
@_safe
def api_proxy_holdings():
    from core.registry import get_client
    client = get_client()
    if not client:
        return jsonify({"error": "Bot not running"}), 503
    return jsonify(client.get_holding_items())


@app.route("/api/proxy/buying-power")
@_safe
def api_proxy_buying_power():
    from core.registry import get_client
    client = get_client()
    if not client:
        return jsonify({"error": "Bot not running"}), 503
    return jsonify(client.get_buying_power())


@app.route("/api/proxy/market-calendar")
@_safe
def api_proxy_calendar():
    from core.registry import get_client
    client = get_client()
    if not client:
        return jsonify({"error": "Bot not running"}), 503
    return jsonify(client.get_us_market_calendar())


# ── 백테스트용 과거 시세 ───────────────────────────────────
# 토스 토큰은 클라이언트당 하나라 다른 프로세스가 직접 조회할 수 없다. 봇의 클라이언트를 거친다.
# 거래 스레드와 호출 한도를 나눠 쓰므로 장중에는 거절한다.

_SYMBOL_RE = re.compile(r"[A-Z0-9][A-Z0-9.\-]{0,11}")


def _history_client():
    """(client, None) 또는 (None, 오류 응답)."""
    from core.registry import get_client, get_status
    client = get_client()
    if not client:
        return None, (jsonify({"error": "Bot not running"}), 503)
    if (get_status() or {}).get("market_open"):
        return None, (jsonify({"error": "장중에는 과거 시세를 조회할 수 없습니다"}), 409)
    return client, None


@app.route("/api/proxy/candles")
@_safe
def api_proxy_candles():
    client, error = _history_client()
    if error:
        return error
    symbol = request.args.get("symbol", "").upper()
    before = request.args.get("before")
    count = request.args.get("count", default=200, type=int)
    interval = request.args.get("interval", "1m")
    if interval not in ("1m", "1d"):
        return jsonify({"error": "interval 은 1m 또는 1d 여야 합니다"}), 400
    if not _SYMBOL_RE.fullmatch(symbol) or not 1 <= count <= 200:
        return jsonify({"error": "symbol 또는 count(1~200)가 잘못됐습니다"}), 400
    if before:
        try:
            if datetime.fromisoformat(before).tzinfo is None:
                raise ValueError
        except ValueError:
            return jsonify({"error": "before 는 시간대가 있는 ISO 8601 이어야 합니다"}), 400
    return jsonify(client.get_candles(symbol, interval=interval, count=count, before=before))


@app.route("/api/proxy/rankings")
@_safe
def api_proxy_rankings():
    client, error = _history_client()
    if error:
        return error
    return jsonify(client.get_rankings(rank_type="MARKET_TRADING_AMOUNT"))


@app.route("/api/proxy/stocks")
@_safe
def api_proxy_stocks():
    client, error = _history_client()
    if error:
        return error
    symbols = request.args.get("symbols", "").upper().split(",")
    if not 1 <= len(symbols) <= 200 or not all(_SYMBOL_RE.fullmatch(s) for s in symbols):
        return jsonify({"error": "symbols(콤마 구분, 최대 200개)가 잘못됐습니다"}), 400
    return jsonify(client.get_stocks(symbols))


def run_dashboard(host="0.0.0.0", port=8080):
    app.run(host=host, port=port, debug=False)
