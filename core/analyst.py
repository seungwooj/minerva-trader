"""Claude CLI 분석 에이전트.

포스트마켓에 거래 데이터를 Claude CLI에 전달하여 AI 분석 리포트를 생성.
"""
from __future__ import annotations

import json
import subprocess
import logging
from core.database import TradeDB
from core.performance import PerformanceTracker
from core.notifier import Notifier
from config import CLAUDE_CLI_PATH

logger = logging.getLogger(__name__)

ANALYST_PROMPT = """You are a day trading analyst reviewing today's performance.
Analyze the following trading data and provide:
1. What worked well and why
2. What failed and why (identify patterns in losses)
3. Specific parameter adjustment recommendations
4. Market regime assessment (trending/ranging/volatile)
5. Recommendations for tomorrow

Respond in Korean. Be concise and actionable.

Trading Data:
{data}

Current Strategy Weights:
{weights}

Recent Performance (last 5 days):
{history}
"""


class AnalystAgent:
    """Claude CLI를 사용한 일일 분석 에이전트."""

    def __init__(self, db: TradeDB, tracker: PerformanceTracker, notifier: Notifier):
        self.db = db
        self.tracker = tracker
        self.notifier = notifier

    def run_analysis(self) -> str | None:
        stats = self.tracker.calculate_daily_stats()
        if stats["summary"].get("total", 0) == 0:
            logger.info("No trades today, skipping analysis")
            return None

        report_data = self.tracker.get_report_data()

        prompt = ANALYST_PROMPT.format(
            data=json.dumps(stats, indent=2, default=str),
            weights=json.dumps(report_data["weights"], indent=2),
            history=json.dumps(report_data["pnl_history"][:5], indent=2, default=str),
        )

        try:
            result = subprocess.run(
                [CLAUDE_CLI_PATH, "-p", prompt, "--output-format", "text"],
                capture_output=True,
                text=True,
                timeout=120,
            )
            if result.returncode != 0:
                logger.error("Claude CLI failed: %s", result.stderr)
                return None

            analysis = result.stdout.strip()
            self.db.save_analyst_report(
                report=analysis,
                recommendations=self._extract_recommendations(analysis),
                applied="pending",
            )
            self.notifier.notify_analyst_report(analysis)
            logger.info("Analyst report generated (%d chars)", len(analysis))
            return analysis

        except subprocess.TimeoutExpired:
            logger.error("Claude CLI timed out")
            return None
        except FileNotFoundError:
            logger.error("Claude CLI not found at: %s", CLAUDE_CLI_PATH)
            return None

    def _extract_recommendations(self, analysis: str) -> str:
        lines = analysis.split("\n")
        recs = []
        in_rec = False
        for line in lines:
            if any(kw in line for kw in ["추천", "조정", "변경", "recommendation", "adjust"]):
                in_rec = True
            if in_rec:
                recs.append(line)
            if in_rec and line.strip() == "":
                in_rec = False
        return "\n".join(recs) if recs else analysis
