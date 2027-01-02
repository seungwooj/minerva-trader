# Minerva Trader

US stock automated trading system using Toss Securities Open API.

Multi-agent architecture with real-time monitoring, Slack notifications, AI-powered daily review, and a web dashboard.

## Architecture

```
main.py
  └─ Orchestrator (event routing, agent lifecycle)
       ├─ TradingAgent     — market detection, daily plan, orders at the open
       ├─ MonitorAgent      — 30s health check, auto-healing, Claude CLI escalation
       ├─ SlackAgent        — priority queue, rate limiting (20 msg/min)
       ├─ ReviewAgent       — post-market AI review (Claude CLI)
       └─ DashboardAgent    — Flask web dashboard (port 8080)
```

### Event Flow

```
TradingAgent ──► trade_executed ──► MonitorAgent
             ──► stop_loss_triggered ──► MonitorAgent
             ──► market_open ──► MonitorAgent, SlackAgent, DashboardAgent
             ──► market_close ──► MonitorAgent, DashboardAgent
             ──► post_market ──► ReviewAgent
ReviewAgent  ──► review_complete ──► SlackAgent
MonitorAgent ──► health_alert ──► SlackAgent
             ──► agent_error ──► SlackAgent
```

## Trading Strategies

Decisions are made once a day on completed daily bars and executed at the next market open.
The market counts as **bearish** when SPY closes below its 200-day average.

| Strategy | Buy | Sell | Slots |
|----------|-----|------|-------|
| Breakout | Bull market, above 200-day average, new 55-day high (stocks) | Close below 20-day low | 3 |
| Pullback | Bull market, above 200-day average, RSI(2) < 5 (stocks) | Close above 5-day average, or 10 sessions | 3 |
| Bear-market pullback | Bear market, above 200-day average, RSI(2) < 5 (stocks + ETFs) | Same as pullback | 3 |
| Defensive breakout | GLD, SLV, TLT, IEF above 200-day average at a new 55-day high | Close below 20-day low | 2 |
| Inverse rebound | Index below 200-day average after 3 up days: buy its -1x ETF (SH, PSQ, RWM, DOG) | -3% on close, or 10 sessions | 2 |

The five intraday strategies (VWAP, RSI, ORB, Volume, EMA) no longer open positions. Positions they already hold are closed by their original rules.

## Trading Rules

| Parameter | Value |
|-----------|-------|
| Market | US equities (NASDAQ + NYSE), regular hours only |
| Universe | Top 100 by trading amount, leveraged ETFs excluded |
| Position size | 10% of capital per position. Falls back to whole shares within that amount when a fractional buy is rejected (inverse ETFs always) |
| Max positions | 10 simultaneous |
| Priority | Larger 5-day average dollar volume first |
| Order time | At the open: sells first, then buys. Unfilled buys are dropped after 30 minutes |
| Cash | No buy when the balance is short |

## Trading Loop

```
06:00 KST  Market close → daily stats, P&L report, AI review
           Build the plan from completed daily bars → data/daily_plan.json + Slack
           Sleep until market open

23:30      Market open → execute the plan (sells, then buys)
           Every 30s: retry unfilled orders, update P&L, manage leftover intraday positions
```

## Multi-Agent System

### TradingAgent
Core trading loop running in its own thread. Detects the market open (time-based, no API polling), builds the next plan after each close, and places its orders at the open. During the session it only retries unfilled orders, updates P&L, and manages positions left from the intraday strategies. All orders execute sequentially in a single process — never parallel.

### MonitorAgent
Checks system health every 30 seconds. Auto-heals common issues (token refresh, scanner reset, rate limit backoff). Escalates to Claude CLI after 3 consecutive failures. Detects stale positions (>10 min without update) and no-trade warnings (>2 hours).

### SlackAgent
3-tier priority queue:
- **CRITICAL**: immediate send (failed plan, failed stop loss, account mismatch)
- **INFO**: normal send (trades, reports, market state)
- **DEBUG**: log only (auto-recovery, heartbeat)

Rate limited to 20 messages/minute. Overflow batched into summaries.

### ReviewAgent
Triggered by `post_market` event. Collects daily trading data, generates the review markdown with Claude CLI (rule-based fallback). Emits `review_complete` with dashboard link.

### DashboardAgent
Runs Flask web server. Exposes:
- `/api/agents` — all agent states
- `/api/events` — recent event log
- Standard dashboard APIs (positions, trades, P&L, strategy performance)

## Monitoring & Auto-Healing

| Event | Action | Slack |
|-------|--------|-------|
| Token expired | Auto-refresh | Silent (daily summary) |
| API failures (3+) | Scanner reset + backoff | Silent |
| API failures (10+) | Claude CLI escalation | Start + complete notification |
| Daily plan not ready | Retry every 10 min until the open | CRITICAL if still missing at the open |
| Stop loss failure (intraday positions) | Retry once, then alert | CRITICAL (immediate) |
| Auto-recovery | Log only | Daily summary |

## Slack Notifications

| Category | Priority | Trigger |
|----------|----------|---------|
| Trading plan | INFO | After market close: what to sell and buy at the next open, with reasons |
| Trade execution | INFO | BUY / SELL success |
| Stop loss | INFO | Intraday position closed at loss (300s cooldown per symbol) |
| Market state | INFO | Open, close, holiday |
| Heartbeat | INFO | Every 1 hour (only when positions change) |
| Daily report | INFO | After market close |
| Errors | INFO | Batched (10s buffer, max 5 per batch) |
| Auto-healing | SILENT | Log only, included in daily summary |
| Critical failures | CRITICAL | Immediate (failed plan, failed stop loss, account mismatch) |

