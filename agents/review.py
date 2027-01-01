"""포스트마켓 리뷰 에이전트.

리뷰 파일의 단일 소유자. 장 마감 후:
1. DB에서 거래 데이터 수집
2. Claude CLI로 AI 분석 (기존 AnalystAgent + ReviewCurator 통합)
3. {date}_review.md 하나만 생성
4. Slack 알림 + 대시보드 연동
"""
from __future__ import annotations

import json
import re
import subprocess
import logging
from enum import Enum
from pathlib import Path

from agents.base import BaseAgent
from config import DASHBOARD_EXTERNAL_URL, CLAUDE_CLI_PATH
from core.database import get_conn, session_date, SESSION_DATE_SQL

logger = logging.getLogger(__name__)

REVIEWS_DIR = Path(__file__).resolve().parent.parent / "reviews"
DASHBOARD_URL = DASHBOARD_EXTERNAL_URL

REVIEW_PROMPT = """너는 미국 주식 자동매매 봇 'Minerva Trader'의 리뷰 분석가야.
아래 거래 데이터를 분석해서 운영자가 다음 거래일에 참고할 상세 리뷰를 작성해줘.

규칙:
- 한국어로 작성
- Markdown 형식
- 아래 구조를 반드시 포함:
  1. 핵심 지표 (순 P&L, 승률, 총 거래 수, 미청산 수)
  2. 전략별 성과 분석 (각 전략의 진입/청산 건수, 수익률, 문제점)
  3. 주요 이슈 (손절, shutdown 매도, 오버나잇 등 비정상 상황)
- '문제 확인', '해결 방안', '개선 권고' 섹션은 본문에 쓰지 마. 아래 ACTION_LIST로 자동 생성된다.
- 마지막에 반드시 아래 형식으로 액션 목록을 출력해. 한 줄에 JSON array로 (없으면 빈 array):
ACTION_LIST: [{{"title":"제목","problem":"확인한 문제","solution":"해결 방안","description":"개선 권고 요약","priority":"critical 또는 high 또는 medium"}}]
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


PRIORITY_LABELS = {"critical": "Critical", "high": "High", "medium": "Medium"}


def _one_line(value) -> str:
    # 대시보드 파서는 항목을 한 줄로 읽고, ✅는 '해결됨' 표시로 해석한다
    return " ".join(str(value or "").replace("**", "").replace("✅", "").split())


def render_action_sections(content: str, actions: list[dict]) -> tuple[str, list[dict]]:
    """대시보드 파서 형식의 세 섹션을 붙이고, 같은 번호의 rec_N 액션을 돌려준다."""
    body = []
    skip_level = 0
    for line in content.split("\n"):
        heading = re.match(r"^(#{1,6})\s+(.*)", line)
        if heading:
            level = len(heading.group(1))
            if level <= skip_level:
                skip_level = 0
            # 본문에 같은 이름의 섹션이 있으면 번호가 어긋나므로 제거한다
            if not skip_level and level >= 2 and re.search(r"문제\s*확인|해결\s*방안|개선\s*권고", heading.group(2)):
                skip_level = level
        if not skip_level:
            body.append(line)
    content = "\n".join(body).strip()

    rows, problems, solutions = [], [], []
    order = list(PRIORITY_LABELS)

    def priority_of(action):
        value = str(action.get("priority", "")).lower()
        return value if value in PRIORITY_LABELS else "medium"

    for num, action in enumerate(sorted(actions, key=lambda a: order.index(priority_of(a))), 1):
        # 파서가 " — "로 제목과 설명을 나누므로 제목에는 남기지 않는다
        title = re.sub(r"\s+-\s+|\s*—\s*", ", ", _one_line(action.get("title"))).strip(" ,-") or f"항목 {num}"
        description = _one_line(action.get("description")) or title
        problems.append(f"{num}. **{title}** — {_one_line(action.get('problem')) or description}")
        solutions.append(f"{num}. **{title}** — {_one_line(action.get('solution')) or description}")
        rows.append({"action_key": f"rec_{num}", "title": title,
                     "description": description, "priority": priority_of(action)})

    if not rows:
        return content + "\n", rows

    recs = []
    for priority, label in PRIORITY_LABELS.items():
        group = [f"- **#{r['action_key'][4:]}** {r['title']} — {r['description']}"
                 for r in rows if r["priority"] == priority]
        if group:
            recs.append(f"### {label}\n\n" + "\n".join(group))

    content += ("\n\n## 문제 확인\n\n" + "\n".join(problems)
                + "\n\n## 해결 방안\n\n" + "\n".join(solutions)
                + "\n\n## 개선 권고\n\n" + "\n\n".join(recs) + "\n")
    return content, rows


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
                today = session_date()
                if today != self._last_review_date:
                    self._execute_review(today, events[-1].data.get("health_stats"))
                    self._last_review_date = today
            self._sleep(60)

    def _execute_review(self, today: str, health_stats: dict | None = None):
        logger.info("[review] Starting daily review for %s", today)
        try:
            self._review_state = ReviewState.COLLECTING
            data = self._collect_data(today, health_stats)

            self._review_state = ReviewState.ANALYZING
            result = self._generate_review(today, data)

            self._review_state = ReviewState.DONE

            # 알림은 review_complete 이벤트를 받는 SlackAgent만 보낸다
            action_count = len(result.get("actions", []))
            self.emit("review_complete", {
                "date": today,
                "action_count": action_count,
                "ai_failed": result["ai_failed"],
                "actions_failed": result["actions_failed"],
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

    def _collect_data(self, today: str, health_stats: dict | None = None) -> dict:
        db = self.context["db"]
        conn = get_conn()
        try:
            trades = conn.execute(
                f"SELECT * FROM trade_details WHERE {SESSION_DATE_SQL} = ?", (today,)
            ).fetchall()
            strat_perf = conn.execute(
                "SELECT * FROM strategy_performance WHERE trade_date = ?", (today,)
            ).fetchall()
        finally:
            conn.close()

        positions = db.get_positions()
        # post_market 이벤트에 담긴 값은 일일 초기화 전에 저장한 통계다
        if health_stats is None:
            health_stats = self.context["health"].get_stats()

        total = len(trades)
        wins = sum(1 for t in trades if (t["pnl_pct"] or 0) > 0)
        losses = sum(1 for t in trades if (t["pnl_pct"] or 0) < 0)
        net_pnl = sum(t["pnl"] or 0 for t in trades)
        even = total - wins - losses
        win_rate = (wins / total * 100) if total else 0

        return {
            "today": today,
            "trades": [dict(t) for t in trades],
            "total": total,
            "wins": wins,
            "losses": losses,
            "even": even,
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

        actions_failed = False
        if ai_review:
            review_content = ai_review["content"]
            actions = ai_review["actions"]
            actions_failed = actions is None
            actions = actions or []
        else:
            logger.warning("[review] AI analysis failed, using rule-based fallback")
            review_content = self._build_fallback_review(today, data)
            actions = self._detect_actions(data)

        review_content, actions = render_action_sections(review_content, actions)
        review_path.write_text(review_content, encoding="utf-8")
        logger.info("[review] Review saved: %s (%d chars)", review_path, len(review_content))

        if actions:
            if self.context["db"].replace_pending_review_actions(today, actions):
                logger.info("[review] Saved %d actions", len(actions))
            else:
                logger.warning("[review] %s already has decided actions, keeping them", today)

        self.context["db"].save_analyst_report(
            report=review_content[:5000],
            recommendations=json.dumps(actions, ensure_ascii=False),
            applied="pending",
        )

        return {"review_path": str(review_path), "actions": actions,
                "ai_failed": not ai_review, "actions_failed": actions_failed}

    def _run_ai_analysis(self, data: dict) -> dict | None:
        prompt = REVIEW_PROMPT.format(
            data=json.dumps(data["trades"], default=str, ensure_ascii=False),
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

            actions = None  # None = ACTION_LIST가 없거나 읽지 못함
            content_lines = []
            for line in output.split("\n"):
                if line.strip().startswith("ACTION_LIST:"):
                    raw = line.strip()[len("ACTION_LIST:"):].strip()
                    try:
                        parsed = json.loads(raw)
                    except json.JSONDecodeError:
                        parsed = None
                    if isinstance(parsed, list) and all(isinstance(a, dict) and a.get("title") for a in parsed):
                        actions = parsed
                    else:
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
        md += f"- 승률: {data['win_rate']:.0f}% ({data['wins']}승 {data['losses']}패 {data['even']}무)\n"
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
                            "description": "승률 40% 미만 — 전략 임계값 검토 필요", "priority": "critical",
                            "problem": "승률 40% 미만", "solution": "전략 임계값 검토"})
        stop_losses = [t for t in data["trades"] if "stop_loss" in (t.get("exit_reason") or "")]
        if len(stop_losses) > data["total"] * 0.3:
            actions.append({"key": "excessive_stops", "title": f"손절 {len(stop_losses)}/{data['total']}건",
                            "description": "과다 손절 — 진입 조건 강화 필요", "priority": "critical",
                            "problem": "과다 손절", "solution": "진입 조건 강화 검토"})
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
