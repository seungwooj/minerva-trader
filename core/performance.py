"""전략 성과 추적.

최근 N일 거래 데이터를 분석하여 전략별 승률/수익률을 계산한다.
"""
from __future__ import annotations
import json
import logging
import threading
from collections import defaultdict
from core.database import TradeDB, session_date
from config import PERFORMANCE_LOOKBACK_DAYS

logger = logging.getLogger(__name__)

# 장 마감 집계와 늦게 온 체결의 재집계가 겹치지 않게 한다
_STATS_LOCK = threading.Lock()


class PerformanceTracker:
    """전략별 성과 추적 및 가중치 자동 조정."""

    def __init__(self, db: TradeDB):
        self.db = db

    def calculate_daily_stats(self, d: str | None = None) -> dict:
        d = d or session_date()
        summary = self.db.get_daily_summary(d)
        trades = summary.get("trades", [])

        strategy_stats = defaultdict(lambda: {"wins": 0, "losses": 0, "even": 0, "total_pnl": 0, "total_pnl_pct": 0, "count": 0})
        for trade in trades:
            signals = json.loads(trade.get("strategy_signals", "[]"))
            pnl = trade.get("pnl", 0) or 0
            primary = signals[0] if signals else "unknown"
            stats = strategy_stats[primary]
            stats["count"] += 1
            stats["total_pnl"] += pnl
            stats["total_pnl_pct"] += trade.get("pnl_pct", 0) or 0
            if pnl > 0:
                stats["wins"] += 1
            elif pnl < 0:
                stats["losses"] += 1
            else:
                stats["even"] += 1

        for strat, stats in strategy_stats.items():
            stats["win_rate"] = stats["wins"] / stats["count"] if stats["count"] > 0 else 0
            stats["avg_pnl"] = stats["total_pnl"] / stats["count"] if stats["count"] > 0 else 0
            stats["avg_pnl_pct"] = stats["total_pnl_pct"] / stats["count"] if stats["count"] > 0 else 0

        return {"date": d, "summary": summary, "by_strategy": dict(strategy_stats)}

    def save_daily_stats(self, stats: dict):
        with _STATS_LOCK:
            # 계산 뒤에 반영된 체결을 놓치지 않게 다시 읽는다
            self._write_daily_stats(self.calculate_daily_stats(stats["date"]))

    def refresh_daily_stats(self, d: str):
        """이미 집계한 날의 거래가 체결 정보로 바뀌면 다시 집계한다. 집계 전이면 아무것도 하지 않는다."""
        with _STATS_LOCK:
            if self.db.has_daily_pnl(d):
                self._write_daily_stats(self.calculate_daily_stats(d))

    def _write_daily_stats(self, stats: dict):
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
        conn = get_conn()
        for strat, s in stats.get("by_strategy", {}).items():
            win_rate = s.get("win_rate", 0)
            avg_pnl_pct = s.get("avg_pnl_pct", 0)
            conn.execute(
                "INSERT OR REPLACE INTO strategy_performance (trade_date, strategy, trades_taken, wins, losses, avg_pnl_pct, win_rate, weight) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (d, strat, s["count"], s["wins"], s["losses"], avg_pnl_pct, win_rate, 0),
            )
        conn.commit()
        conn.close()

    def get_report_data(self) -> dict:
        pnl_history = self.db.get_pnl_history(30)
        recent_perf = self.db.get_recent_strategy_performance(PERFORMANCE_LOOKBACK_DAYS)
        return {
            "pnl_history": pnl_history,
            "strategy_performance": recent_perf,
        }
