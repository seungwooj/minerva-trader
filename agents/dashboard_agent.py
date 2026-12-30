"""웹 대시보드 에이전트.

Flask 서버를 자체 스레드에서 실행하고, Orchestrator 상태를 REST API로 노출.
"""
from __future__ import annotations

import logging
import threading

from agents.base import BaseAgent

logger = logging.getLogger(__name__)


class DashboardAgent(BaseAgent):
    """웹 대시보드를 관리하는 에이전트.

    - Flask 대시보드 서버 실행
    - /api/agents 엔드포인트로 전체 에이전트 상태 노출
    - /api/events 엔드포인트로 최근 이벤트 로그 노출
    """

    def __init__(self, context: dict):
        super().__init__("dashboard", context)
        self._dash_thread: threading.Thread | None = None

    def run(self):
        from config import DASHBOARD_HOST, DASHBOARD_PORT

        self._setup_api_routes()

        logger.info("[dashboard] Starting Flask server on %s:%d", DASHBOARD_HOST, DASHBOARD_PORT)
        from dashboard.app import app
        app.run(host=DASHBOARD_HOST, port=DASHBOARD_PORT, debug=False)

    def _setup_api_routes(self):
        from dashboard.app import app, _safe

        @app.route("/api/agents")
        @_safe
        def api_agents():
            if not self._orchestrator:
                return {"error": "Orchestrator not available"}, 503
            return self._orchestrator.get_status()

        @app.route("/api/events")
        @_safe
        def api_events():
            if not self._orchestrator:
                return {"error": "Orchestrator not available"}, 503
            status = self._orchestrator.get_status()
            return {"events": status.get("recent_events", [])}

        @app.route("/api/agent/<name>")
        @_safe
        def api_agent_detail(name):
            if not self._orchestrator:
                return {"error": "Orchestrator not available"}, 503
            agents = self._orchestrator.get_status().get("agents", {})
            if name not in agents:
                return {"error": f"Agent '{name}' not found"}, 404
            return agents[name]

        logger.info("[dashboard] API routes registered: /api/agents, /api/events, /api/agent/<name>")

    def get_status(self) -> dict:
        base = super().get_status()
        from config import DASHBOARD_HOST, DASHBOARD_PORT
        base["url"] = f"http://{DASHBOARD_HOST}:{DASHBOARD_PORT}"
        return base
