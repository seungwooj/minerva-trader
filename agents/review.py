"""포스트마켓 리뷰 에이전트.

리뷰 파일의 단일 소유자. 장 마감 후:
1. DB에서 거래 데이터 수집
2. Claude CLI로 AI 분석 (기존 AnalystAgent + ReviewCurator 통합)
3. {date}_review.md 하나만 생성
4. Slack 알림 + 대시보드 연동
"""
from __future__ import annotations

import json
import subprocess
import logging
from datetime import date as _date
from enum import Enum
from pathlib import Path

from agents.base import BaseAgent
from config import DASHBOARD_EXTERNAL_URL, CLAUDE_CLI_PATH
from core.database import get_conn

logger = logging.getLogger(__name__)

REVIEWS_DIR = Path(__file__).resolve().parent.parent / "reviews"
DASHBOARD_URL = f"{DASHBOARD_EXTERNAL_URL}/daily-review"

REVIEW_PROMPT = """너는 미국 주식 자동매매 봇 'Minerva Trader'의 리뷰 분석가야.
아래 거래 데이터를 분석해서 운영자가 다음 거래일에 참고할 상세 리뷰를 작성해줘.

규칙:
- 한국어로 작성
- Markdown 형식
- 아래 구조를 반드시 포함:
  1. 핵심 지표 (순 P&L, 승률, 총 거래 수, 미청산 수)
  2. 전략별 성과 분석 (각 전략의 진입/청산 건수, 수익률, 문제점)
  3. 주요 이슈 (손절, shutdown 매도, 오버나잇 등 비정상 상황)
  4. 개선 제안 (우선순위별로 구체적이고 실행 가능한 것만)
- 마지막에 반드시 아래 형식으로 액션 목록을 출력해. 한 줄에 JSON array로:
ACTION_LIST: [{{"key":"snake_case_id","title":"제목","description":"설명","priority":"critical 또는 high 또는 medium"}}]
- 액션은 구체적이고 실행 가능한 것만. 최대 5개, 임팩트 순.

--- 거래 데이터 ---
{data}

--- 전략 성과 ---
{strategy_perf}

--- 미청산 포지션 ---
{positions}

--- 시스템 상태 ---
{health}
"""


class ReviewState(Enum):
    WAITING = "waiting"
    COLLECTING = "collecting"
    ANALYZING = "analyzing"
    DONE = "done"


