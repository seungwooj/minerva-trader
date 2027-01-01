"""Minerva Trader entry point.

Guarantees single instance via flock, initializes all shared resources,
and delegates the trading loop to Orchestrator + TradingAgent.
"""
import sys
import os
import signal
import time
import logging
import fcntl
import atexit
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

PID_FILE = Path(__file__).parent / "data" / "minerva.pid"
_lock_fd = None

def ensure_single_instance():
    """flock으로 단일 인스턴스 보장. 토큰 충돌 방지를 위해 반드시 1개만 실행."""
    global _lock_fd
    PID_FILE.parent.mkdir(parents=True, exist_ok=True)
    _lock_fd = open(PID_FILE, "w")
    try:
        fcntl.flock(_lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        old_pid = open(PID_FILE).read().strip()
        print(f"Another instance is running (PID {old_pid}). Exiting.")
        sys.exit(1)
    _lock_fd.write(str(os.getpid()))
    _lock_fd.flush()
    atexit.register(_cleanup_pid)

def _cleanup_pid():
    if _lock_fd:
        try:
            fcntl.flock(_lock_fd, fcntl.LOCK_UN)
            _lock_fd.close()
            PID_FILE.unlink(missing_ok=True)
        except Exception:
            pass

from config import LOG_DIR, LOG_LEVEL, TOSS_CLIENT_ID
from api.toss_client import TossClient
from core.database import TradeDB, init_db, get_conn
from core.scanner import Scanner
from core.aggregator import SignalAggregator
from core.risk_manager import RiskManager
from core.executor import OrderExecutor
from core.notifier import Notifier
from core.performance import PerformanceTracker
from core.health import HealthMonitor
from agents.orchestrator import Orchestrator
from strategies import VWAPReversion, VolumeMomentum, ORBBreakout, EMACrossover, RSIMomentum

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

_status = {
    "started_at": None,
    "last_scan_at": None,
    "market_open": False,
    "cycle_ms": 0,
    "active_strategies": [],
    "last_error": None,
    "health": "unknown",
}


def get_system_status() -> dict:
    return dict(_status)


_aggregator_ref = None
_client_ref = None
_health_ref = None
_orchestrator_ref = None


def get_aggregator():
    return _aggregator_ref


def get_client():
    return _client_ref


def get_health():
    return _health_ref


def get_orchestrator():
    return _orchestrator_ref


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
        self.health = HealthMonitor(self.notifier)

        self.vwap = VWAPReversion()
        self.volume = VolumeMomentum()
        self.orb = ORBBreakout()
        self.ema = EMACrossover()
        self.rsi = RSIMomentum()
        self.strategies = [self.vwap, self.volume, self.orb, self.ema, self.rsi]

        self.aggregator = SignalAggregator()

        self.orchestrator = Orchestrator.create_default({
            "db": self.db,
            "client": self.client,
            "notifier": self.notifier,
            "health": self.health,
            "executor": self.executor,
            "tracker": self.tracker,
            "scanner": self.scanner,
            "risk": self.risk,
            "aggregator": self.aggregator,
            "strategies": self.strategies,
            "orb": self.orb,
            "_status": _status,
        })

        global _aggregator_ref, _client_ref, _health_ref, _orchestrator_ref
        _aggregator_ref = self.aggregator
        _client_ref = self.client
        _health_ref = self.health
        _orchestrator_ref = self.orchestrator

        from core.registry import set_refs
        set_refs(
            client=self.client,
            aggregator=self.aggregator,
            health=self.health,
            orchestrator=self.orchestrator,
            status=_status,
        )

    def start(self):
        _status["started_at"] = datetime.now().isoformat()
        from config import DAILY_STRATEGY_SLOTS, DISABLED_STRATEGIES
        _status["active_strategies"] = [*DAILY_STRATEGY_SLOTS, *(s.name for s in self.strategies if s.name not in DISABLED_STRATEGIES)]

        self._stop_event = False

        signal.signal(signal.SIGINT, self._handle_signal)
        signal.signal(signal.SIGTERM, self._handle_signal)

        logger.info("=== Minerva Trader starting ===")

        if not self._preflight_check():
            logger.error("Preflight check failed — aborting")
            return

        self.notifier.notify_system("Minerva Trader started")

        self.orchestrator.start_all()
        logger.info("All agents started — main thread waiting for signal")

        try:
            while not self._stop_event:
                time.sleep(1)
        except KeyboardInterrupt:
            pass
        finally:
            self._shutdown()

    def _handle_signal(self, signum, _frame):
        name = signal.Signals(signum).name
        logger.info("Received %s — shutting down gracefully", name)
        self._stop_event = True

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

        try:
            rate = self.client.get_exchange_rate()
            self.risk.update_exchange_rate(rate)
            logger.info("[preflight] Exchange rate: %.2f KRW/USD", rate)
        except Exception as e:
            logger.error("[preflight] Exchange rate fetch failed: %s", e)

        return ok

    def _shutdown(self):
        from config import OVERNIGHT_HOLD_ENABLED
        _status["market_open"] = False
        self.orchestrator.stop_all()
        if not OVERNIGHT_HOLD_ENABLED:
            self.executor.close_all_positions("shutdown")
            self.notifier.notify_system("Minerva Trader stopped")
        else:
            positions = self.executor.db.get_positions()
            symbols = [p["symbol"] for p in positions]
            logger.info("Shutdown with overnight hold: keeping %d positions %s", len(positions), symbols)
            self.notifier.notify_system(f"Minerva Trader stopped (keeping {len(positions)} positions: {', '.join(symbols)})")
        logger.info("=== Minerva Trader stopped ===")


if __name__ == "__main__":
    ensure_single_instance()
    trader = MinervaTrader()
    trader.start()
