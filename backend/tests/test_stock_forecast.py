from datetime import date, datetime, timedelta, timezone

import pytest
from django.contrib.auth import get_user_model

from tunisovereign_core.models import (
    AnomalyAndForecastEvent,
    CustodyTransfer,
    MedicalFacility,
    MedicineBatch,
    PharmacyNode,
)
from tunisovereign_core.stock_forecast import days_of_cover, daily_outflow, moving_average, run_stock_forecast

NOW = datetime(2026, 12, 5, 12, 0, tzinfo=timezone.utc)


# ---------- pure functions ----------
def test_daily_outflow_buckets_by_age_oldest_first():
    transfers = [(NOW - timedelta(hours=2), 10), (NOW - timedelta(days=1, hours=1), 5),
                 (NOW - timedelta(days=6, hours=23), 7)]
    assert daily_outflow(transfers, NOW, window_days=7) == [7, 0, 0, 0, 0, 5, 10]


def test_daily_outflow_ignores_transfers_outside_the_window():
    assert daily_outflow([(NOW - timedelta(days=8), 99), (NOW + timedelta(hours=1), 99)], NOW) == [0] * 7


def test_moving_average_and_days_of_cover():
    assert moving_average([10, 10, 10, 10, 10, 10, 10]) == 10
    assert days_of_cover(30, [10] * 7) == 3.0
    assert days_of_cover(30, [0] * 7) is None            # no outflow: nothing to forecast


# ---------- database ----------
@pytest.fixture
def world(db):
    owner = get_user_model().objects.create_user(username="owner", password="Demo1234!")
    facility = MedicalFacility.objects.create(
        name="Hop Sfax", facility_type="HOSPITAL", governorate="Sfax", stock_quota_limit=1000)
    other = MedicalFacility.objects.create(
        name="Hop Tunis", facility_type="HOSPITAL", governorate="Tunis", stock_quota_limit=1000)
    node = PharmacyNode.objects.create(facility=facility, owner=owner, node_code="S-1")
    batch = MedicineBatch.objects.create(
        gtin="6199010000118", lot_number="LOT-X", expiry_date=date.today() + timedelta(days=60),
        assigned_governorate="Sfax", quantity=20, current_facility=facility)
    return facility, other, node, batch


def transfer(batch, src, dst, quantity, age_days, status="COMPLETED"):
    t = CustodyTransfer.objects.create(batch=batch, from_facility=src, to_facility=dst,
                                       quantity=quantity, status=status)
    CustodyTransfer.objects.filter(pk=t.pk).update(timestamp=datetime.now(timezone.utc) - timedelta(days=age_days, hours=1))
    return t


def test_low_stock_creates_a_medium_forecast_event(world):
    facility, other, node, batch = world       # stock 20, outflow 70 in 7 days = 10/day -> 2 days
    for age in (0, 1, 2, 3, 4, 5, 6):
        transfer(batch, facility, other, 10, age)
    created = run_stock_forecast()
    assert len(created) == 1 and created[0]["cover_days"] == 2.0
    event = AnomalyAndForecastEvent.objects.get(anomaly_type="STOCKOUT_FORECAST")
    assert event.node == node and event.severity == "MEDIUM"
    assert event.isolation_forest_score == 0.0 and event.forecasted_deficit_24h == 0.0


def test_deficit_24h_is_the_missing_units_when_stock_is_below_one_day(world):
    facility, other, node, batch = world       # stock 20, outflow 7 x 30 = 30/day
    for age in range(7):
        transfer(batch, facility, other, 30, age)
    run_stock_forecast()
    assert AnomalyAndForecastEvent.objects.get().forecasted_deficit_24h == 10.0


def test_enough_stock_creates_nothing(world):
    facility, other, node, batch = world
    MedicineBatch.objects.filter(pk=batch.pk).update(quantity=500)
    for age in range(7):
        transfer(batch, facility, other, 10, age)  # 10/day, 500 in stock = 50 days
    assert run_stock_forecast() == []


def test_pending_rejected_and_old_transfers_are_not_demand(world):
    facility, other, node, batch = world
    transfer(batch, facility, other, 100, 0, status="PENDING")
    transfer(batch, facility, other, 100, 0, status="REJECTED")
    transfer(batch, facility, other, 100, 10)              # outside the 7 day window
    transfer(batch, other, facility, 100, 0)               # incoming, not outgoing
    assert run_stock_forecast() == []


def test_running_twice_does_not_duplicate_the_event(world):
    facility, other, node, batch = world
    for age in range(7):
        transfer(batch, facility, other, 10, age)
    run_stock_forecast()
    assert run_stock_forecast() == []
    assert AnomalyAndForecastEvent.objects.count() == 1


def test_facility_without_node_is_skipped(world):
    facility, other, node, batch = world
    for age in range(7):
        transfer(batch, other, facility, 10, age)
    MedicineBatch.objects.create(
        gtin="6199010000286", lot_number="LOT-Y", expiry_date=date.today() + timedelta(days=60),
        assigned_governorate="Tunis", quantity=5, current_facility=other)   # Tunis has stock but no node
    assert run_stock_forecast() == []
