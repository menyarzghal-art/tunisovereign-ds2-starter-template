"""PharmaSovereign LangGraph agent (LLM planner, policy gate, human approval, checkpointing, DB trace)."""
import logging
import uuid
from contextlib import ExitStack
from typing import Callable, Literal

from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt

from agent.llm import react_plan
from agent.recorder import save_execution
from agent.state import AgentState

logger = logging.getLogger(__name__)
MAX_REPLANS = 3


def intake(state: AgentState) -> dict:
    """Read the trigger (anomaly event or text command) and set the intent."""
    logger.info("Intake: %s", state.get("trigger_source"))
    anomaly = state.get("anomaly", {})
    return {
        "intent": {"action": "REBALANCE", "gtin": anomaly.get("gtin", "06191234567890"),
                   "from_gov": anomaly.get("governorate", "Tunis"),
                   "qty": anomaly.get("qty", 3000)},
        "step_count": 0,
        "errors": [],
    }


def mcp_context(state: AgentState) -> dict:
    """Ask the national stock (direct call to the MCP tool function)."""
    from mcp_server.tunisovereign_mcp import query_national_stock
    return {"stock_info": query_national_stock(state["intent"]["gtin"])}


def ml_verify(state: AgentState) -> dict:
    """Confirm the anomaly (MOCK: will call B's ColdChain skill later)."""
    return {"anomaly": {**state.get("anomaly", {}), "verified": True}}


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
    """Escalate to a human auditor (too many replans, or the human refused)."""
    reason = ("Auditor refused the transfer" if state.get("policy_ok")
              else "Escalated to auditor after max replans")
    return {"errors": state.get("errors", []) + [reason]}


def zk_prover(state: AgentState) -> dict:
    """Create the commitment (MOCK: will call D's ZK skill later)."""
    return {"commitment": "0x" + uuid.uuid4().hex.ljust(64, "0")}


def web3_execute(state: AgentState) -> dict:
    """Anchor on-chain (MOCK: will call D's anchor_commitment later)."""
    return {"tx_hash": "0x" + uuid.uuid4().hex.ljust(64, "0")}


def record(state: AgentState) -> dict:
    """Save the finished run in AgentLoopExecution (never crashes the agent)."""
    save_execution(state)
    return {}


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
    for name, fn in [("intake", intake), ("mcp_context", mcp_context),
                     ("ml_verify", ml_verify), ("planner", planner),
                     ("policy_gate", policy_gate), ("replan", replan),
                     ("human_approval", human_approval), ("alert_auditor", alert_auditor),
                     ("zk_prover", zk_prover), ("web3_execute", web3_execute),
                     ("record", record)]:
        builder.add_node(name, traced(name, fn))

    builder.add_edge(START, "intake")
    builder.add_edge("intake", "mcp_context")
    builder.add_edge("mcp_context", "ml_verify")
    builder.add_edge("ml_verify", "planner")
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


def run_agent(trigger_source: str, payload: dict) -> str:
    """Entry point used by the other members. Returns the thread_id.

    A CRITICAL anomaly pauses at human_approval; call resume_agent() to continue."""
    thread_id = payload.get("thread_id") or f"thread-{uuid.uuid4().hex[:8]}"
    with ExitStack() as stack:
        graph = build_graph(_open_checkpointer(stack))
        graph.invoke({"thread_id": thread_id, "trigger_source": trigger_source,
                      "anomaly": payload},
                     config={"configurable": {"thread_id": thread_id}})
    return thread_id


def resume_agent(thread_id: str, approved: bool) -> dict:
    """Resume a paused thread with the auditor's decision."""
    with ExitStack() as stack:
        graph = build_graph(_open_checkpointer(stack))
        return graph.invoke(Command(resume={"approved": approved}),
                            config={"configurable": {"thread_id": thread_id}})


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    graph = build_graph()
    cfg = {"configurable": {"thread_id": "demo-1"}}
    result = graph.invoke({"thread_id": "demo-1", "trigger_source": "ANOMALY",
                           "anomaly": {"qty": 9000}}, config=cfg)
    print("policy_ok:", result["policy_ok"], "| replans:", result["step_count"])
    print("plan:", result.get("plan"))
    print("tx_hash:", result.get("tx_hash"))
    print("trace:", result.get("trace"))