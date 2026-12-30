"""리뷰 큐레이터.

포스트마켓 리뷰 데이터를 수집하고, Claude CLI로 AI 요약을 생성한다.
CLI 실패 시 규칙 기반 폴백으로 기본 리뷰를 생성.
"""
from __future__ import annotations

import json
import subprocess
import logging
from pathlib import Path
from datetime import date

from config import CLAUDE_CLI_PATH
from core.database import TradeDB, get_conn

logger = logging.getLogger(__name__)

AI_PROMPT = (
    "너는 주식 자동매매 봇의 리뷰 큐레이터야. 아래 풀 리뷰와 거래 통계를 읽고 "
    "운영자가 빠르게 판단할 수 있는 짧은 Executive Summary를 만들어줘.\n\n"
    "규칙:\n"
    "- 한국어로 작성\n"
    "- 최대 25줄\n"
    "- 구조:\n"
    "  1. 오늘의 핵심 문제 (최대 3줄, 가장 중요한 것만)\n"
    "  2. 가장 시급한 수정 TOP 3 (각각 제목 + 한 줄 설명)\n"
    "  3. 내일 적용 권장 사항 (2-3줄)\n\n"
    "마지막에 반드시 아래 형식으로 액션 목록을 출력해. 한 줄에 JSON array로:\n"
    "ACTION_LIST: [{\"key\":\"snake_case_id\",\"title\":\"제목\",\"description\":\"설명\",\"priority\":\"critical 또는 high 또는 medium\"}]\n\n"
    "액션은 구체적이고 실행 가능한 것만. 최대 5개, 임팩트 순.\n\n"
    "--- 풀 리뷰 ---\n"
)


