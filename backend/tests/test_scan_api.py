from datetime import date, timedelta

import pytest
from rest_framework.test import APIClient

from tunisovereign_core.models import (
    MedicalFacility, MedicineBatch, PharmacyNode, StakeholderUser, TelemetryReading,
)

GTIN = "4006381333931"  # EAN-13 valide


@pytest.fixture
def setup(db):
    user = StakeholderUser.objects.create_user(
        username="ph_sfax", password="x", role="PHARMACIST", governorate="Sfax"
    )
    fac_sfax = MedicalFacility.objects.create(
        name="Hôpital Sfax", facility_type="HOSPITAL", governorate="Sfax", stock_quota_limit=100
    )
    fac_tunis = MedicalFacility.objects.create(
        name="Hôpital Tunis", facility_type="HOSPITAL", governorate="Tunis", stock_quota_limit=100
    )
    PharmacyNode.objects.create(facility=fac_sfax, owner=user, node_code="T-SFA")
    PharmacyNode.objects.create(facility=fac_tunis, owner=user, node_code="T-TUN")
    MedicineBatch.objects.create(
        gtin=GTIN, lot_number="L1", expiry_date=date.today() + timedelta(days=30),
        assigned_governorate="Sfax", quantity=10, current_facility=fac_sfax,
    )
    client = APIClient()
    client.force_authenticate(user=user)
    return client, user


def test_scan_requires_auth(db):
    r = APIClient().post("/api/v1/scan/", {}, format="json")
    assert r.status_code == 401


def test_scan_missing_fields(setup):
    client, _ = setup
    r = client.post("/api/v1/scan/", {"gtin": GTIN}, format="json")
    assert r.status_code == 400


def test_scan_unknown_node(setup):
    client, _ = setup
    r = client.post("/api/v1/scan/", {"gtin": GTIN, "lot_number": "L1", "node_code": "NOPE"}, format="json")
    assert r.status_code == 404


def test_scan_other_governorate_forbidden(setup):
    client, _ = setup
    r = client.post("/api/v1/scan/", {"gtin": GTIN, "lot_number": "L1", "node_code": "T-TUN"}, format="json")
    assert r.status_code == 403


def test_scan_valid_creates_reading(setup):
    client, _ = setup
    r = client.post("/api/v1/scan/", {"gtin": GTIN, "lot_number": "L1", "node_code": "T-SFA"}, format="json")
    assert r.status_code == 200
    assert r.json()["valid"] is True
    reading = TelemetryReading.objects.get()
    assert reading.metric_type == "SCAN"
    assert reading.value == 1.0
    assert reading.ingestion_protocol == "REST"


def test_scan_unknown_lot_is_invalid(setup):
    client, _ = setup
    r = client.post("/api/v1/scan/", {"gtin": GTIN, "lot_number": "ZZZ", "node_code": "T-SFA"}, format="json")
    assert r.status_code == 200
    assert r.json()["valid"] is False
    assert "UNKNOWN_LOT" in r.json()["reasons"]