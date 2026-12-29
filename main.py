import sys
import signal
import time
import logging
import threading
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

from config import (
    LOG_DIR, LOG_LEVEL, SCAN_INTERVAL_SEC,
    DASHBOARD_HOST, DASHBOARD_PORT,
    TOSS_CLIENT_ID,
)
from api.toss_client import TossClient
from core.database import TradeDB, init_db, get_conn
from core.scanner import Scanner
from core.aggregator import SignalAggregator
from core.risk_manager import RiskManager
from core.executor import OrderExecutor
from core.notifier import Notifier
from core.performance import PerformanceTracker
from core.analyst import AnalystAgent
from strategies import VWAPReversion, VolumeMomentum, ORBBreakout

LOG_DIR.mkdir(parents=True, exist_ok=True)
logging.basicConfig(
    level=getattr(logging, LOG_LEVEL),
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    handlers=[
        logging.FileHandler(LOG_DIR / "minerva.log"),
        logging.StreamHandler(),
    ],
)
logger = logging.getLogger("minerva")

# Shared state the dashboard reads (written here, read by dashboard/app.py).
_status = {
    "started_at": None,
    "last_scan_at": None,
    "market_open": False,
    "cycle_ms": 0,
    "active_strategies": [],
    "last_error": None,
}


def get_system_status() -> dict:
    return dict(_status)


