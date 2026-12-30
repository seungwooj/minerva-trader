# Minerva Trader

US stock day trading bot using Toss Securities Open API.

## Architecture

- `api/` — Toss Securities REST & WebSocket clients
- `core/` — Scanner, Aggregator, Risk Manager, Executor, DB, Performance Tracker, Analyst
- `strategies/` — VWAP Reversion, Volume Momentum, ORB Breakout, EMA Crossover, RSI Momentum
- `dashboard/` — Flask web dashboard (port 8080)
- `main.py` — Entry point, trading loop

## Key Rules

- Day trading only: all positions closed 70 min before market close (fractional share deadline)
- Stop loss: -1% per position, no exceptions
- Max 8 simultaneous positions, 10% capital each (~$150)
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
