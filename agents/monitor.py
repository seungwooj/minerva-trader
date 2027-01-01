"""모니터링 에이전트.

30초 주기로 헬스 체크 → 자동 복구(토큰 갱신, 스캐너 리셋, 백오프)
→ 3회 연속 실패 시 Claude CLI 에스컬레이션.
"""
from __future__ import annotations

import logging
import re
import subprocess
import time
from agents.base import BaseAgent

logger = logging.getLogger(__name__)

# Claude CLI가 제안할 수 있는 안전한 복구 액션 목록
SAFE_ACTIONS = {"refresh_token"}  # 실제 효과가 있는 조치만


class MonitorAgent(BaseAgent):
    """장중 헬스 모니터링 + 자동 치유 에이전트."""

    def __init__(self, context: dict):
        super().__init__("monitor", context)
        self._escalation_count = 0
        self._max_escalations_per_day = 3
        self._issue_streak: dict[str, int] = {}
        self._last_health_report = 0.0
        self._last_trade_check = 0.0
        self._last_position_snapshot: dict[str, float] = {}

    def run(self):
        logger.info("[monitor] Agent started — checking every 30s")
        while self.is_running:
            self._check_health()
            self._check_stale_positions()
            self._check_no_trades()
            self._maybe_emit_health_report()
            self._sleep(30)

    def _check_health(self):
        health = self.context["health"]
        market_open = bool(self.context.get("_status", {}).get("market_open"))
        result = health.check_health(market_open=market_open)

        if result["status"] == "ok":
            self._issue_streak.clear()
            return

        for action in result.get("actions", []):
            self._handle_action(action)

        issues = result.get("issues", [])
        # 메시지의 경과 초·횟수는 매번 바뀌므로 숫자를 뺀 고정 키로 연속 횟수를 센다
        keys = [re.sub(r"\d+", "#", issue) for issue in issues]
        self._issue_streak = {k: v for k, v in self._issue_streak.items() if k in keys}

        for issue, key in zip(issues, keys):
            self._issue_streak[key] = self._issue_streak.get(key, 0) + 1
            if self._issue_streak[key] >= 3:
                self._escalate(issue)
                self._issue_streak[key] = 0

    def _handle_action(self, action: str, escalate_on_failure: bool = True) -> bool:
        """조치를 실행한다. 토큰 재발급에 실패하면 False."""
        client = self.context["client"]
        notifier = self.context["notifier"]

        if action == "clear_scanner_cache":
            notifier.notify_healing_silent("scanner_cache_clear")
            self.emit("scanner_reset")

        elif action == "refresh_token":
            try:
                client._token = ""
                client._token_expires_at = 0
                client._ensure_token()
                notifier.notify_healing_silent("token_refresh_ok")
                self.emit("token_refreshed")
            except Exception as e:
                logger.error("[monitor] Token refresh failed: %s", e)
                if escalate_on_failure:
                    self._escalate(f"토큰 갱신 실패: {e}")
                return False

        elif action == "backoff":
            notifier.notify_healing_silent("rate_limit_backoff")
            self.emit("rate_limit_backoff", {"delay": 60})
        return True

    def _check_stale_positions(self):
        db = self.context["db"]
        positions = db.get_positions()
        now = time.time()

        for pos in positions:
            symbol = pos["symbol"]
            updated = pos.get("updated_at")
            if updated:
                try:
                    from datetime import datetime
                    ts = datetime.fromisoformat(updated).timestamp()
                    if now - ts > 600:
                        if symbol not in self._last_position_snapshot:
                            self._last_position_snapshot[symbol] = now
                        elif now - self._last_position_snapshot[symbol] > 600:
                            self.emit("stale_position", {"symbol": symbol, "stale_sec": int(now - ts)})
                            self._last_position_snapshot[symbol] = now
                except Exception:
                    pass

    def _check_no_trades(self):
        now = time.monotonic()
        if self._last_trade_check and now - self._last_trade_check < 3600:
            return
        self._last_trade_check = now

        db = self.context["db"]
        health = self.context["health"]
        stats = health.get_stats()

        if stats["cycle_count"] > 240:
            try:
                from core.database import get_conn, session_date, SESSION_DATE_SQL
                today = session_date()
                conn = get_conn()
                count = conn.execute(
                    f"SELECT COUNT(*) FROM trade_details WHERE {SESSION_DATE_SQL} = ?", (today,)
                ).fetchone()[0]
                conn.close()
                if count == 0:
                    self.emit("no_trades_warning", {"cycles": stats["cycle_count"]})
            except Exception:
                pass

    def _maybe_emit_health_report(self):
        now = time.monotonic()
        if now - self._last_health_report < 600:
            return
        self._last_health_report = now

        health = self.context["health"]
        self.emit("health_report", health.get_stats())

    def _escalate(self, problem: str):
        notifier = self.context["notifier"]

        if self._escalation_count >= self._max_escalations_per_day:
            logger.warning("[monitor] Daily escalation limit reached (%d), skipping: %s",
                           self._max_escalations_per_day, problem)
            return

        self._escalation_count += 1
        notifier.notify_healing_escalation(problem, self._escalation_count, self._max_escalations_per_day)

        try:
            prompt = (
                f"Minerva Trader 자동매매 봇에서 문제 발생: {problem}. "
                f"해결을 위한 단일 액션을 제안해줘. "
                f"가능한 액션: refresh_token(토큰 재발급), none(해당 없음). "
                f"액션 이름만 한 단어로 답변해."
            )
            result = subprocess.run(
                ["claude", "-p", prompt],
                capture_output=True, text=True, timeout=30,
            )
            response = result.stdout.strip().lower()
            logger.info("[monitor] Claude CLI response: %s", response)

            suggested = None
            for action in SAFE_ACTIONS:
                if action in response:
                    suggested = action
                    break

            if suggested:
                logger.info("[monitor] Executing suggested action: %s", suggested)
                if self._handle_action(suggested, escalate_on_failure=False):
                    notifier.notify_healing_complete(problem, "토큰 재발급")
                else:
                    notifier.notify_healing_failed(problem)
            else:
                logger.warning("[monitor] Claude suggested unknown action: %s", response)
                notifier.notify_healing_failed(problem)

        except subprocess.TimeoutExpired:
            logger.error("[monitor] Claude CLI timed out")
            notifier.notify_healing_failed(problem)
        except FileNotFoundError:
            logger.error("[monitor] Claude CLI not found")
            notifier.notify_healing_failed(problem)
        except Exception as e:
            logger.error("[monitor] Escalation failed: %s", e)
            notifier.notify_healing_failed(problem)

    def reset_daily(self):
        self._escalation_count = 0
        self._issue_streak.clear()
        self._last_position_snapshot.clear()
        self._last_trade_check = 0.0
        self._last_health_report = 0.0
