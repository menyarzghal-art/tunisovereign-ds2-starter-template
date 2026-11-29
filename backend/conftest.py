import pytest


@pytest.fixture(autouse=True)
def _no_agent_autorun(monkeypatch):
    """Tests must never start the real agent (it calls the LLM). test_agent_trigger.py
    switches it back on explicitly, with run_agent mocked."""
    monkeypatch.setenv("AGENT_AUTORUN", "false")
