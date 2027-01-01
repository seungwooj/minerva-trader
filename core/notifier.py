"""Slack 알림 발송기.

메시지 중복 방지(쓰로틀링), 에러 배칭(10초 버퍼), 자동 복구 로그 등을 관리.
Bot Token 방식 우선, Webhook 폴백.
"""
from __future__ import annotations

import time
import logging
import threading
import requests
from collections import defaultdict
from datetime import datetime
from config import SLACK_WEBHOOK_URL, SLACK_CHANNEL, DASHBOARD_EXTERNAL_URL
from strategies.daily import LABELS

logger = logging.getLogger(__name__)

SLACK_BOT_TOKEN = ""
SLACK_CHANNEL_ID = ""

try:
    from config import SLACK_BOT_TOKEN as _sbt
    SLACK_BOT_TOKEN = _sbt
except ImportError:
    pass

try:
    from config import SLACK_CHANNEL_ID as _sci
    SLACK_CHANNEL_ID = _sci
except ImportError:
    pass

ERROR_TRANSLATIONS = {
    "fractional-quantity-outside-regular-hours": "소수점 주문 시간 초과 (05:00 이후 불가)",
    "insufficient-buying-power": "매수 가능 금액 부족",
    "market-closed": "장 마감 상태",
    "rate-limit-exceeded": "API 호출 한도 초과",
    "invalid-quantity": "주문 수량 오류",
}


