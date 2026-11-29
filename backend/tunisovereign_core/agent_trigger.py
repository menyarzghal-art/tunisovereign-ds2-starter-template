"""Run C's LangGraph agent when a CRITICAL anomaly event is created (Track 2).

Rules agreed with A:
  - post_save on AnomalyAndForecastEvent, only when created and severity == CRITICAL
    (MEDIUM events are stored and shown on the dashboard, nothing more).
  - transaction.on_commit, then run the agent in a background thread pool
    (max_workers=2, so several simultaneous CRITICAL events do not hit the LLM rate limit).
  - one agent run per event: thread_id = f"anomaly-{event.id}"; skipped if an
    AgentLoopExecution with this thread_id already exists.
  - the worker never raises: everything is wrapped in try/except with log.exception, and
    DB connections are closed at the start and in finally (threads leak connections otherwise).
  - AGENT_AUTORUN env switch (default true). Tests must set it to false (see backend/conftest.py).
  - Loop guard: an event created from inside the agent's own thread never re-triggers the agent.
"""
import logging
import os
import threading
from concurrent.futures import ThreadPoolExecutor

from django.db import close_old_connections, transaction
from django.db.models.signals import post_save
from django.dispatch import receiver

from .models import AgentLoopExecution, AnomalyAndForecastEvent

log = logging.getLogger(__name__)

_executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="agent-run")
_state = threading.local()   # _state.in_agent is True while this thread runs the agent


def autorun_enabled() -> bool:
    """Read at call time (not import time) so tests and operators can switch it."""
    return os.getenv("AGENT_AUTORUN", "true").strip().lower() in ("1", "true", "yes", "on")


def call_agent(trigger_source: str, payload: dict):
    """Thin wrapper around C's run_agent(trigger_source, payload) -> str.
    Imported lazily so Django starts even if the agent dependencies are missing."""
    from agent.graph import run_agent
    return run_agent(trigger_source, payload)


def build_payload(event) -> dict:
    node = event.node
    payload = {
        "thread_id": f"anomaly-{event.id}",
        "anomaly_id": event.id,
        "node_code": node.node_code,
        "governorate": node.facility.governorate,
        "anomaly_type": event.anomaly_type,
        "severity": event.severity,
        "score": event.isolation_forest_score,
    }
    if event.anomaly_type == AnomalyAndForecastEvent.AnomalyType.DIVERSION and event.batch_id:
        payload.update({"gtin": event.batch.gtin, "lot_number": event.batch.lot_number,
                        "batch_id": str(event.batch_id)})
    return payload


def _already_ran(thread_id: str) -> bool:
    return AgentLoopExecution.objects.filter(thread_id=thread_id).exists()


def _worker(thread_id: str, payload: dict):
    close_old_connections()
    _state.in_agent = True
    try:
        if _already_ran(thread_id):
            log.info("agent already ran for %s, skipping", thread_id)
            return
        result = call_agent("ANOMALY", payload)
        log.info("agent finished for %s: %s", thread_id, result)
    except Exception:
        log.exception("agent run failed for %s", thread_id)
    finally:
        _state.in_agent = False
        close_old_connections()


@receiver(post_save, sender=AnomalyAndForecastEvent)
def run_agent_on_critical(sender, instance, created, **kwargs):
    if not created or instance.severity != AnomalyAndForecastEvent.Severity.CRITICAL:
        return
    if not autorun_enabled():
        return
    if getattr(_state, "in_agent", False):
        log.warning("CRITICAL event %s created from inside the agent: not re-triggering", instance.id)
        return
    try:
        payload = build_payload(instance)
        thread_id = payload["thread_id"]
        transaction.on_commit(lambda: _executor.submit(_worker, thread_id, payload))
    except Exception:   # never break the save of the event
        log.exception("could not schedule the agent for event %s", instance.id)
