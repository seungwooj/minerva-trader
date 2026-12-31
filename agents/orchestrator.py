"""에이전트 오케스트레이터.

에이전트 등록, 이벤트 라우팅(EVENT_ROUTES 테이블 기반),
라이프사이클(start_all/stop_all) 관리를 담당한다.
"""
from __future__ import annotations

import logging
import time
from typing import TYPE_CHECKING

from agents.base import BaseAgent, Event

if TYPE_CHECKING:
    pass

logger = logging.getLogger(__name__)

# 이벤트 → 수신 에이전트 매핑. 빈 리스트 = 로그만, None(미등록) = 브로드캐스트.
EVENT_ROUTES: dict[str, list[str]] = {
    "trade_executed": ["monitor"],  # Slack은 notifier가 직접 전송
    "stop_loss_triggered": ["monitor"],  # Slack은 notifier가 직접 전송
    "health_report": ["slack"],
    "health_alert": ["slack"],
    "healing_escalation": ["slack"],
    "scanner_reset": [],
    "token_refreshed": [],
    "rate_limit_backoff": [],
    "post_market": ["review"],
    "review_complete": ["slack"],
    "market_open": ["monitor", "slack", "dashboard"],
    "market_close": ["monitor", "dashboard"],
    "agent_error": ["slack"],
}


class Orchestrator:
    """에이전트 조율자 — 등록, 이벤트 라우팅, 라이프사이클 관리."""

    def __init__(self, context: dict):
        self.context = context
        self._agents: dict[str, BaseAgent] = {}
        self._event_log: list[dict] = []
        self._running = False

    # ── registration ─────────────────────────────────────

    def register(self, agent: BaseAgent):
        agent.set_orchestrator(self)
        self._agents[agent.name] = agent
        logger.info("[orchestrator] Registered agent: %s", agent.name)

    # ── event routing ────────────────────────────────────

    def dispatch(self, event: Event):
        entry = {
            "time": time.time(),
            "source": event.source,
            "type": event.event_type,
            "data_keys": list(event.data.keys()) if event.data else [],
        }
        self._event_log.append(entry)
        if len(self._event_log) > 100:
            self._event_log = self._event_log[-100:]

        targets = EVENT_ROUTES.get(event.event_type)

        if targets is not None:
            for name in targets:
                agent = self._agents.get(name)
                if agent and agent.is_running:
                    agent.receive(event)
            if not targets:
                logger.debug("[orchestrator] Event %s (log only)", event)
        else:
            for name, agent in self._agents.items():
                if name != event.source and agent.is_running:
                    agent.receive(event)

        logger.debug("[orchestrator] Dispatched %s → %s", event, targets)

    # ── lifecycle ────────────────────────────────────────

    def start_all(self):
        self._running = True
        for agent in self._agents.values():
            agent.start()
        logger.info("[orchestrator] All agents started (%d)", len(self._agents))

    def stop_all(self, timeout: float = 15):
        self._running = False
        per_agent = max(3, timeout / len(self._agents)) if self._agents else timeout
        for agent in self._agents.values():
            agent.stop(timeout=per_agent)
        logger.info("[orchestrator] All agents stopped")

    # ── market lifecycle helpers ─────────────────────────

    def notify_market_open(self):
        self.dispatch(Event("orchestrator", "market_open"))

    def notify_market_close(self):
        self.dispatch(Event("orchestrator", "market_close"))

    def notify_post_market(self):
        self.dispatch(Event("orchestrator", "post_market"))

    def notify_daily_reset(self):
        for agent in self._agents.values():
            if hasattr(agent, "reset_daily"):
                agent.reset_daily()
        logger.info("[orchestrator] Daily reset complete")

    # ── status ───────────────────────────────────────────

    def get_status(self) -> dict:
        return {
            "running": self._running,
            "agents": {name: agent.get_status() for name, agent in self._agents.items()},
            "recent_events": self._event_log[-20:],
        }

    # ── factory ──────────────────────────────────────────

    @classmethod
    def create_default(cls, context: dict) -> "Orchestrator":
        from agents.trading import TradingAgent
        from agents.monitor import MonitorAgent
        from agents.slack_agent import SlackAgent
        from agents.review import ReviewAgent
        from agents.dashboard_agent import DashboardAgent

        orch = cls(context)
        orch.register(TradingAgent(context))
        orch.register(MonitorAgent(context))
        orch.register(SlackAgent(context))
        orch.register(ReviewAgent(context))
        orch.register(DashboardAgent(context))
        return orch
