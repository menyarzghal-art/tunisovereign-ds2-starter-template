from types import SimpleNamespace

import pytest
from asgiref.sync import async_to_sync
from channels.layers import get_channel_layer
from django.test import Client

from tunisovereign_core.models import (
    AgentLoopExecution, AnomalyAndForecastEvent, MedicalFacility,
    OnChainZKReceipt, PharmacyNode, StakeholderUser,
)
from tunisovereign_core.realtime import GROUP, visible_to


@pytest.fixture(autouse=True)
def memory_layer(settings):
    """Les tests n'ont pas besoin de Redis : couche mémoire."""
    settings.CHANNEL_LAYERS = {"default": {"BACKEND": "channels.layers.InMemoryChannelLayer"}}


def listen():
    layer = get_channel_layer()
    channel = async_to_sync(layer.new_channel)()
    async_to_sync(layer.group_add)(GROUP, channel)
    return layer, channel


def test_pharmacist_sees_only_own_governorate():
    ph = SimpleNamespace(role="PHARMACIST", governorate="Sfax")
    assert visible_to(ph, {"governorate": "Sfax"}) is True
    assert visible_to(ph, {"governorate": "Tunis"}) is False


def test_pharmacist_sees_global_events():
    ph = SimpleNamespace(role="PHARMACIST", governorate="Sfax")
    assert visible_to(ph, {"governorate": "ALL"}) is True
    assert visible_to(ph, {}) is True


def test_admin_sees_everything():
    admin = SimpleNamespace(role="NATIONAL_ADMIN", governorate="Tunis")
    assert visible_to(admin, {"governorate": "Sfax"}) is True


def test_anomaly_save_broadcasts(db):
    admin = StakeholderUser.objects.create_user(username="a", password="x", role="NATIONAL_ADMIN")
    fac = MedicalFacility.objects.create(
        name="H", facility_type="HOSPITAL", governorate="Sfax", stock_quota_limit=10)
    node = PharmacyNode.objects.create(facility=fac, owner=admin, node_code="N1")
    layer, channel = listen()
    AnomalyAndForecastEvent.objects.create(
        node=node, anomaly_type="THERMAL_EXCURSION", severity="CRITICAL", isolation_forest_score=-0.4)
    message = async_to_sync(layer.receive)(channel)
    event = message["event"]
    assert message["type"] == "alert.message"
    assert event["kind"] == "anomaly"
    assert event["node_code"] == "N1"
    assert event["governorate"] == "Sfax"


def test_receipt_save_broadcasts(db):
    execution = AgentLoopExecution.objects.create(thread_id="t1", trigger_source="test")
    layer, channel = listen()
    OnChainZKReceipt.objects.create(
        agent_execution=execution, zk_commitment_hash="0x" + "a" * 64, tx_hash="0x" + "b" * 64,
        block_number=5, public_inputs_json={"governorate": "Sfax"})
    event = async_to_sync(layer.receive)(channel)["event"]
    assert event["kind"] == "receipt"
    assert event["block_number"] == 5
    assert event["governorate"] == "Sfax"


def test_sse_requires_authentication(db):
    response = Client().get("/api/v1/stream/alerts/")
    assert response.status_code == 401