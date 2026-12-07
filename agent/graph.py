"""PharmaSovereign LangGraph agent: LLM planner, policy gate, human approval, real Skills."""
import logging
import uuid
from contextlib import ExitStack
from typing import Callable, Literal

from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt

from agent.integrations import (anchor_on_chain, check_cold_chain, make_commitment,
                                parse_darja, pick_batch, resolve_lot, verify_scan)
from agent.llm import react_plan
from agent.recorder import answer_text, is_answer, is_no_action, save_execution, trace_as_dicts
from agent.state import AgentState

logger = logging.getLogger(__name__)
MAX_REPLANS = 3
DEMO_GTIN = "06191234567890"   # used only when the event carries no lot at all
DEMO_QTY = 3000
SEVERITY_RANK = {"WARNING": 1, "CRITICAL": 2}
INFO_ACTIONS = ("VERIFY_LOT", "CHECK_STOCK")   # Darja commands that ask a question, move nothing


def _rank(severity) -> int:
    return SEVERITY_RANK.get(str(severity), 0)


def _with_detail(state: AgentState, node: str, text: str) -> dict[str, str]:
    """Add a one-line detail for a step, shown next to it in the trace."""
    return {**(state.get("trace_details") or {}), node: text}


def _darja_text(state: AgentState) -> str:
    anomaly = state.get("anomaly", {})
    return str(state.get("transcript") or anomaly.get("transcript")
               or anomaly.get("darja_input") or "").strip()


def understand_command(state: AgentState) -> dict:
    """Darja / French command -> structured intent with C's DarjaIntentParserSkill.

    The lot named by the pharmacist is looked up in the database (gtin, batch_id, quantity).
    Only runs for text commands; anomaly events go straight to intake (see route_from_start)."""
    text = _darja_text(state)
    darja = parse_darja(text)
    parsed = darja.get("intent") or {}
    anomaly = dict(state.get("anomaly", {}))
    lot = resolve_lot(parsed.get("lot_number"), parsed.get("gtin"))
    if lot:
        for key in ("gtin", "lot_number", "batch_id", "quantity"):
            anomaly[key] = lot[key]
        anomaly["lot_governorate"] = lot["governorate"]
    elif parsed.get("gtin"):
        anomaly["gtin"] = parsed["gtin"]
        if parsed.get("lot_number"):
            anomaly["lot_number"] = parsed["lot_number"]
    if parsed.get("quantity"):
        anomaly["qty"] = int(parsed["quantity"])
    if parsed.get("governorate"):
        anomaly["darja_governorate"] = parsed["governorate"]
    anomaly["darja_action"] = parsed.get("action", "UNKNOWN")
    detail = (f"{darja.get('source', '?')}: action {anomaly['darja_action']}, "
              f"lot {parsed.get('lot_number') or '-'}"
              + ("" if lot or not parsed.get("lot_number") else " (unknown lot)"))
    return {"transcript": text, "darja": darja, "anomaly": anomaly,
            "trace_details": _with_detail(state, "understand_command", detail)}


def intake(state: AgentState) -> dict:
    """Read the trigger, pick the lot to move and verify the scan with A's GS1 skill (scans only)."""
    logger.info("Intake: %s", state.get("trigger_source"))
    anomaly = state.get("anomaly", {})
    batch, lot_count = pick_batch(anomaly)
    batch = batch or {}
    qty = anomaly.get("qty") or batch.get("quantity") or DEMO_QTY
    action = anomaly.get("darja_action")
    if action is None:                       # anomaly event: always a rebalancing
        action, mode = "REBALANCE", "ACT"
    else:                                    # Darja command: act only on a known lot
        mode = "ACT" if action == "REBALANCE" and batch.get("gtin") else "INFO"
    from_gov = (anomaly.get("darja_governorate") if action == "REBALANCE" else None) \
        or anomaly.get("lot_governorate") or anomaly.get("governorate", "Tunis")
    # GS1 only checks a scan: an anomaly event, or a Darja "verify this lot" command
    if anomaly.get("darja_action") is None:
        gs1 = verify_scan(anomaly)          # skips THERMAL_EXCURSION by itself
    elif action == "VERIFY_LOT":
        gs1 = verify_scan({**anomaly, "scanned_governorate": anomaly.get("scanned_governorate")
                           or anomaly.get("darja_governorate")})
    else:
        gs1 = {}
    update = {
        "intent": {"action": action, "mode": mode, "gtin": batch.get("gtin") or DEMO_GTIN,
                   "from_gov": from_gov, "qty": int(qty),
                   "lot_number": batch.get("lot_number"), "batch_id": batch.get("batch_id"),
                   "lot_quantity": batch.get("quantity")},
        "gs1": gs1,
        "step_count": 0,
        "errors": [],
    }
    if lot_count > 1:
        update["trace_details"] = _with_detail(
            state, "intake",
            f"{lot_count} lots in the facility: handling lot {batch.get('lot_number')} "
            f"(closest expiry first); each other lot needs its own run")
    elif lot_count == 0 and anomaly.get("anomaly_type"):
        update["trace_details"] = _with_detail(
            state, "intake", "no lot in the payload: demo default GTIN and quantity")
    return update


