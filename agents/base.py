"""에이전트 기반 클래스와 이벤트 모델.

모든 에이전트는 BaseAgent를 상속하여 자체 스레드에서 실행되며,
Orchestrator를 통해 Event 객체로 비동기 통신한다.
"""
from __future__ import annotations

import logging
import threading
import time
from abc import ABC, abstractmethod
from enum import Enum
from typing import Any

logger = logging.getLogger(__name__)


class AgentState(Enum):
    IDLE = "idle"
    RUNNING = "running"
    STOPPING = "stopping"
    ERROR = "error"


class Event:
    """에이전트 간 통신 메시지."""

    def __init__(self, source: str, event_type: str, data: dict | None = None):
        self.source = source
        self.event_type = event_type
        self.data = data or {}
        self.timestamp = time.time()

    def __repr__(self):
        return f"Event({self.source}/{self.event_type})"


class BaseAgent(ABC):
    """모든 에이전트의 기본 클래스. 각 에이전트는 자신의 스레드에서 실행."""

    def __init__(self, name: str, context: dict):
        self.name = name
        self.context = context  # 공유 리소스 (db, client, notifier 등)
        self.state = AgentState.IDLE
        self._thread: threading.Thread | None = None
        self._stop_event = threading.Event()
        self._event_queue: list[Event] = []
        self._event_lock = threading.Lock()
        self._orchestrator = None

    def set_orchestrator(self, orchestrator):
        self._orchestrator = orchestrator

    def start(self):
        if self.state == AgentState.RUNNING:
            logger.warning("[%s] Already running", self.name)
            return
        self._stop_event.clear()
        self.state = AgentState.RUNNING
        self._thread = threading.Thread(target=self._run_safe, name=f"agent-{self.name}", daemon=True)
        self._thread.start()
        logger.info("[%s] Started", self.name)

    def stop(self, timeout: float = 10):
        if self.state != AgentState.RUNNING:
            return
        self.state = AgentState.STOPPING
        self._stop_event.set()
        if self._thread:
            self._thread.join(timeout=timeout)
        self.state = AgentState.IDLE
        logger.info("[%s] Stopped", self.name)

    def _run_safe(self):
        try:
            self.run()
        except Exception as e:
            self.state = AgentState.ERROR
            logger.error("[%s] Crashed: %s", self.name, e, exc_info=True)
            self.emit("agent_error", {"error": str(e)})

    @abstractmethod
    def run(self):
        """에이전트의 메인 루프. _stop_event.is_set()이면 종료."""
        ...

    def emit(self, event_type: str, data: dict | None = None):
        event = Event(self.name, event_type, data)
        if self._orchestrator:
            self._orchestrator.dispatch(event)
        else:
            logger.debug("[%s] Emit (no orchestrator): %s", self.name, event)

    def receive(self, event: Event):
        with self._event_lock:
            self._event_queue.append(event)

    def _pop_events(self, event_type: str | None = None) -> list[Event]:
        with self._event_lock:
            if event_type:
                matched = [e for e in self._event_queue if e.event_type == event_type]
                self._event_queue = [e for e in self._event_queue if e.event_type != event_type]
                return matched
            else:
                events = list(self._event_queue)
                self._event_queue.clear()
                return events

    def _sleep(self, seconds: float):
        self._stop_event.wait(seconds)

    @property
    def is_running(self) -> bool:
        return self.state == AgentState.RUNNING and not self._stop_event.is_set()

    def get_status(self) -> dict:
        return {
            "name": self.name,
            "state": self.state.value,
            "thread_alive": self._thread.is_alive() if self._thread else False,
        }
