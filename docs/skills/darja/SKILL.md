# DarjaIntentParserSkill

File: `skills/darja_intent_parser.py` - Owner: member C - Tests: `tests/test_darja_skill.py`,
`tests/test_darja_graph.py`, `backend/tests/test_integration_features.py`

## When to use
When a pharmacist sends a free-text command (Darja in Latin letters, or French) through
`POST /api/v1/darja-intent/` (dashboard console, or Telegram through n8n). The agent calls it in
the `understand_command` node, which only runs for text commands.

## Input
`run({"text": str})` - constructor: `DarjaIntentParserSkill(use_llm=True, llm=None)`
(`llm` is injectable so the tests never call the network; `DARJA_USE_LLM=false` in `.env`
forces the keyword parser).

## Output
{
  "ok": true,
  "skill": "DarjaIntentParserSkill",
  "source": "llm" | "keywords",
  "intent": {"action": "VERIFY_LOT" | "CHECK_STOCK" | "REBALANCE" | "COLD_CHAIN" | "UNKNOWN",
             "gtin": str | null, "lot_number": str | null,
             "governorate": str | null, "quantity": int | null}
}

## Behaviour
1. LLM first (Groq or Ollama, see `agent/llm.py`), French system prompt, JSON answer validated
   by the Pydantic model `DarjaIntent` (anything outside the schema is rejected).
2. On any failure (network, invalid JSON, schema): deterministic keyword + regex fallback
   (`nheb nverifi` -> VERIFY_LOT, `kadech / stock` -> CHECK_STOCK, `nba3ath / transfert` ->
   REBALANCE, `skhana / froid` -> COLD_CHAIN; GTIN 8/12/13/14 digits, `lot XXX`, `200 boites`).

## In the agent
- The lot named is looked up in MedicineBatch (`agent/integrations.resolve_lot`).
- VERIFY_LOT: GS1 skill from the governorate of the node -> ANSWERED (valid) or ESCALATED
  (WRONG_GOVERNORATE = possible diversion).
- CHECK_STOCK: MCP `query_national_stock` -> ANSWERED.
- REBALANCE on a known lot: full loop (planner, policy gate, ZK, on-chain) -> ANCHORED.
- Unknown lot or unclear command: ANSWERED with an explanation, never a transfer.

## Examples
| Command | Result |
|---|---|
| `nheb nverifi lot LOT-INS-2026S` (node SFA-HOP-01) | ANSWERED, GS1 valid + national stock |
| `nheb nverifi lot LOT-INS-2026S` (node TUN-HOP-01) | ESCALATED, WRONG_GOVERNORATE |
| `kadech stock mta3 6199010000118` | ANSWERED, stock per governorate |
| `nba3ath 200 boites mel lot LOT-INS-2026S` | ANCHORED, real tx_hash |
