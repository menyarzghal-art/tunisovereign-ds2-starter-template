"""Save each finished agent run in AgentLoopExecution, then its receipt via D's record_receipt."""
import logging
import os
import sys
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)
BACKEND_DIR = Path(__file__).resolve().parent.parent / "backend"
TRANSFER_FIELDS = ("batch_id", "lot_number", "from_facility", "to_facility", "quantity")


def trace_as_dicts(trace: list[str], details: dict[str, str] | None = None) -> list[dict[str, Any]]:
    """['intake', 'ml_verify'] -> [{'step': 1, 'name': 'intake'}, {'step': 2, 'name': 'ml_verify', 'detail': ...}]"""
    steps = []
    for i, name in enumerate(trace, start=1):
        step: dict[str, Any] = {"step": i, "name": name}
        if details and name in details:
            step["detail"] = details[name]
        steps.append(step)
    return steps


def is_no_action(state: dict[str, Any]) -> bool:
    """True when the ColdChain skill confirmed that nothing is wrong: no transfer was planned."""
    cold = state.get("cold_chain") or {}
    return bool(cold.get("ok") and cold.get("status") == "OK" and not state.get("plan"))


def is_answer(state: dict[str, Any]) -> bool:
    """True for a Darja question (verify a lot, check the stock): answered, nothing moved."""
    return (state.get("intent") or {}).get("mode") == "INFO" and not state.get("errors")


def answer_text(state: dict[str, Any]) -> str:
    """Readable answer to a Darja question, built only from skill and MCP results."""
    intent = state.get("intent") or {}
    anomaly = state.get("anomaly") or {}
    darja = (state.get("darja") or {}).get("intent") or {}
    parts = [f"Command understood as {intent.get('action')}."]
    asked_lot = darja.get("lot_number")
    if asked_lot and not intent.get("batch_id"):
        parts.append(f"Lot {asked_lot} is unknown in the PCT manifest.")
    gs1 = state.get("gs1") or {}
    if gs1:
        verdict = "valid" if gs1.get("valid") else "REJECTED (" + ", ".join(gs1.get("reasons", [])) + ")"
        parts.append(f"GS1 check of lot {intent.get('lot_number')}: {verdict}.")
    stock = (state.get("stock_info") or {})
    if stock.get("found"):
        detail = ", ".join(f"{g} {u}" for g, u in stock.get("stock", {}).items())
        parts.append(f"National stock of {intent.get('gtin')}: {detail} (total {stock.get('total')}).")
    elif intent.get("batch_id"):
        parts.append("No national stock found for this GTIN.")
    if intent.get("action") == "UNKNOWN" and not anomaly.get("gtin"):
        parts.append("Please name a lot (e.g. 'nheb nverifi lot LOT-INS-2026A').")
    return " ".join(parts)


def build_record(state: dict[str, Any]) -> dict[str, Any]:
    """Map the agent state to the fields of AgentLoopExecution (pure function, easy to test)."""
    plan = state.get("plan", {})
    errors = state.get("errors", [])
    tx_hash = state.get("tx_hash")
    cold = state.get("cold_chain") or {}

    if is_answer(state):
        confidence = 0.9 if (state.get("darja") or {}).get("source") == "llm" else 0.7
        recommendation = answer_text(state)
    elif is_no_action(state):
        confidence = 0.8   # heuristic: a deterministic skill confirmed that nothing is wrong
        recommendation = (f"No transfer needed: the cold chain is OK (max {cold.get('max_temp')} C, "
                          f"last {cold.get('last_temp')} C).")
    else:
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
        "parsed_intent_json": {**state.get("intent", {}),
                               **({"darja": state["darja"].get("intent"),
                                   "darja_source": state["darja"].get("source")}
                                  if state.get("darja") else {})},
        "mcp_tools_invoked": list(state.get("tools_invoked", [])),
        "skills_executed": trace_as_dicts(state.get("trace", []), state.get("trace_details")),
        "final_recommendation": recommendation,
        "confidence_score": confidence,
    }


def build_receipt_args(state: dict[str, Any]) -> dict[str, Any] | None:
    """Arguments for record_receipt(execution, zk=, chain=, transfer=, governorate=) (pure function).

    Returns None when nothing was anchored or when the committed transfer is incomplete.
    The salt only travels in zk['salt']: record_receipt stores it in salt_hex, never publicly."""
    if not (state.get("tx_hash") and state.get("commitment")):
        return None
    transfer = state.get("zk_transfer") or {}
    if any(field not in transfer for field in TRANSFER_FIELDS):
        logger.warning("Anchored run without the committed transfer details: no receipt")
        return None
    chain = state.get("chain", {})
    return {
        "zk": {"commitment": state["commitment"], "salt": state.get("zk_salt", ""),
               "public_inputs": state.get("zk_public", {})},
        "chain": {"tx_hash": state["tx_hash"], "block": int(chain.get("block") or 0),
                  "network": str(chain.get("network") or "Foundry-Anvil-Local")[:32],
                  "contract": chain.get("contract")},
        "transfer": {field: transfer[field] for field in TRANSFER_FIELDS},
        "governorate": state.get("plan", {}).get("to_gov", ""),
    }


def _setup_django() -> None:
    """Make the Django ORM usable from the agent process (no-op if Django already runs)."""
    import django
    from django.apps import apps

    if str(BACKEND_DIR) not in sys.path:
        sys.path.insert(0, str(BACKEND_DIR))
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
    if not apps.ready:
        django.setup()


def save_execution(state: dict[str, Any]) -> int | None:
    """Write the AgentLoopExecution first, then its receipt (both with .objects.create).

    Never raises: the agent must not crash on a database or blockchain error."""
    try:
        _setup_django()
        from tunisovereign_core.models import AgentLoopExecution
        execution = AgentLoopExecution.objects.create(**build_record(state))
    except Exception:  # frontier: database / Django setup
        logger.exception("Could not record the agent execution")
        return None

    receipt_args = build_receipt_args(state)
    if receipt_args:
        try:
            from tunisovereign_core.chain_integration import record_receipt
            record_receipt(execution, **receipt_args)
        except Exception:  # the execution is saved; the receipt may exist without verification
            logger.warning("Receipt not recorded or not verified on-chain", exc_info=True)
        record_custody_transfer(receipt_args["transfer"], state.get("plan", {}).get("to_gov", ""))
    return execution.pk


def record_custody_transfer(transfer: dict[str, Any], to_gov: str) -> int | None:
    """Add the anchored transfer to the lot's custody lineage (GraphQL batchLineage).

    Only for a real lot of the database; the destination is a facility of to_gov (hospital
    first). Status COMPLETED = approved and anchored on-chain. Never raises."""
    try:
        from tunisovereign_core.models import CustodyTransfer, MedicalFacility, MedicineBatch
        batch = MedicineBatch.objects.select_related("current_facility").filter(
            pk=transfer.get("batch_id")).first()
        destination = (MedicalFacility.objects.filter(governorate=to_gov)
                       .order_by("-facility_type", "name").first())   # HOSPITAL before DEPOT
        if batch is None or destination is None or destination == batch.current_facility:
            return None
        quantity = min(int(transfer["quantity"]), batch.quantity)
        return CustodyTransfer.objects.create(
            batch=batch, from_facility=batch.current_facility, to_facility=destination,
            quantity=quantity, status=CustodyTransfer.Status.COMPLETED).pk
    except Exception:  # invalid batch_id (demo GTIN), database error...
        logger.info("No custody transfer recorded for %s", transfer.get("batch_id"), exc_info=True)
        return None