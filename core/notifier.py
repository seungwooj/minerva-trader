from __future__ import annotations

import logging
import requests
from config import SLACK_WEBHOOK_URL, SLACK_CHANNEL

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


class Notifier:
    """Slack 알림 — Bot Token 방식(우선) 또는 Webhook 방식."""

    def _send_slack(self, text: str):
        if SLACK_BOT_TOKEN and SLACK_CHANNEL_ID:
            self._send_via_bot(text)
        elif SLACK_WEBHOOK_URL:
            self._send_via_webhook(text)
        else:
            logger.warning("Slack not configured (need BOT_TOKEN+CHANNEL_ID or WEBHOOK_URL)")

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

    def notify_trade(self, side: str, symbol: str, quantity: int, price: float, strategies: list[str], reason: str):
        emoji = ":chart_with_upwards_trend:" if side == "BUY" else ":chart_with_downwards_trend:"
        strats = ", ".join(strategies) if strategies else "N/A"
        text = (
            f"{emoji} *{side}* `{symbol}` x{quantity} @ ${price:.2f}\n"
            f"Strategies: {strats}\n"
            f"Reason: {reason}"
        )
        self._send_slack(text)

    def notify_stop_loss(self, symbol: str, entry_price: float, exit_price: float, pnl_pct: float):
        text = (
            f":rotating_light: *STOP LOSS* `{symbol}`\n"
            f"Entry: ${entry_price:.2f} → Exit: ${exit_price:.2f} ({pnl_pct*100:.2f}%)"
        )
        self._send_slack(text)

    def notify_force_close(self, positions_closed: int):
        self._send_slack(f":clock3: *장 종료 전 강제 청산* {positions_closed}개 포지션 정리 완료")

    def notify_daily_report(self, summary: dict):
        pnl = summary.get("net_pnl", 0)
        pnl_emoji = ":moneybag:" if pnl >= 0 else ":money_with_wings:"
        wr = summary.get("win_rate", 0) * 100
        text = (
            f"{pnl_emoji} *일일 리포트*\n"
            f"총 거래: {summary.get('total', 0)}건\n"
            f"승/패: {summary.get('wins', 0)}W / {summary.get('losses', 0)}L\n"
            f"승률: {wr:.1f}%\n"
            f"순수익: ${pnl:.2f} ({summary.get('net_pnl_pct', 0)*100:.2f}%)"
        )
        self._send_slack(text)

    def notify_error(self, message: str):
        self._send_slack(f":warning: *Error*: {message}")

    def notify_system(self, message: str):
        self._send_slack(f":robot_face: {message}")

    def notify_analyst_report(self, report: str):
        self._send_slack(f":brain: *Analyst Report*\n{report[:2000]}")
