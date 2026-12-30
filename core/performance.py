"""전략 성과 추적 및 가중치 자동 조정.

최근 N일 거래 데이터를 분석하여 전략별 승률/수익률을 계산하고,
가중치 조정안을 제안한다(자동 적용 아님, 대시보드에서 승인 필요).
"""
from __future__ import annotations
import json
import logging
from datetime import date, timedelta
from collections import defaultdict
from core.database import TradeDB
from config import (
    PERFORMANCE_LOOKBACK_DAYS,
    WEIGHT_ADJUST_STEP,
    MIN_STRATEGY_WEIGHT,
    MAX_STRATEGY_WEIGHT,
    STRATEGY_OFF_THRESHOLD,
    DEFAULT_STRATEGY_WEIGHTS,
)

logger = logging.getLogger(__name__)


class PerformanceTracker:
    """전략별 성과 추적 및 가중치 자동 조정."""

    def __init__(self, db: TradeDB):
        self.db = db

    def calculate_daily_stats(self, d: str | None = None) -> dict:
        d = d or date.today().isoformat()
        summary = self.db.get_daily_summary(d)
        trades = summary.get("trades", [])

        strategy_stats = defaultdict(lambda: {"wins": 0, "losses": 0, "even": 0, "total_pnl": 0, "count": 0})
        for trade in trades:
            signals = json.loads(trade.get("strategy_signals", "[]"))
            pnl = trade.get("pnl", 0) or 0
            primary = signals[0] if signals else "unknown"
            stats = strategy_stats[primary]
            stats["count"] += 1
            stats["total_pnl"] += pnl
            if pnl > 0:
                stats["wins"] += 1
            elif pnl < 0:
                stats["losses"] += 1
            else:
                stats["even"] += 1

        for strat, stats in strategy_stats.items():
            stats["win_rate"] = stats["wins"] / stats["count"] if stats["count"] > 0 else 0
            stats["avg_pnl"] = stats["total_pnl"] / stats["count"] if stats["count"] > 0 else 0

        return {"date": d, "summary": summary, "by_strategy": dict(strategy_stats)}

    def save_daily_stats(self, stats: dict):
        d = stats["date"]
        summary = stats["summary"]

        self.db.save_daily_pnl(d, {
            "total": summary.get("total", 0),
            "wins": summary.get("wins", 0),
            "losses": summary.get("losses", 0),
            "gross_profit": sum(t["pnl"] for t in summary.get("trades", []) if t["pnl"] > 0),
            "gross_loss": sum(t["pnl"] for t in summary.get("trades", []) if t["pnl"] <= 0),
            "net_pnl": summary.get("net_pnl", 0),
            "net_pnl_pct": summary.get("net_pnl_pct", 0),
            "strategy_breakdown": stats.get("by_strategy", {}),
        })

        from core.database import get_conn
        weights = self.db.get_strategy_weights()
        conn = get_conn()
        for strat, s in stats.get("by_strategy", {}).items():
            win_rate = s.get("win_rate", 0)
            avg_pnl = s.get("avg_pnl", 0)
            conn.execute(
                "INSERT OR REPLACE INTO strategy_performance (trade_date, strategy, trades_taken, wins, losses, avg_pnl_pct, win_rate, weight) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (d, strat, s["count"], s["wins"], s["losses"], avg_pnl, win_rate, weights.get(strat, 0)),
            )
        conn.commit()
        conn.close()

    def auto_adjust_weights(self, apply: bool = True) -> dict[str, float]:
        from core.database import get_conn
        current_weights = self.db.get_strategy_weights()
        lookback_start = (date.today() - timedelta(days=PERFORMANCE_LOOKBACK_DAYS)).isoformat()

        conn = get_conn()
        rows = conn.execute(
            "SELECT strategy, AVG(win_rate) as avg_win_rate, AVG(avg_pnl_pct) as avg_pnl, COUNT(*) as days "
            "FROM strategy_performance WHERE trade_date >= ? GROUP BY strategy",
            (lookback_start,),
        ).fetchall()
        conn.close()

        if not rows:
            logger.info("No performance data for adjustment")
            return current_weights

        new_weights = dict(current_weights)
        off_streaks = self._check_off_streaks()

        for row in rows:
            strat = row["strategy"]
            avg_wr = row["avg_win_rate"]
            avg_pnl = row["avg_pnl"]

            if strat not in new_weights:
                new_weights[strat] = DEFAULT_STRATEGY_WEIGHTS.get(strat, 0.2)

            if strat in off_streaks and off_streaks[strat] >= 3:
                new_weights[strat] = 0
                logger.warning("Strategy %s turned OFF (3-day losing streak below %.0f%%)", strat, STRATEGY_OFF_THRESHOLD * 100)
                continue

            if avg_wr >= 0.6 and avg_pnl > 0:
                new_weights[strat] = min(new_weights[strat] + WEIGHT_ADJUST_STEP, MAX_STRATEGY_WEIGHT)
            elif avg_wr < 0.4 or avg_pnl < 0:
                new_weights[strat] = max(new_weights[strat] - WEIGHT_ADJUST_STEP, MIN_STRATEGY_WEIGHT)

        total = sum(w for w in new_weights.values() if w > 0)
        if total > 0:
            new_weights = {k: v / total for k, v in new_weights.items()}

        if apply:
            self.db.save_strategy_weights(new_weights)
        logger.info("Weights proposed: %s (apply=%s)", {k: f"{v:.2f}" for k, v in new_weights.items()}, apply)
        return new_weights

    def _check_off_streaks(self) -> dict[str, int]:
        from core.database import get_conn
        conn = get_conn()
        rows = conn.execute(
            "SELECT strategy, trade_date, win_rate FROM strategy_performance ORDER BY strategy, trade_date DESC"
        ).fetchall()
        conn.close()

        streaks = {}
        current_strat = None
        streak = 0

        for row in rows:
            if row["strategy"] != current_strat:
                if current_strat:
                    streaks[current_strat] = streak
                current_strat = row["strategy"]
                streak = 0

            if row["win_rate"] < STRATEGY_OFF_THRESHOLD:
                streak += 1
            else:
                streaks[current_strat] = streak
                break

        if current_strat:
            streaks[current_strat] = streak

        return streaks

    def get_report_data(self) -> dict:
        weights = self.db.get_strategy_weights()
        pnl_history = self.db.get_pnl_history(30)
        recent_perf = self.db.get_recent_strategy_performance(PERFORMANCE_LOOKBACK_DAYS)
        return {
            "weights": weights,
            "pnl_history": pnl_history,
            "strategy_performance": recent_perf,
        }