## Dashboard

Web dashboard accessible at `http://localhost:8080` (or via Tailscale).

One page (`/`) with four tabs:
- **Overview** — positions, today's trades, P&L chart
- **Trading History** — closed trades by date
- **Strategies** — performance per strategy
- **Daily Review** — AI-generated review with approve/reject for each recommendation

### API Endpoints
| Endpoint | Description |
|----------|-------------|
| `/api/positions` | Current positions |
| `/api/today` | Today's summary |
| `/api/trades` | Today's trades |
| `/api/pnl-history` | 30-day P&L history |
| `/api/strategy-performance` | Performance per strategy |
| `/api/daily-review/<date>` | Review report for a session date |
| `/api/agents` | All agent states |
| `/api/events` | Recent event log |
| `/api/health` | System health stats |
| `/api/proxy/holdings` | Toss Securities holdings (proxied) |
| `/api/proxy/buying-power` | Available buying power (proxied) |
| `/api/proxy/market-calendar` | US market calendar (proxied) |
| `/api/proxy/candles` | Past 1-minute or daily candles (market closed only) |
| `/api/proxy/rankings` | Trading amount ranking (market closed only) |
| `/api/proxy/stocks` | Stock type and leverage factor (market closed only) |

## Setup

### Prerequisites
- Python 3.11+
- Toss Securities Open API credentials
- Slack Bot Token (optional, for notifications)

### Installation

```bash
git clone <repo-url>
cd minerva-trader
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

### Configuration

```bash
cp .env.example .env
# Edit .env with your credentials
```

| Variable | Required | Description |
|----------|----------|-------------|
| `TOSS_CLIENT_ID` | Yes | Toss Securities API client ID |
| `TOSS_CLIENT_SECRET` | Yes | Toss Securities API client secret |
| `TOTAL_CAPITAL_KRW` | Yes | Total capital in KRW |
| `SLACK_BOT_TOKEN` | No | Slack Bot OAuth token |
| `SLACK_CHANNEL_ID` | No | Slack channel ID for notifications |
| `DASHBOARD_PORT` | No | Dashboard port (default: 8080) |
| `CLAUDE_CLI_PATH` | No | Path to Claude CLI (for AI review) |

### Running

```bash
./scripts/start.sh    # Start (single instance enforced via flock)
./scripts/stop.sh     # Stop (SIGKILL, positions are kept)
```

## Key Design Decisions

- **Daily decisions**: Signals use completed daily bars only. The plan is saved to a file, so a restart resumes it without placing an order twice.
- **Same rules in tests and production**: `strategies/daily.py` is pure functions with no API, DB, or clock access.
- **Single process**: flock-based PID file guarantees exactly one instance. All trading runs in one thread — no parallel order execution, no token conflicts.
- **Time-based market detection**: Market calendar API called once at startup. No `is_market_open()` polling — sleep until the known open time.
- **Token safety**: Toss Securities tokens are single-use per client. Single process ensures no token revocation from concurrent access.
- **Fractional shares**: All BUY orders use `orderAmount` (USD), not `quantity`. Fractional orders blocked within 1 hour of market close.
- **Event-driven agents**: Agents communicate through the Orchestrator's event dispatch. Deterministic routing via `EVENT_ROUTES` table.

## Project Structure

```
minerva-trader/
├── main.py                  # Entry point (signal handling, orchestrator setup)
├── config.py                # All configuration from .env
├── agents/
│   ├── base.py              # BaseAgent, Event, AgentState
│   ├── orchestrator.py      # Event routing, agent lifecycle
│   ├── trading.py           # TradingAgent (daily plan, orders, intraday leftovers)
│   ├── monitor.py           # MonitorAgent (health check, auto-healing)
│   ├── slack_agent.py       # SlackAgent (priority queue, rate limiting)
│   ├── review.py            # ReviewAgent (post-market AI review)
│   └── dashboard_agent.py   # DashboardAgent (Flask web server)
├── api/
│   ├── toss_client.py       # Toss Securities REST client
│   └── toss_ws.py           # Toss Securities WebSocket client
├── core/
│   ├── daily_plan.py        # Builds the daily plan and places its orders
│   ├── scanner.py           # Stock screening (top 100 by trading amount)
│   ├── aggregator.py        # Signal aggregation (independent judgment)
│   ├── executor.py          # Order execution (buy/sell)
│   ├── risk_manager.py      # Position sizing, capital management
│   ├── database.py          # SQLite (trades, positions, reviews)
│   ├── notifier.py          # Slack notifications (throttling, batching)
│   ├── health.py            # HealthMonitor (auto-recovery)
│   ├── performance.py       # Strategy performance tracking
│   ├── impl_engine.py       # Turns approved review items into task files
│   └── registry.py          # Shared references for the dashboard
├── strategies/
│   ├── daily.py             # The five daily strategies (active)
│   └── *_reversion.py, ...  # Intraday strategies (no new positions)
├── backtest/                # Candle collector and replay of the intraday strategies
├── tests/                   # Unit tests
├── dashboard/
│   ├── app.py               # Flask routes
│   ├── templates/           # HTML templates
│   └── static/              # CSS, JS
├── scripts/
│   ├── start.sh             # Start script
│   └── stop.sh              # Stop script
└── data/                    # Runtime data (gitignored)
```
