"""수집 저장소 → 재생 → 집계 전체. 실행: python -m unittest tests.test_backtest_run"""
import argparse
import tempfile
import types
import unittest
from pathlib import Path

from backtest.run import apply_overrides, parse_override, run

OPEN = 1798641000  # 2026-12-30 23:30 KST
SESSION_MIN = 390


class OverrideTest(unittest.TestCase):
    def setUp(self):
        self.config = types.SimpleNamespace(STOP=-0.01, TP={"rsi": 0.02, "ema": None}, OFF={"vwap"})

    def test_apply(self):
        apply_overrides(self.config, dict([parse_override("STOP=-0.02"), parse_override("TP.ema=0.03"), parse_override('OFF=["orb"]')]))
        self.assertEqual((self.config.STOP, self.config.TP, self.config.OFF), (-0.02, {"rsi": 0.02, "ema": 0.03}, {"orb"}))

    def test_rejects_unknown_names(self):
        for key in ("STOPP", "TP.none", "STOP.x", "TP"):
            with self.assertRaises(ValueError, msg=key):
                apply_overrides(self.config, {key: 1})
        with self.assertRaises(argparse.ArgumentTypeError):
            parse_override("STOP")


class EndToEndTest(unittest.TestCase):
    def test_override_changes_result(self):
        from backtest.report import Costs
        from backtest.store import CandleStore

        # 개장 40분까지 완만히 하락하다 반등해 EMA 골든크로스가 나고, 그 뒤 진입가 대비 -1.5% 로 내려가 머문다
        def price(m):
            if m < 60:
                return 100 - 0.02 * m
            if m < 75:
                return 98.8 + 0.06 * (m - 60)
            return 97.8
        with tempfile.TemporaryDirectory() as folder:
            path = str(Path(folder) / "candles.db")
            store = CandleStore(path)
            store.save_session("2026-12-30", OPEN, OPEN + SESSION_MIN * 60)
            store.save_symbols({"AAA": "Alpha"})
            store.save_bars("AAA", "2026-12-30", [
                (OPEN + (m + 1) * 60, price(m), max(price(m), price(m + 1)), min(price(m), price(m + 1)), price(m + 1), 1000)
                for m in range(SESSION_MIN)])
            store.close()
            text = run(path, {"STOP_LOSS_PCT": -0.05, "OVERNIGHT_SELL_LOSS_PCT": -0.05}, Costs())
            with self.assertRaises(ValueError):
                run(path, {}, Costs(), start="2027-01-01")
        rows = [line for line in text.splitlines() if line.startswith(("| 현재 설정", "| STOP_LOSS_PCT"))]
        self.assertEqual([row.split("|")[2].strip() for row in rows], ["1", "0"], text)
        self.assertIn("| stop_loss | 1 |", text)
        self.assertIn("끝까지 보유: 1개", text)


if __name__ == "__main__":
    unittest.main()
