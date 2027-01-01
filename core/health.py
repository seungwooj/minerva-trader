"""헬스 모니터.

에러 추적, 연속 실패 감지, 자동 복구 액션 결정.
MonitorAgent가 주기적으로 check_health()를 호출한다.
"""
from __future__ import annotations

import time
import logging
from collections import deque
from datetime import datetime

logger = logging.getLogger(__name__)


class HealthMonitor:
    """봇 자가 진단: 에러 추적, 이상 감지, 자동 복구."""

    def __init__(self, notifier):
        self.notifier = notifier
        self._error_counts: dict[str, int] = {}
        self._recent_errors: deque = deque(maxlen=50)
        self._last_successful_cycle: float = time.monotonic()
        self._last_trade_time: float = 0
        self._consecutive_scan_failures: int = 0
        self._consecutive_api_failures: int = 0
        self._alerted: set[str] = set()
        self._cycle_count: int = 0
        self._idle_baseline: float = 0

    def record_cycle_ok(self):
        self._last_successful_cycle = time.monotonic()
        self._consecutive_scan_failures = 0
        self._consecutive_api_failures = 0
        self._cycle_count += 1

    def record_trade(self):
        self._last_trade_time = time.monotonic()

    def record_error(self, category: str, error: str):
        self._error_counts[category] = self._error_counts.get(category, 0) + 1
        self._recent_errors.append({
            "time": datetime.now().isoformat(),
            "category": category,
            "error": error[:200],
        })

        if category == "scan":
            self._consecutive_scan_failures += 1
        elif category == "api":
            self._consecutive_api_failures += 1

    def check_health(self, market_open: bool = True) -> dict:
        """매 사이클 호출. 이상 감지 시 Slack 알림 + 복구 액션 반환."""
        issues = []
        actions = []

        # 거래 루프 정체는 장중에만 검사한다. 장 마감 중에는 기준 시각을 계속 옮겨
        # 개장 직후에 직전 세션의 마지막 사이클이 정체로 잡히지 않게 한다.
        if not market_open:
            self._idle_baseline = time.monotonic()
        idle_sec = time.monotonic() - max(self._last_successful_cycle, self._idle_baseline)
        if market_open and idle_sec > 300:
            issues.append(f"마지막 정상 사이클 {int(idle_sec)}초 전")

        if self._consecutive_scan_failures >= 5:
            alert_key = "scan_fail_5"
            issues.append(f"스캔 연속 {self._consecutive_scan_failures}회 실패")
            if alert_key not in self._alerted:
                self._alerted.add(alert_key)
                actions.append("clear_scanner_cache")

        if self._consecutive_api_failures >= 10:
            alert_key = "api_fail_10"
            issues.append(f"API 연속 {self._consecutive_api_failures}회 실패")
            if alert_key not in self._alerted:
                self._alerted.add(alert_key)
                actions.append("refresh_token")

        rate_limit_count = self._error_counts.get("rate_limit", 0)
        if rate_limit_count > 20:
            alert_key = "rate_limit_20"
            issues.append(f"Rate limit 에러 {rate_limit_count}회")
            if alert_key not in self._alerted:
                self._alerted.add(alert_key)
                actions.append("backoff")

        if actions:
            for a in actions:
                self.notifier.notify_healing_silent(a)
            logger.warning("Health auto-recovery: %s", ", ".join(actions))
        elif issues:
            logger.warning("Health issues: %s", "; ".join(issues))

        return {
            "status": "ok" if not issues else "warning",
            "issues": issues,
            "actions": actions,
            "stats": self.get_stats(),
        }

    def get_stats(self) -> dict:
        return {
            "cycle_count": self._cycle_count,
            "idle_seconds": round(time.monotonic() - self._last_successful_cycle),
            "consecutive_scan_failures": self._consecutive_scan_failures,
            "consecutive_api_failures": self._consecutive_api_failures,
            "error_counts": dict(self._error_counts),
            "recent_errors": list(self._recent_errors)[-10:],
        }

    def reset_alert(self, key: str):
        self._alerted.discard(key)

    def reset_daily(self):
        self._error_counts.clear()
        self._recent_errors.clear()
        self._alerted.clear()
        self._consecutive_scan_failures = 0
        self._consecutive_api_failures = 0
        self._cycle_count = 0
