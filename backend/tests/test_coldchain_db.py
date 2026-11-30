"""ColdChainThermalDriftSkill branchée sur la base : load_recent_readings + run."""
from datetime import timedelta, datetime, timezone

import pytest
from django.contrib.auth import get_user_model

from skills.coldchain_thermal_drift import ColdChainThermalDriftSkill, load_recent_readings
from tunisovereign_core.models import MedicalFacility, PharmacyNode, TelemetryReading

START = datetime(2026, 12, 1, tzinfo=timezone.utc)


@pytest.fixture
def node(db):
    owner = get_user_model().objects.create_user(username="owner", password="Demo1234!")
    facility = MedicalFacility.objects.create(
        name="Hop Sfax", facility_type="HOSPITAL", governorate="Sfax", stock_quota_limit=1000)
    return PharmacyNode.objects.create(facility=facility, owner=owner, node_code="S-1")


def add_readings(node, n=60, hot=range(30, 40)):
    """n lectures de 5 min à 5 °C ; celles de l'intervalle `hot` sont à 9.5 °C."""
    TelemetryReading.objects.bulk_create([
        TelemetryReading(node=node, timestamp=START + timedelta(minutes=5 * i), metric_type="TEMP",
                         value=9.5 if i in hot else 5.0, ingestion_protocol="gRPC")
        for i in range(n)])


def test_skill_reads_the_last_readings_of_a_node(node):
    add_readings(node)                                   # readings 30..39 = 45 min at 9.5 C
    readings = load_recent_readings("S-1", count=60)
    assert len(readings) == 60
    assert readings[0]["timestamp"] < readings[-1]["timestamp"]      # oldest first
    result = ColdChainThermalDriftSkill().run({"readings": readings, "node_code": "S-1"})
    assert result["status"] == "CRITICAL" and result["excursion_minutes"] == 45.0
    assert load_recent_readings("S-1", count=10)[-1]["timestamp"] == readings[-1]["timestamp"]


def test_unknown_node_gives_not_enough_readings(db):
    result = ColdChainThermalDriftSkill().run({"readings": load_recent_readings("NOPE")})
    assert result == {"ok": False, "reasons": ["NOT_ENOUGH_READINGS"]}
