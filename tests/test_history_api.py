"""과거 시세 조회 API: 장중 차단, 입력 검증, 전달값. 실행: python -m unittest tests.test_history_api"""
import unittest

from core import registry
from dashboard.app import app


class FakeClient:
    def __init__(self):
        self.calls = []

    def get_candles(self, symbol, interval="1m", count=60, before=None):
        self.calls.append((symbol, interval, count, before))
        return [{"timestamp": "2026-12-31T06:00:00+09:00", "close": 1.0}]

    def get_stocks(self, symbols):
        self.calls.append(symbols)
        return [{"symbol": s} for s in symbols]

    def get_rankings(self, rank_type):
        self.calls.append(rank_type)
        return [{"symbol": "AAA"}]


class HistoryApiTest(unittest.TestCase):
    def setUp(self):
        self.client = FakeClient()
        self.status = {"market_open": False}
        registry._client, registry._status = self.client, self.status
        self.http = app.test_client()

    def tearDown(self):
        registry._client = registry._status = None

    def test_passes_arguments(self):
        r = self.http.get("/api/proxy/candles", query_string={
            "symbol": "brk.b", "count": 150, "before": "2026-12-31T06:00:00+09:00"})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(self.client.calls, [("BRK.B", "1m", 150, "2026-12-31T06:00:00+09:00")])
        self.assertEqual(self.http.get("/api/proxy/rankings").get_json(), [{"symbol": "AAA"}])

    def test_daily_interval(self):
        self.assertEqual(self.http.get("/api/proxy/candles?symbol=AAA&interval=1d").status_code, 200)
        self.assertEqual(self.client.calls, [("AAA", "1d", 200, None)])
        self.assertEqual(self.http.get("/api/proxy/candles?symbol=AAA&interval=5m").status_code, 400)

    def test_stocks(self):
        r = self.http.get("/api/proxy/stocks?symbols=aaa,brk.b")
        self.assertEqual(r.get_json(), [{"symbol": "AAA"}, {"symbol": "BRK.B"}])
        self.assertEqual(self.http.get("/api/proxy/stocks").status_code, 400)
        self.assertEqual(self.http.get("/api/proxy/stocks?symbols=A/B").status_code, 400)
        self.status["market_open"] = True
        self.assertEqual(self.http.get("/api/proxy/stocks?symbols=AAA").status_code, 409)

    def test_blocked_while_market_open(self):
        self.status["market_open"] = True
        for path in ("/api/proxy/candles?symbol=AAA", "/api/proxy/rankings"):
            self.assertEqual(self.http.get(path).status_code, 409)
        self.assertEqual(self.client.calls, [])

    def test_rejects_bad_input(self):
        for query in ("", "symbol=A/B", "symbol=AAA&count=0", "symbol=AAA&count=201",
                      "symbol=AAA&before=yesterday", "symbol=AAA&before=2026-12-31T06:00:00"):
            self.assertEqual(self.http.get(f"/api/proxy/candles?{query}").status_code, 400, query)
        self.assertEqual(self.client.calls, [])

    def test_bot_not_running(self):
        registry._client = None
        self.assertEqual(self.http.get("/api/proxy/rankings").status_code, 503)


if __name__ == "__main__":
    unittest.main()
