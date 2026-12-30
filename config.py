"""전역 설정.

모든 설정값은 .env 환경변수 또는 여기의 기본값으로 관리.
거래 파라미터, 전략 설정, API/Slack/대시보드 설정 포함.
"""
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
TOTAL_CAPITAL_KRW = int(os.getenv("TOTAL_CAPITAL_KRW", "1000000"))
MAX_POSITION_RATIO = 0.10  # 종목당 10% (100만원의 10% = 10만원 ≈ ~$75)
MAX_POSITIONS = 10  # 5전략 × 2포지션
MAX_POSITIONS_PER_STRATEGY = 2  # 전략당 최대 2포지션
STOP_LOSS_PCT = -0.01  # -1% (당일 전략)
TAKE_PROFIT_PCT = {
    "vwap_reversion": 0.02,      # 2% 고정 익절 (당일 — 평균회귀)
    "volume_momentum": None,      # 트레일링 스탑 (장기 — 추세 추종)
    "orb_breakout": None,         # 트레일링 스탑 (당일 — 돌파)
    "ema_crossover": None,        # 트레일링 스탑 (장기 — 추세 추종)
    "rsi_momentum": 0.02,         # 2% 고정 익절 (당일 — 반등 포착)
}
TRAILING_STOP_PCT = -0.015        # 고점 대비 -1.5% 하락 시 매도 (당일 전략)
TRAILING_ACTIVATE_PCT = 0.02      # +2% 이상 올라야 트레일링 활성화
FORCE_CLOSE_MINUTES_BEFORE = 70  # 장 종료 70분 전 강제 청산 (소수점 매도 마감 05:00 전)

# 오버나잇 선별적 보유
OVERNIGHT_HOLD_ENABLED = True
OVERNIGHT_HOLD_MAX = 4           # 오버나잇 최대 보유 종목 수
OVERNIGHT_SELL_LOSS_PCT = -0.01  # 이 이하 손실은 매도 (stop-loss 동일)
OVERNIGHT_SELL_PROFIT_PCT = 0.02 # 이 이상 수익은 매도 (이익 확정)
OVERNIGHT_MIN_VOLUME = 5_000_000 # 일 거래량 최소 기준 (유동성 확보)

# 장기 전략 설정 (EMA Crossover, Volume Momentum — closing sell 제외)
# LONG_TERM_STRATEGIES = {"ema_crossover", "volume_momentum"}  # TODO: 장기 전략 활성화 시 주석 해제
LONG_TERM_STRATEGIES = set()  # 오늘은 당일 전략만 운영
LONG_TERM_STOP_LOSS_PCT = -0.03   # -3% 손절
LONG_TERM_TRAILING_STOP_PCT = -0.05  # 고점 대비 -5%
LONG_TERM_TRAILING_ACTIVATE_PCT = 0.05  # +5% 이상 올라야 트레일링 활성화
MIN_HOLD_SEC = 300  # 최소 보유 시간 5분
MIN_SELL_PROFIT_PCT = 0.02  # 전략 SELL 시그널 시 최소 수익률 2% 이상이어야 매도 (이하면 보유)
COOLDOWN_SAME_SYMBOL_SEC = 600  # 매도 후 같은 종목 10분간 매수 금지
MAX_TRADES_PER_SYMBOL_PER_DAY = 2  # 종목당 일일 최대 매수 2회
MAX_TRADES_PER_STRATEGY_PER_DAY = 15  # 전략당 일일 최대 거래 (rsi 과매매 방지)
WARMUP_MINUTES = 30  # 개장 후 30분 워밍업 (매수 금지)
DISABLED_STRATEGIES = {"vwap_reversion"}  # 임시 비활성화 (손절 로직 검증 후 해제)

# Scanner
SCAN_TOP_N = 100  # 거래대금 상위 N개
MIN_PRICE_USD = 5.0  # $5 이상만
SCAN_INTERVAL_SEC = 30  # 30초마다 스캔

# Strategy weights (자동 조정됨)
DEFAULT_STRATEGY_WEIGHTS = {
    "vwap_reversion": 0.15,
    "volume_momentum": 0.25,
    "orb_breakout": 0.25,
    "ema_crossover": 0.20,
    "rsi_momentum": 0.15,
}
MIN_CONSENSUS_SCORE = 0.3  # 5개 전략 중 2개 합의 시 진입 (가중합 ~0.3)

# Strategy parameters
VWAP_DEVIATION_ENTRY = 2.0  # VWAP 표준편차 배수
VWAP_DEVIATION_EXIT = 0.5
VOLUME_SPIKE_MULTIPLIER = 2.0  # 평균 거래량 대비 배수 (3.0→2.0 완화)
ORB_WINDOW_MINUTES = 5  # 시가범위 측정 시간 (분)

# Performance tracking
PERFORMANCE_LOOKBACK_DAYS = 5
WEIGHT_ADJUST_STEP = 0.05
MIN_STRATEGY_WEIGHT = 0.10
MAX_STRATEGY_WEIGHT = 0.60
STRATEGY_OFF_THRESHOLD = 0.30  # 승률 30% 미만 3일 연속 → OFF

# Slack (Bot Token 방식 우선, 없으면 Webhook 방식)
SLACK_BOT_TOKEN = os.getenv("SLACK_BOT_TOKEN", "")
SLACK_CHANNEL_ID = os.getenv("SLACK_CHANNEL_ID", "")
SLACK_WEBHOOK_URL = os.getenv("SLACK_WEBHOOK_URL", "")
SLACK_CHANNEL = os.getenv("SLACK_CHANNEL", "#minerva-trader")

# Dashboard
DASHBOARD_HOST = "0.0.0.0"
DASHBOARD_PORT = int(os.getenv("DASHBOARD_PORT", "8080"))
DASHBOARD_EXTERNAL_URL = os.getenv("DASHBOARD_EXTERNAL_URL", f"http://localhost:{DASHBOARD_PORT}")

# Database
DB_PATH = BASE_DIR / "data" / "minerva.db"

# Logging
LOG_DIR = BASE_DIR / "logs"
LOG_LEVEL = os.getenv("LOG_LEVEL", "INFO")

# Claude CLI (for analyst agent)
CLAUDE_CLI_PATH = os.getenv("CLAUDE_CLI_PATH", "claude")
