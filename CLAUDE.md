# Minerva Trader

US stock day trading bot using Toss Securities Open API.

## Architecture

- `api/` — Toss Securities REST & WebSocket clients
- `core/` — Scanner, Aggregator, Risk Manager, Executor, DB, Performance Tracker, Analyst
- `strategies/` — VWAP Reversion, Volume Momentum, ORB Breakout, EMA Crossover, RSI Momentum
- `dashboard/` — Flask web dashboard (port 8080)
- `main.py` — Entry point, trading loop

## Key Rules

- 선별적 오버나잇 보유: 장 마감 70분 전 조건부 청산 (fractional share deadline)
  - 손실 <= -1% → 매도 (stop-loss 동일)
  - 수익 >= 2% → 매도 (이익 확정)
  - 손실 -1%~0% 또는 수익 0%~2% → 오버나잇 보유 (보유 종목 수 상한 없음)
  - 거래량 부족 종목 → 매도 (유동성 리스크)
  - 다음날 장 시작 시 갭다운(-1% 이하) 감지 시 즉시 매도
- Stop loss: -1% per position, no exceptions
- Strategy SELL signal: only executes when profit >= 2% (MIN_SELL_PROFIT_PCT)
  - Profit >= 2% + SELL signal → sell
  - Profit 0%~2% + SELL signal → hold (let profit grow)
  - Loss 0%~-1% + SELL signal → hold (wait for recovery)
  - Loss <= -1% → stop-loss sell (overrides everything)
- Take profit: VWAP/RSI 2% fixed, others trailing stop (+2% activate, -1.5% from peak)
- Max 10 simultaneous positions, 2 per strategy
- Any single strategy BUY signal triggers entry (independent judgment)
- Only the entry strategy can trigger a SELL for that position
- Min hold time: 5 min, cooldown after sell: 10 min same symbol
- Max 2 buys per symbol per day
- 30 min warmup after market open (scan only, no buys)
- Toss API token is single-use per client — never issue tokens from separate processes
- PID file (flock) ensures single bot instance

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
