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
FRACTIONAL_ORDER_CUTOFF_SEC = 3600  # 토스: 소수점 주문은 정규장 종료 1시간 전까지만 접수
FORCE_CLOSE_MINUTES_BEFORE = 70  # 장 종료 70분 전 강제 청산 (소수점 매도 마감 05:00 전)

# 오버나잇 선별적 보유
OVERNIGHT_HOLD_ENABLED = True
OVERNIGHT_SELL_LOSS_PCT = -0.01  # 이 이하 손실은 매도 (stop-loss 동일)
OVERNIGHT_SELL_PROFIT_PCT = 0.02 # 이 이상 수익은 매도 (이익 확정)

# 장기 전략 설정 (EMA Crossover, Volume Momentum — closing sell 제외)
# LONG_TERM_STRATEGIES = {"ema_crossover", "volume_momentum"}  # TODO: 장기 전략 활성화 시 주석 해제
LONG_TERM_STRATEGIES = set()  # 오늘은 당일 전략만 운영
LONG_TERM_STOP_LOSS_PCT = -0.03   # -3% 손절
LONG_TERM_TRAILING_STOP_PCT = -0.05  # 고점 대비 -5%
LONG_TERM_TRAILING_ACTIVATE_PCT = 0.05  # +5% 이상 올라야 트레일링 활성화
MIN_HOLD_SEC = 300  # 최소 보유 시간 5분 (기본값)
STRATEGY_HOLD_SEC = {
    "rsi_momentum": 180,      # 3분 — 단기 반등
    "orb_breakout": 300,      # 5분 — 현행 유지
    "volume_momentum": 600,   # 10분 — 모멘텀 추종
    "ema_crossover": 900,     # 15분 — 중기 추세
    "vwap_reversion": 300,    # 5분 — 평균 회귀
}
MIN_SELL_PROFIT_PCT = 0.02  # 전략 SELL 시그널 시 최소 수익률 2% 이상이어야 매도 (이하면 보유)
COOLDOWN_SAME_SYMBOL_SEC = 600  # 매도 후 같은 종목 10분간 매수 금지
MAX_TRADES_PER_SYMBOL_PER_DAY = 2  # 종목당 일일 최대 매수 2회
MAX_TRADES_PER_STRATEGY_PER_DAY = 15  # 전략당 일일 최대 거래 (rsi 과매매 방지)
WARMUP_MINUTES = 30  # 개장 후 30분 워밍업 (매수 금지)
# 장중(1분봉) 전략은 모두 새로 사지 않는다. 이미 산 종목만 아래 기존 매도 규칙으로 정리한다.
DISABLED_STRATEGIES = {"vwap_reversion", "volume_momentum", "orb_breakout", "ema_crossover", "rsi_momentum"}

# ── 일봉 전략 (2027-01-02 확정). 장 마감 뒤 판단하고 다음 개장에 주문 ──
DAILY_STRATEGY_SLOTS = {  # 전략별 최대 보유 종목 수. 전체 한도는 MAX_POSITIONS
    "daily_breakout": 3,       # 신고가 돌파 (상승장에서만)
    "daily_pullback": 3,       # 상승장 눌림목
    "daily_bear_pullback": 3,  # 하락장 눌림목 (주식 + ETF)
    "daily_defensive": 2,      # 금·은·채권 ETF 돌파
    "daily_inverse": 2,        # 하락 추세의 반등에 -1배 인버스
}
DAILY_MARKET_SYMBOL = "SPY"    # 이 종목이 200일 평균 아래면 하락장
DAILY_BREAKOUT_DAYS = 55       # 직전 55일 최고가를 넘으면 돌파
DAILY_EXIT_LOW_DAYS = 20       # 돌파 전략 매도: 직전 20일 최저가 이탈
DAILY_RSI_BUY = 5              # 눌림목 매수: 2일 RSI 5 미만
DAILY_MAX_HOLD_DAYS = 10       # 눌림목, 인버스 최대 보유 거래일
DAILY_INVERSE_STOP_PCT = -0.03 # 인버스 손절 (종가 기준)
DAILY_DEFENSIVE_SYMBOLS = ("GLD", "SLV", "TLT", "IEF")
DAILY_INVERSE_SYMBOLS = {"SH": "SPY", "PSQ": "QQQ", "RWM": "IWM", "DOG": "DIA"}
WHOLE_SHARE_SYMBOLS = frozenset(DAILY_INVERSE_SYMBOLS)  # 소수점 매수가 안 되는 것이 확인된 종목. 처음부터 1주 단위로 산다
DAILY_EXCLUDED_ETFS = frozenset({"USO", "DBC", "UUP", "UNG"})  # 외국인 매도 대금 10% 원천징수(PTP) 가능
DAILY_BUY_WINDOW_MIN = 30      # 개장 뒤 이 시간 안에 못 사면 그날은 포기

# Scanner
SCAN_TOP_N = 100  # 거래대금 상위 N개
MIN_PRICE_USD = 5.0  # $5 이상만
EXCLUDED_BUY_SYMBOLS = frozenset({"SGOV", "BIL", "SHV"})  # 초단기 국채 ETF (매수 후보에서 제외)
SCAN_INTERVAL_SEC = 30  # 30초마다 스캔

MIN_CONSENSUS_SCORE = 0.3  # 독립 판단 모드에서 사용 (참고용)

# Strategy parameters
VWAP_DEVIATION_ENTRY = 2.0  # VWAP 표준편차 배수
VWAP_DEVIATION_EXIT = 0.5
VOLUME_SPIKE_MULTIPLIER = 2.0  # 평균 거래량 대비 배수 (3.0→2.0 완화)
ORB_WINDOW_MINUTES = 5  # 시가범위 측정 시간 (분)

# Performance tracking
PERFORMANCE_LOOKBACK_DAYS = 5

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