class Notifier:
    """Slack 알림 — 쓰로틀링, 에러 배치, 메시지 포맷 개선."""

    def __init__(self):
        self._last_sent: dict[str, float] = {}
        self._error_buffer: list[dict] = []
        self._error_flush_timer: threading.Timer | None = None
        self._error_lock = threading.Lock()
        self._market_open_notified = False
        self._prev_heartbeat_key = ""
        self._healing_daily: list[str] = []

    # ── transport ─────────────────────────────────────────

    def _send_slack(self, text: str):
        if SLACK_BOT_TOKEN and SLACK_CHANNEL_ID:
            self._send_via_bot(text)
        elif SLACK_WEBHOOK_URL:
            self._send_via_webhook(text)
        else:
            logger.warning("Slack not configured")

    def _send_via_bot(self, text: str):
        try:
            resp = requests.post(
                "https://slack.com/api/chat.postMessage",
                headers={"Authorization": f"Bearer {SLACK_BOT_TOKEN}"},
                json={"channel": SLACK_CHANNEL_ID, "text": text, "mrkdwn": True},
                timeout=5,
            )
            data = resp.json()
            if not data.get("ok"):
                logger.error("Slack Bot API error: %s", data.get("error"))
        except Exception as e:
            logger.error("Slack Bot send failed: %s", e)

    def _send_via_webhook(self, text: str):
        try:
            resp = requests.post(
                SLACK_WEBHOOK_URL,
                json={"channel": SLACK_CHANNEL, "text": text},
                timeout=5,
            )
            if resp.status_code != 200:
                logger.error("Slack webhook failed: %s", resp.text)
        except Exception as e:
            logger.error("Slack webhook error: %s", e)

    # ── throttle ──────────────────────────────────────────

    def _should_send(self, key: str, cooldown_sec: int) -> bool:
        now = time.monotonic()
        last = self._last_sent.get(key, 0)
        if now - last < cooldown_sec:
            return False
        self._last_sent[key] = now
        return True

    # ── error batching ────────────────────────────────────

    def _queue_error(self, category: str, symbol: str, detail: str):
        with self._error_lock:
            self._error_buffer.append({
                "category": category,
                "symbol": symbol,
                "detail": detail,
                "time": time.time(),
            })
            flush_now = len(self._error_buffer) >= 5
            if not flush_now and (not self._error_flush_timer or not self._error_flush_timer.is_alive()):
                self._error_flush_timer = threading.Timer(10.0, self._flush_errors)
                self._error_flush_timer.daemon = True
                self._error_flush_timer.start()
        # _flush_errors가 같은 락을 잡으므로 반드시 락 밖에서 호출한다
        if flush_now:
            self._flush_errors()

    def _flush_errors(self):
        with self._error_lock:
            if not self._error_buffer:
                return
            errors = list(self._error_buffer)
            self._error_buffer.clear()
            # 전송 중에 쌓인 에러가 새 타이머를 걸 수 있도록 비운다
            self._error_flush_timer = None

        by_detail: dict[str, list[str]] = defaultdict(list)
        for e in errors:
            by_detail[e["detail"]].append(e["symbol"])

        lines = []
        for detail, symbols in by_detail.items():
            sym_text = ", ".join(symbols[:5])
            if len(symbols) > 5:
                sym_text += f" 외 {len(symbols) - 5}개"
            lines.append(f"  • {sym_text} — {detail}")

        needs_manual = any("수동 매도" in d or "불가" in d for d in by_detail)
        text = f":warning: *에러 {len(errors)}건*\n" + "\n".join(lines)
        if needs_manual:
            text += f"\n:point_right: 수동 매도 필요: {DASHBOARD_EXTERNAL_URL}"
        self._send_slack(text)

    # ── public: 장 상태 (INFO) ────────────────────────────

    def notify_market_ready(self, strategies: list[str], disabled: set, balance: str = ""):
        if not self._should_send("market_ready", 3600):
            return
        active = [s for s in strategies if s not in disabled]
        off = [s for s in strategies if s in disabled]
        text = f":large_green_circle: *장 준비 완료*"
        text += f" | 전략 {len(active)}개 활성"
        if off:
            text += f" ({', '.join(off)} OFF)"
        if balance:
            text += f" | 잔고 {balance}"
        self._send_slack(text)

    def notify_trading_start(self, end_time: str, stock_count: int):
        if self._market_open_notified:
            return
        self._market_open_notified = True
        text = (
            f":chart_with_upwards_trend: *거래 시작* | ~{end_time}\n"
            f"아침에 알린 매매 계획대로 매도 먼저, 그다음 매수"
        )
        self._send_slack(text)

    def notify_daily_plan(self, plan: dict):
        when = datetime.fromisoformat(plan["market_open"]).astimezone().strftime("%m/%d %H:%M")
        text = f":memo: *매매 계획* | {when} 개장 때 주문 ({plan['based_on']} 종가 기준, {'하락장' if plan['bear'] else '상승장'})"
        for title, orders in (("매도", plan["sells"]), ("매수", plan["buys"])):
            text += f"\n*{title}* {len(orders)}종목" + ("" if orders else " 없음")
            for o in orders:
                text += f"\n• `{o['symbol']}` {LABELS[o['strategy']]} — {o['reason']}"
        self._send_slack(text)

    def notify_market_closed(self, next_date: str = ""):
        self._market_open_notified = False
        if next_date:
            self._send_slack(f":calendar: *휴장* | 다음 거래일: {next_date}")

    # ── public: 거래 (INFO) ───────────────────────────────

    def notify_trade(self, side: str, symbol: str, quantity, price: float,
                     strategies: list[str], reason: str,
                     position_count: int = 0, max_positions: int = 10,
                     daily_pnl: float = 0):
        if side == "BUY":
            strat = LABELS.get(strategies[0], strategies[0]) if strategies else "N/A"
            cost = quantity * price if isinstance(quantity, (int, float)) else 0
            text = (
                f":chart_with_upwards_trend: *BUY* `{symbol}` x{quantity} @ ${price:.2f}"
                f" (${cost:.0f})\n"
                f"전략: {strat} | 보유: {position_count}/{max_positions}"
            )
        else:
            pnl_text = f" | 오늘 P&L: ${daily_pnl:+.2f}" if daily_pnl else ""
            text = (
                f":chart_with_downwards_trend: *SELL* `{symbol}` x{quantity} @ ${price:.2f}\n"
                f"사유: {reason} | 보유: {position_count}/{max_positions}{pnl_text}"
            )
        self._send_slack(text)

    def notify_stop_loss(self, symbol: str, entry_price: float, exit_price: float,
                         pnl_pct: float, position_count: int = 0, daily_pnl: float = 0):
        key = f"stop_loss_{symbol}"
        if not self._should_send(key, 300):
            logger.info("Throttled stop_loss alert for %s", symbol)
            return
        pnl_text = f" | 오늘 P&L: ${daily_pnl:+.2f}" if daily_pnl else ""
        text = (
            f":rotating_light: *손절* `{symbol}` {pnl_pct*100:.1f}%\n"
            f"${entry_price:.2f} → ${exit_price:.2f} | 보유: {position_count}{pnl_text}"
        )
        self._send_slack(text)

    # ── public: 마감 (INFO) ───────────────────────────────

    def notify_closing_warning(self, position_count: int, minutes_left: int):
        text = (
            f":clock3: *마감 전 점검* | 보유 {position_count}종목 (장 마감까지 {minutes_left}분)"
            f" → 손절·익절 조건에 해당하는 종목만 매도"
        )
        self._send_slack(text)

    def notify_force_close(self, sold: int, failed: list[str] | None = None,
                           realized_pnl: float = 0, overnight_held: list[str] | None = None):
        parts = []
        if failed:
            parts.append(
                f":clock3: *마감 전 매도* | {sold}개 성공, {len(failed)}개 실패"
                f" ({', '.join(failed)})\n"
                f":point_right: 수동 매도 필요: {DASHBOARD_EXTERNAL_URL}"
            )
        elif sold:
            parts.append(
                f":white_check_mark: *마감 전 매도* | {sold}개 종목"
                f" | 실현 P&L: ${realized_pnl:+.2f}"
            )
        else:
            parts.append(":white_check_mark: *마감 전 점검* | 매도 대상 없음")
        if overnight_held:
            parts.append(
                f":crescent_moon: *오버나잇 보유* | {len(overnight_held)}개: {', '.join(overnight_held)}"
            )
        self._send_slack("\n".join(parts))

    # ── public: 리포트 (INFO) ─────────────────────────────

    def notify_daily_report(self, summary: dict, strategy_breakdown: str = ""):
        pnl = summary.get("net_pnl", 0)
        pnl_emoji = ":moneybag:" if pnl >= 0 else ":money_with_wings:"
        wr = summary.get("win_rate", 0) * 100
        text = (
            f"{pnl_emoji} *일일 리포트*\n"
            f"거래: {summary.get('total', 0)}건"
            f" ({summary.get('wins', 0)}W / {summary.get('losses', 0)}L,"
            f" {wr:.1f}%)\n"
            f"순수익: ${pnl:.2f} ({summary.get('net_pnl_pct', 0)*100:.2f}%)"
        )
        if strategy_breakdown:
            text += f"\n{strategy_breakdown}"
        if self._healing_daily:
            text += "\n:hospital: *시스템 상태*: " + ", ".join(self._healing_daily)
            self._healing_daily.clear()
        text += f"\n:clipboard: {DASHBOARD_EXTERNAL_URL}"
        self._send_slack(text)

    def notify_analyst_report(self, report: str):
        self._send_slack(f":brain: *Analyst Report*\n{report[:2000]}")

    def notify_proposal(self, changes: list[str]):
        changes_text = "\n".join(f"  • {c}" for c in changes)
        text = (
            f":scales: *전략 가중치 변경 제안*\n"
            f"{changes_text}\n\n"
            f":point_right: 대시보드에서 확인해주세요:\n"
            f"{DASHBOARD_EXTERNAL_URL}"
        )
        self._send_slack(text)

    # ── public: 에러 (배치) ───────────────────────────────

    def notify_error(self, message: str, symbol: str = "", batch: bool = True):
        translated = message
        for code, kr in ERROR_TRANSLATIONS.items():
            if code in message:
                translated = kr
                break

        if batch and symbol:
            self._queue_error("error", symbol, translated)
        else:
            if not self._should_send(f"error_{hash(message) % 10000}", 300):
                logger.info("Throttled error: %s", message[:80])
                return
            self._send_slack(f":warning: *에러*: {translated}")

    def notify_critical(self, message: str):
        self._send_slack(f":rotating_light: *긴급* {message}\n:point_right: {DASHBOARD_EXTERNAL_URL}")

    # ── public: 시스템 (DEBUG — 로그만) ───────────────────

    def notify_system(self, message: str):
        logger.info("[system] %s", message)

    # ── public: 하트비트 (변화 시만) ──────────────────────

    def notify_heartbeat(self, scan_count: int, positions: list[dict],
                         daily_pnl: float = 0, force: bool = False):
        pos_text = ", ".join(
            f"{p['symbol']} {p.get('pnl_pct', 0)*100:+.1f}%"
            for p in positions[:5]
        ) if positions else "없음"
        key = f"{len(positions)}_{pos_text}"

        if not force and key == self._prev_heartbeat_key:
            return
        self._prev_heartbeat_key = key

        text = (
            f":heartbeat: {scan_count}회 스캔 | 보유 {len(positions)}개"
            f" ({pos_text}) | P&L: ${daily_pnl:+.2f}"
        )
        self._send_slack(text)

    # ── public: 자동 치유 ─────────────────────────────────

    def notify_healing_silent(self, action: str):
        self._healing_daily.append(action)
        logger.info("[healing] %s", action)

    def notify_healing_escalation(self, problem: str, attempt: int, max_attempts: int):
        text = (
            f":wrench: *자동 진단 시작*\n"
            f"문제: {problem}\n"
            f"Claude CLI 분석 중... (오늘 {attempt}/{max_attempts}회차)"
        )
        self._send_slack(text)

    def notify_healing_complete(self, cause: str, fix: str):
        text = (
            f":white_check_mark: *자동 조치 실행*\n"
            f"원인: {cause}\n"
            f"조치: {fix}"
        )
        self._send_slack(text)

    def notify_healing_failed(self, problem: str):
        self.notify_critical(
            f"자동 수정 실패 — 수동 조치 필요\n문제: {problem}"
        )

    def reset_daily(self):
        self._market_open_notified = False
        self._healing_daily.clear()
        self._last_sent.clear()
        self._prev_heartbeat_key = ""
