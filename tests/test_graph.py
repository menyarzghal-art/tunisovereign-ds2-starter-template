"""Graph tests (no network, no database: LLM, Skills, blockchain and recorder are faked)."""
from datetime import datetime, timedelta

import pytest
from langgraph.checkpoint.memory import MemorySaver
from langgraph.types import Command

from agent import graph as graph_module
from agent import integrations, recorder
from agent.graph import (build_graph, route_after_human, route_after_intake,
                         route_after_ml, route_after_policy)
from agent.recorder import build_record, trace_as_dicts
from skills.zk_custody_prover import ZKBatchCustodyProverSkill

THERMAL = {"qty": 3000, "anomaly_type": "THERMAL_EXCURSION", "node_code": "FRIDGE-1"}


def fake_react_plan(gtin, from_gov, qty):
    """Fake LLM: proposes exactly the quantity it is asked for."""
    return {"gtin": gtin, "from_gov": from_gov, "to_gov": "Tataouine", "qty": qty,
            "rationale": "fake", "source": "llm", "tools_used": ["query_national_stock"]}


def stubborn_react_plan(gtin, from_gov, qty):
    """Fake LLM that always proposes an impossible quantity."""
    return {"gtin": gtin, "from_gov": from_gov, "to_gov": "Tataouine", "qty": 99999,
            "rationale": "fake", "source": "llm", "tools_used": []}


def fake_make_commitment(state):
    return {"ok": True, "commitment": "0x" + "ab" * 32, "salt": "cd" * 32,
            "public_inputs": {"units": state["plan"]["approved"], "max_units": 9000}}


def fake_anchor(commitment, governorate, thread_id, units, max_units):
    return {"ok": True, "tx_hash": "0x" + "12" * 32, "block": 7,
            "network": "anvil-31337", "contract": "0xabc"}


def cold_result(status, reasons=None):
    """A successful answer of the ColdChain skill."""
    return {"ok": True, "status": status, "reasons": reasons or [],
            "excursion_minutes": 40.0 if status == "CRITICAL" else 0.0,
            "max_temp": 7.1 if status == "OK" else 9.2, "last_temp": 6.8 if status == "OK" else 9.0,
            "slope_30m": 0.0, "node_code": "FRIDGE-1"}


def fake_cold(monkeypatch, result):
    monkeypatch.setattr(graph_module, "check_cold_chain", lambda anomaly: result)


def readings(temps, step_min=5):
    start = datetime(2026, 12, 1, 10, 0)
    return [{"timestamp": (start + timedelta(minutes=step_min * i)).isoformat(), "value": t}
            for i, t in enumerate(temps)]


@pytest.fixture(autouse=True)
def use_fakes(monkeypatch):
    monkeypatch.setattr(graph_module, "react_plan", fake_react_plan)
    monkeypatch.setattr(graph_module, "verify_scan", lambda anomaly: {})        # no scan
    monkeypatch.setattr(graph_module, "check_cold_chain", lambda anomaly: {})   # not applicable
    monkeypatch.setattr(graph_module, "make_commitment", fake_make_commitment)
    monkeypatch.setattr(graph_module, "anchor_on_chain", fake_anchor)


@pytest.fixture(autouse=True)
def fake_db(monkeypatch):
    """Replace the database writer: collects the final states instead."""
    saved = []
    monkeypatch.setattr(graph_module, "save_execution", lambda state: saved.append(dict(state)))
    return saved


@pytest.fixture
def no_django(monkeypatch):
    monkeypatch.setattr(recorder, "_setup_django", lambda: None)


def cfg(thread_id: str) -> dict:
    return {"configurable": {"thread_id": thread_id}}


def run(thread_id: str, anomaly: dict) -> dict:
    graph = build_graph()  # in-memory checkpointer
    return graph.invoke({"thread_id": thread_id, "trigger_source": "ANOMALY",
                         "anomaly": anomaly}, config=cfg(thread_id))


def test_small_request_passes_first_time():
    result = run("t-small", {"qty": 3000})
    assert result["policy_ok"] is True
    assert result["step_count"] == 0          # no replan needed
    assert result["human_approved"] is True   # not CRITICAL: no pause
    assert result["tx_hash"].startswith("0x")
    assert result["chain"]["block"] == 7


def test_large_request_is_replanned_once():
    result = run("t-large", {"qty": 9000})    # Tunis surplus is 8500
    assert result["step_count"] == 1
    assert result["policy_ok"] is True
    assert result["plan"]["approved"] == 8500
    assert result["tx_hash"].startswith("0x")