class MinervaTrader:
    def __init__(self):
        init_db()
        self.client = TossClient()
        self.db = TradeDB()
        self.notifier = Notifier()
        self.risk = RiskManager()
        self.executor = OrderExecutor(self.client, self.db, self.risk, self.notifier)
        self.scanner = Scanner(self.client)
        self.tracker = PerformanceTracker(self.db)
        self.analyst = AnalystAgent(self.db, self.tracker, self.notifier)

        self.vwap = VWAPReversion()
        self.volume = VolumeMomentum()
        self.orb = ORBBreakout()
        self.strategies = [self.vwap, self.volume, self.orb]

        weights = self.db.get_strategy_weights()
        self.aggregator = SignalAggregator(weights)

        self._running = False
        self._orb_set = False

    # ── lifecycle ─────────────────────────────────────────

    def start(self):
        _status["started_at"] = datetime.now().isoformat()
        _status["active_strategies"] = [s.name for s in self.strategies]

        signal.signal(signal.SIGINT, self._handle_signal)
        signal.signal(signal.SIGTERM, self._handle_signal)

        logger.info("=== Minerva Trader starting ===")

        if not self._preflight_check():
            logger.error("Preflight check failed — aborting")
            return

        self.notifier.notify_system("Minerva Trader started")

        dash_thread = threading.Thread(target=self._run_dashboard, daemon=True)
        dash_thread.start()

        self._running = True
        try:
            self._wait_for_market_open()
            self._trading_loop()
        finally:
            self._shutdown()

    def _handle_signal(self, signum, _frame):
        name = signal.Signals(signum).name
        logger.info("Received %s — shutting down gracefully", name)
        self._running = False

    def _run_dashboard(self):
        from dashboard.app import run_dashboard
        run_dashboard(DASHBOARD_HOST, DASHBOARD_PORT)

    # ── preflight ─────────────────────────────────────────

    def _preflight_check(self) -> bool:
        ok = True

        if not TOSS_CLIENT_ID:
            logger.error("[preflight] TOSS_CLIENT_ID not set in .env")
            ok = False

        try:
            self.client._ensure_token()
            logger.info("[preflight] API auth OK")
        except Exception as e:
            logger.error("[preflight] API auth FAILED: %s", e)
            ok = False

        try:
            conn = get_conn()
            conn.execute("SELECT 1")
            conn.close()
            logger.info("[preflight] Database OK")
        except Exception as e:
            logger.error("[preflight] Database FAILED: %s", e)
            ok = False

        self._update_exchange_rate()

        return ok

    # ── market open detection ─────────────────────────────

    def _wait_for_market_open(self):
        logger.info("Waiting for US market to open...")
        failures = 0
        while self._running:
            try:
                is_open = self.client.is_market_open()
                failures = 0
                if is_open:
                    _status["market_open"] = True
                    logger.info("Market is OPEN")
                    self.notifier.notify_system("US market is open — trading started")
                    self._update_exchange_rate()
                    return
            except Exception as e:
                failures += 1
                backoff = min(60 * (2 ** min(failures, 4)), 600)
                logger.error("Market check failed (attempt %d, retry in %ds): %s", failures, backoff, e)
                _status["last_error"] = str(e)
                time.sleep(backoff)
                continue
            time.sleep(60)

    def _update_exchange_rate(self):
        try:
            rate = self.client.get_exchange_rate()
            self.risk.update_exchange_rate(rate)
            logger.info("Exchange rate: %.2f KRW/USD", rate)
        except Exception as e:
            logger.error("Exchange rate fetch failed: %s", e)

    # ── main loop ─────────────────────────────────────────

    def _trading_loop(self):
        logger.info("Entering trading loop (interval: %ds)", SCAN_INTERVAL_SEC)

        while self._running:
            cycle_start = time.monotonic()
            try:
                if not self.client.is_market_open():
                    _status["market_open"] = False
                    logger.info("Market closed, entering post-market phase")
                    self._post_market()
                    self._wait_for_market_open()
                    self._orb_set = False
                    self.orb.clear_ranges()
                    continue

                self._update_positions_pnl()
                self._check_positions()
                self._scan_and_trade()

            except Exception as e:
                logger.error("Trading loop error: %s", e)
                _status["last_error"] = str(e)
                self.notifier.notify_error(f"Loop error: {e}")

            elapsed_ms = (time.monotonic() - cycle_start) * 1000
            _status["cycle_ms"] = round(elapsed_ms)
            _status["last_scan_at"] = datetime.now().isoformat()
            logger.debug("Cycle done in %dms", elapsed_ms)

            sleep_sec = max(0, SCAN_INTERVAL_SEC - elapsed_ms / 1000)
            time.sleep(sleep_sec)

    # ── scan & trade ──────────────────────────────────────

    def _scan_and_trade(self):
        watchlist = self.scanner.scan()
        if not watchlist:
            return

        for stock in watchlist[:20]:
            if not self._running:
                break
            symbol = stock["symbol"]
            try:
                candles = self.client.get_candles(symbol, interval="1m", count=60)
                if not candles:
                    continue

                current_price = float(candles[-1]["close"])

                if not self._orb_set:
                    self.orb.calc_opening_range(symbol, candles)

                signals = [s.evaluate(symbol, candles, current_price) for s in self.strategies]
                result = self.aggregator.aggregate(signals)

                if result["action"] == "BUY":
                    self.executor.execute_buy(
                        symbol, current_price,
                        result.get("strategies", []),
                        result.get("reason", ""),
                    )

            except Exception as e:
                logger.debug("Error processing %s: %s", symbol, e)

        if not self._orb_set and watchlist:
            self._orb_set = True
            logger.info("Opening ranges set for %d symbols", len(watchlist[:20]))

    # ── position management ───────────────────────────────

    def _update_positions_pnl(self):
        positions = self.db.get_positions()
        if not positions:
            return
        conn = get_conn()
        for pos in positions:
            try:
                price_data = self.client.get_price(pos["symbol"])
                current = float(price_data.get("price", 0))
                if current <= 0:
                    continue
                pnl_pct = (current - pos["avg_entry_price"]) / pos["avg_entry_price"]
                conn.execute(
                    "UPDATE positions SET unrealized_pnl_pct = ? WHERE symbol = ?",
                    (pnl_pct, pos["symbol"]),
                )
            except Exception:
                continue
        conn.commit()
        conn.close()

    def _check_positions(self):
        positions = self.db.get_positions()
        for pos in positions:
            symbol = pos["symbol"]
            entry_price = pos["avg_entry_price"]
            quantity = pos["quantity"]

            try:
                price_data = self.client.get_price(symbol)
                current_price = float(price_data.get("price", 0))
            except Exception:
                continue

            hit_stop, pnl_pct = self.risk.check_stop_loss(entry_price, current_price)
            if hit_stop:
                self.executor.execute_sell(symbol, quantity, current_price, "stop_loss")
                self.notifier.notify_stop_loss(symbol, entry_price, current_price, pnl_pct)
                continue

            if self.risk.check_take_profit(entry_price, current_price, 0):
                candles = self.client.get_candles(symbol, interval="1m", count=30)
                signals = [s.evaluate(symbol, candles, current_price) for s in self.strategies]
                result = self.aggregator.aggregate(signals)
                if result["action"] == "SELL" or pnl_pct > 0.005:
                    self.executor.execute_sell(symbol, quantity, current_price, f"take_profit ({pnl_pct*100:.2f}%)")

    # ── post-market ───────────────────────────────────────

    def _post_market(self):
        logger.info("=== Post-market phase ===")
        self.executor.close_all_positions("market_close")
        positions_count = len(self.db.get_positions())
        if positions_count > 0:
            self.notifier.notify_force_close(positions_count)

        stats = self.tracker.calculate_daily_stats()
        self.tracker.save_daily_stats(stats)
        summary = self.db.get_daily_summary()
        self.notifier.notify_daily_report(summary)

        new_weights = self.tracker.auto_adjust_weights()
        self.aggregator.update_weights(new_weights)
        _status["active_strategies"] = [
            s.name for s in self.strategies
            if new_weights.get(s.name, 0) > 0
        ]
        logger.info("Weights updated: %s", new_weights)

        self.analyst.run_analysis()
        logger.info("Post-market phase complete")

    # ── shutdown ──────────────────────────────────────────

    def _shutdown(self):
        self._running = False
        _status["market_open"] = False
        self.executor.close_all_positions("shutdown")
        self.notifier.notify_system("Minerva Trader stopped")
        logger.info("=== Minerva Trader stopped ===")


if __name__ == "__main__":
    trader = MinervaTrader()
    trader.start()
