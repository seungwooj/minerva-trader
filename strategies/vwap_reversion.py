"""VWAP 평균회귀 전략.

가격이 VWAP에서 N 표준편차 이상 이탈하면 회귀를 기대하고 진입.
ADX 필터로 강한 추세장에서는 진입을 회피한다.
"""
from __future__ import annotations
import numpy as np
import logging
from strategies.base import BaseStrategy, Signal
from config import VWAP_DEVIATION_ENTRY, VWAP_DEVIATION_EXIT

logger = logging.getLogger(__name__)

# US regular session: 09:30–16:00 ET.  Candle index 0 = 09:30.
_SKIP_FIRST_CANDLES = 15   # skip first 15 min (high noise)
_SKIP_LAST_CANDLES = 45    # skip last 45 min (institutional flows)
_SESSION_LENGTH = 390       # 6.5 h in minutes

_ADX_PERIOD = 14
_ADX_TREND_THRESHOLD = 35.0  # ADX above this → strong trend, skip reversion (25→35 완화)


def _calc_adx(highs: np.ndarray, lows: np.ndarray, closes: np.ndarray, period: int = _ADX_PERIOD) -> float:
    """Wilder-style ADX from numpy arrays. Returns latest ADX value."""
    n = len(closes)
    if n < period + 1:
        return 0.0

    up_move = highs[1:] - highs[:-1]
    down_move = lows[:-1] - lows[1:]

    plus_dm = np.where((up_move > down_move) & (up_move > 0), up_move, 0.0)
    minus_dm = np.where((down_move > up_move) & (down_move > 0), down_move, 0.0)

    tr = np.maximum(
        highs[1:] - lows[1:],
        np.maximum(np.abs(highs[1:] - closes[:-1]), np.abs(lows[1:] - closes[:-1])),
    )

    alpha = 1.0 / period
    atr = np.empty(len(tr))
    sm_plus = np.empty(len(tr))
    sm_minus = np.empty(len(tr))

    atr[0] = tr[0]
    sm_plus[0] = plus_dm[0]
    sm_minus[0] = minus_dm[0]
    for i in range(1, len(tr)):
        atr[i] = atr[i - 1] * (1 - alpha) + tr[i] * alpha
        sm_plus[i] = sm_plus[i - 1] * (1 - alpha) + plus_dm[i] * alpha
        sm_minus[i] = sm_minus[i - 1] * (1 - alpha) + minus_dm[i] * alpha

    with np.errstate(divide="ignore", invalid="ignore"):
        di_plus = np.where(atr > 0, 100.0 * sm_plus / atr, 0.0)
        di_minus = np.where(atr > 0, 100.0 * sm_minus / atr, 0.0)
        di_sum = di_plus + di_minus
        dx = np.where(di_sum > 0, 100.0 * np.abs(di_plus - di_minus) / di_sum, 0.0)

    adx = np.empty(len(dx))
    adx[0] = dx[0]
    for i in range(1, len(dx)):
        adx[i] = adx[i - 1] * (1 - alpha) + dx[i] * alpha

    return float(adx[-1])


class VWAPReversion(BaseStrategy):
    """
    VWAP 평균회귀 전략.

    가격이 VWAP에서 N 표준편차 이상 벌어지면 되돌림을 기대하고 진입.
    필터: 시간대, ADX(추세 강도), 반전 캔들 거래량 확인.
    """

    name = "vwap_reversion"

    def _calc_vwap(self, candles: list[dict]) -> tuple[float, float]:
        prices = []
        volumes = []
        for c in candles:
            typical = (float(c["high"]) + float(c["low"]) + float(c["close"])) / 3
            vol = float(c.get("volume", 0))
            prices.append(typical)
            volumes.append(vol)

        prices = np.array(prices)
        volumes = np.array(volumes)

        if volumes.sum() == 0:
            return prices.mean(), prices.std()

        vwap = np.sum(prices * volumes) / np.sum(volumes)
        variance = np.sum(volumes * (prices - vwap) ** 2) / np.sum(volumes)
        std_dev = np.sqrt(variance) if variance > 0 else prices.std()

        return vwap, std_dev

    def _session_candle_index(self, candles: list[dict]) -> int:
        """Estimate how many minutes into the session we are based on candle count."""
        return len(candles)

    def evaluate(self, symbol: str, candles: list[dict], current_price: float, volume_data: dict | None = None) -> Signal:
        if len(candles) < 20:
            return Signal(self.name, symbol, "HOLD", 0, "Not enough candle data")

        # ── Time-of-day filter ────────────────────────────
        idx = self._session_candle_index(candles)
        if idx < _SKIP_FIRST_CANDLES:
            return Signal(self.name, symbol, "HOLD", 0, f"Skipping first {_SKIP_FIRST_CANDLES}min of session")
        if idx > _SESSION_LENGTH - _SKIP_LAST_CANDLES:
            return Signal(self.name, symbol, "HOLD", 0, f"Skipping last {_SKIP_LAST_CANDLES}min of session")

        # ── ADX trend filter ──────────────────────────────
        highs = np.array([float(c["high"]) for c in candles])
        lows = np.array([float(c["low"]) for c in candles])
        closes = np.array([float(c["close"]) for c in candles])

        adx = _calc_adx(highs, lows, closes)
        if adx > _ADX_TREND_THRESHOLD:
            return Signal(self.name, symbol, "HOLD", 0, f"ADX {adx:.1f} > {_ADX_TREND_THRESHOLD} (strong trend, skip reversion)")

        # ── VWAP calculation ──────────────────────────────
        vwap, std_dev = self._calc_vwap(candles)
        if std_dev == 0:
            return Signal(self.name, symbol, "HOLD", 0, "No price variance")

        deviation = (current_price - vwap) / std_dev

        # ── Volume confirmation on reversal candle ────────
        volumes = np.array([float(c.get("volume", 0)) for c in candles])
        avg_vol = volumes[:-1].mean() if len(volumes) > 1 else 1.0
        last_vol = volumes[-1]
        vol_ratio = last_vol / avg_vol if avg_vol > 0 else 0
        volume_confirms = vol_ratio >= 1.5

        # ── BUY signal ────────────────────────────────────
        if deviation <= -VWAP_DEVIATION_ENTRY:
            if not volume_confirms:
                return Signal(self.name, symbol, "HOLD", 0,
                              f"VWAP deviation {deviation:.1f}SD but low reversal volume ({vol_ratio:.1f}x)")

            confidence = min(abs(deviation) / (VWAP_DEVIATION_ENTRY + 1), 1.0)
            # Boost confidence when volume is very strong
            if vol_ratio >= 2.5:
                confidence = min(confidence + 0.1, 1.0)

            return Signal(
                strategy=self.name,
                symbol=symbol,
                action="BUY",
                confidence=confidence,
                reason=f"VWAP reversion: {deviation:.1f}SD below VWAP ({vwap:.2f}), ADX={adx:.0f}, vol={vol_ratio:.1f}x",
                target_price=vwap - std_dev * VWAP_DEVIATION_EXIT,
                stop_price=current_price * 0.99,
            )

        # ── SELL signal (take profit near VWAP) ──────────
        if VWAP_DEVIATION_EXIT <= deviation < VWAP_DEVIATION_ENTRY:
            return Signal(self.name, symbol, "SELL", 0.7,
                          f"Price near VWAP (dev={deviation:.1f}SD), take profit")

        return Signal(self.name, symbol, "HOLD", 0,
                      f"VWAP dev {deviation:.1f}SD, ADX={adx:.0f}, vol={vol_ratio:.1f}x")