def test_impossible_request_escalates_to_auditor(monkeypatch):
    monkeypatch.setattr(graph_module, "react_plan", stubborn_react_plan)
    result = run("t-impossible", {"qty": 9000})
    assert result["step_count"] == 3          # MAX_REPLANS reached: no infinite loop
    assert "tx_hash" not in result
    assert any("Escalated" in e for e in result["errors"])


def test_critical_pauses_then_resumes_when_approved():
    graph = build_graph()
    config = cfg("t-critical-yes")
    graph.invoke({"thread_id": "t-critical-yes", "trigger_source": "ANOMALY",
                  "anomaly": {"qty": 3000, "severity": "CRITICAL"}}, config=config)
    assert graph.get_state(config).next == ("human_approval",)   # paused

    result = graph.invoke(Command(resume={"approved": True}), config=config)
    assert result["human_approved"] is True
    assert result["tx_hash"].startswith("0x")


def test_critical_refused_by_human_never_anchors():
    graph = build_graph()
    config = cfg("t-critical-no")
    graph.invoke({"thread_id": "t-critical-no", "trigger_source": "ANOMALY",
                  "anomaly": {"qty": 3000, "severity": "CRITICAL"}}, config=config)

    result = graph.invoke(Command(resume={"approved": False}), config=config)
    assert result["human_approved"] is False
    assert "tx_hash" not in result
    assert "Auditor refused the transfer" in result["errors"]


def test_rejected_scan_goes_to_auditor_and_nothing_is_planned(monkeypatch):
    monkeypatch.setattr(graph_module, "verify_scan", lambda anomaly: {
        "valid": False, "reasons": ["WRONG_GOVERNORATE"],
        "diversion_suspected": True, "batch_id": "b1"})
    result = run("t-scan", {"qty": 3000, "gtin": "x", "lot_number": "y"})
    assert "plan" not in result and "tx_hash" not in result
    assert "planner" not in result["trace"]
    assert "GS1 scan rejected: WRONG_GOVERNORATE" in result["errors"]


def test_zk_failure_anchors_nothing(monkeypatch):
    monkeypatch.setattr(graph_module, "make_commitment",
                        lambda state: {"ok": False, "reasons": ["QUOTA_BREACH"]})
    result = run("t-zk", {"qty": 3000})
    assert "tx_hash" not in result
    assert "ZK commitment failed: QUOTA_BREACH" in result["errors"]


def test_anchoring_failure_never_invents_a_tx_hash(monkeypatch):
    monkeypatch.setattr(graph_module, "anchor_on_chain",
                        lambda *args: {"ok": False, "error": "ConnectionError: Anvil down"})
    result = run("t-chain", {"qty": 3000})
    assert "tx_hash" not in result
    assert any(e.startswith("On-chain anchoring failed") for e in result["errors"])


def test_real_zk_skill_commitment_can_be_verified():
    state = {"plan": {"gtin": "06191234567890", "from_gov": "Tunis",
                      "to_gov": "Tataouine", "approved": 3000},
             "anomaly": {"lot_number": "LOT-1"}, "stock_info": {"stock": {"Tunis": 9000}}}
    out = integrations.make_commitment(state)
    assert out["ok"] is True
    assert out["public_inputs"] == {"units": 3000, "max_units": 9000}
    check = ZKBatchCustodyProverSkill().run({
        "mode": "verify", "commitment": out["commitment"], "salt": out["salt"],
        "batch_id": "06191234567890", "lot_number": "LOT-1",
        "from_facility": "Tunis", "to_facility": "Tataouine", "quantity": 3000})
    assert check["ok"] is True


def test_route_after_intake():
    assert route_after_intake({"gs1": {}}) == "mcp_context"
    assert route_after_intake({"gs1": {"valid": True}}) == "mcp_context"
    assert route_after_intake({"gs1": {"valid": False}}) == "alert_auditor"


def test_route_after_policy():
    assert route_after_policy({"policy_ok": True}) == "human_approval"
    assert route_after_policy({"policy_ok": False, "step_count": 1}) == "replan"
    assert route_after_policy({"policy_ok": False, "step_count": 3}) == "alert_auditor"


def test_route_after_human():
    assert route_after_human({"human_approved": True}) == "zk_prover"
    assert route_after_human({"human_approved": False}) == "alert_auditor"


def test_finished_run_is_recorded_once_with_its_trace(fake_db):
    run("t-record", {"qty": 9000})
    assert len(fake_db) == 1
    trace = fake_db[0]["trace"]
    assert trace.count("replan") == 1         # the loop is visible in the trace
    assert trace[0] == "intake" and "web3_execute" in trace
    assert fake_db[0]["tools_invoked"] == ["query_national_stock"] * 2   # one per planner pass


