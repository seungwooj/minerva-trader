"""주문 실행기.

매수(금액 기반 소수점 주문) 및 매도를 실행하고 DB에 기록한다.
쿨다운, 일일 한도, 전략별 포지션 제한 등 리스크 규칙을 적용.
"""
from __future__ import annotations

import logging
import threading
import time
from datetime import datetime
from api.toss_client import TossAPIError, TossClient
from core.database import TradeDB
from core.performance import PerformanceTracker
from core.risk_manager import RiskManager
from core.notifier import Notifier
from config import DAILY_STRATEGY_SLOTS, WHOLE_SHARE_SYMBOLS, COOLDOWN_SAME_SYMBOL_SEC, MAX_TRADES_PER_SYMBOL_PER_DAY, MAX_POSITIONS_PER_STRATEGY, MAX_TRADES_PER_STRATEGY_PER_DAY

logger = logging.getLogger(__name__)

# 체결 조회를 시도하기 전 대기 시간(초). 별도 스레드라 거래를 지연시키지 않는다.
FILL_LOOKUP_DELAYS = (1, 3, 10, 30)
_FINAL_ORDER_STATUSES = {"FILLED", "CANCELED", "REJECTED", "REPLACED"}


# 1주 단위로 바꿔도 결과가 같은 거절. 나머지 400·422 거절은 소수점 때문일 수 있다고 본다
_NOT_FRACTIONAL_ERRORS = {
    "insufficient-buying-power", "order-hours-closed", "amount-order-outside-regular-hours",
    "account-restricted", "account-header-required", "prerequisite-required", "max-order-amount-exceeded",
}


def _order_id(result) -> str | None:
    return result.get("orderId") if isinstance(result, dict) else None


def _num(value) -> float | None:
    return None if value is None else float(value)


