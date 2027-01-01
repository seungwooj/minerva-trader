"""레버리지 ETF 제외(-1배 인버스는 허용). 실행: python -m unittest tests.test_scanner"""
import unittest

from core.scanner import Scanner


def ranking(symbol):
    return {"symbol": symbol, "price": {"lastPrice": "100", "changeRate": "0"},
            "tradingVolume": "1", "tradingAmount": "100"}


INFO = {
    "AAA": {"securityType": "STOCK", "leverageFactor": None, "englishName": "Ultra Clean Holdings"},
    "IDX": {"securityType": "ETF", "leverageFactor": "1.0", "englishName": "Index ETF"},
    "UP2": {"securityType": "ETF", "leverageFactor": "2.0", "englishName": "Daily Target ETF"},
    "INV": {"securityType": "ETF", "leverageFactor": "-1.0", "englishName": "Short Index ETF"},
    "IN2": {"securityType": "ETF", "leverageFactor": "-2.0", "englishName": "Daily Target ETF"},
    "NOF": {"securityType": "FOREIGN_ETF", "leverageFactor": None, "englishName": "Daily 3X Shares"},
    "TQQQ": {"securityType": "ETF", "leverageFactor": None, "englishName": "ProShares"},
}


class FakeClient:
    def __init__(self, fail=False):
        self.fail, self.requests = fail, []

    def get_rankings(self, rank_type):
        return [ranking(s) for s in INFO]

    def get_stocks(self, symbols):
        self.requests.append(symbols)
        if self.fail:
            raise RuntimeError("down")
        return [{"symbol": s, **INFO[s]} for s in symbols]


class ScannerFilterTest(unittest.TestCase):
    def symbols(self, scanner):
        return [s["symbol"] for s in scanner.scan()]

    def test_excludes_by_leverage_factor(self):
        self.assertEqual(self.symbols(Scanner(FakeClient())), ["AAA", "IDX", "INV"])

    def test_stock_info_is_requested_once(self):
        client = FakeClient()
        scanner = Scanner(client)
        self.symbols(scanner)
        self.symbols(scanner)
        self.assertEqual(client.requests, [list(INFO)])

    def test_lookup_failure_falls_back_to_symbol_list_and_retries(self):
        client = FakeClient(fail=True)
        scanner = Scanner(client)
        with self.assertLogs("core.scanner", "WARNING"):
            self.assertEqual(self.symbols(scanner), ["AAA", "IDX", "UP2", "INV", "IN2", "NOF"])
        client.fail = False
        self.assertEqual(self.symbols(scanner), ["AAA", "IDX", "INV"])


if __name__ == "__main__":
    unittest.main()
