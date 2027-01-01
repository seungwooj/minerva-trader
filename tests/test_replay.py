"""재생 엔진: 손으로 계산한 결과와 대조. 실행: python -m unittest tests.test_replay"""
import random
import unittest
from unittest.mock import patch

import config
from backtest.replay import ReplayError, Session, replay
from strategies.base import BaseStrategy, Signal

DAY = 86400
OPEN = 1798641000  # 2026-12-30 23:30 KST
SESSION_MIN = 390
S1 = Session("2026-12-30", OPEN, OPEN + SESSION_MIN * 60)
S2 = Session("2026-12-31", OPEN + DAY, OPEN + DAY + SESSION_MIN * 60)


def bars(session, price_at, volume=1000):
    """price_at(분) = 그 분에 시작하는 봉의 시가. 종가는 다음 봉의 시가."""
    return [(session.open_ts + (m + 1) * 60, price_at(m), max(price_at(m), price_at(m + 1)),
             min(price_at(m), price_at(m + 1)), price_at(m + 1), volume) for m in range(SESSION_MIN)]


class Scripted(BaseStrategy):
    """정해진 종목을 계속 사려는 전략. sell 이면 보유 점검(30개 조회, 진행 중인 봉 제외 29개) 때 매도 신호를 낸다."""

    def __init__(self, name, symbols, sell=False):
        self.name, self.symbols, self.sell = name, symbols, sell

    def evaluate(self, symbol, candles, current_price, volume_data=None):
        action = "SELL" if self.sell and len(candles) == 29 else "BUY" if symbol in self.symbols else "HOLD"
        return Signal(self.name, symbol, action, 1.0)


def run(data, strategy, sessions=(S1,)):
    # 장중 전략은 운영 설정에서 꺼져 있다
    with patch.object(config, "DISABLED_STRATEGIES", {"vwap_reversion"}):
        return replay(sessions, lambda s: data[s.date], strategies=[strategy])


def minute(trade, field="exit_time"):
    from datetime import datetime
    return round((datetime.fromisoformat(trade[field]).timestamp() - OPEN) / 60)


