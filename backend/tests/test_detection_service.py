from datetime import date, datetime, timedelta, timezone

import numpy as np
import pytest
from django.contrib.auth import get_user_model

from tunisovereign_core.detection_service import run_detection
from tunisovereign_core.models import (
    AnomalyAndForecastEvent,
    MedicalFacility,
    MedicineBatch,
    PharmacyNode,
    TelemetryReading,
)

START = datetime(2026, 12, 1, tzinfo=timezone.utc)


@pytest.fixture
def world(db):
    """Four fridges in Sfax/Tunis/Jendouba/Tataouine and one lot assigned to Sfax."""
    owner = get_user_model().objects.create_user(username="owner", password="Demo1234!")
    nodes = {}
    for code, gov in (("T-1", "Tunis"), ("S-1", "Sfax"), ("J-1", "Jendouba"), ("TA-1", "Tataouine")):
        facility = MedicalFacility.objects.create(
            name=f"Hop {gov}", facility_type="HOSPITAL", governorate=gov, stock_quota_limit=1000)
        nodes[code] = PharmacyNode.objects.create(facility=facility, owner=owner, node_code=code)
    batch = MedicineBatch.objects.create(
        gtin="6199010000118", lot_number="LOT-X", expiry_date=date.today() + timedelta(days=60),
        assigned_governorate="Sfax", quantity=100, current_facility=nodes["S-1"].facility)
    return nodes, batch


def add_temperatures(nodes, hot_node=None, n=200):
    rng = np.random.default_rng(1)
    rows = []
    for code, node in nodes.items():
        for i in range(n):
            ts = START + timedelta(minutes=5 * i)
            hour = ts.hour + ts.minute / 60.0
            value = 5.0 + 1.2 * np.sin(2 * np.pi * (hour - 6) / 24.0) + rng.normal(0, 0.2)
            if code == hot_node and 80 <= i < 90:     # 45 min above 8.5 C
                value = 9.5
            rows.append(TelemetryReading(node=node, timestamp=ts, metric_type="TEMP",
                                         value=round(float(value), 2), ingestion_protocol="gRPC"))
    TelemetryReading.objects.bulk_create(rows)


def test_excursion_creates_one_critical_event(world):
    nodes, _ = world
    add_temperatures(nodes, hot_node="S-1")
    summary = run_detection()
    events = AnomalyAndForecastEvent.objects.filter(node=nodes["S-1"])
    assert summary["critical"] == 1
    assert [(e.anomaly_type, e.severity) for e in events] == [("THERMAL_EXCURSION", "CRITICAL")]
    assert events[0].isolation_forest_score < 0          # real IsolationForest score


def test_running_twice_does_not_duplicate_events(world):
    nodes, _ = world
    add_temperatures(nodes, hot_node="S-1")
    run_detection()
    again = run_detection()
    assert again == {"critical": 0, "medium": 0, "diversion": 0, "critical_event_ids": []}
    assert AnomalyAndForecastEvent.objects.count() == 1


def test_wrong_governorate_scan_creates_diversion_critical_with_batch(world):
    nodes, batch = world
    TelemetryReading.objects.create(
        node=nodes["TA-1"], timestamp=START, metric_type="SCAN", value=0.0, ingestion_protocol="gRPC",
        scan_payload={"gtin": batch.gtin, "lot_number": batch.lot_number, "valid": False,
                      "reasons": ["WRONG_GOVERNORATE"], "diversion_suspected": True,
                      "batch_id": str(batch.id)})
    summary = run_detection()
    event = AnomalyAndForecastEvent.objects.get()
    assert summary["diversion"] == 1
    assert (event.anomaly_type, event.severity) == ("DIVERSION", "CRITICAL")
    assert event.batch == batch and event.node == nodes["TA-1"]


def test_valid_scan_creates_no_event(world):
    nodes, batch = world
    TelemetryReading.objects.create(
        node=nodes["S-1"], timestamp=START, metric_type="SCAN", value=1.0, ingestion_protocol="gRPC",
        scan_payload={"gtin": batch.gtin, "lot_number": batch.lot_number, "valid": True,
                      "reasons": [], "diversion_suspected": False, "batch_id": str(batch.id)})
    run_detection()
    assert AnomalyAndForecastEvent.objects.count() == 0


def test_too_little_history_creates_no_thermal_event(world):
    nodes, _ = world
    add_temperatures(nodes, n=5)
    assert run_detection()["critical"] == 0


def test_events_are_created_with_the_orm_so_post_save_fires(world, monkeypatch):
    """A's dashboard alerts rely on post_save, which bulk_create would not trigger."""
    from django.db.models.signals import post_save
    nodes, _ = world
    seen = []
    receiver = lambda sender, instance, created, **kw: seen.append(instance.severity)  # noqa: E731
    post_save.connect(receiver, sender=AnomalyAndForecastEvent, weak=False)
    try:
        add_temperatures(nodes, hot_node="S-1")
        run_detection()
    finally:
        post_save.disconnect(receiver, sender=AnomalyAndForecastEvent)
    assert seen == ["CRITICAL"]


def test_summary_lists_the_ids_of_new_critical_events(world):
    nodes, _ = world
    add_temperatures(nodes, hot_node="S-1")
    summary = run_detection()
    ids = set(AnomalyAndForecastEvent.objects.filter(severity="CRITICAL").values_list("id", flat=True))
    assert summary["critical"] == 1 and set(summary["critical_event_ids"]) == ids
    assert run_detection()["critical_event_ids"] == []          # nothing new the second time


def test_summary_ids_include_diversion_events(world):
    nodes, batch = world
    add_temperatures(nodes)
    TelemetryReading.objects.create(
        node=nodes["TA-1"], timestamp=START, metric_type="SCAN", value=0.0, ingestion_protocol="gRPC",
        scan_payload={"diversion_suspected": True, "batch_id": str(batch.id)})
    summary = run_detection()
    diversion = AnomalyAndForecastEvent.objects.get(anomaly_type="DIVERSION")
    assert summary["diversion"] == 1 and diversion.id in summary["critical_event_ids"]
