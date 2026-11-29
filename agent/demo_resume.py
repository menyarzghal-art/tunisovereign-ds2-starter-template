"""Demo: pause a CRITICAL thread, stop the program, then resume it from PostgreSQL.

Usage:
    python -m agent.demo_resume start  [thread_id]
    python -m agent.demo_resume resume [thread_id] [yes|no]
"""
import logging
import sys

from langgraph.types import Command

from agent.checkpoint import get_checkpointer
from agent.graph import build_graph


def start(thread_id: str) -> None:
    cfg = {"configurable": {"thread_id": thread_id}}
    with get_checkpointer() as saver:
        graph = build_graph(saver)
        graph.invoke({"thread_id": thread_id, "trigger_source": "ANOMALY",
                      "anomaly": {"qty": 3000, "severity": "CRITICAL"}}, config=cfg)
        print("Paused. Next node:", graph.get_state(cfg).next)
        print("State saved in PostgreSQL. Now stop this program and run 'resume'.")


def resume(thread_id: str, approved: bool) -> None:
    cfg = {"configurable": {"thread_id": thread_id}}
    with get_checkpointer() as saver:
        graph = build_graph(saver)
        print("Loaded from PostgreSQL. Next node:", graph.get_state(cfg).next)
        result = graph.invoke(Command(resume={"approved": approved}), config=cfg)
        print("human_approved:", result.get("human_approved"))
        print("tx_hash:", result.get("tx_hash"))
        print("errors:", result.get("errors"))


if __name__ == "__main__":
    logging.basicConfig(level=logging.WARNING)
    mode = sys.argv[1] if len(sys.argv) > 1 else "start"
    thread = sys.argv[2] if len(sys.argv) > 2 else "demo-critical-1"
    if mode == "start":
        start(thread)
    else:
        resume(thread, (sys.argv[3] if len(sys.argv) > 3 else "yes").lower() != "no")