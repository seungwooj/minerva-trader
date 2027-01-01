"""RSI 모멘텀 전략.

RSI 과매도(35 이하) 진입 후 반등 시 매수, 과매수(70 이상) 시 매도.
2% 고정 익절.
"""
from __future__ import annotations
import numpy as np
import logging
from strategies.base import BaseStrategy, Signal

logger = logging.getLogger(__name__)

_RSI_PERIOD = 14
_RSI_OVERSOLD = 25.0       # 과매도 진입 기준 (강화)
_RSI_OVERBOUGHT = 70.0
_RSI_REVERSAL_DELTA = 3.0  # RSI가 저점에서 N 이상 반등해야 진입
_MIN_CANDLES = 20


def _calc_rsi(closes: np.ndarray, period: int = _RSI_PERIOD) -> np.ndarray:
    if len(closes) < period + 1:
        return np.full(len(closes), 50.0)

    deltas = np.diff(closes)
    gains = np.where(deltas > 0, deltas, 0.0)
    losses = np.where(deltas < 0, -deltas, 0.0)

    alpha = 1.0 / period
    rsi_values = [50.0] * (period + 1)

    avg_gain = gains[:period].mean()
    avg_loss = losses[:period].mean()

    for i in range(period, len(gains)):
        avg_gain = avg_gain * (1 - alpha) + gains[i] * alpha
        avg_loss = avg_loss * (1 - alpha) + losses[i] * alpha
        if avg_loss == 0:
            rsi_values.append(100.0)
        else:
            rs = avg_gain / avg_loss
            rsi_values.append(100.0 - 100.0 / (1.0 + rs))

    return np.array(rsi_values)


def _calc_ema(values: np.ndarray, period: int) -> float:
    alpha = 2.0 / (period + 1)
    ema = values[0]
    for v in values[1:]:
        ema = v * alpha + ema * (1 - alpha)
    return ema


class RSIMomentum(BaseStrategy):
    name = "rsi_momentum"

    def evaluate(self, symbol: str, candles: list[dict], current_price: float, volume_data: dict | None = None) -> Signal:
        if len(candles) < _MIN_CANDLES:
            return Signal(self.name, symbol, "HOLD", 0, "Not enough data")

        closes = np.array([float(c["close"]) for c in candles])
        volumes = np.array([float(c.get("volume", 0)) for c in candles])

        rsi_arr = _calc_rsi(closes)
        rsi_now = rsi_arr[-1]
        rsi_prev = rsi_arr[-2] if len(rsi_arr) >= 2 else 50
        rsi_min_5 = rsi_arr[-5:].min() if len(rsi_arr) >= 5 else rsi_now

        avg_vol = volumes[:-1].mean()
        vol_ratio = volumes[-1] / avg_vol if avg_vol > 0 else 0

        ema20 = _calc_ema(closes, 20)
        price_vs_ema = (current_price - ema20) / ema20

        price_change_3 = (closes[-1] - closes[-4]) / closes[-4] if len(closes) >= 4 else 0

        # 과매도 반등 매수: RSI가 과매도 구간에서 반등 시작
        if rsi_min_5 <= _RSI_OVERSOLD and rsi_now > rsi_min_5 + _RSI_REVERSAL_DELTA:
            if price_change_3 > 0:
                confidence = min(0.4 + ((_RSI_OVERSOLD - rsi_min_5) / 30) * 0.3 + vol_ratio * 0.1, 1.0)
                if confidence < 0.5:
                    return Signal(self.name, symbol, "HOLD", 0, f"RSI reversal weak: conf={confidence:.0%}")
                return Signal(
                    self.name, symbol, "BUY", confidence,
                    f"RSI reversal: {rsi_min_5:.0f}->{rsi_now:.0f}, "
                    f"chg={price_change_3*100:.2f}%, vol={vol_ratio:.1f}x"
                )

        # RSI 상승 모멘텀: RSI 50 돌파 + 가격 상승 + 거래량
        if rsi_prev < 50 <= rsi_now and price_change_3 > 0.001 and vol_ratio >= 0.8:
            confidence = min(0.3 + vol_ratio * 0.1 + price_change_3 * 5, 0.7)
            if confidence < 0.5:
                logger.info(
                    "RSI cross 50 blocked %s: conf=%.1f%% < 50%% (RSI %.0f->%.0f, chg=%.2f%%, vol=%.1fx)",
                    symbol, confidence * 100, rsi_prev, rsi_now, price_change_3 * 100, vol_ratio,
                )
                return Signal(self.name, symbol, "HOLD", 0, f"RSI cross 50 weak: conf={confidence:.0%}")
            return Signal(
                self.name, symbol, "BUY", confidence,
                f"RSI cross 50: {rsi_prev:.0f}->{rsi_now:.0f}, "
                f"chg={price_change_3*100:.2f}%, vol={vol_ratio:.1f}x"
            )

        # 과매수 매도: RSI > 70이고 하락 시작
        if rsi_now >= _RSI_OVERBOUGHT and rsi_now < rsi_prev:
            confidence = min(0.4 + ((rsi_now - _RSI_OVERBOUGHT) / 30) * 0.3, 0.8)
            return Signal(
                self.name, symbol, "SELL", confidence,
                f"RSI overbought reversal: {rsi_now:.0f}, falling"
            )

        return Signal(
            self.name, symbol, "HOLD", 0,
            f"RSI={rsi_now:.0f}, vol={vol_ratio:.1f}x, EMA20 {price_vs_ema*100:+.2f}%"
        )
