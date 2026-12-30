"""포스트마켓 리뷰 에이전트.

장 마감 후 거래 데이터 수집 → 리뷰 마크다운 생성
→ ReviewCurator(Claude CLI)로 AI 큐레이션 → Slack/대시보드 연동.
"""
from __future__ import annotations

import json
import logging
from datetime import date as _date
from enum import Enum
from pathlib import Path

from agents.base import BaseAgent
from config import DASHBOARD_EXTERNAL_URL
from core.database import get_conn
from core.review_curator import ReviewCurator

logger = logging.getLogger(__name__)

REVIEWS_DIR = Path(__file__).resolve().parent.parent / "reviews"
DASHBOARD_URL = f"{DASHBOARD_EXTERNAL_URL}/daily-review"


class ReviewState(Enum):
    WAITING = "waiting"
    COLLECTING = "collecting"
    ANALYZING = "analyzing"
    CURATING = "curating"
    DONE = "done"


class ReviewAgent(BaseAgent):
    """장 종료 후 Daily Review 생성 + AI 큐레이터 실행."""

    def __init__(self, context: dict):
        super().__init__("review", context)
        self._review_state = ReviewState.WAITING
        self._last_review_date: str = ""

    def run(self):
        while self.is_running:
            events = self._pop_events("post_market")
            if events:
                today = _date.today().isoformat()
                if today != self._last_review_date:
                    self._execute_review(today)
                    self._last_review_date = today
            self._sleep(60)

    def _execute_review(self, today: str):
        logger.info("[review] Starting daily review for %s", today)
        try:
            self._review_state = ReviewState.COLLECTING
            data = self._collect_data(today)

            self._review_state = ReviewState.ANALYZING
            review_path = self._generate_review_md(today, data)

            self._review_state = ReviewState.CURATING
            stats = self.context["tracker"].calculate_daily_stats()
            result = self._run_ai_curator(review_path, stats)

            self._review_state = ReviewState.DONE
            action_count = len(result.get("actions", [])) if result else 0

            notifier = self.context["notifier"]
            if result:
                notifier._send_slack(
                    f":clipboard: *리뷰 완료* | 수정 제안 {action_count}건\n"
                    f"{DASHBOARD_URL}"
                )
            else:
                logger.warning("[review] Curator failed — full review only")

            self.emit("review_complete", {
                "date": today,
                "action_count": action_count,
                "review_path": str(review_path),
                "dashboard_url": DASHBOARD_URL,
                "curator_ok": result is not None,
            })
            logger.info("[review] Review complete for %s (%d actions)", today, action_count)

        except Exception as e:
            self._review_state = ReviewState.WAITING
            logger.error("[review] Review failed: %s", e, exc_info=True)
            self.emit("review_complete", {
                "date": today,
                "error": str(e),
                "curator_ok": False,
            })

    def _collect_data(self, today: str) -> dict:
        db = self.context["db"]
        conn = get_conn()
        try:
            trades = conn.execute(
                "SELECT * FROM trade_details WHERE trade_date = ?", (today,)
            ).fetchall()
            strat_perf = conn.execute(
                "SELECT * FROM strategy_performance WHERE trade_date = ?", (today,)
            ).fetchall()
        finally:
            conn.close()

        positions = db.get_positions()
        health_stats = self.context["health"].get_stats()

        total = len(trades)
        wins = sum(1 for t in trades if (t["pnl_pct"] or 0) > 0)
        losses = sum(1 for t in trades if (t["pnl_pct"] or 0) < 0)
        net_pnl = sum(t["pnl"] or 0 for t in trades)
        win_rate = (wins / total * 100) if total else 0

        return {
            "today": today,
            "trades": trades,
            "total": total,
            "wins": wins,
            "losses": losses,
            "net_pnl": net_pnl,
            "win_rate": win_rate,
            "strat_perf": strat_perf,
            "positions": positions,
            "health_stats": health_stats,
        }

    def _generate_review_md(self, today: str, data: dict) -> Path:
        REVIEWS_DIR.mkdir(exist_ok=True)

        review_md = f"""# Daily Review — {today}

## 거래 요약
- 총 거래: {data['total']}건 (승: {data['wins']}, 패: {data['losses']}, 승률: {data['win_rate']:.0f}%)
- 순 손익: ${data['net_pnl']:.2f}
- 미청산 포지션: {len(data['positions'])}개

## 전략별 성과
"""
        for sp in data["strat_perf"]:
            review_md += (
                f"- **{sp['strategy']}**: {sp['trades_taken']}건, "
                f"승률 {sp['win_rate']*100:.0f}%, "
                f"평균 수익 {sp['avg_pnl_pct']*100:.2f}%\n"
            )

        review_md += "\n## 주요 이슈\n_(자동 분석)_\n"
        if any((t["pnl_pct"] or 0) <= -0.01 for t in data["trades"]):
            review_md += "- 손절 발생 종목 있음\n"
        if len(data["positions"]) > 0:
            review_md += f"- {len(data['positions'])}개 종목 미청산 (오버나이트)\n"

        hs = data["health_stats"]
        review_md += f"\n## 시스템 상태\n"
        review_md += f"- 총 사이클: {hs['cycle_count']}회\n"
        review_md += f"- 에러: {json.dumps(hs['error_counts'], ensure_ascii=False)}\n"

        review_path = REVIEWS_DIR / f"{today}_review.md"
        review_path.write_text(review_md, encoding="utf-8")
        logger.info("[review] Full review saved: %s", review_path)
        return review_path

    def _run_ai_curator(self, review_path: Path, stats: dict) -> dict | None:
        try:
            curator = ReviewCurator(self.context["db"])
            return curator.curate(review_path, stats)
        except Exception as e:
            logger.error("[review] Curator error: %s", e)
            return None

    def reset_daily(self):
        self._review_state = ReviewState.WAITING

    def get_status(self) -> dict:
        status = super().get_status()
        status["review_state"] = self._review_state.value
        status["last_review_date"] = self._last_review_date
        return status
