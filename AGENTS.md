# AGENTS.md - PharmaSovereign-TN agent

Short entry point for any AI agent or developer working on the LangGraph agent.
Details of each Skill are in `docs/skills/<name>/SKILL.md` (read them only when needed).

## Mission
Reacts to a cold-chain excursion or a diversion, verifies the scan or the fridge readings,
checks the national stock via MCP, plans an emergency transfer, then anchors a salted
commitment on-chain.

## Entry points (agent/graph.py)
- `run_agent(trigger_source, payload) -> dict`: never raises. Returns
  `{thread_id, status, intent, final_explanation, skills_trace, tx_hash, errors}`.
  status: PAUSED, ANCHORED, ANSWERED, NO_ACTION, ESCALATED or FAILED.
  Blocking (LLM call): call it from a thread.
- `resume_agent(thread_id, approved) -> dict`: resumes a PAUSED thread (CRITICAL anomaly).
- Payload: thread_id, node_code, governorate, anomaly_type (THERMAL_EXCURSION or DIVERSION),
  severity, score. DIVERSION: governorate = where the box was scanned; adds gtin, lot_number,
  batch_id, quantity. THERMAL_EXCURSION: `batches` = lots stored in the node's facility
  (closest expiry first); a lot at the first level (gtin, lot_number, batch_id, quantity)
  wins over `batches`. One run moves one lot.

## Graph
START -> understand_command (text commands only: Darja skill) -> intake
START -> intake (anomaly events)
intake -> mcp_context -> ml_verify -> planner (LLM) -> policy_gate
- policy_gate OK -> human_approval -> zk_prover -> web3_execute -> record -> END
- policy_gate refused -> replan -> planner (max 3 loops, MAX_REPLANS) -> alert_auditor -> record
- intake: picks the lot to move; a rejected GS1 scan goes straight to alert_auditor, nothing
  is planned (GS1 is for scan events only, never for THERMAL_EXCURSION)
- ml_verify (THERMAL_EXCURSION only): the ColdChain skill reads the last 4 hours of readings.
  OK = nothing to fix, straight to record (status NO_ACTION). WARNING/CRITICAL can only raise
  the severity. ok false = "not verified": the severity is kept, never treated as OK.
- human_approval: only CRITICAL anomalies pause (interrupt); the state is saved in PostgreSQL
- Darja questions (VERIFY_LOT, CHECK_STOCK, unknown lot): ml_verify -> record, status ANSWERED,
  nothing is moved. Only REBALANCE on a lot found in the database runs the full loop.
- Diagram: `docs/agent_graph.png` (generated from build_graph())

## Rules
- The LLM proposes, the deterministic policy_gate decides. Never trust an LLM quantity.
- Every external component fails safe: no scan check = rejected, no commitment = nothing
  anchored, blockchain down = no tx_hash (never invented), LLM down = deterministic plan,
  cold chain skill down = excursion not verified (severity kept).
- The salt of a commitment never goes on-chain and never into public_inputs_json
  (only into OnChainZKReceipt.salt_hex). The receipt is created by record_receipt (member D).
- Django is accessed by direct import with `.objects.create` (never bulk_create:
  real-time alerts rely on post_save). Do not call django.setup() when Django already runs.
- No secrets in code. Settings come from environment variables:
  GROQ_API_KEY, GROQ_MODEL, POSTGRES_*, WEB3_RPC_URL, CONTRACT_ADDRESS, AGENT_PRIVATE_KEY,
  MCP_DATA_SOURCE (mock | db), LLM_PROVIDER (groq | ollama), DARJA_USE_LLM.

## Components
- State: `agent/state.py` - LLM planner: `agent/llm.py` (ReAct over the MCP tools, Groq)
- Adapters to the other members' code: `agent/integrations.py`
- Persistence: `agent/recorder.py` (AgentLoopExecution then the receipt),
  `agent/checkpoint.py` (PostgresSaver)
- MCP server: `mcp_server/tunisovereign_mcp.py` (2 resources, 2 tools, 1 prompt), data in
  `mcp_server/inventory.py`

## Skills
- DarjaIntentParserSkill: `docs/skills/darja/SKILL.md`
- GS1BarcodeAndLotVerifierSkill: `docs/skills/gs1/SKILL.md`
- ZKBatchCustodyProverSkill: `docs/skills/zk/SKILL.md`
- ColdChainThermalDriftSkill: `docs/skills/coldchain/SKILL.md`

## Tests
- `python -m pytest tests -q` from the repository root (no network, no database)
- `cd backend && python -m pytest tests -v` (tests that need the database)