# Contrats d'interface (figes au J0, a jour a la remise)

Chaque membre peut travailler seul tant que ces signatures ne changent pas.

| Contrat | Signature / format | Fichier | Membre |
|---|---|---|---|
| Modeles | `StakeholderUser, MedicalFacility, PharmacyNode, MedicineBatch, CustodyTransfer, TelemetryReading, AnomalyAndForecastEvent, AgentLoopExecution, OnChainZKReceipt, ExternalWeatherContext` (UML : `docs/uml_class.png`) | `backend/tunisovereign_core/models.py` | A |
| Roles JWT | `PHARMACIST, REGIONAL_AUDITOR, NATIONAL_ADMIN, AGENT_SERVICE` ; claims `role, governorate, wallet_address, preferred_dialect` | `api_rest.py` | A |
| Fichier .proto | `TelemetryIngestService { StreamTelemetry(stream TelemetryPacket) -> IngestAck ; TriggerUrgentAudit(AuditRequest) -> AuditResponse }` | `protos/tunisovereign.proto` | B |
| Signature HMAC | `HMAC-SHA256(GRPC_HMAC_SECRET, "node|gov|metric|value:.2f|iso_ts|gtin|lot")` | `simulator/simulator.py`, `grpc_service/server.py` | B |
| TelemetryReading | `metric_type` = `TEMP` (degres C) ou `SCAN` (scan GS1, `value` 1.0 valide / 0.0 rejete, verdict dans `scan_payload`) | `models.py` | A + B |
| Evenement d'anomalie | `AnomalyAndForecastEvent.objects.create(...)` (jamais bulk_create : le post_save declenche temps reel, n8n et agent). Payload agent : `thread_id, anomaly_id, node_code, governorate, anomaly_type, severity, score` + lot(s) | `detection_service.py`, `agent_trigger.py` | B + C |
| Entree de l'agent | `run_agent(trigger_source, payload) -> {thread_id, status, intent, final_explanation, skills_trace, tx_hash, errors}` ; `resume_agent(thread_id, approved)` ; status `PAUSED, ANCHORED, ANSWERED, NO_ACTION, ESCALATED, FAILED` | `agent/graph.py` | C |
| API des Skills | `BaseAgentSkill.run(data: dict) -> dict` (+ `safe_run`) | `skills/base.py` | C |
| Blockchain | `anchor_commitment(commitment, governorate, thread_id, units, max_units) -> {tx_hash, block, network, contract}` ; `get_settlement(commitment)` ; leve `AnchorRejected` | `chain/client.py` | D |
| Commitment | `C = SHA-256(batch_id|lot_number|from|to|quantity || sel 32 octets)` ; seul C va on-chain | `skills/zk_custody_prover.py` | D |
| Recu | `record_receipt(execution, zk=, chain=, transfer=, governorate=)` puis `verify_receipt(receipt)` | `chain_integration.py` | D |
| Webhook sortant | `POST N8N_WEBHOOK_URL {payload: "<json>", signature: HMAC-SHA256(WEBHOOK_SHARED_SECRET, payload)}` ; evenements `anomaly.critical`, `receipt.anchored` | `n8n_notify.py`, `alerts_n8n.py` | D |
| Webhooks entrants | `POST /api/v1/external-weather/` (en-tete `X-Webhook-Secret`) ; `POST /api/v1/darja-intent/` (JWT pharmacien) | `api_weather.py`, `api_rest.py` | D |
| Comptes de test | `pharmacist_tunis, pharmacist_sfax, auditor_pct, admin_national, agent_service` / `Demo1234!` | `seed_data.py` | A |
