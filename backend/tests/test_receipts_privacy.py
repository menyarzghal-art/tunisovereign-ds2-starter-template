from rest_framework.test import APIClient

from tunisovereign_core.models import AgentLoopExecution, OnChainZKReceipt, StakeholderUser


def make_receipt(thread, governorate, lot, n):
    execution = AgentLoopExecution.objects.create(thread_id=thread, trigger_source="TEST")
    return OnChainZKReceipt.objects.create(
        agent_execution=execution, zk_commitment_hash="0x" + str(n) * 64, tx_hash="0x" + str(n + 1) * 64,
        block_number=n, public_inputs_json={"governorate": governorate, "units": 10, "transfer": {"lot": lot}})


def client_for(role, governorate):
    user = StakeholderUser.objects.create_user(
        username=f"u_{role}_{governorate}", password="x", role=role, governorate=governorate)
    client = APIClient()
    client.force_authenticate(user=user)
    return client


def test_pharmacist_sees_only_own_governorate_and_no_lot(db):
    make_receipt("t1", "Sfax", "LOT-SFAX", 1)
    make_receipt("t2", "Tunis", "LOT-TUNIS", 3)
    results = client_for("PHARMACIST", "Sfax").get("/api/v1/zk-receipts/").json()["results"]
    assert len(results) == 1
    public = results[0]["public_inputs_json"]
    assert public["governorate"] == "Sfax"
    assert "transfer" not in public


def test_admin_sees_everything(db):
    make_receipt("t1", "Sfax", "LOT-SFAX", 1)
    make_receipt("t2", "Tunis", "LOT-TUNIS", 3)
    results = client_for("NATIONAL_ADMIN", "Tunis").get("/api/v1/zk-receipts/").json()["results"]
    assert len(results) == 2
    assert all("transfer" in r["public_inputs_json"] for r in results)