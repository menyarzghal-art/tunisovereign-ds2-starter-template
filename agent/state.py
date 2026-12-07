"""Shared state of the PharmaSovereign LangGraph agent."""
from typing import Any, TypedDict


class AgentState(TypedDict, total=False):
    thread_id: str              # stable id, used by the checkpointer
    trigger_source: str         # "ANOMALY", "DARJA_TEXT", "N8N_WEBHOOK"...
    transcript: str             # raw text/voice command from the pharmacist
    intent: dict[str, Any]      # parsed intent (action, gtin, lot...)
    anomaly: dict[str, Any]     # event from B (anomaly_type, severity, score, batch_id)
    stock_info: dict[str, Any]  # result of the MCP stock query
    plan: dict[str, Any]        # rebalancing plan
    policy_ok: bool             # result of the Policy_Gate
    commitment: str             # ZK commitment (0x...)
    tx_hash: str                # blockchain transaction hash
    errors: list[str]
    step_count: int             # counts replan loops (max 3)
    human_approved: bool        # decision of the human auditor (CRITICAL cases)
    tools_invoked: list[str]    # MCP tools called by the LLM (for AgentLoopExecution)
    trace: list[str]            # names of the graph steps executed, in order
    trace_details: dict[str, str]  # optional detail per step, shown next to the trace
    gs1: dict[str, Any]         # result of A's GS1 skill ({} = no scan to verify)
    cold_chain: dict[str, Any]  # result of B's ColdChain skill ({} = not applicable)
    zk_salt: str                # salt of the commitment: must stay off-chain
    zk_public: dict[str, Any]   # public inputs of the commitment (units, max_units)
    zk_transfer: dict[str, Any] # committed transfer details (needed to verify the receipt)
    chain: dict[str, Any]       # block, network and contract returned by the anchoring
    darja: dict[str, Any]       # result of C's DarjaIntentParserSkill (text commands only)