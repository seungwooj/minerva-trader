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
        if not signals:
            return {"action": "HOLD", "score": 0, "signals": [], "reason": "No signals"}

        symbol = signals[0].symbol
        buy_score = 0
        sell_score = 0
        buy_signals = []
        sell_signals = []

        for sig in signals:
            w = self.weights.get(sig.strategy, 0.1)
            if sig.action == "BUY":
                buy_score += w * sig.confidence
                buy_signals.append(sig)
            elif sig.action == "SELL":
                sell_score += w * sig.confidence
                sell_signals.append(sig)

        if buy_score >= MIN_CONSENSUS_SCORE and buy_score > sell_score:
            reasons = [f"{s.strategy}({s.confidence:.0%})" for s in buy_signals]
            best_target = max((s.target_price for s in buy_signals if s.target_price > 0), default=0)
            best_stop = min((s.stop_price for s in buy_signals if s.stop_price > 0), default=0)
            return {
                "action": "BUY",
                "score": buy_score,
                "signals": buy_signals,
                "strategies": [s.strategy for s in buy_signals],
                "reason": f"Consensus BUY ({buy_score:.2f}): {', '.join(reasons)}",
                "target_price": best_target,
                "stop_price": best_stop,
                "symbol": symbol,
            }

        if sell_score > 0.3:
            return {
                "action": "SELL",
                "score": sell_score,
                "signals": sell_signals,
                "strategies": [s.strategy for s in sell_signals],
                "reason": f"Sell signal ({sell_score:.2f})",
                "symbol": symbol,
            }

        return {
            "action": "HOLD",
            "score": max(buy_score, sell_score),
            "signals": signals,
            "reason": f"Below threshold (buy={buy_score:.2f}, sell={sell_score:.2f})",
            "symbol": symbol,
        }