class ReviewCurator:
    """AI 기반 큐레이터. Claude CLI로 executive summary 생성, 실패 시 규칙 기반 fallback."""

    def __init__(self, db: TradeDB):
        self.db = db

    def curate(self, review_path: Path, stats: dict | None = None) -> dict | None:
        if not review_path.exists():
            logger.error("Review file not found: %s", review_path)
            return None

        result = self._curate_ai(review_path, stats)
        if result:
            return result

        logger.warning("AI curator failed, falling back to rule-based")
        return self._curate_rules(review_path, stats)

    # ── AI 기반 ──────────────────────────────────────────

    def _curate_ai(self, review_path: Path, stats: dict | None) -> dict | None:
        review_content = review_path.read_text(encoding="utf-8")
        stats_str = json.dumps(stats, indent=2, default=str) if stats else "{}"

        prompt = AI_PROMPT + review_content[:6000] + "\n\n--- 거래 통계 ---\n" + stats_str[:2000]

        try:
            result = subprocess.run(
                [CLAUDE_CLI_PATH, "-p", prompt, "--output-format", "text"],
                capture_output=True,
                text=True,
                timeout=180,
            )
            if result.returncode != 0:
                logger.error("AI curator CLI failed (rc=%d): %s", result.returncode, result.stderr[:200])
                return None

            output = result.stdout.strip()
            if not output:
                logger.error("AI curator returned empty output")
                return None

            return self._parse_ai_output(output, review_path)

        except subprocess.TimeoutExpired:
            logger.error("AI curator timed out")
            return None
        except FileNotFoundError:
            logger.error("Claude CLI not found at: %s", CLAUDE_CLI_PATH)
            return None

    def _parse_ai_output(self, output: str, review_path: Path) -> dict | None:
        actions = []
        summary_lines = []

        for line in output.split("\n"):
            if line.strip().startswith("ACTION_LIST:"):
                raw = line.strip()[len("ACTION_LIST:"):].strip()
                try:
                    actions = json.loads(raw)
                except json.JSONDecodeError:
                    logger.warning("Failed to parse ACTION_LIST: %s", raw[:100])
            else:
                summary_lines.append(line)

        summary = "\n".join(summary_lines).strip()
        if len(summary) < 20:
            logger.error("AI summary too short (%d chars)", len(summary))
            return None

        today = date.today().isoformat()
        summary_path = review_path.parent / f"{today}_summary.md"
        summary_path.write_text(
            f"# Executive Summary — {today}\n\n{summary}\n",
            encoding="utf-8",
        )
        logger.info("AI executive summary saved: %s (%d chars)", summary_path, len(summary))

        if actions:
            self.db.save_review_actions(today, actions)
            logger.info("Saved %d AI-curated actions", len(actions))

        return {
            "summary": summary,
            "summary_path": str(summary_path),
            "actions": actions,
            "full_review_path": str(review_path),
        }

    # ── 규칙 기반 fallback ───────────────────────────────

    def _curate_rules(self, review_path: Path, stats: dict | None) -> dict | None:
        try:
            today = date.today().isoformat()
            data = self._gather_trade_data(today)
            issues = self._detect_issues(data)
            actions = self._prioritize_actions(issues, data)
            summary = self._build_summary(data, issues, actions)

            summary_path = review_path.parent / f"{today}_summary.md"
            summary_path.write_text(
                f"# Executive Summary — {today}\n\n{summary}\n",
                encoding="utf-8",
            )
            logger.info("Rule-based summary saved: %s", summary_path)

            if actions:
                self.db.save_review_actions(today, actions)

            return {
                "summary": summary,
                "summary_path": str(summary_path),
                "actions": actions,
                "full_review_path": str(review_path),
            }
        except Exception as e:
            logger.error("Rule-based curator failed: %s", e)
            return None

    def _gather_trade_data(self, today: str) -> dict:
        conn = get_conn()
        trades = conn.execute(
            "SELECT * FROM trade_details WHERE trade_date = ?", (today,)
        ).fetchall()
        strat_perf = conn.execute(
            "SELECT * FROM strategy_performance WHERE trade_date = ?", (today,)
        ).fetchall()
        positions = conn.execute("SELECT * FROM positions").fetchall()
        conn.close()

        total = len(trades)
        wins = sum(1 for t in trades if (t["pnl_pct"] or 0) > 0)
        losses = sum(1 for t in trades if (t["pnl_pct"] or 0) < 0)
        net_pnl = sum(t["pnl"] or 0 for t in trades)
        win_rate = (wins / total * 100) if total else 0
        stop_losses = [t for t in trades if "stop_loss" in (t["exit_reason"] or "")]

        strategy_stats = {}
        for sp in strat_perf:
            strategy_stats[sp["strategy"]] = {
                "trades": sp["trades_taken"],
                "win_rate": sp["win_rate"],
                "avg_pnl_pct": sp["avg_pnl_pct"],
            }

        return {
            "total": total, "wins": wins, "losses": losses,
            "net_pnl": net_pnl, "win_rate": win_rate,
            "stop_losses": len(stop_losses),
            "positions_open": len(positions),
            "strategy_stats": strategy_stats,
        }

    def _detect_issues(self, data: dict) -> list[dict]:
        issues = []
        if data["win_rate"] < 40:
            issues.append({"type": "low_win_rate", "severity": "critical",
                           "detail": f"승률 {data['win_rate']:.0f}% — 40% 미만"})
        if data["stop_losses"] > data["total"] * 0.3:
            issues.append({"type": "excessive_stop_loss", "severity": "critical",
                           "detail": f"손절 {data['stop_losses']}/{data['total']}건"})
        if data["net_pnl"] < -5:
            issues.append({"type": "significant_loss", "severity": "high",
                           "detail": f"순 손실 ${data['net_pnl']:.2f}"})
        for strat, ss in data["strategy_stats"].items():
            if ss["avg_pnl_pct"] < -0.05:
                issues.append({"type": "strategy_heavy_loss", "severity": "critical",
                               "detail": f"{strat}: 평균 {ss['avg_pnl_pct']*100:.2f}%"})
        if data["positions_open"] > 0:
            issues.append({"type": "overnight_positions", "severity": "high",
                           "detail": f"{data['positions_open']}개 미청산"})
        return issues

    def _prioritize_actions(self, issues: list[dict], data: dict) -> list[dict]:
        severity_map = {"critical": 0, "high": 1, "medium": 2}
        sorted_issues = sorted(issues, key=lambda i: severity_map.get(i["severity"], 3))
        actions = []
        for issue in sorted_issues[:5]:
            actions.append({
                "key": issue["type"],
                "title": issue["detail"].split(":")[0] if ":" in issue["detail"] else issue["detail"][:20],
                "description": issue["detail"],
                "priority": issue["severity"],
            })
        return actions

    def _build_summary(self, data: dict, issues: list[dict], actions: list[dict]) -> str:
        lines = ["## 오늘의 핵심 문제"]
        if not issues:
            lines.append("- 특이사항 없음")
        for i in issues[:3]:
            lines.append(f"- **[{i['severity'].upper()}]** {i['detail']}")

        lines.append("\n## 가장 시급한 수정 TOP 3")
        for idx, a in enumerate(actions[:3], 1):
            lines.append(f"{idx}. **{a['title']}** — {a['description']}")

        lines.append(f"\n## 내일 적용 권장")
        lines.append(f"- 거래: {data['total']}건, 승률 {data['win_rate']:.0f}%, 순손익 ${data['net_pnl']:.2f}")
        if actions:
            lines.append(f"- 최우선: {actions[0]['title']}")
        return "\n".join(lines)
