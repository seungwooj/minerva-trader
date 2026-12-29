# Minerva Trader

US stock day trading bot using Toss Securities Open API.

## Architecture

- `api/` — Toss Securities REST & WebSocket clients
- `core/` — Scanner, Aggregator, Risk Manager, Executor, DB, Performance Tracker, Analyst
- `strategies/` — VWAP Reversion, Volume Momentum, ORB Breakout
- `dashboard/` — Flask web dashboard (port 8080)
- `main.py` — Entry point, trading loop

## Key Rules

- Day trading only: all positions closed before market close
- Stop loss: -1% per position, no exceptions
- Max 5 simultaneous positions, 20% capital each
- Strategy consensus: 2+ strategies must agree before entry
- Weights auto-adjust daily based on performance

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
