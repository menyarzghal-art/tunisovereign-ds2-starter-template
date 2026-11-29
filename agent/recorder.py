"""Save each finished agent run in AgentLoopExecution (Django table owned by member A)."""
import logging
import os
import sys
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)
BACKEND_DIR = Path(__file__).resolve().parent.parent / "backend"


def build_record(state: dict[str, Any]) -> dict[str, Any]:
    """Map the agent state to the fields of AgentLoopExecution (pure function, easy to test)."""
    plan = state.get("plan", {})
    errors = state.get("errors", [])
    tx_hash = state.get("tx_hash")

    if errors:
        confidence = 0.0
    else:  # heuristic: LLM plan > fallback plan, minus 0.1 per replan
        base = 0.9 if plan.get("source") == "llm" else 0.7
        confidence = max(0.0, round(base - 0.1 * state.get("step_count", 0), 2))

    if tx_hash:
        recommendation = (f"Transfer {plan.get('approved')} units of {plan.get('gtin')} "
                          f"from {plan.get('from_gov')} to {plan.get('to_gov')}. "
                          f"Anchored in tx {str(tx_hash)[:18]}...")
    else:
        recommendation = "No transfer executed: " + ("; ".join(errors) or "unknown reason")

    return {
        "thread_id": state.get("thread_id", ""),
        "trigger_source": str(state.get("trigger_source", ""))[:64],
        "darja_transcript": state.get("transcript", ""),
        "parsed_intent_json": state.get("intent", {}),
        "mcp_tools_invoked": list(state.get("tools_invoked", [])),
        "skills_executed": list(state.get("trace", [])),
        "final_recommendation": recommendation,
        "confidence_score": confidence,
    }


def _setup_django() -> None:
    """Make the Django ORM usable from the agent process."""
    import django
    from django.apps import apps

    if str(BACKEND_DIR) not in sys.path:
        sys.path.insert(0, str(BACKEND_DIR))
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
    if not apps.ready:
        django.setup()


def save_execution(state: dict[str, Any]) -> int | None:
    """Write one AgentLoopExecution row. Never raises: the agent must not crash on a DB error."""
    try:
        _setup_django()
        from tunisovereign_core.models import AgentLoopExecution
        return AgentLoopExecution.objects.create(**build_record(state)).pk
    except Exception:  # frontier: database / Django setup
        logger.exception("Could not record the agent execution")
        return None