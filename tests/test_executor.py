"""매수 주문의 수량 방식. 실행: python -m unittest tests.test_executor"""
import unittest
from unittest.mock import MagicMock, patch

from api.toss_client import TossAPIError
from core.executor import OrderExecutor


class BuyQuantityTest(unittest.TestCase):
    def setUp(self):
        self.client, self.db, risk = MagicMock(), MagicMock(), MagicMock(max_per_position_usd=75.0, MAX_POSITIONS=10)
        self.client.get_buying_power.return_value = {"cashBuyingPower": "500"}
        self.client.buy_market.return_value = self.client.buy_market_amount.return_value = {}
        self.db.get_positions.return_value = []
        self.db.get_last_sell_time.return_value = None
        self.db.count_session_buys.return_value = self.db.count_session_strategy_buys.return_value = 0
        self.executor = OrderExecutor(self.client, self.db, risk, MagicMock())

    def buy(self, symbol, price, strategy="daily_inverse"):
        return self.executor.execute_buy(symbol, price, [strategy], "t", strategy=strategy)

    def test_inverse_etf_is_bought_in_whole_shares_within_the_amount(self):
        self.assertTrue(self.buy("PSQ", 27.07))
        self.client.buy_market.assert_called_once_with("PSQ", 2)
        self.client.buy_market_amount.assert_not_called()
        self.assertEqual(self.db.record_entry.call_args[0][:3], ("PSQ", 2, 27.07))

    def test_inverse_etf_above_the_amount_is_not_bought(self):
        self.assertFalse(self.buy("SH", 80.0))
        self.client.buy_market.assert_not_called()
        self.client.buy_market_amount.assert_not_called()

    def test_other_symbols_are_still_bought_by_amount(self):
        self.assertTrue(self.buy("GE", 300.0, "daily_bear_pullback"))
        self.client.buy_market_amount.assert_called_once_with("GE", 75.0)
        self.client.buy_market.assert_not_called()
        self.assertEqual(self.db.record_entry.call_args[0][1], 0.25)

    def reject(self, code, status):
        self.client.buy_market_amount.side_effect = TossAPIError(code, "x", status=status)

    def test_rejected_fractional_buy_falls_back_to_whole_shares_and_remembers(self):
        self.reject("stock-restricted", 422)
        self.assertTrue(self.buy("KO", 30.0, "daily_pullback"))
        self.client.buy_market.assert_called_once_with("KO", 2)
        self.assertEqual(self.db.record_entry.call_args[0][:3], ("KO", 2, 30.0))
        self.buy("KO", 30.0, "daily_pullback")
        self.assertEqual(self.client.buy_market_amount.call_count, 1)  # 같은 거절을 반복하지 않는다

    def test_fallback_is_skipped_when_one_share_costs_more(self):
        self.reject("stock-restricted", 422)
        self.assertFalse(self.buy("GE", 300.0, "daily_pullback"))
        self.client.buy_market.assert_not_called()

    def test_no_second_order_when_the_first_may_have_filled_or_size_is_irrelevant(self):
        for code, status in (("max_retries_exceeded", 0), ("internal-error", 500), ("request-in-progress", 409),
                             ("rate-limit-exceeded", 429), ("insufficient-buying-power", 422), ("order-hours-closed", 422)):
            with self.subTest(code):
                self.reject(code, status)
                self.assertFalse(self.buy("KO", 30.0, "daily_pullback"))
                self.client.buy_market.assert_not_called()

    def test_order_body_has_integer_quantity_and_no_amount(self):
        from api.toss_client import TossClient
        with patch.object(TossClient, "_request", return_value={"result": {}}) as request:
            TossClient().buy_market("PSQ", 2)
        body = request.call_args[1]["json"]
        self.assertEqual((body["quantity"], type(body["quantity"]), "orderAmount" in body), (2, int, False))


if __name__ == "__main__":
    unittest.main()
