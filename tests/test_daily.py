"""일봉 전략과 매매 계획. 실행: python -m unittest tests.test_daily"""
import json
import tempfile
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import config
from core.daily_plan import DailyPlanner, last_completed_session
from strategies.daily import Bar, decide, exit_reason, rsi2

DAYS = [(date(2026, 1, 1) + timedelta(days=i)).isoformat() for i in range(260)]


def series(closes, volume=1000):
    return [Bar(d, c, c + 1, c - 1, c, volume) for d, c in zip(DAYS, closes)]


RISING = [100 + i * 0.5 for i in range(260)]
FALLING = [300 - i * 0.5 for i in range(260)]
DIP = RISING[:257] + [RISING[256] - 4, RISING[256] - 8, RISING[256] - 12]  # 200일 평균 위에서 급락
FLAT = [100 + (i % 2) * 0.1 for i in range(260)]


def market(spy, **extra):
    base = {s: series(FLAT) for s in ("SPY", "QQQ", "IWM", "DIA", *config.DAILY_DEFENSIVE_SYMBOLS, *config.DAILY_INVERSE_SYMBOLS)}
    return {**base, "SPY": series(spy), **{k: v if isinstance(v[0], Bar) else series(v) for k, v in extra.items()}}


def buys(bars, stocks=(), etfs=(), positions=()):
    return [(b["symbol"], b["strategy"]) for b in decide(bars, list(stocks), list(etfs), list(positions))[1]]


class DecideTest(unittest.TestCase):
    def test_bull_market_buys_breakouts_and_dips(self):
        jump = RISING[:-1] + [RISING[-2] + 20]
        got = buys(market(RISING, UP=jump, DIP=DIP, ETF=DIP), ["UP", "DIP"], ["ETF"])
        self.assertEqual(got, [("UP", "daily_breakout"), ("DIP", "daily_pullback")])

    def test_bear_market_stops_breakouts_and_buys_resilient_dips_including_etfs(self):
        jump = RISING[:-1] + [RISING[-2] + 20]
        weak = FALLING[:-1] + [FALLING[-2] - 20]  # 급락했지만 200일 평균 아래
        got = buys(market(FALLING, UP=jump, DIP=DIP, ETF=DIP, WEAK=weak), ["UP", "DIP", "WEAK"], ["ETF"])
        self.assertEqual(got, [("DIP", "daily_bear_pullback"), ("ETF", "daily_bear_pullback")])

    def test_defensive_and_inverse(self):
        bounce = FALLING[:-3] + [FALLING[-4] + 1, FALLING[-4] + 2, FALLING[-4] + 3]
        got = buys(market(FALLING, QQQ=bounce, GLD=RISING[:-1] + [RISING[-2] + 20]))
        self.assertEqual(got, [("GLD", "daily_defensive"), ("PSQ", "daily_inverse")])

    def test_slots_total_limit_and_priority_by_dollar_volume(self):
        names = [f"S{i}" for i in range(5)]
        bars = market(RISING, **{n: series(DIP, volume=1000 + i) for i, n in enumerate(names)})
        self.assertEqual(buys(bars, names), [(n, "daily_pullback") for n in ("S4", "S3", "S2")])
        old = [{"symbol": f"OLD{i}", "strategy": "ema_crossover", "entry_price": 1, "entry_date": DAYS[0]} for i in range(9)]
        self.assertEqual(buys(bars, names, positions=old), [("S4", "daily_pullback")])

    def test_ignores_short_history_and_intraday_positions(self):
        bars = market(RISING, NEW=series(DIP)[-150:], OLD=series(FALLING))
        sells, got = decide(bars, ["NEW"], [], [{"symbol": "OLD", "strategy": "ema_crossover", "entry_price": 999, "entry_date": DAYS[0]}])
        self.assertEqual((sells, got), ([], []))

    def test_exits(self):
        self.assertIsNone(exit_reason("daily_breakout", series(RISING), 100, DAYS[250]))
        self.assertIn("최저가", exit_reason("daily_breakout", series(RISING[:-1] + [RISING[-22] - 5]), 100, DAYS[250]))
        self.assertIsNone(exit_reason("daily_pullback", series(DIP), 230, DAYS[251]))           # 9거래일, 5일 평균 아래
        self.assertIn("10거래일", exit_reason("daily_pullback", series(DIP), 230, DAYS[250]))
        self.assertIn("5일 평균", exit_reason("daily_bear_pullback", series(RISING), 230, DAYS[258]))
        self.assertIn("stop_loss", exit_reason("daily_inverse", series(FLAT), FLAT[-1] / 0.97, DAYS[258]))
        self.assertIsNone(exit_reason("daily_inverse", series(FLAT), FLAT[-1] / 0.98, DAYS[258]))
        self.assertIsNone(exit_reason("daily_inverse", series(FLAT), 1, "2099-01-01"))          # 매수한 날의 봉이 아직 없다

    def test_rsi(self):
        self.assertEqual(rsi2(series(RISING)), 100)
        self.assertLess(rsi2(series(DIP)), 5)


OPEN = datetime(2026, 9, 18, 13, 30, tzinfo=timezone.utc)


class FakeClient:
    def __init__(self, bars, holdings=()):
        self.bars, self.holdings = bars, holdings

    def get_rankings(self, rank_type):
        return [{"symbol": s, "price": {"lastPrice": "100"}} for s in ("DIP", "ETF", "LEV", "USO")]

    def get_stocks(self, symbols):
        kind = {"DIP": ("STOCK", None), "ETF": ("ETF", "1"), "LEV": ("ETF", "2"), "USO": ("ETF", "1")}
        return [{"symbol": s, "securityType": kind[s][0], "leverageFactor": kind[s][1]} for s in symbols]

    def get_candles(self, symbol, interval, count, before=None):
        rows = [{"timestamp": f"{b.date}T00:00:00-04:00", **b._asdict()} for b in self.bars.get(symbol, [])]
        if before:
            rows = [r for r in rows if r["timestamp"] <= before]
        return rows[-count:]

    def get_holding_items(self):
        return [{"symbol": s, "quantity": 1} for s in self.holdings]