def mcp_context(state: AgentState) -> dict:
    """Ask the national stock (direct call to the MCP tool function)."""
    from mcp_server.tunisovereign_mcp import query_national_stock
    return {"stock_info": query_national_stock(state["intent"]["gtin"])}


def ml_verify(state: AgentState) -> dict:
    """Confirm a thermal excursion with B's ColdChain skill (THERMAL_EXCURSION events only).

    OK = nothing to fix. WARNING/CRITICAL can only raise the severity. ok False = not verified:
    the event severity is kept and the excursion is never treated as OK."""
    anomaly = dict(state.get("anomaly", {}))
    cold = check_cold_chain(anomaly)
    if not cold:
        return {"cold_chain": {}}

    event_severity = anomaly.get("severity")
    if not cold.get("ok"):
        reasons = ", ".join(cold.get("reasons", [])) or "unknown"
        logger.warning("Cold chain not verified (%s): event severity kept", reasons)
        return {"cold_chain": cold, "trace_details": _with_detail(
            state, "ml_verify",
            f"cold chain NOT verified ({reasons}); event severity {event_severity} kept")}

    status = cold["status"]
    if status == "OK":
        detail = f"cold chain OK on the recent window (max {cold.get('max_temp')} C): no transfer planned"
        if event_severity == "CRITICAL":
            detail = ("event says CRITICAL but the recent window (4 h) shows no excursion: "
                      "no transfer planned")
            logger.warning("CRITICAL event contradicted by the cold chain skill (status OK)")
        return {"cold_chain": cold, "anomaly": {**anomaly, "verified": True},
                "trace_details": _with_detail(state, "ml_verify", detail)}

    reasons = ", ".join(cold.get("reasons", [])) or "no reason given"
    severity = event_severity if _rank(event_severity) >= _rank(status) else status
    detail = (f"{status} confirmed ({reasons}; {cold.get('excursion_minutes')} min above the limit); "
              f"severity {severity}")
    return {"cold_chain": cold,
            "anomaly": {**anomaly, "severity": severity, "event_severity": event_severity,
                        "verified": True},
            "trace_details": _with_detail(state, "ml_verify", detail)}


def planner(state: AgentState) -> dict:
    """The LLM proposes a transfer plan (ReAct over the MCP tools)."""
    intent = state["intent"]
    proposal = react_plan(intent["gtin"], intent["from_gov"], intent["qty"])
    return {"plan": proposal,
            "tools_invoked": state.get("tools_invoked", []) + proposal.get("tools_used", [])}


def policy_gate(state: AgentState) -> dict:
    """Deterministic check of the LLM proposal against the policy."""
    from mcp_server.tunisovereign_mcp import plan_emergency_rebalancing
    intent, proposal = state["intent"], state["plan"]
    check = plan_emergency_rebalancing(intent["gtin"], intent["from_gov"], proposal["qty"])
    approved = int(check.get("approved", 0))
    ok = bool(check.get("ok")) and approved == proposal["qty"] == intent["qty"]
    return {"plan": {**proposal, "approved": approved}, "policy_ok": ok}


def replan(state: AgentState) -> dict:
    """Policy refused: reduce the quantity to the approved surplus and retry."""
    approved = state["plan"].get("approved", 0)
    intent = {**state["intent"], "qty": max(0, int(approved))}
    return {"intent": intent, "step_count": state.get("step_count", 0) + 1}


def human_approval(state: AgentState) -> dict:
    """CRITICAL anomalies pause here until a human auditor decides (needs a checkpointer)."""
    if state.get("anomaly", {}).get("severity") != "CRITICAL":
        return {"human_approved": True}
    decision = interrupt({"question": "Approve this transfer?", "plan": state["plan"]})
    approved = bool(decision.get("approved")) if isinstance(decision, dict) else bool(decision)
    logger.info("Human decision: approved=%s", approved)
    return {"human_approved": approved}


def alert_auditor(state: AgentState) -> dict:
    """Escalate to a human auditor (bad scan, too many replans, or the human refused)."""
    gs1 = state.get("gs1") or {}
    if gs1 and not gs1.get("valid"):
        reason = "GS1 scan rejected: " + ", ".join(gs1.get("reasons", []))
    elif state.get("policy_ok"):
        reason = "Auditor refused the transfer"
    else:
        reason = "Escalated to auditor after max replans"
    return {"errors": state.get("errors", []) + [reason]}


