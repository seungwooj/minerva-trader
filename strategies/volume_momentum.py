"""거래량 모멘텀 전략.

평균 거래량 대비 N배 이상 급증 + RSI/EMA 추세 확인 시 진입.
트레일링 스탑으로 익절.
"""
from __future__ import annotations
import numpy as np
import logging
from strategies.base import BaseStrategy, Signal
from config import VOLUME_SPIKE_MULTIPLIER

logger = logging.getLogger(__name__)

_RSI_PERIOD = 14
_RSI_BUY_THRESHOLD = 50.0
_EMA_PERIOD = 20


def _calc_rsi(closes: np.ndarray, period: int = _RSI_PERIOD) -> float:
    """Wilder-smoothed RSI from a close-price array. Returns latest value."""
    if len(closes) < period + 1:
        return 50.0  # neutral when insufficient data

    deltas = np.diff(closes)
    gains = np.where(deltas > 0, deltas, 0.0)
    losses = np.where(deltas < 0, -deltas, 0.0)

    alpha = 1.0 / period
    avg_gain = gains[0]
    avg_loss = losses[0]
    for i in range(1, len(gains)):
        avg_gain = avg_gain * (1 - alpha) + gains[i] * alpha
        avg_loss = avg_loss * (1 - alpha) + losses[i] * alpha

    if avg_loss == 0:
        return 100.0
    rs = avg_gain / avg_loss
    return 100.0 - 100.0 / (1.0 + rs)


def _calc_ema(values: np.ndarray, period: int = _EMA_PERIOD) -> float:
    """EMA of the last *period* values. Returns latest EMA."""
    if len(values) < period:
        return float(values.mean())
    alpha = 2.0 / (period + 1)
    ema = float(values[0])
    for v in values[1:]:
        ema = ema * (1 - alpha) + float(v) * alpha
    return ema


class VolumeMomentum(BaseStrategy):
    """
    거래량 급증 모멘텀 전략.

    거래량이 평균 대비 N배 이상 급증 + 가격 상승 + RSI > 50 + 가격 > EMA20
    일 때 매수. 거래량이 평균 수준으로 되돌아오면 모멘텀 소진으로 매도.
    """

    name = "volume_momentum"

    def evaluate(self, symbol: str, candles: list[dict], current_price: float, volume_data: dict | None = None) -> Signal:
        if len(candles) < 20:
            return Signal(self.name, symbol, "HOLD", 0, "Not enough data")

        volumes = np.array([float(c.get("volume", 0)) for c in candles])
        closes = np.array([float(c["close"]) for c in candles])

        recent_vol = volumes[-1]
        avg_vol = volumes[:-1].mean()
        vol_ratio = recent_vol / avg_vol if avg_vol > 0 else 0

        price_change_3 = (closes[-1] - closes[-4]) / closes[-4] if len(closes) >= 4 else 0
        is_uptrend = closes[-1] > closes[-3] > closes[-5] if len(closes) >= 5 else False

        rsi = _calc_rsi(closes)
        ema20 = _calc_ema(closes, _EMA_PERIOD)

        # ── Momentum decay detection (SELL) ───────────────
        # Volume returned to average after a spike in the last 5 bars
        if len(volumes) >= 6:
            recent_max_vol = volumes[-6:-1].max()
            had_spike = recent_max_vol > avg_vol * VOLUME_SPIKE_MULTIPLIER
            spike_faded = vol_ratio < 1.2
            price_stalling = abs(price_change_3) < 0.001

            if had_spike and spike_faded and price_stalling:
                return Signal(self.name, symbol, "SELL", 0.65,
                              f"Momentum decay: vol dropped to {vol_ratio:.1f}x avg after spike, price stalling")

        # ── Volume spike with downtrend → SELL ────────────
        if vol_ratio >= VOLUME_SPIKE_MULTIPLIER and price_change_3 < -0.003:
            return Signal(self.name, symbol, "SELL", 0.6, "Volume spike with downtrend, exit")

        # ── BUY conditions ────────────────────────────────
        if vol_ratio >= VOLUME_SPIKE_MULTIPLIER and price_change_3 > 0.002 and is_uptrend:
            # RSI filter
            if rsi < _RSI_BUY_THRESHOLD:
                return Signal(self.name, symbol, "HOLD", 0,
                              f"Volume spike but RSI {rsi:.0f} < {_RSI_BUY_THRESHOLD} (weak momentum)")

            # Price-above-EMA filter
            if current_price < ema20:
                return Signal(self.name, symbol, "HOLD", 0,
                              f"Volume spike but price ${current_price:.2f} < EMA20 ${ema20:.2f}")

            confidence = min(vol_ratio / (VOLUME_SPIKE_MULTIPLIER + 2), 1.0)
            # Boost when RSI is in a strong zone
            if rsi >= 60:
                confidence = min(confidence + 0.1, 1.0)

            return Signal(
                strategy=self.name,
                symbol=symbol,
                action="BUY",
                confidence=confidence,
                reason=(
                    f"Vol spike {vol_ratio:.1f}x, +{price_change_3*100:.2f}% (3-bar), "
                    f"RSI={rsi:.0f}, price > EMA20"
                ),
                target_price=current_price * 1.005,
                stop_price=current_price * 0.99,
            )

        return Signal(self.name, symbol, "HOLD", 0,
                      f"Vol {vol_ratio:.1f}x, chg {price_change_3*100:.2f}%, RSI={rsi:.0f}")
