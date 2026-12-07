"""Features added during the final integration: Darja command through REST with the real GS1
skill, django-filter, n8n receipt webhook, gRPC TriggerUrgentAudit."""
from datetime import date, timedelta
from unittest import mock

import pytest
from langgraph.checkpoint.memory import MemorySaver
from rest_framework.test import APIClient

from agent import graph as graph_module
from tunisovereign_core import alerts_n8n
from tunisovereign_core.models import (
    AgentLoopExecution, AnomalyAndForecastEvent, MedicalFacility, MedicineBatch,
    OnChainZKReceipt, PharmacyNode, StakeholderUser, TelemetryReading,
)

GTIN = "4006381333931"  # EAN-13 valide


@pytest.fixture
def world(db, monkeypatch):
    monkeypatch.setattr(graph_module, "_open_checkpointer", lambda stack: MemorySaver())
    ph = StakeholderUser.objects.create_user(username="ph", password="x", role="PHARMACIST",
                                             governorate="Sfax")
    auditor = StakeholderUser.objects.create_user(username="aud", password="x",
                                                  role="REGIONAL_AUDITOR", governorate="Tunis")
    sfax = MedicalFacility.objects.create(name="H Sfax", facility_type="HOSPITAL",
                                          governorate="Sfax", stock_quota_limit=100)
    tata = MedicalFacility.objects.create(name="H Tataouine", facility_type="HOSPITAL",
                                          governorate="Tataouine", stock_quota_limit=100)
    n_sfax = PharmacyNode.objects.create(facility=sfax, owner=ph, node_code="N-SFA")
    n_tata = PharmacyNode.objects.create(facility=tata, owner=auditor, node_code="N-TAT")
    MedicineBatch.objects.create(gtin=GTIN, lot_number="LOT-X1", assigned_governorate="Sfax",
                                 expiry_date=date.today() + timedelta(days=90), quantity=50,
                                 current_facility=sfax)
    return {"ph": ph, "auditor": auditor, "n_sfax": n_sfax, "n_tata": n_tata}


def client_for(user):
    c = APIClient()
    c.force_authenticate(user=user)
    return c


def test_darja_verify_lot_with_real_gs1_skill_is_answered(world):
    r = client_for(world["ph"]).post("/api/v1/darja-intent/", {
        "darja_input": "nheb nverifi lot LOT-X1", "node_code": "N-SFA"}, format="json")
    assert r.status_code == 200
    out = r.json()
    assert out["status"] == "ANSWERED", out
    assert out["skills_trace"][0]["name"] == "understand_command"
    execution = AgentLoopExecution.objects.get(thread_id=out["thread_id"])
    assert execution.darja_transcript == "nheb nverifi lot LOT-X1"
    assert execution.parsed_intent_json["darja"]["action"] == "VERIFY_LOT"


def test_darja_verify_lot_from_wrong_governorate_is_escalated(world):
    r = client_for(world["auditor"]).post("/api/v1/darja-intent/", {
        "darja_input": "nheb nverifi lot LOT-X1", "node_code": "N-TAT"}, format="json")
    out = r.json()
    assert out["status"] == "ESCALATED"
    assert any("WRONG_GOVERNORATE" in e for e in out["errors"])


def test_darja_unknown_node_is_404(world):
    r = client_for(world["ph"]).post("/api/v1/darja-intent/", {
        "darja_input": "nheb nverifi lot LOT-X1", "node_code": "NOPE"}, format="json")
    assert r.status_code == 404


def test_django_filter_on_telemetry(world):
    from django.utils import timezone
    for node, metric in ((world["n_sfax"], "TEMP"), (world["n_sfax"], "SCAN"),
                         (world["n_tata"], "TEMP")):
        TelemetryReading.objects.create(node=node, timestamp=timezone.now(),
                                        metric_type=metric, value=5.0)
    c = client_for(world["auditor"])
    r = c.get("/api/v1/telemetry/", {"node": world["n_sfax"].id, "metric_type": "TEMP"})
    assert r.status_code == 200 and r.json()["count"] == 1
    r = c.get("/api/v1/anomalies/", {"severity": "BAD"})
    assert r.status_code == 400                     # invalid choice rejected by the filter


def test_anchored_receipt_is_sent_to_n8n(world, monkeypatch, django_capture_on_commit_callbacks):
    sent = []
    monkeypatch.setattr(alerts_n8n, "send_event", lambda event, data: sent.append((event, data)))
    execution = AgentLoopExecution.objects.create(thread_id="t-r", trigger_source="ANOMALY")
    with django_capture_on_commit_callbacks(execute=True):
        OnChainZKReceipt.objects.create(
            agent_execution=execution, zk_commitment_hash="0x" + "ab" * 32, salt_hex="cd" * 32,
            public_inputs_json={"units": 10, "max_units": 50, "governorate": "Tunis",
                                "transfer": {"lot_number": "LOT-X1"}},
            tx_hash="0x" + "12" * 32, block_number=3)
    assert sent and sent[0][0] == "receipt.anchored"
    data = sent[0][1]
    assert data["tx_hash"] == "0x" + "12" * 32 and data["lot_number"] == "LOT-X1"
    assert "salt" not in str(data) and "cd" * 32 not in str(data)   # the salt never leaves the DB


def test_grpc_trigger_urgent_audit_runs_the_agent(world, monkeypatch):
    import grpc_service.server as server
    # close_old_connections() would close the test transaction's connection
    monkeypatch.setattr(server, "close_old_connections", lambda: None)
    AnomalyAndForecastEvent.objects.create(node=world["n_sfax"], anomaly_type="THERMAL_EXCURSION",
                                           severity="MEDIUM", isolation_forest_score=-0.3)
    fake = {"status": "NO_ACTION", "thread_id": "audit-x", "tx_hash": None}
    with mock.patch.object(server.agent_trigger, "call_agent", return_value=fake) as call:
        resp = server.TelemetryIngestServicer().TriggerUrgentAudit(
            server.pb2.AuditRequest(node_code="N-SFA", reason="test"), mock.Mock())
    assert call.call_args[0][0] == "GRPC_URGENT_AUDIT"
    assert call.call_args[0][1]["node_code"] == "N-SFA"
    assert resp.status.startswith("NO_ACTION") and resp.tx_hash == ""
