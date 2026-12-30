"""Slack 알림 에이전트.

3단계 우선순위 큐(CRITICAL/INFO/DEBUG)로 메시지 관리.
분당 20건 rate limiting, 초과 시 배치 요약으로 전송.
"""
from __future__ import annotations

import logging
import time
import threading
from collections import defaultdict
from enum import IntEnum

from agents.base import BaseAgent, Event
from config import DASHBOARD_EXTERNAL_URL

logger = logging.getLogger(__name__)


class Priority(IntEnum):
    CRITICAL = 0
    INFO = 1
    DEBUG = 2


class SlackAgent(BaseAgent):
    """Slack 알림 큐 관리 — 우선순위, 레이트 리밋, 스마트 집계."""

    RATE_LIMIT = 20  # max messages per minute

    def __init__(self, context: dict):
        super().__init__("slack", context)
        self._queue: list[tuple[Priority, float, str]] = []
        self._queue_lock = threading.Lock()
        self._send_timestamps: list[float] = []
        self._daily_counts: dict[str, int] = defaultdict(int)
        self._daily_lock = threading.Lock()

    @property
    def _notifier(self):
        return self.context["notifier"]

    # ── public API ────────────────────────────────────────

    def queue_message(self, priority: Priority, text: str):
        with self._queue_lock:
            self._queue.append((priority, time.time(), text))
            self._queue.sort(key=lambda x: (x[0], x[1]))

    def get_daily_stats(self) -> dict:
        with self._daily_lock:
            return dict(self._daily_counts)

    def reset_daily(self):
        with self._daily_lock:
            self._daily_counts.clear()
        with self._queue_lock:
            self._queue.clear()
        self._send_timestamps.clear()

    # ── main loop ─────────────────────────────────────────

    def run(self):
        logger.info("[slack] Agent started — processing event queue")
        while self.is_running:
            self._process_incoming_events()
            self._drain_queue()
            self._sleep(2)

    # ── event handling ────────────────────────────────────

    def _process_incoming_events(self):
        events = self._pop_events()
        for event in events:
            self._handle_event(event)

    def _handle_event(self, event: Event):
        handler = {
            "trade_executed": self._on_trade,
            "stop_loss_triggered": self._on_stop_loss,
            "health_report": self._on_health_report,
            "health_alert": self._on_health_alert,
            "healing_escalation": self._on_healing_escalation,
            "daily_report": self._on_daily_report,
            "review_complete": self._on_review_complete,
            "market_state_change": self._on_market_state,
            "agent_error": self._on_agent_error,
        }.get(event.event_type)

        if handler:
            handler(event)
        else:
            logger.debug("[slack] Unhandled event type: %s", event.event_type)

    def _on_trade(self, event: Event):
        d = event.data
        side = d.get("side", "?")
        symbol = d.get("symbol", "?")
        price = d.get("price", 0)
        quantity = d.get("quantity", 0)
        reason = d.get("reason", "")
        pos_count = d.get("position_count", 0)
        max_pos = d.get("max_positions", 10)

        if side == "BUY":
            cost = quantity * price if isinstance(quantity, (int, float)) else 0
            strategy = d.get("strategy", "N/A")
            text = (
                f":chart_with_upwards_trend: *BUY* `{symbol}` x{quantity} @ ${price:.2f}"
                f" (${cost:.0f})\n"
                f"전략: {strategy} | 보유: {pos_count}/{max_pos}"
            )
        else:
            text = (
                f":chart_with_downwards_trend: *SELL* `{symbol}` x{quantity} @ ${price:.2f}\n"
                f"사유: {reason} | 보유: {pos_count}/{max_pos}"
            )
        self.queue_message(Priority.INFO, text)

    def _on_stop_loss(self, event: Event):
        d = event.data
        symbol = d.get("symbol", "?")
        pnl_pct = d.get("pnl_pct", 0)
        entry = d.get("entry_price", 0)
        exit_ = d.get("exit_price", 0)
        pos_count = d.get("position_count", 0)
        text = (
            f":rotating_light: *손절* `{symbol}` {pnl_pct*100:.1f}%\n"
            f"${entry:.2f} → ${exit_:.2f} | 보유: {pos_count}"
        )
        self.queue_message(Priority.CRITICAL, text)

    def _on_health_report(self, event: Event):
        logger.debug("[slack] Health report (debug-only): %s", event.data)

    def _on_health_alert(self, event: Event):
        issues = event.data.get("issues", [])
        actions = event.data.get("actions", [])
        lines = [f"  • {i}" for i in issues]
        text = f":warning: *시스템 경고*\n" + "\n".join(lines)
        if actions:
            text += f"\n자동 복구: {', '.join(actions)}"
        self.queue_message(Priority.INFO, text)

    def _on_healing_escalation(self, event: Event):
        problem = event.data.get("problem", "알 수 없음")
        attempt = event.data.get("attempt", 0)
        max_attempts = event.data.get("max_attempts", 3)
        text = (
            f":wrench: *자동 진단 시작*\n"
            f"문제: {problem}\n"
            f"Claude CLI 분석 중... (오늘 {attempt}/{max_attempts}회차)"
        )
        self.queue_message(Priority.CRITICAL, text)

    def _on_daily_report(self, event: Event):
        d = event.data
        pnl = d.get("net_pnl", 0)
        emoji = ":moneybag:" if pnl >= 0 else ":money_with_wings:"
        total = d.get("total", 0)
        wins = d.get("wins", 0)
        losses = d.get("losses", 0)
        wr = d.get("win_rate", 0) * 100
        text = (
            f"{emoji} *일일 리포트*\n"
            f"거래: {total}건 ({wins}W / {losses}L, {wr:.1f}%)\n"
            f"순수익: ${pnl:.2f}"
        )
        stats = self.get_daily_stats()
        if stats:
            stat_text = ", ".join(f"{k}: {v}" for k, v in stats.items())
            text += f"\n:bar_chart: 알림 통계: {stat_text}"
        text += f"\n:clipboard: {DASHBOARD_EXTERNAL_URL}/review"
        self.queue_message(Priority.INFO, text)

    def _on_review_complete(self, event: Event):
        action_count = event.data.get("action_count", 0)
        text = (
            f":clipboard: *리뷰 완료* | 수정 제안 {action_count}건\n"
            f"{DASHBOARD_EXTERNAL_URL}/daily-review"
        )
        self.queue_message(Priority.INFO, text)

    def _on_market_state(self, event: Event):
        state = event.data.get("state", "unknown")
        if state == "open":
            end_time = event.data.get("end_time", "?")
            stock_count = event.data.get("stock_count", 0)
            text = (
                f":chart_with_upwards_trend: *거래 시작* | ~{end_time}\n"
                f"워밍업 30분 | {stock_count}종목 감시"
            )
        elif state == "closed":
            next_date = event.data.get("next_date", "")
            text = f":calendar: *휴장* | 다음 거래일: {next_date}" if next_date else ":calendar: *장 마감*"
        elif state == "ready":
            active = event.data.get("active_count", 0)
            disabled = event.data.get("disabled", [])
            text = f":large_green_circle: *장 준비 완료* | 전략 {active}개 활성"
            if disabled:
                text += f" ({', '.join(disabled)} OFF)"
        else:
            text = f":information_source: 장 상태: {state}"
        self.queue_message(Priority.INFO, text)

    def _on_agent_error(self, event: Event):
        source = event.source
        error = event.data.get("error", "unknown")
        text = (
            f":rotating_light: *에이전트 오류* [{source}]\n"
            f"{error[:300]}\n"
            f":point_right: {DASHBOARD_EXTERNAL_URL}"
        )
        self.queue_message(Priority.CRITICAL, text)

    # ── queue drain with rate limiting ────────────────────

    def _drain_queue(self):
        now = time.time()
        self._send_timestamps = [t for t in self._send_timestamps if now - t < 60]

        with self._queue_lock:
            if not self._queue:
                return
            pending = list(self._queue)
            self._queue.clear()

        sent = 0
        overflow: list[str] = []

        for priority, ts, text in pending:
            if priority == Priority.DEBUG:
                continue

            remaining_capacity = self.RATE_LIMIT - len(self._send_timestamps)
            if remaining_capacity <= 0:
                overflow.append(text)
                continue

            if priority == Priority.CRITICAL or remaining_capacity > 2:
                self._send(text, priority)
                sent += 1
            else:
                overflow.append(text)

        if overflow:
            summary = f":fast_forward: *{len(overflow)}건 알림 대기 중* (레이트 리밋)"
            top = overflow[:3]
            for t in top:
                first_line = t.split("\n")[0][:60]
                summary += f"\n  • {first_line}…"
            self._send(summary, Priority.INFO)

    def _send(self, text: str, priority: Priority):
        try:
            self._notifier._send_slack(text)
            self._send_timestamps.append(time.time())
            category = "critical" if priority == Priority.CRITICAL else "info"
            with self._daily_lock:
                self._daily_counts[category] = self._daily_counts.get(category, 0) + 1
        except Exception as e:
            logger.error("[slack] Send failed: %s", e)
