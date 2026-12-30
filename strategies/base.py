"""전략 기반 클래스와 Signal 데이터 모델."""
from __future__ import annotations

from dataclasses import dataclass


@dataclass
class Signal:
    strategy: str
    symbol: str
    action: str  # "BUY", "SELL", "HOLD"
    confidence: float  # 0.0 ~ 1.0
    reason: str = ""
    target_price: float = 0
    stop_price: float = 0


class BaseStrategy:
    name: str = "base"

    def evaluate(self, symbol: str, candles: list[dict], current_price: float, volume_data: dict | None = None) -> Signal:
        raise NotImplementedError
