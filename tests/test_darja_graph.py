"""Darja command -> LangGraph (no network, no database): the DarjaIntentParserSkill is wired
into the graph through the understand_command node."""
import pytest

from agent import checkpoint
from agent import graph as graph_module
from agent.graph import route_from_start, run_agent
from mcp_server import tunisovereign_mcp as mcp_tools

LOT = {"gtin": "6199010000118", "lot_number": "LOT-INS-2026S", "batch_id": "b-s",
       "quantity": 1200, "governorate": "Sfax"}


@pytest.fixture(autouse=True)
def fakes(monkeypatch):
    monkeypatch.setenv("DARJA_USE_LLM", "false")          # keyword parser, no Groq call
    monkeypatch.setattr(graph_module, "resolve_lot",
                        lambda lot, gtin=None: dict(LOT) if lot == "LOT-INS-2026S" else None)
    monkeypatch.setattr(graph_module, "verify_scan",
                        lambda a: {"valid": a.get("scanned_governorate") == "Sfax",
                                   "reasons": [] if a.get("scanned_governorate") == "Sfax"
                                   else ["WRONG_GOVERNORATE"]})
    monkeypatch.setattr(graph_module, "check_cold_chain", lambda a: {})
    monkeypatch.setattr(graph_module, "react_plan",
                        lambda g, f, q: {"gtin": g, "from_gov": f, "to_gov": "Tunis", "qty": q,
                                         "rationale": "fake", "source": "llm", "tools_used": []})
    monkeypatch.setattr(graph_module, "make_commitment",
                        lambda s: {"ok": True, "commitment": "0x" + "ab" * 32, "salt": "cd" * 32,
                                   "public_inputs": {"units": s["plan"]["approved"],
                                                     "max_units": 1200}})
    monkeypatch.setattr(graph_module, "anchor_on_chain",
                        lambda *a: {"ok": True, "tx_hash": "0x" + "12" * 32, "block": 9,
                                    "network": "anvil-31337", "contract": "0xabc"})
    monkeypatch.setattr(graph_module, "save_execution", lambda state: None)
    monkeypatch.setattr(graph_module, "_open_checkpointer",
                        lambda stack: graph_module.MemorySaver())


def test_text_command_goes_through_the_darja_node():
    assert route_from_start({"transcript": "nheb nverifi lot X"}) == "understand_command"
    assert route_from_start({"anomaly": {"anomaly_type": "DIVERSION"}}) == "intake"


def test_verify_lot_in_its_governorate_is_answered_without_transfer():
    out = run_agent("DARJA_TEXT", {"thread_id": "d1", "darja_input": "nheb nverifi lot LOT-INS-2026S",
                                   "scanned_governorate": "Sfax"})
    names = [s["name"] for s in out["skills_trace"]]
    assert names[0] == "understand_command" and "planner" not in names
    assert out["status"] == "ANSWERED" and out["tx_hash"] is None
    assert "valid" in out["final_explanation"]


def test_verify_lot_outside_its_governorate_is_escalated():
    out = run_agent("DARJA_TEXT", {"thread_id": "d2", "darja_input": "nheb nverifi lot LOT-INS-2026S",
                                   "scanned_governorate": "Tataouine"})
    assert out["status"] == "ESCALATED"
    assert any("WRONG_GOVERNORATE" in e for e in out["errors"])


def test_rebalance_command_on_a_known_lot_is_anchored():
    out = run_agent("DARJA_TEXT", {"thread_id": "d3",
                                   "darja_input": "nba3ath 200 boites mel lot LOT-INS-2026S"})
    assert out["intent"]["action"] == "REBALANCE" and out["intent"]["qty"] == 200
    assert out["intent"]["from_gov"] == "Sfax"            # where the lot is stored
    assert out["status"] == "ANCHORED" and out["tx_hash"].startswith("0x")


def test_unknown_lot_never_triggers_a_transfer():
    out = run_agent("DARJA_TEXT", {"thread_id": "d4", "darja_input": "nba3ath lot LOT-FAUX-999"})
    assert out["status"] == "ANSWERED" and out["tx_hash"] is None
    assert "unknown" in out["final_explanation"]


def test_checkpointer_setup_runs_once(monkeypatch):
    calls = []

    class FakeSaver:
        def setup(self):
            calls.append(1)

    monkeypatch.setattr(checkpoint, "_setup_done", False)
    for _ in range(3):
        checkpoint._ensure_setup(FakeSaver())
    assert calls == [1]


def test_mcp_prompt_names_the_tools():
    text = mcp_tools.emergency_rebalancing_prompt("6199010000118", "Sfax")
    assert "query_national_stock" in text and "plan_emergency_rebalancing" in text