def test_build_record_success_and_escalation():
    ok = build_record({
        "thread_id": "t", "trigger_source": "ANOMALY", "intent": {"qty": 3000},
        "plan": {"gtin": "06191234567890", "from_gov": "Tunis", "to_gov": "Tataouine",
                 "approved": 3000, "source": "llm"},
        "tools_invoked": ["query_national_stock"], "trace": ["intake", "planner"],
        "tx_hash": "0x" + "ab" * 32, "step_count": 1, "errors": []})
    assert ok["confidence_score"] == 0.8      # 0.9 (LLM) - 0.1 (one replan)
    assert ok["mcp_tools_invoked"] == ["query_national_stock"]
    assert ok["skills_executed"][0] == {"step": 1, "name": "intake"}
    assert "Anchored" in ok["final_recommendation"]

    failed = build_record({"thread_id": "t", "errors": ["Escalated to auditor after max replans"]})
    assert failed["confidence_score"] == 0.0
    assert failed["final_recommendation"].startswith("No transfer executed")


# --- ColdChain skill (member B) in ml_verify ---------------------------------------------

def test_cold_chain_ok_plans_nothing(monkeypatch, fake_db):
    fake_cold(monkeypatch, cold_result("OK"))
    result = run("t-cold-ok", {**THERMAL, "severity": "WARNING"})
    assert "planner" not in result["trace"] and "tx_hash" not in result
    assert result["trace"][-1] == "record"
    assert "no transfer planned" in result["trace_details"]["ml_verify"]
    assert len(fake_db) == 1                  # the run is still recorded


def test_critical_event_with_an_ok_window_is_logged_and_not_transferred(monkeypatch):
    fake_cold(monkeypatch, cold_result("OK"))
    graph = build_graph()
    config = cfg("t-cold-contradiction")
    result = graph.invoke({"thread_id": "t-cold-contradiction", "trigger_source": "ANOMALY",
                           "anomaly": {**THERMAL, "severity": "CRITICAL"}}, config=config)
    assert graph.get_state(config).next == ()          # nothing to approve: no pause
    assert "tx_hash" not in result
    assert "event says CRITICAL" in result["trace_details"]["ml_verify"]


def test_confirmed_critical_pauses_for_the_auditor(monkeypatch):
    fake_cold(monkeypatch, cold_result("CRITICAL", ["EXCURSION_OVER_30_MIN"]))
    graph = build_graph()
    config = cfg("t-cold-critical")
    graph.invoke({"thread_id": "t-cold-critical", "trigger_source": "ANOMALY",
                  "anomaly": {**THERMAL, "severity": "WARNING"}}, config=config)
    snapshot = graph.get_state(config)
    assert snapshot.next == ("human_approval",)
    assert snapshot.values["anomaly"]["severity"] == "CRITICAL"       # raised by the skill
    assert snapshot.values["anomaly"]["event_severity"] == "WARNING"


def test_a_confirmed_warning_never_lowers_a_critical_event(monkeypatch):
    fake_cold(monkeypatch, cold_result("WARNING", ["EXCURSION_UNDER_30_MIN"]))
    graph = build_graph()
    config = cfg("t-cold-warning")
    graph.invoke({"thread_id": "t-cold-warning", "trigger_source": "ANOMALY",
                  "anomaly": {**THERMAL, "severity": "CRITICAL"}}, config=config)
    snapshot = graph.get_state(config)
    assert snapshot.next == ("human_approval",)
    assert snapshot.values["anomaly"]["severity"] == "CRITICAL"


def test_unverified_cold_chain_is_not_treated_as_ok(monkeypatch):
    fake_cold(monkeypatch, {"ok": False, "reasons": ["NOT_ENOUGH_READINGS"]})
    graph = build_graph()
    config = cfg("t-cold-unverified")
    graph.invoke({"thread_id": "t-cold-unverified", "trigger_source": "ANOMALY",
                  "anomaly": {**THERMAL, "severity": "CRITICAL"}}, config=config)
    snapshot = graph.get_state(config)
    assert "planner" in snapshot.values["trace"]                      # planning was not skipped
    assert snapshot.next == ("human_approval",)                       # event severity kept
    assert "NOT verified" in snapshot.values["trace_details"]["ml_verify"]


