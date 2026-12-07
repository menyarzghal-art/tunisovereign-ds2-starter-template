"""Lots in the event payload (member B): which lot the agent moves and what it commits."""
import pytest

from agent import graph as graph_module
from agent import integrations
from agent.graph import intake
from agent.integrations import make_commitment, pick_batch
from skills.zk_custody_prover import ZKBatchCustodyProverSkill

LOT_A = {"gtin": "06191234567890", "lot_number": "LOT-A", "batch_id": "b-a", "quantity": 400}
LOT_B = {"gtin": "06199876543210", "lot_number": "LOT-B", "batch_id": "b-b", "quantity": 900}
THERMAL = {"anomaly_type": "THERMAL_EXCURSION", "node_code": "F1", "governorate": "Sfax"}


@pytest.fixture(autouse=True)
def no_scan(monkeypatch):
    monkeypatch.setattr(graph_module, "verify_scan", lambda anomaly: {})


def test_single_lot_event_moves_that_lot():
    out = intake({"anomaly": {**THERMAL, **LOT_A, "batches": [LOT_A]}})
    assert out["intent"] == {"action": "REBALANCE", "mode": "ACT", "gtin": LOT_A["gtin"],
                             "from_gov": "Sfax", "qty": 400, "lot_number": "LOT-A",
                             "batch_id": "b-a", "lot_quantity": 400}
    assert "trace_details" not in out            # nothing was chosen: no detail needed


def test_several_lots_take_the_first_one_and_say_so():
    out = intake({"anomaly": {**THERMAL, "batches": [LOT_A, LOT_B]}})   # closest expiry first
    assert out["intent"]["lot_number"] == "LOT-A" and out["intent"]["qty"] == 400
    assert "2 lots" in out["trace_details"]["intake"]


def test_a_lot_at_the_first_level_wins_over_batches():
    out = intake({"anomaly": {**THERMAL, **LOT_B, "batches": [LOT_A, LOT_B]}})
    assert out["intent"]["lot_number"] == "LOT-B" and out["intent"]["qty"] == 900
    assert "trace_details" not in out


def test_event_without_any_lot_keeps_the_demo_defaults():
    out = intake({"anomaly": dict(THERMAL)})
    assert out["intent"]["gtin"] == "06191234567890" and out["intent"]["qty"] == 3000
    assert out["intent"]["lot_number"] is None
    assert "demo default" in out["trace_details"]["intake"]


def test_an_explicit_qty_wins_over_the_lot_quantity():
    out = intake({"anomaly": {"qty": 250, "batches": [LOT_A]}})
    assert out["intent"]["qty"] == 250 and out["intent"]["lot_number"] == "LOT-A"


def test_diversion_lot_at_the_first_level_is_used():
    out = intake({"anomaly": {"anomaly_type": "DIVERSION", "governorate": "Sfax", **LOT_B}})
    assert out["intent"]["gtin"] == LOT_B["gtin"] and out["intent"]["qty"] == 900


def test_malformed_batches_are_ignored():
    assert pick_batch({}) == (None, 0)
    assert pick_batch({"batches": ["oops", {"lot_number": "x"}, LOT_B]}) == (LOT_B, 1)
    assert pick_batch({"batches": "not a list"}) == (None, 0)


def test_commitment_uses_the_lot_chosen_at_intake():
    state = {"intent": {"batch_id": "b-b", "lot_number": "LOT-B"}, "anomaly": {},
             "plan": {"gtin": LOT_B["gtin"], "from_gov": "Tunis", "to_gov": "Tataouine",
                      "approved": 300},
             "stock_info": {"stock": {"Tunis": 9000}}}
    out = make_commitment(state)
    assert out["ok"] is True
    assert out["transfer"]["batch_id"] == "b-b" and out["transfer"]["lot_number"] == "LOT-B"
    check = ZKBatchCustodyProverSkill().run({
        "mode": "verify", **out["transfer"], "commitment": out["commitment"], "salt": out["salt"]})
    assert check["ok"] is True


def test_gs1_is_not_used_for_thermal_events(monkeypatch):
    import skills.gs1_verifier as gs1

    class MustNotRun:
        def run(self, data):
            raise AssertionError("GS1 must not run for a thermal event")

    monkeypatch.setattr(gs1, "GS1BarcodeAndLotVerifierSkill", MustNotRun)
    assert integrations.verify_scan({**THERMAL, **LOT_A}) == {}