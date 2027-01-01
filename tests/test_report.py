"""집계: 손으로 계산한 값과 대조. 실행: python -m unittest tests.test_report"""
import unittest

from backtest.report import Costs, build, exit_kind, mean_interval, summarize, to_markdown


def trade(entry, exit_, strategy="ema_crossover", reason="stop_loss (-1.00%)", session="2026-12-31"):
    return {"entry_price": entry, "exit_price": exit_, "strategy": strategy, "exit_reason": reason, "session": session}


class ReportTest(unittest.TestCase):
    def test_costs_apply_to_both_sides(self):
        self.assertAlmostEqual(Costs(0.001, 0).net_return(100, 100), 0.999 / 1.001 - 1)
        self.assertAlmostEqual(Costs(0.001, 0.0005).net_return(100, 102), 102 * 0.9995 * 0.999 / (100 * 1.0005 * 1.001) - 1)
        self.assertAlmostEqual(Costs(0, 0).net_return(100, 99), -0.01)

    def test_summary(self):
        s = summarize([0.02, -0.01, -0.01, 0.03])
        self.assertEqual((s["trades"], s["win_rate"]), (4, 0.5))
        self.assertAlmostEqual(s["mean"], 0.0075)
        self.assertAlmostEqual(s["median"], 0.005)
        self.assertAlmostEqual(s["profit_factor"], 2.5)
        self.assertAlmostEqual(s["max_drawdown"], -0.02)
        self.assertEqual(summarize([]), {"trades": 0})
        self.assertIsNone(summarize([0.01])["profit_factor"])

    def test_exit_kind(self):
        self.assertEqual([exit_kind(r) for r in ("stop_loss (-1.20%)", "strategy_sell/rsi_momentum (2%)", "closing_sell", None)],
                         ["stop_loss", "strategy_sell", "closing_sell", "unknown"])

    def test_interval_needs_days_and_resamples_sessions(self):
        self.assertIsNone(mean_interval({str(d): [0.01] * 50 for d in range(4)}))
        low, high = mean_interval({str(d): [0.01 if d % 2 else -0.01] * 50 for d in range(10)})
        self.assertLess(low, -0.003)  # 거래 500건이어도 10일치의 불확실성을 가진다
        self.assertGreater(high, 0.003)

    def test_build_and_markdown(self):
        result = {"trades": [trade(100, 102, reason="trailing_stop (x)"), trade(100, 99), trade(50, 50, "rsi_momentum")],
                  "open_positions": [{"entry_price": 100, "last_price": 101}]}
        report = build(result, Costs(0, 0))
        self.assertEqual({k: v["trades"] for k, v in report["by_strategy"].items()}, {"ema_crossover": 2, "rsi_momentum": 1})
        self.assertEqual({k: v["trades"] for k, v in report["by_exit"].items()}, {"stop_loss": 2, "trailing_stop": 1})
        self.assertAlmostEqual(report["open"]["mean"], 0.01)
        text = to_markdown({"현재": report, "빈 결과": build({"trades": [], "open_positions": []}, Costs())}, Costs(), "테스트")
        self.assertIn("| 현재 | 3 | 33% | +0.33% |", text)
        self.assertIn("| 빈 결과 | 0 |", text)


if __name__ == "__main__":
    unittest.main()
