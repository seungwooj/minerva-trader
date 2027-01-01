"""완성 봉 지표 비교 (로그 전용).

토스 1분봉의 timestamp 는 봉 종료 시각이라, 현재보다 뒤면 아직 진행 중인 봉이다.
그 봉을 뺀 계산을 함께 해서 전략 신호(BUY/SELL/HOLD)가 달라질 때만 로그를 남긴다.
현재가는 그대로 쓴다. 매매에는 아무것도 반영하지 않는다.
"""
from __future__ import annotations

import logging
from contextlib import contextmanager
from datetime import datetime, timezone

logger = logging.getLogger(__name__)


@contextmanager
def _quiet_strategy_logs():
    """비교용 재계산이 전략의 INFO 로그를 한 번 더 남기지 않게 한다."""
    strategy_logger = logging.getLogger("strategies")
    level = strategy_logger.level
    strategy_logger.setLevel(logging.WARNING)
    try:
        yield
    finally:
        strategy_logger.setLevel(level)


def _label(action: str, confidence: float) -> str:
    return action if action == "HOLD" else f"{action}({confidence:.0%})"


class CompletedBarComparer:
    """진행 중인 봉을 포함한 신호와 뺀 신호를 비교한다."""

    def __init__(self):
        self._logged_bar: dict[str, str] = {}  # 종목 → 마지막으로 로그를 남긴 봉
        self._first_check_logged = False
        self._error_logged = False

    def compare(self, symbol, candles, current_price, strategies, live_signals, aggregator):
        """strategies 와 live_signals 는 같은 순서여야 한다. 예외를 밖으로 내지 않는다."""
        try:
            self._compare(symbol, candles, current_price, strategies, live_signals, aggregator)
        except Exception as e:
            if not self._error_logged:
                self._error_logged = True
                logger.warning("[bar-compare] failed for %s (logged once): %s", symbol, e)

    def _compare(self, symbol, candles, current_price, strategies, live_signals, aggregator):
        bar_end_raw = candles[-1]["timestamp"]
        bar_end = datetime.fromisoformat(bar_end_raw)
        now = datetime.now(timezone.utc)
        remaining = (bar_end - now).total_seconds()

        if not self._first_check_logged:
            # 봉 종료 시각 가정을 실제 응답으로 확인하기 위한 1회 로그
            self._first_check_logged = True
            logger.info("[bar-compare] first check: %s last bar timestamp=%s, now=%s (%+.0fs)",
                        symbol, bar_end_raw, now.astimezone(bar_end.tzinfo).isoformat(timespec="seconds"), remaining)

        if remaining <= 0 or self._logged_bar.get(symbol) == bar_end_raw:
            return

        closed = candles[:-1]
        with _quiet_strategy_logs():
            closed_signals = [s.evaluate(symbol, closed, current_price) for s in strategies]

        diffs = [
            (live, done) for live, done in zip(live_signals, closed_signals)
            if live.action != done.action
        ]
        if not diffs:
            return

        self._logged_bar[symbol] = bar_end_raw
        details = " | ".join(
            f"{live.strategy} {_label(live.action, live.confidence)} -> {_label(done.action, done.confidence)} "
            f"(live: {live.reason}; closed: {done.reason})"
            for live, done in diffs
        )
        logger.info("[bar-compare] %s bar_end=%s elapsed=%.0fs price=%.2f entry %s -> %s | %s",
                    symbol, bar_end_raw, 60 - remaining, current_price,
                    aggregator.aggregate(live_signals)["action"],
                    aggregator.aggregate(closed_signals)["action"],
                    details)