class ReplayTest(unittest.TestCase):
    def test_warmup_then_buy_and_stop_loss(self):
        # 30분까지 100, 40분부터 98.5 → 30분에 사서 40분에 그 시가로 손절
        data = {S1.date: {"AAA": bars(S1, lambda m: 100 if m < 40 else 98.5)}}
        first = run(data, Scripted("ema_crossover", {"AAA"}))["trades"][0]
        self.assertEqual((minute(first, "entry_time"), minute(first)), (30, 40))
        self.assertEqual((first["entry_price"], first["exit_price"]), (100, 98.5))
        self.assertTrue(first["exit_reason"].startswith("stop_loss"))

    def test_cooldown_and_two_buys_per_day(self):
        # 계속 내려 살 때마다 손절. 매도 10분 뒤에 다시 사고, 하루 두 번까지만 산다
        data = {S1.date: {"AAA": bars(S1, lambda m: 100 * 0.998 ** m)}}
        trades = run(data, Scripted("ema_crossover", {"AAA"}))["trades"]
        self.assertEqual(len(trades), 2)
        self.assertEqual(minute(trades[1], "entry_time") - minute(trades[0]), 10)

    def test_trailing_stop_from_peak(self):
        # 103 까지 오른 뒤 101.4 로 내림: 고점 대비 -1.55%
        price = lambda m: 100 if m < 60 else 103 if m < 90 else 101.4
        trade = run({S1.date: {"AAA": bars(S1, price)}}, Scripted("ema_crossover", {"AAA"}))["trades"][0]
        self.assertEqual((minute(trade), trade["exit_price"]), (90, 101.4))
        self.assertTrue(trade["exit_reason"].startswith("trailing_stop"))

    def test_fixed_take_profit_waits_for_min_hold(self):
        # 31분에 +2.5% 가 되지만 RSI 최소 보유 3분 뒤인 33분에 판다
        price = lambda m: 100 if m < 31 else 102.5
        trade = run({S1.date: {"AAA": bars(S1, price)}}, Scripted("rsi_momentum", {"AAA"}))["trades"][0]
        self.assertEqual(minute(trade), 33)
        self.assertTrue(trade["exit_reason"].startswith("take_profit"))

    def test_strategy_sell_needs_two_percent(self):
        for top, expected in ((101.9, 0), (102.1, 1)):
            price = lambda m: 100 if m < 60 else top
            result = run({S1.date: {"AAA": bars(S1, price)}}, Scripted("ema_crossover", {"AAA"}, sell=True))
            sells = [t for t in result["trades"] if t["exit_reason"].startswith("strategy_sell")]
            self.assertEqual(bool(sells), bool(expected), top)

    def test_position_limit_per_strategy(self):
        data = {S1.date: {s: bars(S1, lambda m: 50) for s in ("AAA", "BBB", "CCC")}}
        self.assertEqual(len(run(data, Scripted("ema_crossover", {"AAA", "BBB", "CCC"}))["open_positions"]), 2)

    def test_overnight_hold_then_gap_down(self):
        data = {S1.date: {"AAA": bars(S1, lambda m: 100)}, S2.date: {"AAA": bars(S2, lambda m: 97)}}
        held = run(data, Scripted("ema_crossover", {"AAA"}))
        self.assertEqual((len(held["trades"]), held["open_positions"][0]["last_price"]), (0, 100))
        trade = run(data, Scripted("ema_crossover", {"AAA"}), (S1, S2))["trades"][0]
        self.assertEqual((minute(trade), trade["exit_price"]), (DAY // 60, 97))
        self.assertTrue(trade["exit_reason"].startswith("overnight_stoploss"))

    def test_no_stop_loss_in_last_hour(self):
        # 소수점 주문은 마감 1시간 전까지만 된다. 그 뒤의 하락은 다음 개장에 판다
        data = {S1.date: {"AAA": bars(S1, lambda m: 100 if m < SESSION_MIN - 30 else 95)},
                S2.date: {"AAA": bars(S2, lambda m: 95)}}
        trades = run(data, Scripted("ema_crossover", {"AAA"}), (S1, S2))["trades"]
        self.assertEqual((minute(trades[0]), trades[0]["exit_price"]), (DAY // 60, 95))

    def test_bot_errors_are_raised(self):
        class Broken(Scripted):
            def evaluate(self, *args, **kwargs):
                raise ValueError("broken")
        with self.assertRaises(ReplayError):
            run({S1.date: {"AAA": bars(S1, lambda m: 100)}}, Broken("ema_crossover", {"AAA"}))

    def test_future_bars_do_not_change_past_decisions(self):
        """실제 전략으로, 200분 뒤의 시세를 바꿔도 그 전의 매매가 같아야 한다."""
        def walk(seed, split_seed):
            rng, prices = random.Random(seed), [100.0]
            for m in range(SESSION_MIN):
                if m == 200:
                    rng = random.Random(split_seed)
                prices.append(prices[-1] * (1 + rng.gauss(0, 0.002)))
            volume = random.Random(seed + 1)
            return [(ts, o, h, l, c, volume.choice((500, 1000, 3000))) for ts, o, h, l, c, _ in bars(S1, prices.__getitem__)]

        def early(split_seed):
            data = {f"S{i}": walk(i, split_seed + i) for i in range(12)}
            with patch.object(config, "DISABLED_STRATEGIES", {"vwap_reversion"}):
                result = replay([S1], lambda s: data)
            rows = [(t["symbol"], minute(t, "entry_time"), t["entry_price"]) for t in result["trades"] + result["open_positions"]]
            exits = [(t["symbol"], minute(t), t["exit_price"]) for t in result["trades"]]
            return sorted(r for r in rows if r[1] < 200), sorted(r for r in exits if r[1] < 200)

        one, two = early(1000), early(2000)
        self.assertGreater(len(one[0]), 3)
        self.assertEqual(one, two)


if __name__ == "__main__":
    unittest.main()