class ReviewAgent(BaseAgent):
    """리뷰 파일의 단일 소유자. reviews/{date}_review.md만 생성."""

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
            result = self._generate_review(today, data)

            self._review_state = ReviewState.DONE

            notifier = self.context["notifier"]
            action_count = len(result.get("actions", []))
            notifier._send_slack(
                f":clipboard: *리뷰 완료* | 수정 제안 {action_count}건\n"
                f"{DASHBOARD_URL}"
            )

            self.emit("review_complete", {
                "date": today,
                "action_count": action_count,
                "review_path": result["review_path"],
                "dashboard_url": DASHBOARD_URL,
            })
            logger.info("[review] Review complete for %s (%d actions)", today, action_count)

        except Exception as e:
            self._review_state = ReviewState.WAITING
            logger.error("[review] Review failed: %s", e, exc_info=True)
            self.emit("review_complete", {
                "date": today,
                "error": str(e),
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
            "trades": [dict(t) for t in trades],
            "total": total,
            "wins": wins,
            "losses": losses,
            "net_pnl": net_pnl,
            "win_rate": win_rate,
            "strat_perf": [dict(sp) for sp in strat_perf],
            "positions": [dict(p) for p in positions],
            "health_stats": health_stats,
        }

    def _generate_review(self, today: str, data: dict) -> dict:
        REVIEWS_DIR.mkdir(exist_ok=True)
        review_path = REVIEWS_DIR / f"{today}_review.md"

        ai_review = self._run_ai_analysis(data)

        if ai_review:
            review_content = ai_review["content"]
            actions = ai_review["actions"]
        else:
            logger.warning("[review] AI analysis failed, using rule-based fallback")
            review_content = self._build_fallback_review(today, data)
            actions = self._detect_actions(data)

        review_path.write_text(review_content, encoding="utf-8")
        logger.info("[review] Review saved: %s (%d chars)", review_path, len(review_content))

        if actions:
            self.context["db"].save_review_actions(today, actions)
            logger.info("[review] Saved %d actions", len(actions))

        self.context["db"].save_analyst_report(
            report=review_content[:5000],
            recommendations=json.dumps(actions, ensure_ascii=False),
            applied="pending",
        )

        return {"review_path": str(review_path), "actions": actions}

    def _run_ai_analysis(self, data: dict) -> dict | None:
        prompt = REVIEW_PROMPT.format(
            data=json.dumps(data["trades"][:50], indent=2, default=str, ensure_ascii=False)[:4000],
            strategy_perf=json.dumps(data["strat_perf"], indent=2, default=str, ensure_ascii=False),
            positions=json.dumps(data["positions"], indent=2, default=str, ensure_ascii=False),
            health=json.dumps(data["health_stats"], indent=2, default=str, ensure_ascii=False),
        )

        try:
            result = subprocess.run(
                [CLAUDE_CLI_PATH, "-p", prompt, "--output-format", "text"],
                capture_output=True,
                text=True,
                timeout=180,
            )
            if result.returncode != 0:
                logger.error("[review] Claude CLI failed (rc=%d): %s", result.returncode, result.stderr[:200])
                return None

            output = result.stdout.strip()
            if len(output) < 100:
                logger.error("[review] AI output too short (%d chars)", len(output))
                return None

            actions = []
            content_lines = []
            for line in output.split("\n"):
                if line.strip().startswith("ACTION_LIST:"):
                    raw = line.strip()[len("ACTION_LIST:"):].strip()
                    try:
                        actions = json.loads(raw)
                    except json.JSONDecodeError:
                        logger.warning("[review] Failed to parse ACTION_LIST: %s", raw[:100])
                else:
                    content_lines.append(line)

            content = "\n".join(content_lines).strip()
            return {"content": content, "actions": actions}

        except subprocess.TimeoutExpired:
            logger.error("[review] Claude CLI timed out")
            return None
        except FileNotFoundError:
            logger.error("[review] Claude CLI not found at: %s", CLAUDE_CLI_PATH)
            return None

    def _build_fallback_review(self, today: str, data: dict) -> str:
        md = f"# Daily Review — {today}\n\n"
        md += "## 핵심 지표\n"
        md += f"- 순 P&L: **${data['net_pnl']:.2f}**\n"
        md += f"- 승률: {data['win_rate']:.0f}% ({data['wins']}승 {data['losses']}패)\n"
        md += f"- 총 거래: {data['total']}건\n"
        md += f"- 미청산: {len(data['positions'])}개\n\n"

        md += "## 전략별 성과\n"
        for sp in data["strat_perf"]:
            md += (
                f"- **{sp['strategy']}**: {sp['trades_taken']}건, "
                f"승률 {sp['win_rate']*100:.0f}%, "
                f"평균 {sp['avg_pnl_pct']*100:.2f}%\n"
            )

        md += "\n## 주요 이슈\n"
        stop_losses = [t for t in data["trades"] if "stop_loss" in (t.get("exit_reason") or "")]
        if stop_losses:
            md += f"- 손절 {len(stop_losses)}건 발생\n"
        shutdowns = [t for t in data["trades"] if "shutdown" in (t.get("exit_reason") or "")]
        if shutdowns:
            md += f"- Shutdown 매도 {len(shutdowns)}건\n"
        if data["positions"]:
            symbols = [p.get("symbol", "?") for p in data["positions"]]
            md += f"- 오버나잇 보유: {', '.join(symbols)}\n"

        hs = data["health_stats"]
        md += f"\n## 시스템 상태\n"
        md += f"- 사이클: {hs.get('cycle_count', 0)}회\n"
        errors = hs.get("error_counts", {})
        if errors:
            md += f"- 에러: {json.dumps(errors, ensure_ascii=False)}\n"
        else:
            md += "- 에러 없음\n"

        return md

    def _detect_actions(self, data: dict) -> list[dict]:
        actions = []
        if data["win_rate"] < 40:
            actions.append({"key": "low_win_rate", "title": f"승률 {data['win_rate']:.0f}%",
                            "description": "승률 40% 미만 — 전략 임계값 검토 필요", "priority": "critical"})
        stop_losses = [t for t in data["trades"] if "stop_loss" in (t.get("exit_reason") or "")]
        if len(stop_losses) > data["total"] * 0.3:
            actions.append({"key": "excessive_stops", "title": f"손절 {len(stop_losses)}/{data['total']}건",
                            "description": "과다 손절 — 진입 조건 강화 필요", "priority": "critical"})
        if data["net_pnl"] < -5:
            actions.append({"key": "significant_loss", "title": f"순손실 ${data['net_pnl']:.2f}",
                            "description": "유의미한 손실 발생", "priority": "high"})
        return actions[:5]

    def reset_daily(self):
        self._review_state = ReviewState.WAITING

    def get_status(self) -> dict:
        status = super().get_status()
        status["review_state"] = self._review_state.value
        status["last_review_date"] = self._last_review_date
        return status