class OrderExecutor:
    """주문 실행 및 거래 기록."""

    def __init__(self, client: TossClient, db: TradeDB, risk: RiskManager, notifier: "Notifier"):
        self.client = client
        self.db = db
        self.risk = risk
        self.notifier = notifier
        self._blocked_alerted: set[str] = set()
        self._whole_only: set[str] = set(WHOLE_SHARE_SYMBOLS)
        self._fractional_blocked = False
        self._last_daily_reset: str = ""

    def _reset_daily_counts_if_needed(self):
        today = datetime.now().strftime("%Y-%m-%d")
        if self._last_daily_reset != today:
            self._fractional_blocked = False
            self._blocked_alerted.clear()
            self._last_daily_reset = today

    def release_sell_block(self, new_session: bool = False):
        """소수점 주문 거부로 막힌 매도를 다시 허용한다. 새 세션이면 긴급 알림도 다시 1회 허용."""
        if new_session:
            self._blocked_alerted.clear()
        if self._fractional_blocked:
            logger.info("Fractional sell block released")
        self._fractional_blocked = False

    def claim_blocked_alert(self, symbol: str) -> bool:
        """매도 실패 긴급 알림을 보내도 되는지 판단. 차단 중에는 종목당 1회만 True."""
        if not self._fractional_blocked:
            return True
        if symbol in self._blocked_alerted:
            return False
        self._blocked_alerted.add(symbol)
        return True

    def execute_buy(self, symbol: str, price: float, strategies: list[str], reason: str, strategy: str = "") -> bool:
        self._reset_daily_counts_if_needed()
        positions = self.db.get_positions()
        current_count = len(positions)

        if any(p["symbol"] == symbol for p in positions):
            logger.info("Already holding %s, skip", symbol)
            return False

        import time
        last_sell = self.db.get_last_sell_time(symbol)
        if last_sell is not None:
            elapsed = time.time() - last_sell
            if elapsed < COOLDOWN_SAME_SYMBOL_SEC:
                logger.info("Cooldown: %s sold %.0fs ago (need %ds)", symbol, elapsed, COOLDOWN_SAME_SYMBOL_SEC)
                return False

        buy_count = self.db.count_session_buys(symbol)
        if buy_count >= MAX_TRADES_PER_SYMBOL_PER_DAY:
            logger.info("Daily limit: %s already bought %d times this session", symbol, buy_count)
            return False

        if strategy:
            strategy_positions = sum(1 for p in positions if p.get("strategy") == strategy)
            limit = DAILY_STRATEGY_SLOTS.get(strategy, MAX_POSITIONS_PER_STRATEGY)
            if strategy_positions >= limit:
                logger.info("Strategy limit: %s already has %d positions (max %d)", strategy, strategy_positions, limit)
                return False
            strategy_count = self.db.count_session_strategy_buys(strategy)
            if strategy_count >= MAX_TRADES_PER_STRATEGY_PER_DAY:
                logger.info("Strategy daily limit: %s already %d trades this session (max %d)", strategy, strategy_count, MAX_TRADES_PER_STRATEGY_PER_DAY)
                return False

        amount_usd = self.risk.max_per_position_usd
        if current_count >= self.risk.MAX_POSITIONS:
            logger.info("Cannot buy %s: max positions reached (%d)", symbol, self.risk.MAX_POSITIONS)
            return False

        try:
            bp = self.client.get_buying_power()
            buying_power_usd = float(bp.get("cashBuyingPower", 0))
        except Exception as e:
            logger.error("Failed to get buying power: %s", e)
            return False

        if amount_usd > buying_power_usd:
            logger.info("Cannot buy %s: need $%.2f, have $%.2f", symbol, amount_usd, buying_power_usd)
            return False
        if amount_usd < 1.0:
            logger.info("Cannot buy %s: order amount $%.2f < $1 minimum", symbol, amount_usd)
            return False

        try:
            placed = self._place_buy(symbol, price, amount_usd)
            if placed is None:
                return False
            result, quantity = placed
            amount_usd = quantity * price
            order_id = _order_id(result)
            self.db.record_entry(symbol, quantity, price, strategies, strategy=strategy, order_id=order_id)
            self._record_fill_async(order_id)
            pos_count = len(self.db.get_positions())
            from config import MAX_POSITIONS
            self.notifier.notify_trade(
                "BUY", symbol, quantity, price, strategies, reason,
                position_count=pos_count, max_positions=MAX_POSITIONS,
            )
            logger.info("BUY %s $%.2f (~%.4f shares) @ $%.2f | %s", symbol, amount_usd, quantity, price, reason)
            return True
        except Exception as e:
            logger.error("Buy order failed for %s: %s", symbol, e)
            self.notifier.notify_error(f"매수 실패: {symbol}", symbol=symbol)
            return False

    def _place_buy(self, symbol: str, price: float, amount_usd: float) -> tuple[dict, float] | None:
        """금액(소수점)으로 산다. 소수점 주문이 거절되는 종목은 금액 안에서 내림한 정수 수량으로 산다.

        (주문 응답, 수량)을 돌려준다. 1주가 금액보다 비싸면 None.
        """
        if symbol not in self._whole_only:
            try:
                return self.client.buy_market_amount(symbol, amount_usd), round(amount_usd / price, 6)
            except TossAPIError as e:
                # 시간 초과나 서버 오류는 이미 체결됐을 수 있어 다시 주문하지 않는다
                if e.status not in (400, 422) or e.code in _NOT_FRACTIONAL_ERRORS:
                    raise
                logger.warning("Fractional buy rejected for %s, using whole shares: %s", symbol, e)
                self._whole_only.add(symbol)
        quantity = int(amount_usd // price)
        if quantity < 1:
            logger.info("Cannot buy %s: one share $%.2f exceeds $%.2f per position", symbol, price, amount_usd)
            return None
        return self.client.buy_market(symbol, quantity), quantity

    def execute_sell(self, symbol: str, quantity: float, price: float, reason: str) -> bool:
        if self._fractional_blocked:
            logger.warning("Fractional orders blocked — skipping sell for %s", symbol)
            return False
        try:
            actual_qty = self._get_actual_quantity(symbol)
            if actual_qty is not None and actual_qty > 0:
                quantity = actual_qty
            result = self.client.sell_market(symbol, quantity)
            order_id = _order_id(result)
            self.db.record_exit(symbol, quantity, price, reason, order_id=order_id)
            self._record_fill_async(order_id)
            self._blocked_alerted.discard(symbol)
            pos_count = len(self.db.get_positions())
            from config import MAX_POSITIONS
            self.notifier.notify_trade(
                "SELL", symbol, quantity, price, [], reason,
                position_count=pos_count, max_positions=MAX_POSITIONS,
            )
            logger.info("SELL %s x%.6f @ $%.2f | %s", symbol, quantity, price, reason)
            return True
        except Exception as e:
            err_str = str(e)
            if "fractional-quantity-outside-regular-hours" in err_str:
                self._fractional_blocked = True
                logger.warning("Fractional orders blocked by exchange — stopping all sell retries")
                self.notifier.notify_error("소수점 주문 시간 초과 — 매도 일시 중단", batch=False)
                return False
            if "insufficient-sellable-quantity" in err_str:
                logger.warning("Not yet sellable %s, will retry next cycle", symbol)
                return False
            logger.error("Sell order failed for %s: %s", symbol, e)
            self.notifier.notify_error(str(e), symbol=symbol)
            return False

    def _record_fill_async(self, order_id: str | None):
        """실제 체결가와 수수료를 백그라운드에서 조회해 기록한다. 실패해도 거래에는 영향이 없다."""
        if not order_id:
            return
        try:
            threading.Thread(target=self._record_fill, args=(order_id,), name=f"fill-{order_id[:8]}", daemon=True).start()
        except Exception as e:
            logger.warning("Fill lookup not started for %s: %s", order_id, e)

    def _record_fill(self, order_id: str):
        for delay in FILL_LOOKUP_DELAYS:
            time.sleep(delay)
            try:
                order = self.client.get_order(order_id)
                execution = order.get("execution") or {}
                fill_price = execution.get("averageFilledPrice")
                if order.get("status") not in _FINAL_ORDER_STATUSES or fill_price is None:
                    continue
                commission = execution.get("commission")
                days = self.db.record_fill(
                    order_id, float(fill_price), _num(commission),
                    tax=_num(execution.get("tax")), filled_quantity=_num(execution.get("filledQuantity")),
                )
                for day in days:
                    PerformanceTracker(self.db).refresh_daily_stats(day)
                if commission is not None:
                    return
            except Exception as e:
                logger.warning("Fill lookup failed for %s: %s", order_id, e)
        logger.warning("Fill info incomplete for order %s", order_id)

    def _get_actual_quantity(self, symbol: str) -> float | None:
        try:
            items = self.client.get_holding_items()
            for item in items:
                if item.get("symbol") == symbol:
                    return float(item["quantity"])
        except Exception:
            pass
        return None

    def close_all_positions(self, reason: str = "Force close"):
        positions = self.db.get_positions()
        if not positions:
            logger.info("No positions to close")
            return

        for pos in positions:
            symbol = pos["symbol"]
            quantity = pos["quantity"]
            try:
                price_data = self.client.get_price(symbol)
                current_price = float(price_data.get("lastPrice", 0))
                self.execute_sell(symbol, quantity, current_price, reason)
            except Exception as e:
                logger.error("Force close failed for %s: %s", symbol, e)
                try:
                    order_id = _order_id(self.client.sell_market(symbol, quantity))
                    self.db.record_exit(symbol, quantity, 0, f"{reason} (price unknown)", order_id=order_id)
                    self._record_fill_async(order_id)
                except Exception as e2:
                    logger.critical("CRITICAL: Cannot close %s: %s", symbol, e2)
                    self.notifier.notify_error(f"CRITICAL: Cannot close {symbol}: {e2}")
