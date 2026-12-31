"""공유 레지스트리 — main.py ↔ dashboard/app.py 간 참조 공유.

main.py의 __main__ vs main 이중 로딩 문제를 해결한다.
"""
_client = None
_aggregator = None
_health = None
_orchestrator = None
_status = None


def set_refs(*, client=None, aggregator=None, health=None, orchestrator=None, status=None):
    global _client, _aggregator, _health, _orchestrator, _status
    if client is not None:
        _client = client
    if aggregator is not None:
        _aggregator = aggregator
    if health is not None:
        _health = health
    if orchestrator is not None:
        _orchestrator = orchestrator
    if status is not None:
        _status = status


def get_client():
    return _client


def get_aggregator():
    return _aggregator


def get_health():
    return _health


def get_orchestrator():
    return _orchestrator


def get_status():
    return _status
