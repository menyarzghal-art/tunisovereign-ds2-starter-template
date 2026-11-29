"""Graph routing tests (no network, no database: LLM planner and recorder are faked)."""
import pytest
from langgraph.types import Command

from agent import graph as graph_module
from agent.graph import build_graph, route_after_human, route_after_policy
from agent.recorder import build_record


def fake_react_plan(gtin, from_gov, qty):
    """Fake LLM: proposes exactly the quantity it is asked for."""
    return {"gtin": gtin, "from_gov": from_gov, "to_gov": "Tataouine", "qty": qty,
            "rationale": "fake", "source": "llm", "tools_used": ["query_national_stock"]}


def stubborn_react_plan(gtin, from_gov, qty):
    """Fake LLM that always proposes an impossible quantity."""
    return {"gtin": gtin, "from_gov": from_gov, "to_gov": "Tataouine", "qty": 99999,
            "rationale": "fake", "source": "llm", "tools_used": []}


@pytest.fixture(autouse=True)
def use_fake_llm(monkeypatch):
    monkeypatch.setattr(graph_module, "react_plan", fake_react_plan)


@pytest.fixture(autouse=True)
def fake_db(monkeypatch):
    """Replace the database writer: collects the final states instead."""
    saved = []
    monkeypatch.setattr(graph_module, "save_execution", lambda state: saved.append(dict(state)))
    return saved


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
    assert "Anchored" in ok["final_recommendation"]

    failed = build_record({"thread_id": "t", "errors": ["Escalated to auditor after max replans"]})
    assert failed["confidence_score"] == 0.0
    assert failed["final_recommendation"].startswith("No transfer executed")