def zk_prover(state: AgentState) -> dict:
    """Create the salted commitment with D's ZK skill. The salt stays off-chain."""
    result = make_commitment(state)
    if not result.get("ok"):
        reasons = ", ".join(result.get("reasons", [])) or "unknown"
        return {"errors": state.get("errors", []) + ["ZK commitment failed: " + reasons]}
    return {"commitment": result["commitment"], "zk_salt": result["salt"],
            "zk_public": result["public_inputs"], "zk_transfer": result.get("transfer", {})}


def web3_execute(state: AgentState) -> dict:
    """Anchor the commitment on-chain with D's client. No commitment = nothing to anchor."""
    if not state.get("commitment"):
        return {}
    public = state["zk_public"]
    result = anchor_on_chain(state["commitment"], state["plan"].get("to_gov", ""),
                             state["thread_id"], public["units"], public["max_units"])
    if not result.get("ok"):
        return {"errors": state.get("errors", [])
                + ["On-chain anchoring failed: " + result.get("error", "unknown")]}
    return {"tx_hash": result["tx_hash"],
            "chain": {"block": result.get("block"), "network": result.get("network"),
                      "contract": result.get("contract")}}


def record(state: AgentState) -> dict:
    """Save the finished run in AgentLoopExecution (never crashes the agent)."""
    save_execution(state)
    return {}


def route_after_intake(state: AgentState) -> Literal["mcp_context", "alert_auditor"]:
    """Conditional edge: a rejected scan goes straight to the auditor, nothing is planned."""
    gs1 = state.get("gs1")
    return "alert_auditor" if gs1 and not gs1.get("valid") else "mcp_context"


def route_after_ml(state: AgentState) -> Literal["planner", "record"]:
    """Conditional edge: the cold chain is confirmed OK -> nothing to fix, skip the planning.

    A skill failure (ok False) or no skill at all never skips the planning."""
    if (state.get("intent") or {}).get("mode") == "INFO":   # Darja question: answer, move nothing
        return "record"
    cold = state.get("cold_chain") or {}
    return "record" if cold.get("ok") and cold.get("status") == "OK" else "planner"


def route_from_start(state: AgentState) -> Literal["understand_command", "intake"]:
    """Conditional edge: a text command is parsed by the Darja skill first."""
    return "understand_command" if _darja_text(state) else "intake"


def route_after_policy(state: AgentState) -> Literal["human_approval", "replan", "alert_auditor"]:
    """Conditional edge: where to go after the Policy_Gate."""
    if state.get("policy_ok"):
        return "human_approval"
    if state.get("step_count", 0) >= MAX_REPLANS:
        return "alert_auditor"
    return "replan"


def route_after_human(state: AgentState) -> Literal["zk_prover", "alert_auditor"]:
    """Conditional edge: continue only if the human (or the rules) approved."""
    return "zk_prover" if state.get("human_approved") else "alert_auditor"


def traced(name: str, fn: Callable[[AgentState], dict]) -> Callable[[AgentState], dict]:
    """Wrap a node so that every execution is appended to state['trace']."""
    def wrapper(state: AgentState) -> dict:
        update = dict(fn(state))
        update["trace"] = state.get("trace", []) + [name]
        return update
    return wrapper


def build_graph(checkpointer=None):
    builder = StateGraph(AgentState)
    for name, fn in [("understand_command", understand_command),
                     ("intake", intake), ("mcp_context", mcp_context),
                     ("ml_verify", ml_verify), ("planner", planner),
                     ("policy_gate", policy_gate), ("replan", replan),
                     ("human_approval", human_approval), ("alert_auditor", alert_auditor),
                     ("zk_prover", zk_prover), ("web3_execute", web3_execute),
                     ("record", record)]:
        builder.add_node(name, traced(name, fn))

    builder.add_conditional_edges(START, route_from_start)
    builder.add_edge("understand_command", "intake")
    builder.add_conditional_edges("intake", route_after_intake)
    builder.add_edge("mcp_context", "ml_verify")
    builder.add_conditional_edges("ml_verify", route_after_ml)
    builder.add_edge("planner", "policy_gate")
    builder.add_conditional_edges("policy_gate", route_after_policy)
    builder.add_edge("replan", "planner")              # the cycle
    builder.add_conditional_edges("human_approval", route_after_human)
    builder.add_edge("zk_prover", "web3_execute")
    builder.add_edge("web3_execute", "record")
    builder.add_edge("alert_auditor", "record")
    builder.add_edge("record", END)
    return builder.compile(checkpointer=checkpointer or MemorySaver())


def _open_checkpointer(stack: ExitStack):
    """PostgreSQL checkpointer if reachable, otherwise in-memory (the agent never crashes)."""
    try:
        from agent.checkpoint import get_checkpointer
        return stack.enter_context(get_checkpointer())
    except Exception:
        logger.exception("PostgreSQL checkpointer unavailable, using MemorySaver")
        return MemorySaver()