def test_route_after_ml():
    assert route_after_ml({"cold_chain": {"ok": True, "status": "OK"}}) == "record"
    assert route_after_ml({"cold_chain": {"ok": True, "status": "WARNING"}}) == "planner"
    assert route_after_ml({"cold_chain": {"ok": False, "reasons": ["MISSING_READINGS"]}}) == "planner"
    assert route_after_ml({"cold_chain": {}}) == "planner"
    assert route_after_ml({}) == "planner"


def test_check_cold_chain_skips_diversions_and_events_without_a_node():
    assert integrations.check_cold_chain({"anomaly_type": "DIVERSION", "node_code": "F1"}) == {}
    assert integrations.check_cold_chain({"anomaly_type": "THERMAL_EXCURSION"}) == {}


def test_check_cold_chain_with_the_real_skill(monkeypatch, no_django):
    import skills.coldchain_thermal_drift as coldchain
    event = {"anomaly_type": "THERMAL_EXCURSION", "node_code": "F1"}

    monkeypatch.setattr(coldchain, "load_recent_readings", lambda node: readings([7.0] * 6 + [9.0] * 9))
    critical = integrations.check_cold_chain(event)       # 40 minutes above 8.5 C
    assert critical["status"] == "CRITICAL" and "EXCURSION_OVER_30_MIN" in critical["reasons"]

    monkeypatch.setattr(coldchain, "load_recent_readings", lambda node: readings([6.0] * 12))
    assert integrations.check_cold_chain(event)["status"] == "OK"

    monkeypatch.setattr(coldchain, "load_recent_readings", lambda node: [])
    empty = integrations.check_cold_chain(event)           # no readings: not verified
    assert empty["ok"] is False and empty["reasons"] == ["NOT_ENOUGH_READINGS"]


def test_check_cold_chain_never_raises(monkeypatch, no_django):
    import skills.coldchain_thermal_drift as coldchain

    def broken(node):
        raise RuntimeError("database down")

    monkeypatch.setattr(coldchain, "load_recent_readings", broken)
    out = integrations.check_cold_chain({"anomaly_type": "THERMAL_EXCURSION", "node_code": "F1"})
    assert out == {"ok": False, "reasons": ["COLDCHAIN_UNAVAILABLE"]}


def test_diversion_uses_its_governorate_as_the_scan_place(monkeypatch, no_django):
    import skills.gs1_verifier as gs1
    seen = {}

    class FakeGS1:
        def run(self, data):
            seen.update(data)
            return {"valid": True, "reasons": [], "diversion_suspected": False, "batch_id": "b1"}

    monkeypatch.setattr(gs1, "GS1BarcodeAndLotVerifierSkill", FakeGS1)
    event = {"anomaly_type": "DIVERSION", "governorate": "Sfax", "gtin": "g", "lot_number": "l"}

    integrations.verify_scan(event)
    assert seen["scanned_governorate"] == "Sfax"       # confirmed by B: the node that scanned
    integrations.verify_scan({**event, "scanned_governorate": "Tunis"})
    assert seen["scanned_governorate"] == "Tunis"      # an explicit value wins
    integrations.verify_scan({**event, "anomaly_type": "MANUAL_SCAN"})
    assert seen["scanned_governorate"] is None         # the fallback is for DIVERSION only
    seen.clear()
    integrations.verify_scan({**event, "anomaly_type": "THERMAL_EXCURSION"})
    assert seen == {}                                  # not a scan: GS1 is skipped
def test_step_details_appear_in_the_trace():
    steps = trace_as_dicts(["intake", "ml_verify"], {"ml_verify": "cold chain OK"})
    assert steps[0] == {"step": 1, "name": "intake"}
    assert steps[1] == {"step": 2, "name": "ml_verify", "detail": "cold chain OK"}


def test_build_record_for_a_no_action_run():
    out = build_record({"thread_id": "t", "trigger_source": "ANOMALY",
                        "cold_chain": {"ok": True, "status": "OK", "max_temp": 7.1, "last_temp": 6.8},
                        "trace": ["intake", "ml_verify"]})
    assert out["confidence_score"] == 0.8
    assert out["final_recommendation"].startswith("No transfer needed")


def test_run_agent_reports_no_action(monkeypatch):
    saver = MemorySaver()
    monkeypatch.setattr(graph_module, "_open_checkpointer", lambda stack: saver)
    fake_cold(monkeypatch, cold_result("OK"))
    out = graph_module.run_agent("ANOMALY", {**THERMAL, "thread_id": "t-no-action"})
    assert out["status"] == "NO_ACTION"
    assert out["tx_hash"] is None
    ml_step = [s for s in out["skills_trace"] if s["name"] == "ml_verify"][0]
    assert "no transfer planned" in ml_step["detail"]