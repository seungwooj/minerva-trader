# Minerva Trader

US stock day trading bot using Toss Securities Open API.

## Architecture

- `main.py` — Entry point, 프로세스 하나에서 아래를 모두 실행
- `agents/` — 봇 안의 스레드 (Trading, Monitor, Slack, Review, Dashboard)와 이벤트를 전달하는 Orchestrator. 매매 판단은 고정 로직이며 AI를 쓰지 않는다.
- `strategies/` — VWAP Reversion(비활성), Volume Momentum, ORB Breakout, EMA Crossover, RSI Momentum
- `core/` — Scanner, Aggregator, Risk Manager, Executor, DB, Performance Tracker, Health, Notifier, Implementation Engine
- `api/` — Toss Securities REST & WebSocket clients
- `dashboard/` — Flask web dashboard (port 8080)
- `config.py` — 모든 매매 기준값

Claude가 하는 일은 봇 밖에 있다.

- 이 파일: 항상 지키는 규칙
- `.claude/agents/`: 분석 담당
- `.claude/skills/`: 리뷰, 수정·배포, 장중 점검 등 작업별 절차

## Key Rules

- 선별적 오버나잇 보유: 장 마감 70분 전 조건부 청산 (fractional share deadline)
  - 손실 <= -1% → 매도 (stop-loss 동일)
  - 수익 >= 2% → 매도 (이익 확정)
  - 손실 -1%~0% 또는 수익 0%~2% → 오버나잇 보유 (보유 종목 수 상한 없음)
  - 다음날 장 시작 시 갭다운(-1% 이하) 감지 시 즉시 매도
- Stop loss: -1% per position, no exceptions (최소 보유 시간 중에도 적용)
- Strategy SELL signal: only executes when profit >= 2% (MIN_SELL_PROFIT_PCT)
  - Profit >= 2% + SELL signal → sell
  - Profit 0%~2% + SELL signal → hold (let profit grow)
  - Loss 0%~-1% + SELL signal → hold (wait for recovery)
  - Loss <= -1% → stop-loss sell (overrides everything)
- Take profit: VWAP/RSI 2% fixed, others trailing stop (+2% activate, -1.5% from peak)
- Max 10 simultaneous positions, 2 per strategy
- Any single strategy BUY signal triggers entry (independent judgment)
- Only the entry strategy can trigger a SELL for that position
- Min hold time: 전략별 3~15분 (`STRATEGY_HOLD_SEC`), cooldown after sell: 10 min same symbol
- Max 2 buys per symbol per day
- 30 min warmup after market open (scan only, no buys)
- 지표는 완성된 1분봉으로만 계산한다. 캔들 `timestamp`는 봉이 끝나는 시각이다.
- Toss API token is single-use per client — never issue tokens from separate processes
- PID file (flock) ensures single bot instance

## Operating Rules (Claude가 지킬 것)

- **매매 규칙:** 사용자가 지시하지 않은 조건이나 숫자를 넣지 않는다. 필요하면 값까지 제안하고 명시적인 답을 받은 뒤에 넣는다. 답이 없는 것은 동의가 아니다.
- **브랜치:** main에 직접 커밋하거나 push하지 않는다. 긴급 수정도 브랜치 → PR → 머지로 한다. 머지는 사용자가 하거나, 사용자가 시킬 때만 한다.
- **봇 정지:** 항상 `kill -9`를 쓴다.
- **단일 실행:** 봇은 하나만 띄운다. 다른 작업 폴더(worktree)에서 `python main.py`를 실행하지 않는다. PID 파일이 따로 생겨 두 번째 봇이 뜬다.
- **증권사 조회:** 봇의 대시보드 API(`http://localhost:8080/api/proxy/...`)로만 한다.
- **완료 보고:** 테스트와 함께 API나 화면으로 동작을 확인한 뒤에만 완료라고 한다. 확인하지 못한 것은 그렇게 적는다.
- **공개 저장소:** 커밋, PR, 이슈에 계좌 금액, 손익, 보유 종목, 개인정보, 인증 정보를 쓰지 않는다. `.env`는 커밋하지 않고 값을 출력하지도 않는다.
- **세션 날짜:** 거래 집계는 KST 달력 날짜가 아니라 미국 거래일 기준이다 (`core/database.py`의 `SESSION_DATE_SQL`).

봇이 `claude -p`로 부르는 자동 리뷰와 장애 문의는 프롬프트에 적힌 출력 형식만 따른다. skill이나 서브에이전트를 쓰지 않고 파일도 바꾸지 않는다.

## Running

```bash
cp .env.example .env  # Fill in credentials
./scripts/start.sh
```

## API

Toss Securities Open API (REST + WebSocket)
- Base: https://openapi.tossinvest.com
- Auth: OAuth 2.0 Client Credentials (form-encoded, NOT JSON)
- Account header: X-Tossinvest-Account (accountSeq, not account number)
- Rate limits: MARKET_DATA 15/s, ORDER 10/s
