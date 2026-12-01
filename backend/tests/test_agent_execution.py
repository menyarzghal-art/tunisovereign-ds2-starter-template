"""run_agent writes an AgentLoopExecution and its receipt (LLM, scan, ZK and blockchain are simulated)."""
import pytest
from langgraph.checkpoint.memory import MemorySaver

from agent import graph as graph_module
from tunisovereign_core import chain_integration
from tunisovereign_core.models import AgentLoopExecution, OnChainZKReceipt


@pytest.fixture(autouse=True)
def simulate(monkeypatch):
    saver = MemorySaver()   # one shared saver, so that a paused thread can be resumed
    monkeypatch.setattr(graph_module, "_open_checkpointer", lambda stack: saver)
    monkeypatch.setattr(graph_module, "react_plan", lambda gtin, from_gov, qty: {
        "gtin": gtin, "from_gov": from_gov, "to_gov": "Tataouine", "qty": qty,
        "rationale": "fake", "source": "llm", "tools_used": ["query_national_stock"]})
    monkeypatch.setattr(graph_module, "verify_scan", lambda anomaly: {})
    monkeypatch.setattr(graph_module, "make_commitment", lambda state: {
        "ok": True, "commitment": "0x" + "ab" * 32, "salt": "cd" * 32,
        "public_inputs": {"units": state["plan"]["approved"], "max_units": 9000},
        "transfer": {"batch_id": state["plan"]["gtin"], "lot_number": "UNKNOWN",
                     "from_facility": state["plan"]["from_gov"],
                     "to_facility": state["plan"]["to_gov"],
                     "quantity": state["plan"]["approved"]}})
    monkeypatch.setattr(graph_module, "anchor_on_chain", lambda *args: {
        "ok": True, "tx_hash": "0x" + "12" * 32, "block": 7,
        "network": "anvil-31337", "contract": "0xabc"})


@pytest.fixture(autouse=True)
def verified(monkeypatch):
    """Replace D's on-chain verification (no blockchain in tests); records the calls."""
    calls = []
    monkeypatch.setattr(chain_integration, "verify_receipt",
                        lambda receipt: calls.append(receipt.pk) or {})
    return calls


def test_run_agent_creates_an_agent_loop_execution(db):
    result = graph_module.run_agent("ANOMALY", {"thread_id": "t-db-1", "qty": 9000})

    assert result["status"] == "ANCHORED"
    assert result["thread_id"] == "t-db-1"
    assert result["final_explanation"]
    names = [step["name"] for step in result["skills_trace"]]
    assert names[0] == "intake" and "replan" in names

    execution = AgentLoopExecution.objects.get(thread_id="t-db-1")
    assert execution.trigger_source == "ANOMALY"
    assert execution.confidence_score == 0.8           # LLM plan, one replan
    assert execution.skills_executed[0]["name"] == "intake"
    assert "Anchored" in execution.final_recommendation


def test_critical_run_is_saved_only_after_the_auditor_resumes_it(db):
    paused = graph_module.run_agent(
        "ANOMALY", {"thread_id": "t-db-2", "qty": 3000, "severity": "CRITICAL"})
    assert paused["status"] == "PAUSED"
    assert paused["tx_hash"] is None
    assert not AgentLoopExecution.objects.filter(thread_id="t-db-2").exists()

    done = graph_module.resume_agent("t-db-2", approved=True)
    assert done["status"] == "ANCHORED"
    assert AgentLoopExecution.objects.filter(thread_id="t-db-2").count() == 1


def test_refused_critical_run_is_saved_as_escalated(db):
    graph_module.run_agent("ANOMALY", {"thread_id": "t-db-3", "qty": 3000, "severity": "CRITICAL"})
    done = graph_module.resume_agent("t-db-3", approved=False)
    assert done["status"] == "ESCALATED"
    assert "Auditor refused the transfer" in done["errors"]
    assert AgentLoopExecution.objects.get(thread_id="t-db-3").confidence_score == 0.0


def test_anchored_run_creates_a_receipt_with_record_receipt(db, verified):
    graph_module.run_agent("ANOMALY", {"thread_id": "t-db-4", "qty": 3000})

    execution = AgentLoopExecution.objects.get(thread_id="t-db-4")
    receipt = execution.zk_receipt                      # OneToOne, created after the execution
    assert receipt.tx_hash == "0x" + "12" * 32
    assert receipt.zk_commitment_hash == "0x" + "ab" * 32
    assert receipt.block_number == 7
    assert receipt.network_name == "anvil-31337"
    pub = receipt.public_inputs_json
    assert pub["governorate"] == "Tataouine"
    assert pub["units"] == 3000 and pub["max_units"] == 9000
    assert pub["thread_id"] == "t-db-4"
    assert pub["transfer"]["batch_id"] == "06191234567890"
    assert receipt.salt_hex == "cd" * 32                # off-chain, in its own field
    assert "cd" * 32 not in str(pub)                    # never in the public inputs
    assert verified == [receipt.pk]                     # D's verification ran once


def test_escalated_run_creates_no_receipt(db):
    graph_module.run_agent("ANOMALY", {"thread_id": "t-db-5", "qty": 3000, "severity": "CRITICAL"})
    graph_module.resume_agent("t-db-5", approved=False)

    assert AgentLoopExecution.objects.filter(thread_id="t-db-5").exists()
    assert not OnChainZKReceipt.objects.filter(agent_execution__thread_id="t-db-5").exists()
    

def test_no_action_run_is_recorded_without_a_receipt(db, monkeypatch):
    monkeypatch.setattr(graph_module, "check_cold_chain", lambda anomaly: {
        "ok": True, "status": "OK", "reasons": [], "max_temp": 7.1, "last_temp": 6.8})
    result = graph_module.run_agent("ANOMALY", {
        "thread_id": "t-db-6", "qty": 3000,
        "anomaly_type": "THERMAL_EXCURSION", "node_code": "F1"})

    assert result["status"] == "NO_ACTION"
    execution = AgentLoopExecution.objects.get(thread_id="t-db-6")
    assert execution.confidence_score == 0.8
    assert execution.final_recommendation.startswith("No transfer needed")
    assert any(s.get("detail") for s in execution.skills_executed)     # the detail is saved
    assert not OnChainZKReceipt.objects.filter(agent_execution=execution).exists()