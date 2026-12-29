from __future__ import annotations

import logging
from api.toss_client import TossClient
from core.database import TradeDB
from core.risk_manager import RiskManager
from core.notifier import Notifier

logger = logging.getLogger(__name__)


class OrderExecutor:
    """주문 실행 및 거래 기록."""

    def __init__(self, client: TossClient, db: TradeDB, risk: RiskManager, notifier: "Notifier"):
        self.client = client
        self.db = db
        self.risk = risk
        self.notifier = notifier

    def execute_buy(self, symbol: str, price: float, strategies: list[str], reason: str) -> bool:
        positions = self.db.get_positions()
        current_count = len(positions)

        if any(p["symbol"] == symbol for p in positions):
            logger.info("Already holding %s, skip", symbol)
            return False

        try:
            bp = self.client.get_buying_power()
            buying_power_usd = float(bp.get("availableAmount", 0))
        except Exception as e:
            logger.error("Failed to get buying power: %s", e)
            return False

        can_buy, msg = self.risk.can_open_position(current_count, buying_power_usd, price)
        if not can_buy:
            logger.info("Cannot buy %s: %s", symbol, msg)
            return False

        quantity = self.risk.calc_quantity(price)
        if quantity == 0:
            return False

        try:
            result = self.client.buy_market(symbol, quantity)
            self.db.record_entry(symbol, quantity, price, strategies)
            self.notifier.notify_trade(
                "BUY", symbol, quantity, price, strategies, reason
            )
            logger.info("BUY %s x%d @ $%.2f | %s", symbol, quantity, price, reason)
            return True
        except Exception as e:
            logger.error("Buy order failed for %s: %s", symbol, e)
            self.notifier.notify_error(f"Buy failed: {symbol} - {e}")
            return False

    def execute_sell(self, symbol: str, quantity: int, price: float, reason: str) -> bool:
        try:
            result = self.client.sell_market(symbol, quantity)
            self.db.record_exit(symbol, quantity, price, reason)
            self.notifier.notify_trade("SELL", symbol, quantity, price, [], reason)
            logger.info("SELL %s x%d @ $%.2f | %s", symbol, quantity, price, reason)
            return True
        except Exception as e:
            logger.error("Sell order failed for %s: %s", symbol, e)
            self.notifier.notify_error(f"Sell failed: {symbol} - {e}")
            return False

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
                current_price = float(price_data.get("price", 0))
                self.execute_sell(symbol, quantity, current_price, reason)
            except Exception as e:
                logger.error("Force close failed for %s: %s", symbol, e)
                try:
                    self.client.sell_market(symbol, quantity)
                    self.db.record_exit(symbol, quantity, 0, f"{reason} (price unknown)")
                except Exception as e2:
                    logger.critical("CRITICAL: Cannot close %s: %s", symbol, e2)
                    self.notifier.notify_error(f"CRITICAL: Cannot close {symbol}: {e2}")
