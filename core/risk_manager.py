"""리스크 관리.

포지션 사이징(자본의 10%), 환율 기반 USD 전환, 포지션 한도 관리.
"""
from __future__ import annotations

import logging
from datetime import datetime
from config import (
    STOP_LOSS_PCT,
    MAX_POSITION_RATIO,
    MAX_POSITIONS,
    TOTAL_CAPITAL_KRW,
    FORCE_CLOSE_MINUTES_BEFORE,
)

logger = logging.getLogger(__name__)


class RiskManager:
    """리스크 관리: 손절, 포지션 한도, 강제 청산."""
    MAX_POSITIONS = MAX_POSITIONS

    def __init__(self, exchange_rate: float = 1400):
        self.exchange_rate = exchange_rate

    def update_exchange_rate(self, rate: float):
        self.exchange_rate = rate

    @property
    def capital_usd(self) -> float:
        return TOTAL_CAPITAL_KRW / self.exchange_rate

    @property
    def max_per_position_usd(self) -> float:
        return self.capital_usd * MAX_POSITION_RATIO

    def calc_quantity(self, price: float) -> float:
        if price <= 0:
            return 0.0
        qty = self.max_per_position_usd / price
        qty = int(qty * 10000) / 10000  # 소수점 4자리 절사
        return max(qty, 0.0)

    def can_open_position(self, current_positions: int, buying_power_usd: float, price: float) -> tuple[bool, str]:
        if current_positions >= MAX_POSITIONS:
            return False, f"Max positions reached ({MAX_POSITIONS})"

        qty = self.calc_quantity(price)
        cost = qty * price
        if cost > buying_power_usd:
            return False, f"Insufficient buying power (need ${cost:.2f}, have ${buying_power_usd:.2f})"

        if qty <= 0:
            return False, f"Quantity would be 0 at ${price:.2f}"

        return True, f"OK: {qty:.4f} shares at ${price:.2f} = ${cost:.2f}"

    def check_stop_loss(self, entry_price: float, current_price: float) -> tuple[bool, float]:
        pnl_pct = (current_price - entry_price) / entry_price
        if pnl_pct <= STOP_LOSS_PCT:
            return True, pnl_pct
        return False, pnl_pct

    def should_force_close(self, market_close_time: datetime) -> bool:
        now = datetime.now()
        minutes_to_close = (market_close_time - now).total_seconds() / 60
        return minutes_to_close <= FORCE_CLOSE_MINUTES_BEFORE

    def check_take_profit(self, entry_price: float, current_price: float, target_price: float) -> bool:
        if target_price <= 0:
            return current_price >= entry_price * 1.005
        return current_price >= target_price
