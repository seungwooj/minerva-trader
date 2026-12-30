"""EMA 크로스오버 전략.

단기 EMA(9)가 장기 EMA(21)를 상향 돌파하면 매수, 하향 돌파하면 매도.
트레일링 스탑으로 익절.
"""
from __future__ import annotations
import numpy as np
import logging
from strategies.base import BaseStrategy, Signal

logger = logging.getLogger(__name__)

_EMA_SHORT = 9
_EMA_LONG = 21
_MIN_CANDLES = 25
_MIN_PRICE_CHANGE = 0.001  # 0.1% 최소 변동


def _calc_ema(values: np.ndarray, period: int) -> np.ndarray:
    alpha = 2.0 / (period + 1)
    ema = np.empty_like(values)
    ema[0] = values[0]
    for i in range(1, len(values)):
        ema[i] = values[i] * alpha + ema[i - 1] * (1 - alpha)
    return ema


class EMACrossover(BaseStrategy):
    name = "ema_crossover"

    def evaluate(self, symbol: str, candles: list[dict], current_price: float, volume_data: dict | None = None) -> Signal:
        if len(candles) < _MIN_CANDLES:
            return Signal(self.name, symbol, "HOLD", 0, "Not enough data")

        closes = np.array([float(c["close"]) for c in candles])
        volumes = np.array([float(c.get("volume", 0)) for c in candles])

        ema_short = _calc_ema(closes, _EMA_SHORT)
        ema_long = _calc_ema(closes, _EMA_LONG)

        curr_diff = ema_short[-1] - ema_long[-1]
        prev_diff = ema_short[-2] - ema_long[-2]

        avg_vol = volumes[:-1].mean()
        vol_ratio = volumes[-1] / avg_vol if avg_vol > 0 else 0

        price_change_5 = (closes[-1] - closes[-6]) / closes[-6] if len(closes) >= 6 else 0

        # 골든 크로스: 단기 EMA가 장기 EMA를 상향 돌파
        if prev_diff <= 0 < curr_diff:
            if vol_ratio >= 0.8 and price_change_5 > _MIN_PRICE_CHANGE:
                confidence = min(0.5 + vol_ratio * 0.15 + abs(price_change_5) * 10, 1.0)
                return Signal(
                    self.name, symbol, "BUY", confidence,
                    f"Golden cross EMA{_EMA_SHORT}/{_EMA_LONG}, "
                    f"vol={vol_ratio:.1f}x, chg={price_change_5*100:.2f}%"
                )
            return Signal(
                self.name, symbol, "HOLD", 0,
                f"Cross but weak: vol={vol_ratio:.1f}x, chg={price_change_5*100:.2f}%"
            )

        # 데드 크로스: 단기 EMA가 장기 EMA를 하향 돌파
        if prev_diff >= 0 > curr_diff:
            if vol_ratio >= 0.8:
                confidence = min(0.4 + vol_ratio * 0.1, 0.8)
                return Signal(
                    self.name, symbol, "SELL", confidence,
                    f"Death cross EMA{_EMA_SHORT}/{_EMA_LONG}, vol={vol_ratio:.1f}x"
                )

        # 추세 지속 중 — 단기 EMA가 장기 EMA 위이고 가격 상승 중
        if curr_diff > 0 and price_change_5 > 0.001 and vol_ratio >= 0.5:
            confidence = min(0.3 + vol_ratio * 0.1 + abs(price_change_5) * 5, 0.7)
            return Signal(
                self.name, symbol, "BUY", confidence,
                f"Uptrend: EMA{_EMA_SHORT} > EMA{_EMA_LONG}, "
                f"vol={vol_ratio:.1f}x, chg={price_change_5*100:.2f}%"
            )

        return Signal(
            self.name, symbol, "HOLD", 0,
            f"EMA diff={curr_diff/closes[-1]*100:.3f}%, vol={vol_ratio:.1f}x"
        )
