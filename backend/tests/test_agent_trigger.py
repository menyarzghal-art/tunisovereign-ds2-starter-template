from datetime import date, timedelta
from unittest.mock import Mock

import pytest
from django.contrib.auth import get_user_model

from tunisovereign_core import agent_trigger
from tunisovereign_core.models import (
    AgentLoopExecution,
    AnomalyAndForecastEvent,
    MedicalFacility,
    MedicineBatch,
    PharmacyNode,
)


class SyncExecutor:
    """Runs the submitted job immediately, so the test is deterministic."""
    def submit(self, fn, *args, **kwargs):
        fn(*args, **kwargs)


@pytest.fixture
def agent(monkeypatch):
    """Autorun ON, run_agent mocked, jobs run synchronously, connections left alone
    (close_old_connections would break the test transaction)."""
    monkeypatch.setenv("AGENT_AUTORUN", "true")
    mock = Mock(return_value="anomaly-thread")
    monkeypatch.setattr(agent_trigger, "call_agent", mock)
    monkeypatch.setattr(agent_trigger, "_executor", SyncExecutor())
    monkeypatch.setattr(agent_trigger, "close_old_connections", lambda: None)
    return mock


@pytest.fixture
def world(db):
    owner = get_user_model().objects.create_user(username="owner", password="Demo1234!")
    facility = MedicalFacility.objects.create(
        name="Hop Sfax", facility_type="HOSPITAL", governorate="Sfax", stock_quota_limit=1000)
    node = PharmacyNode.objects.create(facility=facility, owner=owner, node_code="S-1")
    batch = MedicineBatch.objects.create(
        gtin="6199010000118", lot_number="LOT-X", expiry_date=date.today() + timedelta(days=60),
        assigned_governorate="Tunis", quantity=100, current_facility=facility)
    return node, batch


def make_event(node, severity="CRITICAL", anomaly_type="THERMAL_EXCURSION", batch=None):
    return AnomalyAndForecastEvent.objects.create(
        node=node, batch=batch, anomaly_type=anomaly_type, severity=severity,
        isolation_forest_score=-0.7)


def test_critical_event_triggers_one_agent_run(agent, world, django_capture_on_commit_callbacks):
    node, _ = world
    with django_capture_on_commit_callbacks(execute=True):
        event = make_event(node)
    agent.assert_called_once()
    trigger_source, payload = agent.call_args.args
    assert trigger_source == "ANOMALY"
    assert payload["thread_id"] == f"anomaly-{event.id}"
    assert payload["node_code"] == "S-1" and payload["governorate"] == "Sfax"
    assert payload["anomaly_type"] == "THERMAL_EXCURSION" and payload["severity"] == "CRITICAL"
    assert payload["anomaly_id"] == event.id and payload["score"] == -0.7


def test_medium_event_triggers_no_agent_run(agent, world, django_capture_on_commit_callbacks):
    node, _ = world
    with django_capture_on_commit_callbacks(execute=True):
        make_event(node, severity="MEDIUM")
    agent.assert_not_called()


def test_resaving_the_same_event_triggers_nothing(agent, world, django_capture_on_commit_callbacks):
    node, _ = world
    with django_capture_on_commit_callbacks(execute=True):
        event = make_event(node)
    agent.reset_mock()
    with django_capture_on_commit_callbacks(execute=True):
        event.isolation_forest_score = -0.9
        event.save()
    agent.assert_not_called()


def test_diversion_payload_has_lot_information(agent, world, django_capture_on_commit_callbacks):
    node, batch = world
    with django_capture_on_commit_callbacks(execute=True):
        make_event(node, anomaly_type="DIVERSION", batch=batch)
    payload = agent.call_args.args[1]
    assert payload["gtin"] == batch.gtin
    assert payload["lot_number"] == "LOT-X"
    assert payload["batch_id"] == str(batch.id)


def test_diversion_payload_has_the_lot_quantity_too(agent, world, django_capture_on_commit_callbacks):
    node, batch = world
    with django_capture_on_commit_callbacks(execute=True):
        make_event(node, anomaly_type="DIVERSION", batch=batch)
    assert agent.call_args.args[1]["quantity"] == 100


