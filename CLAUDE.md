# Minerva Trader

US stock trading bot using Toss Securities Open API. 일봉으로 판단하고 며칠~몇 주 보유한다.

## Architecture

- `main.py` — Entry point, 프로세스 하나에서 아래를 모두 실행
- `agents/` — 봇 안의 스레드 (Trading, Monitor, Slack, Review, Dashboard)와 이벤트를 전달하는 Orchestrator. 매매 판단은 고정 로직이며 AI를 쓰지 않는다.
- `strategies/daily.py` — 일봉 전략 5개 (운영 중). 나머지 파일은 꺼진 장중 전략
- `core/daily_plan.py` — 매일의 매매 계획 작성과 개장 주문
- `core/` — Scanner, Aggregator, Risk Manager, Executor, DB, Performance Tracker, Health, Notifier, Implementation Engine
- `api/` — Toss Securities REST & WebSocket clients
- `dashboard/` — Flask web dashboard (port 8080)
- `config.py` — 모든 매매 기준값

Claude가 하는 일은 봇 밖에 있다.

- 이 파일: 항상 지키는 규칙
- `.claude/agents/`: 분석 담당
- `.claude/skills/`: 리뷰, 수정·배포, 장중 점검 등 작업별 절차

## Key Rules

하루 흐름: 장 마감 → 완성된 일봉으로 계획을 만들어 Slack 알림(`data/daily_plan.json`) → 다음 개장에 매도 먼저, 그다음 매수. 장중에는 새로 판단하지 않는다.

하락장은 SPY 종가가 200일 평균 아래인 상태다.

| 전략 | 매수 | 매도 | 자리 |
|---|---|---|---|
| `daily_breakout` | 상승장, 200일 평균 위, 55일 신고가 (주식) | 20일 최저가 이탈 | 3 |
| `daily_pullback` | 상승장, 200일 평균 위, 2일 RSI < 5 (주식) | 5일 평균 회복 또는 10거래일 | 3 |
| `daily_bear_pullback` | 하락장, 200일 평균 위, 2일 RSI < 5 (주식 + ETF) | 위와 같음 | 3 |
| `daily_defensive` | GLD·SLV·TLT·IEF 가 200일 평균 위, 55일 신고가 | 20일 최저가 이탈 | 2 |
| `daily_inverse` | 지수가 200일 평균 아래에서 3일 연속 상승 → SH·PSQ·RWM·DOG | -3%(종가) 또는 10거래일 | 2 |

- 전체 최대 10종목, 종목당 자본의 10%. 잔고가 모자라면 사지 않는다.
- 소수점 매수가 거절된 종목은 종목당 금액 안에서 내림한 1주 단위로 산다. 1주가 그 금액보다 비싸면 사지 않는다. 인버스 ETF는 처음부터 1주 단위로 산다.
- 후보가 많으면 최근 5일 거래대금이 큰 순서. 대상은 거래대금 상위 100종목이고 레버리지 ETF는 제외한다.
- 개장 30분 안에 못 사면 그날은 포기한다. 못 판 종목은 다음 계획에서 이어서 판다.
- 일봉 전략에는 고정 손절·익절, 마감 전 정리, 갭 매도가 없다(인버스만 -3%). 손실 -1%를 이상으로 보지 않는다.
- 장중 전략(`ema_crossover` 등)은 새로 사지 않는다. 이미 산 종목만 기존 규칙(-1% 손절, +2% 익절 또는 트레일링, 마감 70분 전 정리)으로 판다.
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
