"""수집기: 거래일 판별, 페이지 넘김, 이어받기. 실행: python -m unittest tests.test_collect"""
import unittest
from datetime import date, datetime, timedelta, timezone

from backtest.collect import PRE_OPEN_MINUTES, CollectError, collect, fetch_session, session_bounds
from backtest.store import CandleStore

KST = timezone(timedelta(hours=9))
HOLIDAY = date(2026, 12, 25)
NOW = datetime(2026, 12, 30, 22, 0, tzinfo=timezone.utc)  # 12/30 장 마감 뒤


class FakeApi:
    """before 를 포함해 그 이전 200개를 최신순으로 준다. 휴장일에는 봉이 없다."""

    def __init__(self, fail_after=None):
        self.requests = 0
        self.fail_after = fail_after

    def rankings(self):
        return [{"symbol": "AAA", "name": "Alpha"}, {"symbol": "BBB"}]

    def candles(self, symbol, before_ts):
        self.requests += 1
        if self.fail_after is not None and self.requests > self.fail_after:
            raise CollectError("HTTP 409")
        out, ts = [], before_ts - before_ts % 60
        while len(out) < 200:
            if datetime.fromtimestamp(ts - 60, timezone.utc).date() != HOLIDAY:
                out.append({"timestamp": datetime.fromtimestamp(ts, KST).isoformat(),
                            "open": 1.0, "high": 1.0, "low": 1.0, "close": ts / 1e6, "volume": 5})
            ts -= 60
        return out


class CollectTest(unittest.TestCase):
    def test_session_bounds_follow_dst_and_early_close(self):
        def kst(day):
            return [datetime.fromtimestamp(t, KST).strftime("%H:%M") for t in session_bounds(day)]
        self.assertEqual(kst(date(2026, 12, 30)), ["23:30", "06:00"])
        self.assertEqual(kst(date(2026, 7, 1)), ["22:30", "05:00"])
        self.assertEqual(kst(date(2026, 11, 27)), ["23:30", "03:00"])
        self.assertEqual(kst(date(2026, 12, 24)), ["23:30", "03:00"])

    def test_fetch_session_is_complete_without_duplicates(self):
        open_ts, close_ts = session_bounds(date(2026, 12, 30))
        api = FakeApi()
        bars = fetch_session(api, "AAA", open_ts, close_ts)
        self.assertEqual([b[0] for b in bars], list(range(open_ts - PRE_OPEN_MINUTES * 60 + 60, close_ts + 60, 60)))
        self.assertEqual(api.requests, 3)

    def test_collect_skips_holiday_and_resumes(self):
        store = CandleStore(":memory:")
        with self.assertRaises(CollectError):
            collect(FakeApi(fail_after=20), store, days=4, top=10, now=NOW, log=lambda *_: None)
        collect(FakeApi(), store, days=4, top=10, now=NOW, log=lambda *_: None)
        self.assertEqual([s[0] for s in store.sessions()], ["2026-12-24", "2026-12-28", "2026-12-29", "2026-12-30"])
        for day, open_ts, close_ts in store.sessions():
            expected = (close_ts - open_ts) // 60 + PRE_OPEN_MINUTES
            for symbol in ("AAA", "BBB", "SPY"):
                self.assertEqual(store.fetched_count(symbol, day), expected)
        again = FakeApi()
        self.assertEqual(collect(again, store, days=4, top=10, now=NOW, log=lambda *_: None), 0)
        self.assertEqual(again.requests, 0)
        self.assertEqual(store.names(), {"AAA": "Alpha", "BBB": "BBB"})

    def test_running_session_is_not_collected(self):
        store = CandleStore(":memory:")
        now = datetime(2026, 12, 30, 16, 0, tzinfo=timezone.utc)  # 장중
        collect(FakeApi(), store, days=1, top=10, now=now, log=lambda *_: None)
        self.assertEqual([s[0] for s in store.sessions()], ["2026-12-29"])


if __name__ == "__main__":
    unittest.main()
