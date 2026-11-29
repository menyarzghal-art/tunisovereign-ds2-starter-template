from datetime import date, timedelta

import pytest
from asgiref.sync import async_to_sync

from tunisovereign_core.models import (
    AnomalyAndForecastEvent, CustodyTransfer, MedicalFacility, MedicineBatch,
    PharmacyNode, StakeholderUser,
)
from tunisovereign_core.schema_graphql import make_loaders, schema


def run(query, user=None, variables=None):
    async def _run():
        ctx = {"user": user, "loaders": make_loaders()}
        return await schema.execute(query, variable_values=variables, context_value=ctx)

    return async_to_sync(_run)()


@pytest.fixture
def world(db):
    admin = StakeholderUser.objects.create_user(
        username="adm", password="x", role="NATIONAL_ADMIN", governorate="Tunis")
    pharma = StakeholderUser.objects.create_user(
        username="ph", password="x", role="PHARMACIST", governorate="Sfax")
    facilities = []
    for gov in ("Tunis", "Sfax", "Jendouba"):
        f = MedicalFacility.objects.create(
            name=f"Hôpital {gov}", facility_type="HOSPITAL", governorate=gov, stock_quota_limit=100)
        facilities.append(f)
        for i in range(2):  # 2 noeuds par établissement
            n = PharmacyNode.objects.create(facility=f, owner=admin, node_code=f"{gov[:3]}-{i}")
            for _ in range(2):  # 2 anomalies par noeud
                AnomalyAndForecastEvent.objects.create(
                    node=n, anomaly_type="THERMAL_EXCURSION", severity="CRITICAL",
                    isolation_forest_score=-0.3)
    return admin, pharma, facilities


NESTED = "{ facilities { name nodes { nodeCode latestAnomalies { severity } } } }"


def test_requires_authentication(world):
    result = run(NESTED, user=None)
    assert result.errors
    assert "Authentification" in str(result.errors[0])


def test_nested_query_returns_data(world):
    admin, _, _ = world
    result = run(NESTED, user=admin)
    assert result.errors is None
    facilities = result.data["facilities"]
    assert len(facilities) == 3
    assert len(facilities[0]["nodes"]) == 2
    assert len(facilities[0]["nodes"][0]["latestAnomalies"]) == 2


def test_no_n_plus_one(world, django_assert_max_num_queries):
    """3 établissements x 2 noeuds x 2 anomalies : sans DataLoader = 1+3+6 = 10 requêtes.
    Avec DataLoader = 3 (établissements, noeuds, anomalies)."""
    admin, _, _ = world
    with django_assert_max_num_queries(3):
        result = run(NESTED, user=admin)
    assert result.errors is None


def test_pharmacist_sees_only_own_governorate(world):
    _, pharma, _ = world
    result = run("{ facilities { governorate } }", user=pharma)
    assert [f["governorate"] for f in result.data["facilities"]] == ["Sfax"]


def test_governorate_filter(world):
    admin, _, _ = world
    result = run('{ facilities(governorate: "Tunis") { name } }', user=admin)
    assert [f["name"] for f in result.data["facilities"]] == ["Hôpital Tunis"]


def test_batch_lineage(world):
    admin, _, facilities = world
    batch = MedicineBatch.objects.create(
        gtin="4006381333931", lot_number="L1", expiry_date=date.today() + timedelta(days=30),
        assigned_governorate="Sfax", quantity=50, current_facility=facilities[0])
    CustodyTransfer.objects.create(
        batch=batch, from_facility=facilities[0], to_facility=facilities[1], quantity=10)
    q = '{ batchLineage(gtin: "4006381333931", lotNumber: "L1") { lotNumber custodyLineage { fromFacility toFacility quantity } } }'
    result = run(q, user=admin)
    assert result.errors is None
    lineage = result.data["batchLineage"]["custodyLineage"]
    assert lineage == [{"fromFacility": "Hôpital Tunis", "toFacility": "Hôpital Sfax", "quantity": 10}]


def test_agent_executions_forbidden_for_pharmacist(world):
    _, pharma, _ = world
    result = run("{ agentExecutions { threadId } }", user=pharma)
    assert result.errors
    assert "Réservé" in str(result.errors[0])