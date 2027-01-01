"""시가범위 돌파(ORB) 전략.

장 시작 후 첫 N분의 고가/저가를 기록(시각 지정 조회), 이후 돌파 시 매수.
트레일링 스탑으로 익절.
"""
from __future__ import annotations
import numpy as np
import logging
from datetime import datetime, timedelta, timezone
from strategies.base import BaseStrategy, Signal
from config import ORB_WINDOW_MINUTES

logger = logging.getLogger(__name__)

_HOLD_CANDLES = 2           # price must stay above ORB high for N candles
_WIDE_RANGE_PENALTY = 0.02  # ORB range > 2% of price → lower confidence


class ORBBreakout(BaseStrategy):
    """
    시가범위 돌파(Opening Range Breakout) 전략.

    장 시작 후 첫 N분의 고가/저가를 기록하고, 이후 가격이 고가를 돌파하면 매수.
    필터: 거래량 확인, 허위 돌파 방지 (N캔들 유지), 범위 대비 신뢰도 조정.
    """

    name = "orb_breakout"

    def __init__(self):
        self._opening_ranges: dict[str, dict] = {}
        self._no_opening_range: set[str] = set()  # 개장 구간 봉이 없는 종목 (재조회 방지)

    def set_opening_range(self, symbol: str, high: float, low: float):
        self._opening_ranges[symbol] = {
            "high": high,
            "low": low,
            "range": high - low,
            "mid": (high + low) / 2,
        }
        logger.info("ORB set for %s: H=%.2f L=%.2f range=%.2f", symbol, high, low, high - low)

    def ensure_opening_range(self, symbol: str, client, market_open: str):
        """개장 후 첫 N분의 1분봉을 시각 지정으로 조회해 시가범위를 만든다.

        캔들 timestamp 는 봉 종료 시각이므로 (개장, 개장+N분] 구간만 쓴다.
        개장 시각과 같은 timestamp 의 봉은 개장 전 1분이라 제외한다.
        N개를 모두 구하지 못하면 범위를 만들지 않는다.
        """
        if symbol in self._opening_ranges or symbol in self._no_opening_range:
            return
        start = datetime.fromisoformat(market_open)
        end = start + timedelta(minutes=ORB_WINDOW_MINUTES)
        if datetime.now(timezone.utc) < end:
            return

        try:
            candles = client.get_candles(symbol, interval="1m", count=ORB_WINDOW_MINUTES, before=end.isoformat())
        except Exception as e:
            # 일시적 오류일 수 있으므로 캐시하지 않고 다음 스캔에서 다시 시도
            logger.warning("ORB candles fetch failed for %s: %s", symbol, e)
            return

        orb_candles = [c for c in candles if start < datetime.fromisoformat(c["timestamp"]) <= end]
        if len(orb_candles) < ORB_WINDOW_MINUTES:
            self._no_opening_range.add(symbol)
            logger.info("ORB not set for %s: %d/%d opening candles", symbol, len(orb_candles), ORB_WINDOW_MINUTES)
            return

        high = max(float(c["high"]) for c in orb_candles)
        low = min(float(c["low"]) for c in orb_candles)
        self.set_opening_range(symbol, high, low)

    def evaluate(self, symbol: str, candles: list[dict], current_price: float, volume_data: dict | None = None) -> Signal:
        orb = self._opening_ranges.get(symbol)
        if not orb:
            return Signal(self.name, symbol, "HOLD", 0, "No opening range set")

        range_size = orb["range"]
        if range_size <= 0:
            return Signal(self.name, symbol, "HOLD", 0, "Zero range")

        orb_high = orb["high"]
        orb_low = orb["low"]

        # ── Breakdown below ORB low → SELL ────────────────
        if current_price < orb_low:
            return Signal(self.name, symbol, "SELL", 0.6,
                          f"Breakdown below ORB low {orb_low:.2f}")

        # ── Inside range → HOLD ───────────────────────────
        if current_price <= orb_high:
            return Signal(self.name, symbol, "HOLD", 0,
                          f"Inside ORB range [{orb_low:.2f}, {orb_high:.2f}]")

        # ── Price above ORB high: apply filters ───────────
        breakout_pct = (current_price - orb_high) / orb_high

        # 1. Volume confirmation: breakout candle above average
        volumes = np.array([float(c.get("volume", 0)) for c in candles])
        avg_volume = volumes.mean() if len(volumes) > 0 else 1.0
        last_vol = volumes[-1] if len(volumes) > 0 else 0
        volume_confirms = last_vol > avg_volume * 1.5

        if not volume_confirms:
            return Signal(self.name, symbol, "HOLD", 0,
                          f"Breakout above ORB but low volume ({last_vol / avg_volume:.1f}x avg)")

        # 2. False-breakout filter: price held above ORB high for N candles
        if len(candles) >= _HOLD_CANDLES:
            recent_closes = [float(c["close"]) for c in candles[-_HOLD_CANDLES:]]
            held = all(c > orb_high for c in recent_closes)
        else:
            held = False

        if not held:
            return Signal(self.name, symbol, "HOLD", 0,
                          f"Breakout not confirmed: price hasn't held above ORB high for {_HOLD_CANDLES} candles")

        # 3. Range-relative confidence: wider ORB → lower confidence
        range_pct = range_size / orb_high if orb_high > 0 else 0
        confidence = min(0.5 + breakout_pct * 10, 1.0)

        # Volume boost
        vol_ratio = last_vol / avg_volume
        if vol_ratio >= 2.5:
            confidence = min(confidence + 0.15, 1.0)

        # Wide-range penalty
        if range_pct > _WIDE_RANGE_PENALTY:
            penalty = min((range_pct - _WIDE_RANGE_PENALTY) * 10, 0.3)
            confidence = max(confidence - penalty, 0.2)

        return Signal(
            strategy=self.name,
            symbol=symbol,
            action="BUY",
            confidence=confidence,
            reason=(
                f"ORB breakout: +{breakout_pct*100:.2f}% above {orb_high:.2f}, "
                f"held {_HOLD_CANDLES} bars, vol {vol_ratio:.1f}x, range {range_pct*100:.1f}%"
            ),
            target_price=orb_high + range_size,
            stop_price=orb["mid"],
        )

    def clear_ranges(self):
        self._opening_ranges.clear()
        self._no_opening_range.clear()
