import pytest


@pytest.fixture(autouse=True)
def _no_agent_autorun(monkeypatch):
    """Tests must never start the real agent (it calls the LLM). test_agent_trigger.py
    switches it back on explicitly, with run_agent mocked."""
    monkeypatch.setenv("AGENT_AUTORUN", "false")


@pytest.fixture(autouse=True)
def _deterministic_env(monkeypatch):
    """Same results on every machine, whatever the developer's .env says:
    MCP mock data (known stock), keyword Darja parser (no Groq call), no n8n webhook."""
    monkeypatch.setenv("MCP_DATA_SOURCE", "mock")
    monkeypatch.setenv("DARJA_USE_LLM", "false")
    monkeypatch.setenv("N8N_WEBHOOK_URL", "")
