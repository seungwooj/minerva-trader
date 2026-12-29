import os
from pathlib import Path
from dotenv import load_dotenv

load_dotenv()

BASE_DIR = Path(__file__).parent

# Toss Securities API
TOSS_CLIENT_ID = os.getenv("TOSS_CLIENT_ID", "")
TOSS_CLIENT_SECRET = os.getenv("TOSS_CLIENT_SECRET", "")
TOSS_API_BASE = "https://openapi.tossinvest.com"
TOSS_WS_URL = "wss://openapi-ws.tossinvest.com/ws/v1"

# Trading parameters
MARKET = "us"
TOTAL_CAPITAL_KRW = int(os.getenv("TOTAL_CAPITAL_KRW", "2000000"))
MAX_POSITION_RATIO = 0.20  # 종목당 20%
MAX_POSITIONS = 5
STOP_LOSS_PCT = -0.01  # -1%
FORCE_CLOSE_MINUTES_BEFORE = 10  # 장 종료 10분 전 강제 청산

# Scanner
SCAN_TOP_N = 50  # 거래대금 상위 N개
MIN_PRICE_USD = 5.0  # $5 이상만
SCAN_INTERVAL_SEC = 60  # 1분마다 스캔

# Strategy weights (자동 조정됨)
DEFAULT_STRATEGY_WEIGHTS = {
    "vwap_reversion": 0.35,
    "volume_momentum": 0.35,
    "orb_breakout": 0.30,
}
MIN_CONSENSUS_SCORE = 0.5  # 가중 투표 합산 임계값

# Strategy parameters
VWAP_DEVIATION_ENTRY = 2.0  # VWAP 표준편차 배수
VWAP_DEVIATION_EXIT = 0.5
VOLUME_SPIKE_MULTIPLIER = 3.0  # 평균 거래량 대비 배수
ORB_WINDOW_MINUTES = 5  # 시가범위 측정 시간 (분)

# Performance tracking
PERFORMANCE_LOOKBACK_DAYS = 5
WEIGHT_ADJUST_STEP = 0.05
MIN_STRATEGY_WEIGHT = 0.10
MAX_STRATEGY_WEIGHT = 0.60
STRATEGY_OFF_THRESHOLD = 0.30  # 승률 30% 미만 3일 연속 → OFF

# Slack (Bot Token 방식 우선, 없으면 Webhook 방식)
SLACK_BOT_TOKEN = os.getenv("SLACK_BOT_TOKEN", "")
SLACK_CHANNEL_ID = os.getenv("SLACK_CHANNEL_ID", "C0D0N7D8EDR")  # #minerva-trader
SLACK_WEBHOOK_URL = os.getenv("SLACK_WEBHOOK_URL", "")
SLACK_CHANNEL = os.getenv("SLACK_CHANNEL", "#minerva-trader")

# Dashboard
DASHBOARD_HOST = "0.0.0.0"
DASHBOARD_PORT = int(os.getenv("DASHBOARD_PORT", "8080"))

# Database
DB_PATH = BASE_DIR / "data" / "minerva.db"

# Logging
LOG_DIR = BASE_DIR / "logs"
LOG_LEVEL = os.getenv("LOG_LEVEL", "INFO")

# Claude CLI (for analyst agent)
CLAUDE_CLI_PATH = os.getenv("CLAUDE_CLI_PATH", "claude")