def _explain(thread_id: str, values: dict, paused: bool) -> str:
    """One readable sentence describing the outcome of a run."""
    plan = values.get("plan", {})
    head = f"[PharmaSovereign Agent | Thread {thread_id}] "
    move = (f"{plan.get('approved', plan.get('qty'))} units of {plan.get('gtin')} "
            f"from {plan.get('from_gov')} to {plan.get('to_gov')}") if plan else "the requested transfer"
    if paused:
        return head + f"CRITICAL anomaly: waiting for an auditor to approve the transfer of {move}."
    if is_answer(values):
        return head + answer_text(values)
    if is_no_action(values):
        cold = values["cold_chain"]
        return head + (f"No transfer needed: the cold chain check found no excursion "
                       f"(max {cold.get('max_temp')} C, last {cold.get('last_temp')} C).")
    if values.get("tx_hash"):
        return head + (f"Transfer of {move} approved. Commitment {str(values.get('commitment'))[:18]}... "
                       f"anchored in tx {str(values['tx_hash'])[:18]}... "
                       f"(block {values.get('chain', {}).get('block')}).")
    errors = "; ".join(values.get("errors", [])) or "unknown reason"
    return head + f"No transfer executed: {errors}"


def _result(thread_id: str, graph, config: dict) -> dict:
    """Public result of a run: the dict returned to the other members."""
    snapshot = graph.get_state(config)
    values, paused = snapshot.values, bool(snapshot.next)
    if paused:
        status = "PAUSED"
    elif values.get("tx_hash"):
        status = "ANCHORED"
    elif is_answer(values):
        status = "ANSWERED"
    elif is_no_action(values):
        status = "NO_ACTION"
    else:
        status = "ESCALATED"
    return {
        "thread_id": thread_id,
        "status": status,          # PAUSED | ANCHORED | ANSWERED | NO_ACTION | ESCALATED | FAILED
        "intent": values.get("intent", {}),
        "final_explanation": _explain(thread_id, values, paused),
        "skills_trace": trace_as_dicts(values.get("trace", []), values.get("trace_details")),
        "tx_hash": values.get("tx_hash"),
        "errors": values.get("errors", []),
    }


def _failed(thread_id: str, exc: Exception) -> dict:
    logger.exception("Agent run failed")
    return {"thread_id": thread_id, "status": "FAILED", "tx_hash": None,
            "final_explanation": f"[PharmaSovereign Agent | Thread {thread_id}] "
                                 f"Run failed: {type(exc).__name__}",
            "skills_trace": [], "errors": [str(exc)]}


def run_agent(trigger_source: str, payload: dict) -> dict:
    """Official entry point (A's REST endpoint, B's detection). Never raises.

    Returns {thread_id, status, final_explanation, skills_trace, tx_hash, errors}.
    status: PAUSED (CRITICAL, waiting for resume_agent), ANCHORED, ANSWERED (Darja question such
    as "verify lot X": answered, nothing moved), NO_ACTION (the cold chain check found nothing
    wrong), ESCALATED or FAILED. One run moves one lot."""
    thread_id = payload.get("thread_id") or f"thread-{uuid.uuid4().hex[:8]}"
    config = {"configurable": {"thread_id": thread_id}}
    try:
        with ExitStack() as stack:
            graph = build_graph(_open_checkpointer(stack))
            graph.invoke({"thread_id": thread_id, "trigger_source": trigger_source,
                          "transcript": str(payload.get("transcript") or payload.get("darja_input") or ""),
                          "anomaly": payload}, config=config)
            return _result(thread_id, graph, config)
    except Exception as exc:  # frontier: the callers must always get a dict
        return _failed(thread_id, exc)


def resume_agent(thread_id: str, approved: bool) -> dict:
    """Resume a paused thread with the auditor's decision. Same result format as run_agent."""
    config = {"configurable": {"thread_id": thread_id}}
    try:
        with ExitStack() as stack:
            graph = build_graph(_open_checkpointer(stack))
            graph.invoke(Command(resume={"approved": approved}), config=config)
            return _result(thread_id, graph, config)
    except Exception as exc:
        return _failed(thread_id, exc)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    graph = build_graph()
    cfg = {"configurable": {"thread_id": "demo-1"}}
    result = graph.invoke({"thread_id": "demo-1", "trigger_source": "ANOMALY",
                           "anomaly": {"qty": 9000}}, config=cfg)
    print("policy_ok:", result["policy_ok"], "| replans:", result["step_count"])
    print("plan:", result.get("plan"))
    print("tx_hash:", result.get("tx_hash"))
    print("errors:", result.get("errors"))
    print("trace:", result.get("trace"))