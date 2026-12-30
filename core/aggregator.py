"""신호 종합기.

5개 전략의 독립 판단을 종합한다. 1개라도 BUY 신호를 내면 진입(독립 판단 모드).
"""
from __future__ import annotations
import logging
from strategies.base import Signal
from config import MIN_CONSENSUS_SCORE

logger = logging.getLogger(__name__)


class SignalAggregator:
    """여러 전략의 신호를 가중 투표로 종합 판단."""

    def __init__(self, weights: dict[str, float]):
        self.weights = weights

    def update_weights(self, weights: dict[str, float]):
        self.weights = weights

    def aggregate(self, signals: list[Signal]) -> dict:
        """각 전략이 독립적으로 판단 — 1개라도 BUY면 진입."""
        if not signals:
            return {"action": "HOLD", "score": 0, "signals": [], "reason": "No signals"}

        symbol = signals[0].symbol
        buy_signals = [s for s in signals if s.action == "BUY"]
        sell_signals = [s for s in signals if s.action == "SELL"]

        if buy_signals:
            best = max(buy_signals, key=lambda s: s.confidence)
            return {
                "action": "BUY",
                "score": best.confidence,
                "signals": buy_signals,
                "strategies": [s.strategy for s in buy_signals],
                "reason": f"{best.strategy} BUY ({best.confidence:.0%}): {best.reason}",
                "target_price": best.target_price,
                "stop_price": best.stop_price,
                "symbol": symbol,
            }

        if sell_signals:
            best = max(sell_signals, key=lambda s: s.confidence)
            return {
                "action": "SELL",
                "score": best.confidence,
                "signals": sell_signals,
                "strategies": [s.strategy for s in sell_signals],
                "reason": f"{best.strategy} SELL ({best.confidence:.0%}): {best.reason}",
                "symbol": symbol,
            }

        return {
            "action": "HOLD",
            "score": 0,
            "signals": signals,
            "reason": "All strategies HOLD",
            "symbol": symbol,
        }
