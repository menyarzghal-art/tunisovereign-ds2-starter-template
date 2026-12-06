"""When the LLM fails, the run falls back with ONE warning line, not a traceback."""
import logging

from agent import llm as llm_module

GTIN = "06191234567890"


class FakeHTTPError(Exception):
    def __init__(self, status_code):
        super().__init__(f"Error code: {status_code}")
        self.status_code = status_code


def failing_llm(error):
    def boom():
        raise error
    return boom


def test_invalid_key_falls_back_with_a_single_warning(monkeypatch, caplog):
    monkeypatch.setattr(llm_module, "get_llm", failing_llm(FakeHTTPError(401)))
    with caplog.at_level(logging.WARNING):
        plan = llm_module.react_plan(GTIN, "Tunis", 3000)

    assert plan["source"] == "fallback" and plan["qty"] == 3000
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1 and "401" in warnings[0].getMessage()
    assert "GROQ_API_KEY" in warnings[0].getMessage()
    assert all(r.exc_info is None for r in caplog.records)      # no traceback


def test_unknown_model_and_rate_limit_have_their_own_message(monkeypatch, caplog):
    for status, word in ((404, "GROQ_MODEL"), (429, "rate limit")):
        caplog.clear()
        monkeypatch.setattr(llm_module, "get_llm", failing_llm(FakeHTTPError(status)))
        with caplog.at_level(logging.WARNING):
            llm_module.react_plan(GTIN, "Tunis", 3000)
        assert word in caplog.records[-1].getMessage()


def test_any_other_error_still_falls_back(monkeypatch, caplog):
    monkeypatch.setattr(llm_module, "get_llm", failing_llm(ValueError("bad json")))
    with caplog.at_level(logging.WARNING):
        plan = llm_module.react_plan(GTIN, "Tunis", 3000)
    assert plan["source"] == "fallback"
    assert "ValueError" in caplog.records[-1].getMessage()
    assert all(r.exc_info is None for r in caplog.records)