class FakeDb:
    def __init__(self, positions=()):
        self.positions = list(positions)

    def get_positions(self):
        return list(self.positions)


class Recorder:
    """executor 와 notifier 역할. 부른 순서를 남긴다."""

    def __init__(self, db, buy_ok=True, sell_ok=True):
        self.db, self.buy_ok, self.sell_ok, self.calls = db, buy_ok, sell_ok, []

    def execute_buy(self, symbol, price, strategies, reason, strategy):
        self.calls.append(("buy", symbol, strategy))
        if self.buy_ok:
            self.db.positions.append({"symbol": symbol, "strategy": strategy})
        return self.buy_ok

    def execute_sell(self, symbol, quantity, price, reason):
        self.calls.append(("sell", symbol))
        if self.sell_ok:
            self.db.positions = [p for p in self.db.positions if p["symbol"] != symbol]
        return self.sell_ok

    def __getattr__(self, name):
        return lambda *a, **k: self.calls.append((name,))


def held(symbol, strategy, day=250):
    return {"symbol": symbol, "strategy": strategy, "avg_entry_price": 100, "quantity": 1, "entry_time": f"{DAYS[day]}T23:35:00"}


class PlannerTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)

    def planner(self, positions=(), holdings=(), bars=None, **ok):
        db = FakeDb(positions)
        self.rec = Recorder(db, **ok)
        bars = bars or market(FALLING, DIP=DIP, ETF=DIP, LEV=DIP, USO=DIP, OUT=RISING)
        return DailyPlanner({"client": FakeClient(bars, holdings), "db": db, "executor": self.rec, "notifier": self.rec},
                            Path(self.dir.name) / "plan.json")

    def run_at(self, planner, minutes=0):
        planner.execute(OPEN, OPEN + timedelta(minutes=minutes), lambda s: 100.0)
        return [c for c in self.rec.calls if c[0] in ("buy", "sell")]

    def test_plan_filters_universe_and_orders_sells_first_once(self):
        p = self.planner([held("OUT", "daily_pullback"), held("KEEP", "ema_crossover")])
        plan = p.build(OPEN, DAYS[-1])
        self.assertEqual([s["symbol"] for s in plan["sells"]], ["OUT"])
        self.assertEqual([b["symbol"] for b in plan["buys"]], ["DIP", "ETF"])  # 레버리지, 원천징수 대상 ETF 제외
        expected = [("sell", "OUT"), ("buy", "DIP", "daily_bear_pullback"), ("buy", "ETF", "daily_bear_pullback")]
        self.assertEqual(self.run_at(p), expected)
        self.assertEqual(self.run_at(p, 1), expected)  # 다음 주기에 다시 주문하지 않는다

    def test_uses_only_completed_bars_and_waits_for_them(self):
        p = self.planner()
        self.assertTrue(p.build(OPEN, DAYS[-2])["based_on"] == DAYS[-2])
        with self.assertRaises(Exception):
            p.build(OPEN, "2026-12-31")

    def test_failed_buy_retries_then_expires(self):
        p = self.planner(buy_ok=False)
        p.build(OPEN, DAYS[-1])
        self.run_at(p)
        self.assertEqual(len(self.run_at(p, 10)), 4)
        self.assertEqual(len(self.run_at(p, 31)), 4)
        self.assertEqual({b["status"] for b in p.load()["buys"]}, {"expired"})

    def test_does_not_rebuy_when_account_already_holds_it(self):
        p = self.planner(holdings=["DIP"])
        p.build(OPEN, DAYS[-1])
        self.assertEqual(self.run_at(p), [("buy", "ETF", "daily_bear_pullback")])
        self.assertIn(("notify_critical",), self.rec.calls)

    def test_unsold_position_is_carried_over(self):
        bars = market(FALLING, DIP=RISING[:-2] + [RISING[-3], RISING[-3] - 8], OUT=RISING[:-1] + [RISING[-2] - 9])
        p = self.planner([held("OUT", "daily_pullback", 257)], bars=bars, sell_ok=False)
        p.build(OPEN, DAYS[-2])  # 이날은 5일 평균 위라 매도
        self.run_at(p)
        plan = p.build(OPEN + timedelta(days=1), DAYS[-1])  # 다음 날은 조건이 사라졌다
        self.assertEqual([s["symbol"] for s in plan["sells"]], ["OUT"])

    def test_plan_for_another_session_is_ignored(self):
        p = self.planner()
        p.build(OPEN + timedelta(days=1), DAYS[-1])
        self.assertEqual(self.run_at(p), [])

    def test_late_plan_only_sells(self):
        p = self.planner([held("OUT", "daily_pullback")])
        plan = p.build(OPEN, DAYS[-1], allow_buys=False)
        self.assertEqual((len(plan["sells"]), plan["buys"]), (1, []))

    def test_last_completed_session(self):
        cal = {"today": {"regularMarket": None}, "previousBusinessDay": {"regularMarket": {"endTime": "2027-01-01T06:00:00+09:00"}}}
        self.assertEqual(last_completed_session(cal, datetime(2027, 1, 2, tzinfo=timezone.utc)), "2026-12-31")


if __name__ == "__main__":
    unittest.main()