def test_thermal_payload_with_one_lot_has_gtin_and_quantity(agent, world, django_capture_on_commit_callbacks):
    node, batch = world
    with django_capture_on_commit_callbacks(execute=True):
        make_event(node)
    payload = agent.call_args.args[1]
    assert payload["gtin"] == "6199010000118" and payload["lot_number"] == "LOT-X"
    assert payload["quantity"] == 100 and payload["batch_id"] == str(batch.id)
    assert payload["batches"] == [{"gtin": "6199010000118", "lot_number": "LOT-X",
                                   "batch_id": str(batch.id), "quantity": 100}]


def test_thermal_payload_with_several_lots_does_not_guess(agent, world, django_capture_on_commit_callbacks):
    node, _ = world
    MedicineBatch.objects.create(
        gtin="6199010000286", lot_number="LOT-Y", expiry_date=date.today() + timedelta(days=30),
        assigned_governorate="Sfax", quantity=40, current_facility=node.facility)
    with django_capture_on_commit_callbacks(execute=True):
        make_event(node)
    payload = agent.call_args.args[1]
    assert [b["lot_number"] for b in payload["batches"]] == ["LOT-Y", "LOT-X"]   # soonest expiry first
    assert "gtin" not in payload and "quantity" not in payload


def test_thermal_payload_without_lot_has_no_lot_fields(agent, world, django_capture_on_commit_callbacks):
    node, batch = world
    batch.delete()
    with django_capture_on_commit_callbacks(execute=True):
        make_event(node)
    payload = agent.call_args.args[1]
    assert "gtin" not in payload and "batches" not in payload and "quantity" not in payload


def test_diversion_governorate_is_the_scanning_node_governorate(agent, world, django_capture_on_commit_callbacks):
    node, batch = world        # node in Sfax, lot assigned to Tunis, scanned in Sfax
    with django_capture_on_commit_callbacks(execute=True):
        make_event(node, anomaly_type="DIVERSION", batch=batch)
    assert agent.call_args.args[1]["governorate"] == "Sfax" != batch.assigned_governorate


def test_existing_agent_execution_is_skipped(agent, world, django_capture_on_commit_callbacks):
    node, _ = world
    with django_capture_on_commit_callbacks(execute=True):
        event = make_event(node)
    agent.reset_mock()
    AgentLoopExecution.objects.create(thread_id=f"anomaly-{event.id}", trigger_source="ANOMALY")
    agent_trigger._worker(f"anomaly-{event.id}", {})     # same thread_id again
    agent.assert_not_called()


def test_already_ran_is_false_for_an_unknown_thread(db):
    assert agent_trigger._already_ran("anomaly-does-not-exist") is False


def test_switch_off_means_no_agent_run(agent, world, monkeypatch, django_capture_on_commit_callbacks):
    monkeypatch.setenv("AGENT_AUTORUN", "false")
    node, _ = world
    with django_capture_on_commit_callbacks(execute=True):
        make_event(node)
    agent.assert_not_called()


def test_agent_failure_does_not_break_the_event(agent, world, django_capture_on_commit_callbacks):
    node, _ = world
    agent.side_effect = RuntimeError("LLM down")
    with django_capture_on_commit_callbacks(execute=True):
        event = make_event(node)                     # must not raise
    assert AnomalyAndForecastEvent.objects.filter(pk=event.pk).exists()


def test_event_created_from_inside_the_agent_does_not_retrigger(agent, world,
                                                                 django_capture_on_commit_callbacks):
    node, _ = world

    def agent_that_creates_an_event(trigger_source, payload):
        make_event(node)                             # would loop forever without the guard
        return "done"

    agent.side_effect = agent_that_creates_an_event
    with django_capture_on_commit_callbacks(execute=True):
        make_event(node)
    assert agent.call_count == 1                     # only the first event ran the agent
    assert AnomalyAndForecastEvent.objects.count() == 2
